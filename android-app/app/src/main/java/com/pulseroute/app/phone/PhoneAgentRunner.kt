package com.pulseroute.app.phone

import android.util.Log
import io.github.colonelpanic8.freefall.control.CaptureRejected
import io.github.colonelpanic8.freefall.control.PortalCommand
import io.github.colonelpanic8.freefall.control.PortalCommandFailure
import io.github.colonelpanic8.freefall.control.ScreenPoint
import io.github.colonelpanic8.freefall.control.ScreenPrimitives
import io.github.colonelpanic8.freefall.data.FreefallSettings
import io.github.colonelpanic8.freefall.skydive.InputVisual
import io.github.colonelpanic8.freefall.skydive.SkydiveDisplay
import io.github.colonelpanic8.freefall.skydive.overlay.HudTone
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.channels.ClosedReceiveChannelException
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.delay
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.isActive
import kotlinx.coroutines.withContext
import kotlin.math.roundToInt

/**
 * Runs the observe -> DeepSeek plan -> execute phone-action loop.
 *
 * The session stays alive after a goal finishes so the user can send a follow-up.
 */
internal class PhoneAgentRunner(
    private val session: PhoneAgentSession,
    private val client: PhoneAgentClient,
    private val settings: FreefallSettings,
    private val nanoTime: () -> Long = System::nanoTime,
) {
    private val followUps = Channel<String>(Channel.UNLIMITED)

    @Volatile
    private var isStopped = false

    private val steps = mutableListOf<PhoneActionStep>()
    private var effects = 0
    private var latestReply: String? = null
    private var latestGoal: String? = null
    private var latestPlan: List<PhonePlanItem> = emptyList()
    private var report: (SessionProgress) -> Unit = {}

    fun sendFollowUp(text: String) {
        val clean = text.trim()
        if (clean.isEmpty() || isStopped) return
        followUps.trySend(clean)
    }

    fun cancel() {
        isStopped = true
        followUps.close()
    }

    suspend fun run(
        initialGoal: String,
        onProgress: (SessionProgress) -> Unit,
    ): SessionResult {
        report = onProgress
        try {
            progress(SessionPhase.CONNECTING, "하루 화면 비서 준비 중…")
            session.awaitBackground()
            val goal = initialGoal.trim()
            latestGoal = goal
            val outcome = executeGoal(goal)
            return when (outcome) {
                is GoalOutcome.Failed -> {
                    withContext(NonCancellable) { runCatching { session.showStopReason(outcome.message) } }
                    finish(SessionOutcome.FAILED, outcome.message)
                }

                GoalOutcome.Cancelled -> finish(SessionOutcome.CANCELLED, "세션을 중지했습니다.")

                is GoalOutcome.Done -> {
                    val reply = outcome.reply?.takeIf { it.isNotBlank() }
                    if (reply != null) {
                        latestReply = reply
                        withContext(NonCancellable) { runCatching { session.showReply(reply) } }
                    }
                    val summary = reply ?: "작업을 마쳤습니다."
                    progress(SessionPhase.LISTENING, summary, goal = latestGoal, plan = latestPlan)
                    finish(SessionOutcome.COMPLETED, summary)
                }
            }
        } catch (error: CancellationException) {
            throw error
        } catch (error: CaptureRejected) {
            val message =
                if (error.secure) {
                    "현재 앱은 보안 화면이라 캡처할 수 없습니다. 해당 화면을 닫고 다시 시도하세요."
                } else {
                    "화면을 캡처하지 못했습니다. 잠금 해제 상태와 접근성 서비스를 확인하세요."
                }
            withContext(NonCancellable) { runCatching { session.showStopReason(message) } }
            return finish(SessionOutcome.FAILED, message)
        } catch (error: PhoneAgentException) {
            val message = error.message ?: "하루 화면 비서 요청에 실패했습니다."
            withContext(NonCancellable) { runCatching { session.showStopReason(message) } }
            return finish(SessionOutcome.FAILED, message)
        } catch (error: Exception) {
            Log.e("PhoneAgent", "session failed", error)
            val message = error.message ?: "${error.javaClass.simpleName}: 화면 비서 세션에 실패했습니다."
            withContext(NonCancellable) { runCatching { session.showStopReason(message) } }
            return finish(SessionOutcome.FAILED, message)
        } finally {
            withContext(NonCancellable) { runCatching { session.close() } }
        }
    }

    private suspend fun executeGoal(goal: String): GoalOutcome {
        val effort = settings.current.effort
        var previousReply: String? = null
        val history = mutableListOf<PhoneAgentHistoryEntry>()
        val goalFollowUps = mutableListOf<String>()
        val installedApps = session.installedApps()
        var forceScreen = false
        var step = 0
        val goalText = goal.trim()
        latestGoal = goalText
        var planItems: List<PhonePlanItem> = emptyList()
        var previousActive: String? = null
        var previousActionsOk: Boolean? = null
        client.openStream()
        try {
            suspend fun drainFollowUps() {
                while (true) {
                    val received = followUps.tryReceive()
                    val text = received.getOrNull() ?: break
                    if (text.isNotBlank()) goalFollowUps += text
                }
            }

            suspend fun publishPlan(
                status: String,
                tone: HudTone = HudTone.ACTING,
            ) {
                latestGoal = goalText
                latestPlan = planItems
                progress(SessionPhase.ACTING, status, goal = goalText, plan = planItems)
                withContext(NonCancellable) {
                    runCatching { session.showPlan(goalText, planItems, status, tone) }
                }
            }

            while (currentCoroutineContext().isActive && !isStopped) {
                currentCoroutineContext().ensureActive()
                if (isStopped) return GoalOutcome.Cancelled
                drainFollowUps()
                session.awaitBackground()
                if (isStopped) return GoalOutcome.Cancelled
                if (step == 0) {
                    val fastKey = fastLocalNavKey(goal)
                    if (fastKey != null) {
                        val res = executeAction(PhoneAgentAction.Key(fastKey))
                        steps += PhoneActionStep(steps.size + 1, res.kind, res.detail, if (res.ok) "ok" else "failed", 2L)
                        val sentence = if (fastKey == "back") "뒤로 이동한다" else "홈으로 이동한다"
                        planItems = listOf(PhonePlanItem(sentence, if (res.ok) PhonePlanStatus.DONE else PhonePlanStatus.FAILED))
                        publishPlan(res.detail, if (res.ok) HudTone.LISTENING else HudTone.MUTED_OR_WARN)
                        if (res.ok) return GoalOutcome.Done("${res.detail} 완료했어요.")
                    }
                    val fastApp = fastLocalOpenApp(goal, installedApps)
                    if (fastApp != null) {
                        val res = executeAction(PhoneAgentAction.OpenApp(fastApp))
                        steps += PhoneActionStep(steps.size + 1, res.kind, res.detail, if (res.ok) "ok" else "failed", 2L)
                        planItems =
                            listOf(
                                PhonePlanItem(
                                    "${fastApp} 앱을 연다",
                                    if (res.ok) PhonePlanStatus.DONE else PhonePlanStatus.FAILED,
                                ),
                            )
                        publishPlan(res.detail, if (res.ok) HudTone.LISTENING else HudTone.MUTED_OR_WARN)
                        if (res.ok) return GoalOutcome.Done("${fastApp} 앱을 열었어요.")
                    }
                }
                step++
                if (planItems.isEmpty()) {
                    planItems = listOf(PhonePlanItem(goalText, PhonePlanStatus.ACTIVE))
                }
                publishPlan(if (step == 1) "화면을 보고 있어요…" else "다음 문장을 준비하고 있어요…")
                val foregroundApp = session.foregroundApp()
                val uiNodes = session.dumpUiNodes()
                val useTreeOnly = !forceScreen && uiNodes.size >= 3
                forceScreen = false
                val captured = if (useTreeOnly) null else session.captureScreen()
                val displayInfo = captured?.display ?: session.currentDisplayFallback()
                val plan =
                    client.plan(
                        PhoneAgentRequest(
                            goal = goalText,
                            step = step,
                            maxSteps = 0,
                            display = displayInfo,
                            jpeg = captured?.jpeg,
                            history = history.toList(),
                            followUps = goalFollowUps.toList(),
                            previousReply = previousReply,
                            effort = effort,
                            installedApps = installedApps,
                            uiNodes = uiNodes,
                            foregroundApp = foregroundApp,
                            plan = planItems.map { it.text },
                            completed = planItems.filter { it.status == PhonePlanStatus.DONE }.map { it.text },
                        ),
                    )
                val completed = linkedSetOf<String>()
                planItems.filter { it.status == PhonePlanStatus.DONE }.forEach { completed += it.text }
                plan.completed.forEach { item ->
                    val text = item.trim()
                    if (text.isNotEmpty()) completed += text
                }
                val incomingPlan = plan.plan.map { it.trim() }.filter { it.isNotEmpty() }
                val ordered =
                    incomingPlan.ifEmpty {
                        planItems.map { it.text }.ifEmpty {
                            listOf(plan.sentence.trim().takeIf { it.isNotEmpty() } ?: goalText)
                        }
                    }
                val newActive =
                    plan.sentence.trim().takeIf { it.isNotEmpty() }
                        ?: ordered.firstOrNull { it !in completed }
                if (!previousActive.isNullOrBlank() && previousActive != newActive && previousActionsOk != false) {
                    completed += previousActive.orEmpty()
                }
                val activeText = newActive?.takeIf { it in ordered } ?: ordered.firstOrNull { it !in completed }
                planItems =
                    ordered.map { text ->
                        when {
                            text in completed -> PhonePlanItem(text, PhonePlanStatus.DONE)
                            text == activeText -> PhonePlanItem(text, PhonePlanStatus.ACTIVE)
                            else -> PhonePlanItem(text, PhonePlanStatus.PENDING)
                        }
                    }
                if (planItems.isEmpty()) {
                    planItems = listOf(PhonePlanItem(goalText, PhonePlanStatus.ACTIVE))
                }
                val currentSentence = activeText ?: planItems.firstOrNull { it.status == PhonePlanStatus.ACTIVE }?.text
                if (plan.actions.isNotEmpty()) {
                    delay(380L)
                }
                if (plan.reply.isNotBlank()) {
                    latestReply = plan.reply
                    previousReply = plan.reply
                    withContext(NonCancellable) { runCatching { session.showReply(plan.reply) } }
                }
                publishPlan(currentSentence ?: "다음 동작 준비 중")
                if (plan.actions.isEmpty()) {
                    if (plan.done || plan.sentenceDone) {
                        planItems =
                            planItems.map {
                                if (it.text == currentSentence) it.copy(status = PhonePlanStatus.DONE) else it
                            }
                    }
                    previousActive = currentSentence
                    previousActionsOk = true
                    publishPlan(plan.reply.ifBlank { "완료" }, HudTone.LISTENING)
                    return GoalOutcome.Done(plan.reply.ifBlank { plan.status })
                }
                val beforeScreenVer = session.screenVersion()
                val details = mutableListOf<String>()
                var failed = false
                for (action in plan.actions) {
                    currentCoroutineContext().ensureActive()
                    if (isStopped) return GoalOutcome.Cancelled
                    val started = nanoTime()
                    if (action is PhoneAgentAction.NeedScreen) {
                        forceScreen = true
                        details += "화면 이미지 요청"
                        continue
                    }
                    val result = executeAction(action, uiNodes)
                    details += result.detail
                    if (!result.ok) failed = true
                    if (action is PhoneAgentAction.Draw && !action.label.isNullOrBlank()) {
                        val label = action.label.trim()
                        latestReply = label
                        previousReply = label
                        withContext(NonCancellable) { runCatching { session.showReply(label) } }
                    }
                    steps +=
                        PhoneActionStep(
                            number = steps.size + 1,
                            kind = result.kind,
                            detail = result.detail,
                            status = if (result.ok) "ok" else "failed",
                            durationMs = (nanoTime() - started) / 1_000_000,
                        )
                    publishPlan(currentSentence ?: result.detail)
                    if (!result.ok) {
                        delay(180)
                    }
                }
                history +=
                    PhoneAgentHistoryEntry(
                        step = step,
                        action = details.joinToString("; ").take(420),
                        result =
                            if (failed) {
                                "일부 동작을 실행하지 못했습니다. 현재 화면을 다시 보고 다음 동작을 결정하세요."
                            } else {
                                "동작 완료. 현재 화면을 확인하세요."
                            },
                        status = plan.status,
                    )
                previousActive = currentSentence
                previousActionsOk = !failed
                if (!failed && (plan.sentenceDone || plan.done)) {
                    planItems =
                        planItems.map {
                            if (it.text == currentSentence) it.copy(status = PhonePlanStatus.DONE) else it
                        }
                } else if (failed) {
                    planItems =
                        planItems.map {
                            if (it.text == currentSentence) it.copy(status = PhonePlanStatus.FAILED) else it
                        }
                }
                publishPlan(currentSentence ?: "계속 진행 중")
                if (plan.done) {
                    return GoalOutcome.Done(plan.reply.ifBlank { plan.status })
                }
                if (steps.size > 0) {
                    session.awaitScreenChange(beforeScreenVer, 450L)
                }
            }
            return GoalOutcome.Cancelled
        } finally {
            client.closeStream()
        }
    }

    private suspend fun executeAction(
        action: PhoneAgentAction,
        uiNodes: List<UiNodeCandidate> = emptyList(),
    ): ActionResult {
        return try {
            when (action) {
                is PhoneAgentAction.Tap -> {
                    val display = session.currentDisplay
                    val point = screenPoint(display, action.x, action.y)
                    session.showInput(InputVisual.Tap(point))
                    session.perform(ScreenPrimitives.tap(point), "탭하는 중")
                    effects++
                    ActionResult("tap", "탭 (${point.x}, ${point.y})")
                }

                is PhoneAgentAction.LongPress -> {
                    val display = session.currentDisplay
                    val point = screenPoint(display, action.x, action.y)
                    session.showInput(InputVisual.Tap(point, longPress = true))
                    session.perform(
                        ScreenPrimitives.swipe(point, point, ScreenPrimitives.LONG_PRESS_MS),
                        "길게 누르는 중",
                    )
                    effects++
                    ActionResult("long_press", "길게 누름 (${point.x}, ${point.y})")
                }

                is PhoneAgentAction.Swipe -> {
                    val display = session.currentDisplay
                    val start = screenPoint(display, action.x1, action.y1)
                    val end = screenPoint(display, action.x2, action.y2)
                    val duration = action.durationMs.coerceIn(120, 1800)
                    session.showInput(InputVisual.Swipe(start, end, duration))
                    session.perform(ScreenPrimitives.swipe(start, end, duration), "스와이프 중")
                    effects++
                    ActionResult("swipe", "스와이프 (${start.x}, ${start.y}) → (${end.x}, ${end.y})")
                }

                is PhoneAgentAction.Scroll -> {
                    val display = session.currentDisplay
                    val x = screenPoint(display, action.x, action.y).x
                    val centerY = (action.y / 1000f * display.screenHeight).roundToInt().coerceIn(0, display.screenHeight - 1)
                    val available = display.screenHeight * 0.62f
                    val distance = (available * action.amount.coerceIn(0.1f, 1.0f)).roundToInt().coerceAtLeast(120)
                    val half = distance / 2
                    val margin = (display.screenHeight * 0.06f).roundToInt().coerceAtLeast(40)
                    val startY: Int
                    val endY: Int
                    if (action.direction == "down") {
                        startY = (centerY + half).coerceIn(margin, display.screenHeight - margin)
                        endY = (centerY - half).coerceIn(margin, display.screenHeight - margin)
                    } else {
                        startY = (centerY - half).coerceIn(margin, display.screenHeight - margin)
                        endY = (centerY + half).coerceIn(margin, display.screenHeight - margin)
                    }
                    val start = ScreenPoint(x, startY)
                    val end = ScreenPoint(x, endY)
                    session.showInput(InputVisual.Swipe(start, end, 300))
                    session.perform(ScreenPrimitives.swipe(start, end, 300), "스크롤 중")
                    effects++
                    ActionResult("scroll", "스크롤 ${action.direction} (${start.y} → ${end.y})")
                }

                is PhoneAgentAction.TypeText -> {
                    if (action.text.isEmpty()) {
                        ActionResult("type", "입력할 텍스트 없음", ok = false)
                    } else {
                        session.perform(
                            ScreenPrimitives.inputCommand(action.text, action.clear),
                            "텍스트 입력 중",
                        )
                        effects++
                        ActionResult("type", "텍스트 입력: ${action.text.take(28)}${if (action.text.length > 28) "…" else ""}")
                    }
                }

                is PhoneAgentAction.Key -> performKey(action.key)
                is PhoneAgentAction.OpenApp -> {
                    val ok = session.openApp(action.app)
                    if (ok) {
                        effects++
                        delay(650L)
                    }
                    ActionResult(
                        "open_app",
                        if (ok) "${action.app} 실행" else "${action.app} 앱을 찾지 못했습니다",
                        ok = ok,
                    )
                }
                is PhoneAgentAction.ClickNode -> {
                    val node = uiNodes.firstOrNull { it.id == action.nodeId }
                    if (node == null) {
                        ActionResult("click_node", "노드 #${action.nodeId}을 찾지 못했습니다", ok = false)
                    } else {
                        val point = ScreenPoint(node.px, node.py)
                        session.showInput(InputVisual.Tap(point))
                        session.perform(ScreenPrimitives.tap(point), "누르는 중")
                        effects++
                        ActionResult("click_node", "'${node.label.take(20)}' 클릭")
                    }
                }
                PhoneAgentAction.NeedScreen -> ActionResult("need_screen", "화면 캡처 전환")
                is PhoneAgentAction.Wait -> {
                    delay(action.ms.coerceIn(80, 5000))
                    ActionResult("wait", "${action.ms}ms 대기")
                }

                is PhoneAgentAction.Draw -> {
                    val display = session.currentDisplay
                    val points =
                        action.points.map { (x, y) ->
                            val fx = (x / 1000f * display.width).roundToInt().coerceIn(0, display.width - 1).toFloat()
                            val fy = (y / 1000f * display.height).roundToInt().coerceIn(0, display.height - 1).toFloat()
                            fx to fy
                        }
                    val error = session.drawMark(points, action.color, action.size, action.label)
                    if (error != null) {
                        ActionResult("draw", error, ok = false)
                    } else {
                        ActionResult("draw", action.label?.let { "주석: ${it.take(60)}" } ?: "화면 잉크 표시")
                    }
                }

                PhoneAgentAction.ClearInk -> {
                    session.clearInk()
                    ActionResult("clear_ink", "잉크 지움")
                }
            }
        } catch (error: PortalCommandFailure) {
            ActionResult(action.kind, error.message ?: "동작이 거부되었습니다.", ok = false)
        } catch (error: IllegalArgumentException) {
            ActionResult(action.kind, error.message ?: "동작을 실행할 수 없습니다.", ok = false)
        } catch (error: PhoneAgentException) {
            ActionResult(action.kind, error.message ?: "동작을 실행할 수 없습니다.", ok = false)
        }
    }

    private suspend fun performKey(key: String): ActionResult {
        val (command, label) =
            when (key) {
                "enter" -> ScreenPrimitives.key(ScreenPrimitives.KEYCODE_ENTER) to "Enter"
                "back" -> ScreenPrimitives.global(ScreenPrimitives.GLOBAL_BACK) to "뒤로"
                "home" -> ScreenPrimitives.global(ScreenPrimitives.GLOBAL_HOME) to "홈"
                "delete" -> ScreenPrimitives.key(67) to "백스페이스"
                "tab" -> ScreenPrimitives.key(61) to "Tab"
                else -> return ActionResult("key", "지원하지 않는 키: $key", ok = false)
            }
        session.perform(command, "$label 입력 중")
        effects++
        return ActionResult("key", label)
    }

    private fun screenPoint(
        display: SkydiveDisplay,
        normalizedX: Float,
        normalizedY: Float,
    ): ScreenPoint =
        ScreenPoint(
            (normalizedX.coerceIn(0f, 1000f) / 1000f * display.screenWidth).roundToInt().coerceIn(0, display.screenWidth - 1),
            (normalizedY.coerceIn(0f, 1000f) / 1000f * display.screenHeight).roundToInt().coerceIn(0, display.screenHeight - 1),
        )

    private fun progress(
        phase: SessionPhase,
        statusLine: String,
        stepsArg: List<PhoneActionStep> = steps.toList(),
        effectsArg: Int = effects,
        goal: String? = latestGoal,
        plan: List<PhonePlanItem> = latestPlan,
    ) {
        report(
            SessionProgress(
                phase = phase,
                statusLine = statusLine,
                latestReply = latestReply,
                steps = stepsArg,
                effects = effectsArg,
                goal = goal,
                plan = plan,
            ),
        )
    }

    private fun finish(
        outcome: SessionOutcome,
        summary: String,
    ): SessionResult =
        SessionResult(
            outcome = outcome,
            summary = summary,
            effects = effects,
            steps = steps.toList(),
            latestReply = latestReply,
            goal = latestGoal,
            plan = latestPlan,
        )

    private sealed interface GoalOutcome {
        data class Done(val reply: String) : GoalOutcome

        data class Failed(val message: String) : GoalOutcome

        data object Cancelled : GoalOutcome
    }

    private data class ActionResult(
        val kind: String,
        val detail: String,
        val ok: Boolean = true,
    )

    private fun fastLocalNavKey(goal: String): String? {
        val g = goal.trim().lowercase()
        return when {
            g in setOf("홈", "홈으로", "홈으로 가", "홈으로 가줘", "홈 화면", "go home", "home") -> "home"
            g in setOf("뒤로", "뒤로 가", "뒤로 가줘", "이전", "go back", "back") -> "back"
            g in setOf("최근 앱", "앱 전환", "recents") -> "recents"
            else -> null
        }
    }

    private fun previewActionText(action: PhoneAgentAction?): String =
        when (action) {
            is PhoneAgentAction.OpenApp -> "${action.app} 앱을 열게요"
            is PhoneAgentAction.ClickNode -> "화면 항목(#${action.nodeId})을 누를게요"
            PhoneAgentAction.NeedScreen -> "화면을 자세히 볼게요"
            is PhoneAgentAction.Tap -> "화면을 누를게요"
            is PhoneAgentAction.LongPress -> "길게 누를게요"
            is PhoneAgentAction.Swipe -> "화면을 밀어 넘길게요"
            is PhoneAgentAction.Scroll -> "화면을 스크롤할게요"
            is PhoneAgentAction.TypeText -> "'${action.text.take(16)}' 입력할게요"
            is PhoneAgentAction.Key -> "${action.key} 키를 누를게요"
            is PhoneAgentAction.Wait -> "잠시 기다릴게요"
            is PhoneAgentAction.Draw -> "화면에 표시할게요"
            PhoneAgentAction.ClearInk -> "표시를 지울게요"
            null -> "다음 동작 준비 중"
        }

    private fun fastLocalOpenApp(
        goal: String,
        installedApps: List<String>,
    ): String? {
        val raw = goal.trim()
        val lower = raw.lowercase()
        val en = Regex("""^(?:open|launch|start)\s+(.+?)(?:\s+app)?[.!]?$""", RegexOption.IGNORE_CASE).find(raw)
        val ko = Regex("""^(.+?)\s*(?:앱\s*)?(?:열어줘|열어|켜줘|켜|실행해줘|실행해|실행)[.!]?$""").find(raw)
        val candidate =
            when {
                en != null -> en.groupValues[1].trim().takeIf { !it.contains(" and ") && !it.contains(" then ") }
                ko != null -> ko.groupValues[1].trim().takeIf { !lower.contains("에서") && !lower.contains("검색") && !lower.contains("하고") }
                else -> null
            } ?: return null
        val norm = candidate.lowercase().replace(Regex("[\\s._-]+"), "")
        if (norm.isEmpty()) return null
        // Allow fast-path when candidate is a simple single-app launch (openApp uses dynamic PackageManager matching)
        return candidate
    }

    private companion object {
        const val ACTION_SETTLE_MS = 220L
    }
}

private val PhoneAgentAction.kind: String
    get() =
        when (this) {
            is PhoneAgentAction.Tap -> "tap"
            is PhoneAgentAction.LongPress -> "long_press"
            is PhoneAgentAction.Swipe -> "swipe"
            is PhoneAgentAction.Scroll -> "scroll"
            is PhoneAgentAction.TypeText -> "type"
            is PhoneAgentAction.Key -> "key"
            is PhoneAgentAction.OpenApp -> "open_app"
            is PhoneAgentAction.ClickNode -> "click_node"
            PhoneAgentAction.NeedScreen -> "need_screen"
            is PhoneAgentAction.Wait -> "wait"
            is PhoneAgentAction.Draw -> "draw"
            PhoneAgentAction.ClearInk -> "clear_ink"
        }
