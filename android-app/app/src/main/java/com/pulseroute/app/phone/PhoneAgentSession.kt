package com.pulseroute.app.phone

import android.app.KeyguardManager
import android.content.Context
import android.graphics.Bitmap
import android.os.Build
import android.os.PowerManager
import android.widget.Toast
import io.github.colonelpanic8.freefall.control.CaptureRejected
import io.github.colonelpanic8.freefall.control.PortalCommand
import io.github.colonelpanic8.freefall.data.FreefallSettings
import io.github.colonelpanic8.freefall.data.OverlayRestMode
import io.github.colonelpanic8.freefall.skydive.InkPoint
import io.github.colonelpanic8.freefall.skydive.InputVisual
import io.github.colonelpanic8.freefall.skydive.ScreenFrame
import io.github.colonelpanic8.freefall.skydive.SkydiveDisplay
import io.github.colonelpanic8.freefall.skydive.SkydiveInk
import io.github.colonelpanic8.freefall.skydive.overlay.FreefallHudOverlay
import io.github.colonelpanic8.freefall.skydive.overlay.HudActions
import io.github.colonelpanic8.freefall.skydive.overlay.HudPlanItem
import io.github.colonelpanic8.freefall.skydive.overlay.HudPlanState
import io.github.colonelpanic8.freefall.skydive.overlay.HudTone
import io.github.colonelpanic8.freefall.skydive.overlay.SkydiveInkOverlay
import io.github.colonelpanic8.freefall.skydive.overlay.overlayPermissionGranted
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.withContext
import java.io.ByteArrayOutputStream
import kotlin.math.hypot

