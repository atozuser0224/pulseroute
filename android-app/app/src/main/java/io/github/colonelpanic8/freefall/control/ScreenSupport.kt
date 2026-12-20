package io.github.colonelpanic8.freefall.control

/** Minimal transport contract used by the Android Freefall session. */
interface ScreenTransport {
    suspend fun command(command: PortalCommand)

    suspend fun screenshot(): ByteArray
}

class PortalCommandFailure(
    val detail: String,
) : Exception("Screen control refused the command: $detail")

class CaptureRejected(
    val secure: Boolean,
) : Exception("Screen capture was rejected.")

data class ScreenRouteStatus(
    val id: String,
    val label: String,
    val health: Health,
    val detail: String,
) {
    enum class Health {
        READY,
        SETUP_NEEDED,
        ERROR,
    }
}

data class ScreenControlStatus(
    val routes: List<ScreenRouteStatus> = emptyList(),
) {
    val activeRoute: ScreenRouteStatus?
        get() = routes.firstOrNull { it.health == ScreenRouteStatus.Health.READY }

    val ready: Boolean
        get() = activeRoute != null
}
