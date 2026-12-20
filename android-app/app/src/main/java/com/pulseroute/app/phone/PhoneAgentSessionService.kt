package com.pulseroute.app.phone

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import com.pulseroute.app.R

/** Foreground service that keeps a DeepSeek Phone Agent session and its HUD alive across apps. */
class PhoneAgentSessionService : Service() {
    private val handler = Handler(Looper.getMainLooper())
    private var foregrounded = false
    private var controller: PhoneAgentController? = null

    private val ticker =
        object : Runnable {
            override fun run() {
                val current = controller ?: return
                if (!current.isSessionActive()) {
                    stopSelfClean()
                    return
                }
                updateNotification(current)
                handler.postDelayed(this, 900L)
            }
        }

    override fun onCreate() {
        super.onCreate()
        controller = PhoneAgentRuntime.controller(this)
        ensureChannel()
    }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(
        intent: Intent?,
        flags: Int,
        startId: Int,
    ): Int {
        val current = controller ?: PhoneAgentRuntime.controller(this).also { controller = it }
        if (intent?.action == ACTION_END) {
            current.endSession()
            if (!current.isSessionActive()) stopSelfClean()
            return START_NOT_STICKY
        }
        if (!current.isSessionActive()) {
            stopSelfClean()
            return START_NOT_STICKY
        }
        if (!foregrounded) startForegroundCompat(current)
        updateNotification(current)
        handler.removeCallbacks(ticker)
        handler.postDelayed(ticker, 900L)
        return START_NOT_STICKY
    }

    override fun onDestroy() {
        handler.removeCallbacks(ticker)
        val current = controller
        if (current != null && current.isSessionActive()) {
            current.interruptSession("Android이 DeepSeek Phone 백그라운드 세션을 중지했습니다.")
        }
        controller = null
        super.onDestroy()
    }

    private fun updateNotification(current: PhoneAgentController) {
        if (!foregrounded) return
        runCatching {
            getSystemService(NotificationManager::class.java).notify(NOTIFICATION_ID, buildNotification(current))
        }
    }

    private fun startForegroundCompat(current: PhoneAgentController) {
        val notification = buildNotification(current)
        try {
            if (Build.VERSION.SDK_INT >= 34) {
                startForeground(
                    NOTIFICATION_ID,
                    notification,
                    ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE,
                )
            } else {
                startForeground(NOTIFICATION_ID, notification)
            }
            foregrounded = true
        } catch (error: Exception) {
            current.log("포그라운드 서비스 시작 실패: ${error.message ?: error.javaClass.simpleName}")
            stopSelf()
        }
    }

    private fun buildNotification(current: PhoneAgentController): Notification {
        val state = current.state.value
        val paused = PhoneAgentRuntime.backgroundSince.value == null
        val title =
            when {
                paused -> "일시정지 · 앱 열림"
                state.phase == SessionPhase.CONNECTING -> "연결 중 · DeepSeek Phone"
                state.phase == SessionPhase.THINKING -> "생각 중 · DeepSeek Phone"
                state.phase == SessionPhase.ACTING -> "동작 중 · DeepSeek Phone"
                else -> "대기 중 · DeepSeek Phone"
            }
        val details =
            state.latestReply?.takeIf { it.isNotBlank() }
                ?: state.statusLine.ifBlank { "DeepSeek가 화면을 보고 기기를 조작합니다." }
        val openIntent =
            PendingIntent.getActivity(
                this,
                0,
                Intent(this, PhoneAgentActivity::class.java).apply {
                    addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP)
                },
                PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
            )
        val stopIntent =
            PendingIntent.getService(
                this,
                1,
                Intent(this, PhoneAgentSessionService::class.java).apply { action = ACTION_END },
                PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
            )
        return Notification.Builder(this, CHANNEL_ID)
            .setSmallIcon(R.drawable.ic_pulseroute)
            .setContentTitle(title)
            .setContentText(details)
            .setStyle(Notification.BigTextStyle().bigText(details))
            .setOngoing(true)
            .setOnlyAlertOnce(true)
            .setShowWhen(false)
            .setContentIntent(openIntent)
            .setPriority(Notification.PRIORITY_LOW)
            .addAction(Notification.Action.Builder(null, "중지", stopIntent).build())
            .build()
    }

    private fun stopSelfClean() {
        handler.removeCallbacks(ticker)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.N) {
            stopForeground(STOP_FOREGROUND_REMOVE)
        } else {
            @Suppress("DEPRECATION")
            stopForeground(true)
        }
        foregrounded = false
        stopSelf()
    }

    private fun ensureChannel() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val manager = getSystemService(NotificationManager::class.java) ?: return
            val channel =
                NotificationChannel(
                    CHANNEL_ID,
                    "DeepSeek Phone 세션",
                    NotificationManager.IMPORTANCE_LOW,
                ).apply {
                    description = "DeepSeek Phone Agent가 화면을 보고 조작하는 동안 표시합니다."
                }
            manager.createNotificationChannel(channel)
        }
    }

    companion object {
        const val ACTION_START = "com.pulseroute.app.phone.START"
        const val ACTION_END = "com.pulseroute.app.phone.END"
        private const val CHANNEL_ID = "phone_agent_session"
        private const val NOTIFICATION_ID = 78

        fun start(context: Context): Boolean =
            try {
                val intent = Intent(context, PhoneAgentSessionService::class.java).apply { action = ACTION_START }
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                    context.startForegroundService(intent)
                } else {
                    context.startService(intent)
                }
                true
            } catch (_: Exception) {
                false
            }

        fun stop(context: Context) {
            runCatching { context.stopService(Intent(context, PhoneAgentSessionService::class.java)) }
        }
    }
}