/** Captures the phone screen and executes DeepSeek actions, with HUD and ink feedback. */
internal class PhoneAgentSession(
    private val app: Context,
    private val settings: FreefallSettings,
    private val transport: AccessibilityScreenTransport = AccessibilityScreenTransport(),
    private val onOpenApp: (openSettings: Boolean) -> Unit,
    private val onEndRequested: () -> Unit,
) {
    private val keyguard = checkNotNull(app.getSystemService(KeyguardManager::class.java))
    private val power = checkNotNull(app.getSystemService(PowerManager::class.java))
    private val density = app.resources.displayMetrics.density

    private var inkOverlay: SkydiveInkOverlay? = null
    private var hudOverlay: FreefallHudOverlay? = null
    private var keepBannerOnClose = false

    @Volatile
    private var display: SkydiveDisplay? = null
    private var lastActionLabel: String? = null
    private var activeTone: HudTone = HudTone.LISTENING
    private var lastStatus: String = "대기 중"
    private var lastTone: HudTone = HudTone.LISTENING
    private var lastWarning: Boolean = false
    private var goalText: String? = null
    private var planItems: List<HudPlanItem> = emptyList()

    val currentDisplay: SkydiveDisplay
        get() = display ?: error("화면 크기를 아직 확인하지 못했습니다.")

    private val hudActions =
        object : HudActions {
            override fun onClearInk() {
                inkOverlay?.clearMarks()
            }

            override fun onOpenApp() = onOpenApp(false)

            override fun onOpenSettings() = onOpenApp(true)

            override fun onEndSession() = onEndRequested()

            override fun onSetEffort(effort: String) = settings.setEffort(effort)

            override fun onSetTapFeedback(enabled: Boolean) = settings.setTapFeedback(enabled)

            override fun onSetShowInk(enabled: Boolean) {
                settings.setShowInk(enabled)
                if (Build.VERSION.SDK_INT >= 26) inkOverlay?.setMarksVisible(enabled)
            }

            override fun onSetRestMode(mode: OverlayRestMode) = settings.setRestMode(mode)

            override fun onBoundsChanged() {
                if (Build.VERSION.SDK_INT >= 26) inkOverlay?.refreshLayout()
            }
        }

    private fun checkScreen() {
        if (keyguard.isKeyguardLocked || !power.isInteractive) {
            throw PhoneAgentException("화면 잠금을 해제한 뒤 다시 시작하세요.")
        }
    }

    private fun overlayProblem(): String? =
        when {
            PhoneAgentRuntime.backgroundSince.value == null -> "Phone Agent 화면이 열려 있습니다."
            !overlayPermissionGranted(app) -> "다른 앱 위에 표시 권한이 필요합니다."
            else -> null
        }

    private fun hideOverlays() {
        if (Build.VERSION.SDK_INT >= 26) {
            inkOverlay?.close()
            hudOverlay?.close()
        }
        inkOverlay = null
        hudOverlay = null
    }

    private fun updateDisplay(next: SkydiveDisplay) {
        if (display == next) return
        display = next
        if (Build.VERSION.SDK_INT >= 26) {
            inkOverlay?.close()
            inkOverlay = null
        }
    }

    /** Waits until the Phone Agent activity is no longer covering the target app. */
    suspend fun awaitBackground() {
        if (PhoneAgentRuntime.backgroundSince.value == null) {
            withContext(Dispatchers.Main.immediate) { hideOverlays() }
        }
        while (PhoneAgentRuntime.backgroundSince.value == null) {
            delay(120)
        }
    }

    suspend fun captureScreen(): CapturedScreen =
        withContext(Dispatchers.Default) {
            checkScreen()
            if (!PhoneAgentAccessibilityService.isConnected()) {
                throw PhoneAgentException("접근성 서비스가 꺼져 있습니다.")
            }
            val frame =
                withContext(Dispatchers.Main.immediate) {
                    if (Build.VERSION.SDK_INT >= 26) hudOverlay?.setCaptureHidden(true)
                    inkOverlay?.let {
                        if (Build.VERSION.SDK_INT >= 26) it.setMarksVisible(false)
                    }
                    null
                }.let {
                    captureAccessibilityFrame()
                }
            withContext(Dispatchers.Main.immediate) {
                if (Build.VERSION.SDK_INT >= 26) {
                    hudOverlay?.setCaptureHidden(false)
                    inkOverlay?.setMarksVisible(settings.current.showInk)
                }
                refreshHud()
            }
            frame.use {
                withContext(Dispatchers.Main.immediate) { updateDisplay(it.display) }
                checkScreen()
                val src = it.bitmap
                val maxSide = 768
                val w = src.width
                val h = src.height
                val scaled =
                    if (w > maxSide || h > maxSide) {
                        val ratio = maxSide.toFloat() / maxOf(w, h).toFloat()
                        Bitmap.createScaledBitmap(
                            src,
                            (w * ratio).toInt().coerceAtLeast(1),
                            (h * ratio).toInt().coerceAtLeast(1),
                            true,
                        )
                    } else {
                        src
                    }
                val out = ByteArrayOutputStream(48 * 1024)
                if (!scaled.compress(Bitmap.CompressFormat.JPEG, 65, out)) {
                    throw PhoneAgentException("화면을 JPEG로 변환하지 못했습니다.")
                }
                if (scaled !== src) scaled.recycle()
                CapturedScreen(it.display, out.toByteArray())
            }
        }

    suspend fun showWorking(
        status: String,
        tone: HudTone = HudTone.ACTING,
        warning: Boolean = false,
    ) {
        activeTone = tone
        withContext(Dispatchers.Main.immediate) {
            if (overlayProblem() != null) return@withContext
            updateHud(status = status, tone = tone, warning = warning)
        }
    }

    suspend fun showPlan(
        goal: String?,
        items: List<PhonePlanItem>,
        status: String,
        tone: HudTone = HudTone.ACTING,
    ) {
        goalText = goal?.trim()?.takeIf { it.isNotEmpty() }
        planItems =
            items.map { item ->
                val state =
                    when (item.status) {
                        PhonePlanStatus.DONE -> HudPlanState.DONE
                        PhonePlanStatus.ACTIVE -> HudPlanState.ACTIVE
                        PhonePlanStatus.FAILED -> HudPlanState.FAILED
                        PhonePlanStatus.PENDING -> HudPlanState.PENDING
                    }
                HudPlanItem(item.text, state)
            }
        val active = items.firstOrNull { it.status == PhonePlanStatus.ACTIVE }?.text
        if (!active.isNullOrBlank()) lastActionLabel = active
        showWorking(status = status, tone = tone)
    }

    suspend fun showLabel(text: String?) {
        withContext(Dispatchers.Main.immediate) {
            if (overlayProblem() != null) return@withContext
            updateHud(status = text?.takeIf { it.isNotBlank() } ?: "대기 중", tone = activeTone)
        }
    }

    suspend fun showReply(text: String?) {
        val clean = text?.trim()?.takeIf { it.isNotEmpty() } ?: return
        withContext(Dispatchers.Main.immediate) {
            if (overlayProblem() != null) return@withContext
            ensureHudOverlay()?.showReplyPeek(clean)
        }
    }

    suspend fun showStopReason(reason: String) {
        withContext(Dispatchers.Main.immediate) {
            if (PhoneAgentRuntime.backgroundSince.value == null) return@withContext
            if (Build.VERSION.SDK_INT >= 26 && overlayPermissionGranted(app)) {
                inkOverlay?.close()
                inkOverlay = null
                val hud = ensureHudOverlay()
                if (hud != null) {
                    keepBannerOnClose = hud.showStopBanner("하루 화면 제어 중지됨", reason, isError = true)
                } else {
                    Toast.makeText(app, reason, Toast.LENGTH_LONG).show()
                }
            } else {
                Toast.makeText(app, reason, Toast.LENGTH_LONG).show()
            }
        }
    }

    suspend fun showInput(visual: InputVisual) {
        withContext(Dispatchers.Main.immediate) {
            if (overlayProblem() != null) return@withContext
            hudOverlay?.stepAsideFor(visual)
            if (visual is InputVisual.Swipe) {
                val distPx = hypot((visual.end.x - visual.start.x).toDouble(), (visual.end.y - visual.start.y).toDouble())
                if (distPx > 24.0 * density) {
                    inkOverlay?.fadeAndClearMarks()
                }
            }
            if (settings.current.tapFeedback) {
                ensureInkOverlay()?.showInput(visual)
            }
            lastActionLabel =
                when (visual) {
                    is InputVisual.Tap -> if (visual.longPress) "길게 누름 (${visual.at.x}, ${visual.at.y})" else "탭 (${visual.at.x}, ${visual.at.y})"
                    is InputVisual.Swipe -> "스와이프 (${visual.start.x}, ${visual.start.y}) → (${visual.end.x}, ${visual.end.y})"
                    is InputVisual.Pinch -> if (visual.zoomIn) "확대" else "축소"
                }
            val status =
                when (visual) {
                    is InputVisual.Tap -> if (visual.longPress) "길게 누르는 중" else "탭하는 중"
                    is InputVisual.Swipe -> "스와이프 중"
                    is InputVisual.Pinch -> if (visual.zoomIn) "확대 중" else "축소 중"
                }
            updateHud(status = status, tone = HudTone.ACTING)
        }
    }

    suspend fun draw(ink: SkydiveInk): String? =
        withContext(Dispatchers.Main.immediate) {
            if (ink == SkydiveInk.Clear) {
                if (Build.VERSION.SDK_INT >= 26) inkOverlay?.apply(ink)
                return@withContext null
            }
            overlayProblem()?.let { return@withContext it }
            if (Build.VERSION.SDK_INT < 26) return@withContext "잉크 표시에는 Android 8 이상이 필요합니다."
            checkScreen()
            val layer = ensureInkOverlay() ?: return@withContext "Android가 잉크 오버레이를 거부했습니다."
            if (layer.apply(ink)) null else "Android가 잉크 오버레이를 거부했습니다."
        }

    suspend fun drawMark(
        points: List<Pair<Float, Float>>,
        color: String,
        size: Float,
        label: String?,
    ): String? {
        if (points.isEmpty()) return "그릴 좌표가 없습니다."
        val mark =
            SkydiveInk.Mark(
                points = points.map { (x, y) -> InkPoint(x, y) },
                size = size,
                color = color,
                label = label,
            )
        return draw(mark)
    }

    suspend fun perform(
        command: PortalCommand,
        status: String,
    ) {
        checkScreen()
        withContext(Dispatchers.Main.immediate) {
            if (overlayProblem() == null) {
                updateHud(status = status, tone = HudTone.ACTING)
            }
        }
        transport.command(command)
    }

    suspend fun clearInk() {
        withContext(Dispatchers.Main.immediate) {
            if (Build.VERSION.SDK_INT >= 26) inkOverlay?.clearMarks()
        }
    }

    fun installedApps(): List<String> {
        val service = PhoneAgentAccessibilityService.instance ?: return emptyList()
        return service.installedApps().take(280).map { (label, pkg) -> "$label|$pkg" }
    }

    fun currentDisplayFallback(): SkydiveDisplay {
        display?.let { return it }
        val dm = app.resources.displayMetrics
        val w = dm.widthPixels.coerceAtLeast(1)
        val h = dm.heightPixels.coerceAtLeast(1)
        return SkydiveDisplay(w, h, w, h).also { display = it }
    }

    fun screenVersion(): Long =
        PhoneAgentAccessibilityService.instance?.screenVersion?.value ?: 0L

    suspend fun awaitScreenChange(
        since: Long,
        timeoutMs: Long = 450L,
    ) {
        val svc = PhoneAgentAccessibilityService.instance
        if (svc != null) {
            svc.awaitScreenChange(since, timeoutMs)
        } else {
            delay(timeoutMs)
        }
    }

    fun foregroundApp(): String =
        PhoneAgentAccessibilityService.instance?.foregroundApp().orEmpty()

    fun dumpUiNodes(): List<UiNodeCandidate> {
        val service = PhoneAgentAccessibilityService.instance ?: return emptyList()
        val d = currentDisplayFallback()
        return service.dumpUiNodes(d.screenWidth, d.screenHeight)
    }

    suspend fun openApp(appName: String): Boolean {
        checkScreen()
        val service = PhoneAgentAccessibilityService.instance
            ?: throw PhoneAgentException("접근성 서비스가 꺼져 있습니다.")
        withContext(Dispatchers.Main.immediate) {
            if (overlayProblem() == null) {
                updateHud(status = "$appName 여는 중", tone = HudTone.ACTING)
            }
        }
        return service.openApp(appName)
    }

    suspend fun hideForForeground() {
        withContext(Dispatchers.Main.immediate) { hideOverlays() }
    }

    suspend fun refreshHud() {
        withContext(Dispatchers.Main.immediate) {
            if (overlayProblem() != null) return@withContext
            updateHud(lastStatus, lastTone, lastWarning)
        }
    }

    suspend fun close() {
        withContext(Dispatchers.Main.immediate) {
            if (Build.VERSION.SDK_INT >= 26) {
                inkOverlay?.close()
                if (!keepBannerOnClose) hudOverlay?.close()
            }
            inkOverlay = null
            if (!keepBannerOnClose) hudOverlay = null
            keepBannerOnClose = false
            lastActionLabel = null
            activeTone = HudTone.LISTENING
            goalText = null
            planItems = emptyList()
        }
    }

    private fun ensureInkOverlay(): SkydiveInkOverlay? {
        if (Build.VERSION.SDK_INT < 26 || overlayProblem() != null) return null
        val existing = inkOverlay
        if (existing != null) return existing
        val current = display ?: return null
        return SkydiveInkOverlay(
            context = app,
            display = current,
            occupiedBounds = { hudOverlay?.currentBounds() },
            onOpened = { hudOverlay?.bringToFront() },
        ).also {
            it.setMarksVisible(settings.current.showInk)
            inkOverlay = it
        }
    }

    private fun ensureHudOverlay(): FreefallHudOverlay? {
        if (Build.VERSION.SDK_INT < 26 || overlayProblem() != null || !settings.current.floatingPill) return null
        return hudOverlay ?: FreefallHudOverlay(
            context = app,
            actions = hudActions,
            settings = { settings.current },
            loadPosition = settings::loadHudPosition,
            savePosition = settings::saveHudPosition,
        ).also { hudOverlay = it }
    }

    private fun updateHud(
        status: String,
        tone: HudTone,
        warning: Boolean = false,
    ): Boolean {
        lastStatus = status
        lastTone = tone
        lastWarning = warning
        if (Build.VERSION.SDK_INT < 26) return false
        val hud = ensureHudOverlay() ?: return false
        val active = !warning && tone != HudTone.MUTED_OR_WARN
        val activeSentence = planItems.firstOrNull { it.state == HudPlanState.ACTIVE }?.text
        return hud.show(
            status = status,
            tone = tone,
            micActive = active,
            level = if (active) ({ 0.12f }) else null,
            hasWarning = warning,
            lastAction = activeSentence ?: lastActionLabel,
            detail = null,
            goal = goalText,
            plan = planItems,
        )
    }
}
