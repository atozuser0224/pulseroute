package io.github.colonelpanic8.freefall.skydive

import io.github.colonelpanic8.freefall.control.ScreenPoint

/** One fixed mapping for a session. Rotation or folding requires a new capture display. */
data class SkydiveDisplay(
    val width: Int,
    val height: Int,
    val screenWidth: Int,
    val screenHeight: Int,
) {
    init {
        require(width > 0 && height > 0 && screenWidth > 0 && screenHeight > 0)
    }
}

/** Brief visual cue rendered on the click-through overlay when the agent performs a touch action. */
sealed interface InputVisual {
    data class Tap(
        val at: ScreenPoint,
        val longPress: Boolean = false,
    ) : InputVisual

    data class Swipe(
        val start: ScreenPoint,
        val end: ScreenPoint,
        val durationMs: Int,
    ) : InputVisual

    data class Pinch(
        val startA: ScreenPoint,
        val endA: ScreenPoint,
        val startB: ScreenPoint,
        val endB: ScreenPoint,
        val durationMs: Int,
        val zoomIn: Boolean,
    ) : InputVisual
}
