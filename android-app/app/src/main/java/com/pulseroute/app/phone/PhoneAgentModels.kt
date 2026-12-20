package com.pulseroute.app.phone

import io.github.colonelpanic8.freefall.skydive.SkydiveDisplay

enum class SessionPhase {
    CONNECTING,
    LISTENING,
    THINKING,
    ACTING,
}

enum class SessionOutcome {
    COMPLETED,
    CANCELLED,
    FAILED,
    UNKNOWN,
}

data class PhoneActionStep(
    val number: Int,
    val kind: String,
    val detail: String,
    val status: String,
    val durationMs: Long = 0L,
)

enum class PhonePlanStatus {
    PENDING,
    ACTIVE,
    DONE,
    FAILED,
}

data class PhonePlanItem(
    val text: String,
    val status: PhonePlanStatus = PhonePlanStatus.PENDING,
)

data class SessionProgress(
    val phase: SessionPhase,
    val statusLine: String,
    val latestReply: String? = null,
    val steps: List<PhoneActionStep> = emptyList(),
    val effects: Int = 0,
    val goal: String? = null,
    val plan: List<PhonePlanItem> = emptyList(),
)

data class SessionResult(
    val outcome: SessionOutcome,
    val summary: String,
    val effects: Int,
    val steps: List<PhoneActionStep>,
    val latestReply: String? = null,
    val goal: String? = null,
    val plan: List<PhonePlanItem> = emptyList(),
)

data class CapturedScreen(
    val display: SkydiveDisplay,
    val jpeg: ByteArray,
)

data class UiNodeCandidate(
    val id: Int,
    val label: String,
    val viewId: String,
    val clickable: Boolean,
    val editable: Boolean,
    val scrollable: Boolean,
    val nx: Int,
    val ny: Int,
    val px: Int,
    val py: Int,
)

data class PhoneAgentHistoryEntry(
    val step: Int,
    val action: String,
    val result: String,
    val status: String = "",
)

data class PhoneAgentHealth(
    val ok: Boolean,
    val provider: String,
    val model: String,
    val configured: Boolean,
    val error: String,
)

sealed interface PhoneAgentAction {
    data class Tap(val x: Float, val y: Float) : PhoneAgentAction

    data class LongPress(val x: Float, val y: Float) : PhoneAgentAction

    data class Swipe(val x1: Float, val y1: Float, val x2: Float, val y2: Float, val durationMs: Int) : PhoneAgentAction

    data class Scroll(val x: Float, val y: Float, val direction: String, val amount: Float) : PhoneAgentAction

    data class TypeText(val text: String, val clear: Boolean) : PhoneAgentAction

    data class Key(val key: String) : PhoneAgentAction

    data class OpenApp(val app: String) : PhoneAgentAction

    data class ClickNode(val nodeId: Int) : PhoneAgentAction

    data object NeedScreen : PhoneAgentAction

    data class Wait(val ms: Long) : PhoneAgentAction

    data class Draw(
        val points: List<Pair<Float, Float>>,
        val label: String?,
        val color: String,
        val size: Float,
    ) : PhoneAgentAction

    data object ClearInk : PhoneAgentAction
}

data class PhoneAgentPlan(
    val goal: String = "",
    val plan: List<String> = emptyList(),
    val sentence: String = "",
    val sentenceDone: Boolean = false,
    val completed: List<String> = emptyList(),
    val status: String,
    val reply: String,
    val done: Boolean,
    val actions: List<PhoneAgentAction>,
)

class PhoneAgentException(
    message: String,
) : Exception(message)
