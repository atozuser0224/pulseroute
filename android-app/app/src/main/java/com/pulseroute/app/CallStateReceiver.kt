package com.pulseroute.app

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.os.Build
import android.telephony.TelephonyManager
import android.util.Log

class CallStateReceiver : BroadcastReceiver() {

    override fun onReceive(context: Context?, intent: Intent?) {
        val ctx = context ?: return
        if (intent?.action != TelephonyManager.ACTION_PHONE_STATE_CHANGED) return

        val prefs = ctx.getSharedPreferences(
            NotificationForwarderService.PREFS_NAME,
            Context.MODE_PRIVATE
        )
        val enabled = prefs.getBoolean(CallRecordingService.KEY_AUTO_CALL_ENABLED, true)
        if (!enabled) return

        val state = intent.getStringExtra(TelephonyManager.EXTRA_STATE) ?: return
        @Suppress("DEPRECATION")
        val number = intent.getStringExtra(TelephonyManager.EXTRA_INCOMING_NUMBER).orEmpty().trim()
        if (number.isNotEmpty()) {
            prefs.edit().putString(CallRecordingService.KEY_LAST_CALLER, number).apply()
        }

        when (state) {
            TelephonyManager.EXTRA_STATE_RINGING -> {
                if (number.isNotEmpty()) {
                    prefs.edit().putString(CallRecordingService.KEY_LAST_CALLER, number).apply()
                }
            }

            TelephonyManager.EXTRA_STATE_OFFHOOK -> {
                val alreadyOffhook = prefs.getBoolean(KEY_WAS_OFFHOOK, false)
                if (alreadyOffhook) return
                AppLogReporter.log(ctx, "CallStateReceiver", "INFO", "통화 연결 감지 (OFFHOOK) caller=$number")
                prefs.edit()
                    .putBoolean(KEY_WAS_OFFHOOK, true)
                    .putLong(CallRecordingService.KEY_CALL_STARTED_MS, System.currentTimeMillis())
                    .apply()
                val svcIntent = Intent(ctx, CallRecordingService::class.java).apply {
                    action = CallRecordingService.ACTION_CALL_STARTED
                    putExtra(CallRecordingService.EXTRA_CALLER, number)
                }
                startServiceCompat(ctx, svcIntent)
            }

            TelephonyManager.EXTRA_STATE_IDLE -> {
                val wasOffhook = prefs.getBoolean(KEY_WAS_OFFHOOK, false)
                if (!wasOffhook) return
                AppLogReporter.log(ctx, "CallStateReceiver", "INFO", "통화 종료 감지 (IDLE)")
                prefs.edit().putBoolean(KEY_WAS_OFFHOOK, false).apply()
                val svcIntent = Intent(ctx, CallRecordingService::class.java).apply {
                    action = CallRecordingService.ACTION_CALL_ENDED
                    putExtra(
                        CallRecordingService.EXTRA_CALLER,
                        prefs.getString(CallRecordingService.KEY_LAST_CALLER, "").orEmpty()
                    )
                }
                startServiceCompat(ctx, svcIntent)
            }
        }
    }

    private fun startServiceCompat(context: Context, intent: Intent) {
        try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                context.startForegroundService(intent)
            } else {
                context.startService(intent)
            }
        } catch (err: Exception) {
            Log.w(TAG, "CallRecordingService 시작 실패: ${err.message}", err)
        }
    }

    companion object {
        private const val TAG = "CallStateReceiver"
        private const val KEY_WAS_OFFHOOK = "call_was_offhook"
    }
}
