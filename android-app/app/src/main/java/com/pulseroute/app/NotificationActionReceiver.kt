package com.pulseroute.app

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.os.Handler
import android.os.Looper
import android.util.Log
import android.widget.Toast
import java.net.HttpURLConnection
import java.net.URL
import java.nio.charset.StandardCharsets

/**
 * Handles the [반영] / [유지] actions attached to a PulseRoute proposal
 * notification, even while the app UI is closed.
 */
class NotificationActionReceiver : BroadcastReceiver() {

    override fun onReceive(context: Context, intent: Intent) {
        val decisionId = intent.getStringExtra(EXTRA_DECISION_ID).orEmpty()
        val action = intent.action.orEmpty()
        if (decisionId.isBlank()) return
        val isUndo = action == ACTION_UNDO
        when (action) {
            ACTION_APPROVE, ACTION_REJECT, ACTION_UNDO -> Unit
            else -> return
        }

        val approve = action == ACTION_APPROVE
        val pendingResult = goAsync()
        Thread {
            val baseUrl = NotificationForwarderService.resolveBaseUrl(context)
            val endpoint = when {
                isUndo -> "$baseUrl/api/decisions/$decisionId/undo"
                approve -> "$baseUrl/api/decisions/$decisionId/approve"
                else -> "$baseUrl/api/decisions/$decisionId/reject"
            }
            val body = when {
                isUndo -> "{}"
                approve -> "{}"
                else -> "{\"reason\":\"알림에서 기존 일정 유지 선택\"}"
            }
            val ok = postJson(context, endpoint, body)
            if (ok) {
                if (isUndo) {
                    DecisionNotifier.cancelAutoApplied(context, decisionId)
                } else {
                    DecisionNotifier.cancel(context, decisionId)
                }
                val statusLabel = when {
                    isUndo -> "되돌리기"
                    approve -> "반영"
                    else -> "유지"
                }
                context.getSharedPreferences(
                    NotificationForwarderService.PREFS_NAME,
                    Context.MODE_PRIVATE
                ).edit()
                    .putString(
                        NotificationForwarderService.KEY_LAST_STATUS,
                        "알림 승인 처리: $statusLabel"
                    )
                    .apply()
                val refresh = Intent(NotificationForwarderService.ACTION_NOTIFICATION_INGESTED).apply {
                    setPackage(context.packageName)
                    putExtra(
                        "decision_type",
                        when {
                            isUndo -> "UNDONE"
                            approve -> "APPROVED"
                            else -> "REJECTED"
                        }
                    )
                    putExtra("sender", "PulseRoute")
                }
                context.sendBroadcast(refresh)
            }
            val message = when {
                ok && isUndo -> "반영을 되돌렸어요."
                ok && approve -> "일정 변경을 반영했습니다."
                ok -> "기존 일정을 유지했습니다."
                isUndo -> "되돌리기에 실패했습니다. 앱에서 다시 시도해 주세요."
                else -> "서버 반영에 실패했습니다. 앱에서 다시 시도해 주세요."
            }
            Handler(Looper.getMainLooper()).post {
                Toast.makeText(context, message, Toast.LENGTH_SHORT).show()
            }
            pendingResult.finish()
        }.start()
    }

    private fun postJson(context: Context, endpoint: String, body: String): Boolean {
        var connection: HttpURLConnection? = null
        return try {
            connection = URL(endpoint).openConnection() as HttpURLConnection
            connection.requestMethod = "POST"
            connection.connectTimeout = 10_000
            connection.readTimeout = 10_000
            connection.doOutput = true
            connection.setRequestProperty("Content-Type", "application/json; charset=utf-8")
            NotificationForwarderService.resolveAuthToken(context)?.let {
                connection.setRequestProperty("Authorization", "Bearer $it")
            }
            connection.outputStream.use { stream ->
                stream.write(body.toByteArray(StandardCharsets.UTF_8))
            }
            val code = connection.responseCode
            val stream = if (code in 200..299) connection.inputStream else connection.errorStream
            stream?.close()
            Log.d(TAG, "decision action $code for $endpoint")
            code in 200..299
        } catch (error: Exception) {
            Log.w(TAG, "decision action failed: ${error.message}")
            false
        } finally {
            connection?.disconnect()
        }
    }

    companion object {
        private const val TAG = "PulseRouteAction"
        const val ACTION_APPROVE = "com.pulseroute.app.ACTION_APPROVE_DECISION"
        const val ACTION_REJECT = "com.pulseroute.app.ACTION_REJECT_DECISION"
        const val ACTION_UNDO = "com.pulseroute.app.ACTION_UNDO_DECISION"
        const val EXTRA_DECISION_ID = "decision_id"
    }
}
