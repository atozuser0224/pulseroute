package com.pulseroute.app.phone

import android.content.Context
import android.content.Intent
import android.os.Build
import io.github.colonelpanic8.freefall.data.FreefallSettings
import io.github.colonelpanic8.freefall.data.OverlayRestMode
import io.github.colonelpanic8.freefall.skydive.InkPoint
import io.github.colonelpanic8.freefall.skydive.SkydiveDisplay
import io.github.colonelpanic8.freefall.skydive.SkydiveInk
import io.github.colonelpanic8.freefall.skydive.overlay.FreefallHudOverlay
import io.github.colonelpanic8.freefall.skydive.overlay.HudActions
import io.github.colonelpanic8.freefall.skydive.overlay.HudTone
import io.github.colonelpanic8.freefall.skydive.overlay.SkydiveInkOverlay
import io.github.colonelpanic8.freefall.skydive.overlay.overlayPermissionGranted
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.launch
import kotlin.math.sqrt

/** Local-only preview of the HUD + click-through ink overlay used by DeepSeek Phone Agent. */
class PhoneAgentOverlayDemo(
    private val context: Context,
    private val settings: FreefallSettings,
) {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
    private var ink: SkydiveInkOverlay? = null
    private var hud: FreefallHudOverlay? = null
    private var active = false

    var onStopped: (() -> Unit)? = null

    fun start(onError: (String) -> Unit): Boolean {
        if (active) return true
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O || !overlayPermissionGranted(context)) {
            onError("먼저 '다른 앱 위에 표시' 권한을 허용하세요.")
            return false
        }
        if (PhoneAgentRuntime.controller(context).isSessionActive()) {
            onError("세션이 실행 중일 때는 데모를 시작할 수 없습니다.")
            return false
        }
        active = true
        scope.launch {
            try {
                val display = demoDisplay()
                val layer =
                    SkydiveInkOverlay(
                        context = context,
                        display = display,
                        occupiedBounds = { hud?.currentBounds() },
                        onOpened = { hud?.bringToFront() },
                    ).also { ink = it }
                val actions =
                    object : HudActions {
                        override fun onClearInk() {
                            layer.clearMarks()
                        }

                        override fun onOpenApp() {
                            stop()
                            openActivity()
                        }

                        override fun onOpenSettings() {
                            stop()
                            openActivity()
                        }

                        override fun onEndSession() {
                            stop()
                        }

                        override fun onSetEffort(effort: String) = settings.setEffort(effort)

                        override fun onSetTapFeedback(enabled: Boolean) = settings.setTapFeedback(enabled)

                        override fun onSetShowInk(enabled: Boolean) {
                            settings.setShowInk(enabled)
                            layer.setMarksVisible(enabled)
                        }

                        override fun onSetRestMode(mode: OverlayRestMode) = settings.setRestMode(mode)

                        override fun onBoundsChanged() {
                            layer.refreshLayout()
                        }
                    }
                val pill =
                    FreefallHudOverlay(
                        context = context,
                        actions = actions,
                        settings = { settings.current },
                        loadPosition = settings::loadHudPosition,
                        savePosition = settings::saveHudPosition,
                    ).also { hud = it }
                drawSample(layer, display)
                pill.show(
                    status = "DeepSeek Phone 데모",
                    tone = HudTone.LISTENING,
                    micActive = true,
                    level = { 0.12f },
                    hasWarning = false,
                    lastAction = null,
                    detail = null,
                )
                pill.showReplyPeek("DeepSeek Phone HUD · 길게 눌러 설정, 중지로 종료")
            } catch (error: Exception) {
                stop()
                onError(error.message ?: "오버레이 데모를 시작하지 못했습니다.")
            }
        }
        return true
    }

    fun stop() {
        if (!active) return
        active = false
        ink?.close()
        ink = null
        hud?.close()
        hud = null
        scope.cancel()
        onStopped?.invoke()
    }

    private fun drawSample(
        layer: SkydiveInkOverlay,
        display: SkydiveDisplay,
    ) {
        val w = display.width.toFloat()
        val h = display.height.toFloat()
        val box =
            SkydiveInk.Mark(
                points =
                    listOf(
                        InkPoint(w * 0.14f, h * 0.20f),
                        InkPoint(w * 0.86f, h * 0.20f),
                        InkPoint(w * 0.86f, h * 0.42f),
                        InkPoint(w * 0.14f, h * 0.42f),
                        InkPoint(w * 0.14f, h * 0.20f),
                    ),
                size = 5f,
                color = "cyan",
            )
        layer.apply(box)
        layer.apply(
            SkydiveInk.Mark(
                points = listOf(InkPoint(w * 0.50f, h * 0.31f)),
                size = 26f,
                color = "primary",
                label = "DeepSeek Phone 오버레이 데모\n접근성 캡처 · HUD · 클릭스루 잉크",
            ),
        )
    }

    private suspend fun demoDisplay(): SkydiveDisplay {
        val service = PhoneAgentAccessibilityService.instance
        if (service != null && Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            return service.captureFrame().use { it.display }
        }
        val metrics = context.resources.displayMetrics
        val w = metrics.widthPixels.coerceAtLeast(1)
        val h = metrics.heightPixels.coerceAtLeast(1)
        val scale = minOf(1.0, 1280.0 / w, 1280.0 / h, sqrt(1280.0 * 720 / (w.toDouble() * h)))
        fun aligned(size: Int) = (size * scale / 16).toInt().coerceAtLeast(1) * 16
        return SkydiveDisplay(aligned(w), aligned(h), w, h)
    }

    private fun openActivity() {
        runCatching {
            context.startActivity(
                Intent(context, PhoneAgentActivity::class.java).apply {
                    addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP)
                },
            )
        }
    }
}
