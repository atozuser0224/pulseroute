package io.github.colonelpanic8.freefall.skydive

data class InkPoint(
    val x: Float,
    val y: Float,
)

/** Drawing marks rendered by the click-through overlay. */
sealed interface SkydiveInk {
    data object Clear : SkydiveInk

    data class Mark(
        val points: List<InkPoint>,
        val size: Float,
        val color: String,
        val label: String? = null,
        val erase: Boolean = false,
    ) : SkydiveInk
}
