package com.pulseroute.app.phone

import android.content.Context
import android.os.SystemClock
import kotlinx.coroutines.flow.MutableStateFlow

/** Process-wide DeepSeek Phone Agent host shared by the activity, overlays and foreground service. */
object PhoneAgentRuntime {
    /** Null while the Phone Agent screen is open; screen capture pauses until the user leaves it. */
    val backgroundSince = MutableStateFlow<Long?>(SystemClock.elapsedRealtime())

    @Volatile
    private var shared: PhoneAgentController? = null

    fun controller(context: Context): PhoneAgentController {
        shared?.let { return it }
        synchronized(this) {
            shared?.let { return it }
            val created = PhoneAgentController(context.applicationContext)
            shared = created
            return created
        }
    }

    fun appendLog(
        context: Context,
        line: String,
    ) = controller(context).log(line)

    fun onHostResumed() {
        backgroundSince.value = null
    }

    fun onHostPaused() {
        backgroundSince.value = SystemClock.elapsedRealtime()
    }
}
