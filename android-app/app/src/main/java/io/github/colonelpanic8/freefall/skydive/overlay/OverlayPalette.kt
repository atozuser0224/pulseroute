package io.github.colonelpanic8.freefall.skydive.overlay

import android.content.Context
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.graphics.Typeface
import android.os.Build
import android.provider.Settings
import android.view.View

internal fun overlayPermissionGranted(context: Context): Boolean = Build.VERSION.SDK_INT >= 26 && Settings.canDrawOverlays(context)

/** Haru-style warm cream glass palette for overlays floating over arbitrary apps. */
internal object OverlayPalette {
    const val SURFACE = 0xF5FBF9F5.toInt()
    const val LIGHT_CARD = 0xFFFFFFFF.toInt()
    const val BORDER = 0xFFE5DFD5.toInt()
    const val LIGHT_BORDER = 0xFFD9D2C7.toInt()
    const val RAISED = 0xFFF0ECE4.toInt()

    const val TEXT = 0xFF17140F.toInt()
    const val DARK_TEXT = 0xFF17140F.toInt()
    const val MUTED = 0xFF706A61.toInt()
    const val REPLY = 0xFF2B2620.toInt()

    const val BLUE = 0xFF3A82F6.toInt()
    const val BRAND_COBALT = 0xFF2563EB.toInt()
    const val ORANGE = 0xFFF97316.toInt()
    const val BRAND_ORANGE = 0xFFEA580C.toInt()
    const val AMBER = 0xFFD97706.toInt()
    const val STOP = 0xFFEF4444.toInt()
    const val ERROR_BORDER = 0xFFFCA5A5.toInt()
    const val GREEN = 0xFF0E7355.toInt()
    const val GREEN_SOFT = 0xFFE6F6EF.toInt()

    const val TOGGLE_ON_FILL = 0xFF17140F.toInt()
    const val TOGGLE_ON_BORDER = 0xFF17140F.toInt()
    const val TOGGLE_ON_TEXT = 0xFFFFFFFF.toInt()

    const val FEEDBACK_RING = 0xFF3A82F6.toInt()
    const val FEEDBACK_HALO = 0xCCFFFFFF.toInt()
    const val FEEDBACK_DOT = 0xFF2563EB.toInt()

    val INK_PALETTE =
        mapOf(
            "primary" to BLUE,
            "cyan" to Color.CYAN,
            "blue" to 0xFF4094FF.toInt(),
            "green" to 0xFF33D973.toInt(),
            "red" to 0xFFFF4040.toInt(),
            "yellow" to 0xFFFFD926.toInt(),
            "orange" to ORANGE,
            "purple" to 0xFFB859FF.toInt(),
            "pink" to 0xFFFF6BB8.toInt(),
            "magenta" to Color.MAGENTA,
            "white" to Color.WHITE,
            "black" to Color.BLACK,
            "gray" to Color.GRAY,
        )
}

/** Lightweight Android View drawing Haru's glowing blue orb mark. */
internal class AgentMarkView(
    context: Context,
) : View(context) {
    private val outerPaint =
        Paint(Paint.ANTI_ALIAS_FLAG).apply {
            style = Paint.Style.FILL
            color = 0xFF2563EB.toInt()
        }
    private val midPaint =
        Paint(Paint.ANTI_ALIAS_FLAG).apply {
            style = Paint.Style.FILL
            color = 0xFF60A5FA.toInt()
        }
    private val corePaint =
        Paint(Paint.ANTI_ALIAS_FLAG).apply {
            style = Paint.Style.FILL
            color = 0xFFEFF6FF.toInt()
        }

    var markColor: Int = OverlayPalette.BLUE
        set(value) {
            field = value
            outerPaint.color = value
            invalidate()
        }

    override fun onDraw(canvas: Canvas) {
        val size = minOf(width - paddingLeft - paddingRight, height - paddingTop - paddingBottom).toFloat()
        if (size <= 0f) return
        val cx = paddingLeft + (width - paddingLeft - paddingRight) / 2f
        val cy = paddingTop + (height - paddingTop - paddingBottom) / 2f
        val r = size * 0.44f
        canvas.drawCircle(cx, cy, r, outerPaint)
        canvas.drawCircle(cx - r * 0.08f, cy - r * 0.08f, r * 0.72f, midPaint)
        canvas.drawCircle(cx - r * 0.16f, cy - r * 0.16f, r * 0.36f, corePaint)
    }
}
