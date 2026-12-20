package com.pulseroute.app.phone

import android.content.Context
import android.content.Intent
import android.os.Build
import android.util.Log
import com.pulseroute.app.NotificationForwarderService
import io.github.colonelpanic8.freefall.data.FreefallSettings
import io.github.colonelpanic8.freefall.skydive.overlay.overlayPermissionGranted
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.collect
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import java.time.LocalTime
import java.time.format.DateTimeFormatter

const val EXTRA_PHONE_RESULT = "com.pulseroute.app.phone.PHONE_RESULT"

data class PhoneAgentState(
    val active: Boolean = false,
    val phase: SessionPhase = SessionPhase.CONNECTING,
    val statusLine: String = "대기 중",
    val latestReply: String? = null,
    val goal: String? = null,
    val plan: List<PhonePlanItem> = emptyList(),
    val steps: List<PhoneActionStep> = emptyList(),
    val effects: Int = 0,
    val lastResult: SessionResult? = null,
    val errorBanner: String? = null,
    val log: String = "",
    val backendChecked: Boolean = false,
    val backendReady: Boolean? = null,
    val backendModel: String? = null,
    val backendError: String? = null,
)

/** Hosts the DeepSeek screen agent session and its foreground service. */
class PhoneAgentController internal constructor(
    private val app: Context,
) {
    val settings = FreefallSettings(app)
    private val client = PhoneAgentClient(app)

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
    private val mutableState = MutableStateFlow(PhoneAgentState())
    val state: StateFlow<PhoneAgentState> = mutableState.asStateFlow()

    private var activeJob: Job? = null
    private var activeRunner: PhoneAgentRunner? = null
    private var activeSession: PhoneAgentSession? = null
    private var activeTaskId: String? = null
    private var activeSource: String = "manual"

    private val timeFormat = DateTimeFormatter.ofPattern("HH:mm:ss")

    init {
        scope.launch {
            PhoneAgentRuntime.backgroundSince.collect { since ->
                val session = activeSession ?: return@collect
                if (since == null) {
                    runCatching { session.hideForForeground() }
                } else {
                    runCatching { session.refreshHud() }
                }
            }
        }
    }

    fun log(line: String) {
        val stamped = "[${LocalTime.now().format(timeFormat)}] $line"
        mutableState.update { state ->
            state.copy(log = (state.log + stamped + "\n").takeLast(MAX_LOG_CHARS))
        }
    }

    fun clearErrorBanner() {
        mutableState.update { it.copy(errorBanner = null) }
    }

    fun checkBackend() {
        log("하루 화면 비서 연결 확인 중")
        scope.launch {
            try {
                val health = client.health()
                val ready = health.ok && health.configured
                mutableState.update {
                    it.copy(
                        backendChecked = true,
                        backendReady = ready,
                        backendModel = health.model,
                        backendError = if (ready) null else health.error.ifBlank { "DeepSeek 키가 서버에 설정되지 않았습니다." },
                    )
                }
                if (ready) {
                    log("하루 화면 비서 연결 OK")
                } else {
                    log("하루 화면 비서 연결 실패 · ${health.error.ifBlank { "서버 설정 확인 필요" }}")
                }
            } catch (error: PhoneAgentException) {
                val message = error.message ?: "하루 서버에 연결하지 못했습니다."
                mutableState.update {
                    it.copy(backendChecked = true, backendReady = false, backendError = message)
                }
                log("하루 서버 연결 실패 · $message")
            }
        }
    }

    fun startOrFollowUp(
        goal: String,
        taskId: String? = null,
        source: String = "manual",
    ): Boolean {
        val clean = goal.trim()
        val running = activeRunner
        val cleanTaskId = taskId?.trim()?.takeIf { it.isNotEmpty() }
        if (running != null && mutableState.value.active) {
            if (cleanTaskId != null && cleanTaskId == activeTaskId) {
                return true
            }
            if (clean.isNotEmpty()) {
                running.sendFollowUp(clean)
                log("사용자 추가 지시: $clean")
            }
            return true
        }
        if (mutableState.value.active) return true
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.R) {
            mutableState.update { it.copy(errorBanner = "화면 캡처는 Android 11 이상에서 동작합니다.") }
            return false
        }
        if (!PhoneAgentAccessibilityService.isConnected()) {
            mutableState.update { it.copy(errorBanner = "접근성 서비스에서 하루 화면 제어를 켜주세요.") }
            return false
        }
        if (!overlayPermissionGranted(app)) {
            mutableState.update { it.copy(errorBanner = "HUD와 잉크 표시를 위해 '다른 앱 위에 표시' 권한을 허용하세요.") }
            return false
        }
        if (clean.isEmpty()) {
            mutableState.update { it.copy(errorBanner = "먼저 지시를 입력하거나 음성 입력 버튼으로 말하세요.") }
            return false
        }
        val previous = mutableState.value
        mutableState.value =
            previous.copy(
                active = true,
                phase = SessionPhase.CONNECTING,
                statusLine = "하루 화면 제어 준비 중…",
                latestReply = null,
                goal = clean,
                plan = emptyList(),
                steps = emptyList(),
                effects = 0,
                errorBanner = null,
                lastResult = null,
            )
        activeTaskId = cleanTaskId
        activeSource = source.ifBlank { "manual" }
        log("화면 비서 세션 시작 요청: $clean (source=${activeSource}, task=${cleanTaskId ?: "-"})")
        if (!PhoneAgentSessionService.start(app)) {
            mutableState.update {
                it.copy(active = false, statusLine = "백그라운드 서비스를 시작하지 못했습니다.", errorBanner = "Android가 백그라운드 세션을 거부했습니다.")
            }
            log("포그라운드 서비스 시작 실패")
            return false
        }
        activeJob =
            scope.launch {
                var runner: PhoneAgentRunner? = null
                val taskIdLocal = cleanTaskId
                val sourceLocal = activeSource
                try {
                    if (taskIdLocal != null) {
                        runCatching { client.startTask(taskIdLocal) }
                    }
                    val createdSession =
                        PhoneAgentSession(
                            app = app,
                            settings = settings,
                            onOpenApp = { openSettings -> openApp(openSettings) },
                            onEndRequested = { endSession() },
                        )
                    val createdRunner = PhoneAgentRunner(createdSession, client, settings)
                    runner = createdRunner
                    activeRunner = createdRunner
                    activeSession = createdSession
                    log("DeepSeek Phone 세션 시작 · 서버=${NotificationForwarderService.resolveBaseUrl(app)}")
                    val result =
                        createdRunner.run(clean) { progress ->
                            mutableState.update { state ->
                                state.copy(
                                    active = true,
                                    phase = progress.phase,
                                    statusLine = progress.statusLine,
                                    latestReply = progress.latestReply ?: state.latestReply,
                                    goal = progress.goal ?: state.goal,
                                    plan = if (progress.plan.isNotEmpty()) progress.plan else state.plan,
                                    steps = progress.steps,
                                    effects = progress.effects,
                                )
                            }
                        }
                    mutableState.update { state ->
                        state.copy(
                            active = false,
                            phase = SessionPhase.LISTENING,
                            statusLine = result.summary,
                            latestReply = result.latestReply ?: state.latestReply,
                            goal = result.goal ?: state.goal,
                            plan = result.plan.ifEmpty { state.plan },
                            steps = result.steps,
                            effects = result.effects,
                            lastResult = result,
                            errorBanner = result.summary.takeIf { result.outcome == SessionOutcome.FAILED || result.outcome == SessionOutcome.UNKNOWN },
                        )
                    }
                    if (result.outcome == SessionOutcome.COMPLETED || result.outcome == SessionOutcome.FAILED) {
                        val status = if (result.outcome == SessionOutcome.COMPLETED) "COMPLETED" else "FAILED"
                        val analysis =
                            runCatching {
                                client.submitPhoneResult(
                                    taskId = taskIdLocal,
                                    goal = clean,
                                    source = sourceLocal,
                                    status = status,
                                    outcome = result.outcome.name,
                                    reply = result.latestReply.orEmpty(),
                                    summary = result.summary,
                                    steps = result.steps,
                                    plan = result.plan,
                                )
                            }.getOrNull()
                        log(
                            if (analysis.isNullOrBlank()) {
                                "휴대폰 작업 결과를 앱에 전달했습니다."
                            } else {
                                "휴대폰 작업 결과 분석: ${analysis.replace(Regex("\\s+"), " ").take(120)}"
                            },
                        )
                        returnToOriginalApp()
                    }
                    log("세션 종료 · ${result.summary}")
                } catch (_: CancellationException) {
                    mutableState.update {
                        it.copy(active = false, phase = SessionPhase.LISTENING, statusLine = "중지됨")
                    }
                    log("세션 취소")
                } catch (error: Exception) {
                    Log.e("PhoneAgent", "controller session failed", error)
                    val message = error.message ?: "${error.javaClass.simpleName}: DeepSeek Phone 세션을 시작하지 못했습니다."
                    mutableState.update {
                        it.copy(active = false, phase = SessionPhase.LISTENING, statusLine = message, errorBanner = message)
                    }
                    log("세션 실패: $message")
                } finally {
                    if (activeRunner === runner) {
                        activeRunner = null
                        activeSession = null
                        activeTaskId = null
                        activeSource = "manual"
                    }
                    if (activeJob === coroutineContext[Job]) activeJob = null
                    if (mutableState.value.active) {
                        mutableState.update {
                            it.copy(active = false, phase = SessionPhase.LISTENING, statusLine = "중지됨")
                        }
                    }
                    PhoneAgentSessionService.stop(app)
                }
            }
        return true
    }

    fun sendFollowUp(text: String) {
        val clean = text.trim()
        if (clean.isEmpty()) return
        val runner = activeRunner
        if (runner == null || !mutableState.value.active) {
            log("실행 중인 세션이 없습니다.")
            return
        }
        runner.sendFollowUp(clean)
        log("사용자: $clean")
    }

    fun endSession() {
        val runner = activeRunner
        if (runner == null) {
            activeJob?.cancel()
            activeJob = null
            if (mutableState.value.active) {
                mutableState.update { it.copy(active = false, statusLine = "중지됨") }
                PhoneAgentSessionService.stop(app)
                log("세션 중지")
            }
            return
        }
        log("사용자 중지 요청")
        runner.cancel()
        activeJob?.cancel()
        activeJob = null
        activeRunner = null
        activeSession = null
        activeTaskId = null
        activeSource = "manual"
        mutableState.update {
            it.copy(active = false, phase = SessionPhase.LISTENING, statusLine = "중지됨", errorBanner = null)
        }
        PhoneAgentSessionService.stop(app)
    }

    fun interruptSession(reason: String) {
        activeRunner?.cancel()
        activeJob?.cancel()
        activeJob = null
        activeRunner = null
        activeSession = null
        activeTaskId = null
        activeSource = "manual"
        mutableState.update {
            it.copy(active = false, phase = SessionPhase.LISTENING, statusLine = reason, errorBanner = reason)
        }
        log("세션 중단: $reason")
        PhoneAgentSessionService.stop(app)
    }

    fun isSessionActive(): Boolean = mutableState.value.active

    fun runDiagnostics() {
        scope.launch {
            log("진단 시작")
            val service = PhoneAgentAccessibilityService.instance
            if (service == null) {
                log("접근성 서비스가 꺼져 있습니다.")
            } else if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
                try {
                    service.captureFrame().use { frame ->
                        val display = frame.display
                        log(
                            "화면 캡처 OK · ${display.screenWidth}x${display.screenHeight} " +
                                "→ ${display.width}x${display.height}",
                        )
                    }
                } catch (error: Exception) {
                    log("화면 캡처 실패: ${error.message ?: error.javaClass.simpleName}")
                }
            } else {
                log("화면 캡처는 Android 11 이상에서 지원됩니다.")
            }
            try {
                val health = client.health()
                val ready = health.ok && health.configured
                mutableState.update {
                    it.copy(
                        backendChecked = true,
                        backendReady = ready,
                        backendModel = health.model,
                        backendError = if (ready) null else health.error.ifBlank { "DeepSeek 키가 서버에 설정되지 않았습니다." },
                    )
                }
                if (ready) {
                    log("DeepSeek 연결 OK · ${health.model}")
                } else {
                    log("DeepSeek 연결 실패 · ${health.error.ifBlank { "서버에 DeepSeek 키가 없습니다." }}")
                }
            } catch (error: Exception) {
                val message = error.message ?: "DeepSeek 서버에 연결하지 못했습니다."
                mutableState.update {
                    it.copy(backendChecked = true, backendReady = false, backendError = message)
                }
                log("DeepSeek 연결 실패 · $message")
            }
        }
    }

    private fun returnToOriginalApp() {
        val intent =
            Intent(app, com.pulseroute.app.MainActivity::class.java).apply {
                addFlags(
                    Intent.FLAG_ACTIVITY_NEW_TASK or
                        Intent.FLAG_ACTIVITY_SINGLE_TOP or
                        Intent.FLAG_ACTIVITY_CLEAR_TOP,
                )
                putExtra(EXTRA_PHONE_RESULT, true)
            }
        runCatching { app.startActivity(intent) }
    }

    private fun openApp(openSettings: Boolean) {
        val targetCls =
            if (openSettings) {
                PhoneAgentActivity::class.java
            } else {
                com.pulseroute.app.MainActivity::class.java
            }
        val intent =
            Intent(app, targetCls).apply {
                addFlags(
                    Intent.FLAG_ACTIVITY_NEW_TASK or
                        Intent.FLAG_ACTIVITY_SINGLE_TOP or
                        Intent.FLAG_ACTIVITY_CLEAR_TOP,
                )
                if (openSettings) putExtra(PhoneAgentActivity.EXTRA_OPEN_SETTINGS, true)
            }
        runCatching { app.startActivity(intent) }
    }

    private companion object {
        const val MAX_LOG_CHARS = 9_000
    }
}
