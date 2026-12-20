package com.pulseroute.app

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.RemoteInput
import android.content.Context
import android.content.Intent
import android.os.Build

/**
 * Builds the lock-screen actionable notification shown when PulseRoute proposes a
 * schedule change or needs a clarification reply.
 */
object DecisionNotifier {

    const val CHANNEL_ID = "pulseroute_decisions"
    const val CHANNEL_ID_AUTO = "pulseroute_auto_applied"
    const val CHANNEL_ID_PROACTIVE = "pulseroute_proactive"
    private const val NOTIFICATION_BASE = 2400
    private const val AUTO_APPLIED_BASE = 100_000
    private const val PROACTIVE_BASE = 200_000
    private const val RANGE_MASK = 0x3FFF

    fun postDecisionNotification(
        context: Context,
        decisionId: String,
        decisionType: String,
        summary: String,
        replyDraft: String
    ) {
        if (decisionId.isBlank()) return
        if (decisionType != "ACTION_PROPOSED" && decisionType != "HOLD") return

        ensureChannel(context)

        val notificationId = NOTIFICATION_BASE + (decisionId.hashCode() and 0xFFFF)
        val openIntent = Intent(context, MainActivity::class.java).apply {
            flags = Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP
            putExtra(NotificationActionReceiver.EXTRA_DECISION_ID, decisionId)
        }
        val flags = PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        val contentIntent = PendingIntent.getActivity(context, notificationId, openIntent, flags)

        val builder = Notification.Builder(context, CHANNEL_ID)
            .setSmallIcon(R.drawable.ic_pulseroute)
            .setColor(0xFFFF5A36.toInt())
            .setContentTitle(
                if (decisionType == "ACTION_PROPOSED") "일정 변경 제안" else "일정 확인 질문"
            )
            .setContentText(summary.ifBlank { "PulseRoute가 새 일정안을 준비했습니다." })
            .setStyle(
                Notification.BigTextStyle().bigText(
                    buildString {
                        append(summary.ifBlank { "PulseRoute가 새 일정안을 준비했습니다." })
                        if (replyDraft.isNotBlank()) {
                            append("\n\n답장 초안: ")
                            append(replyDraft)
                        }
                    }
                )
            )
            .setContentIntent(contentIntent)
            .setAutoCancel(true)
            .setOnlyAlertOnce(false)
            .setCategory(Notification.CATEGORY_MESSAGE)
            .setVisibility(Notification.VISIBILITY_PUBLIC)
            .setPriority(Notification.PRIORITY_HIGH)

        if (decisionType == "ACTION_PROPOSED") {
            builder.addAction(
                Notification.Action.Builder(
                    android.R.drawable.ic_menu_close_clear_cancel,
                    "유지",
                    broadcast(context, NotificationActionReceiver.ACTION_REJECT, decisionId, notificationId + 1)
                ).build()
            )
            builder.addAction(
                Notification.Action.Builder(
                    android.R.drawable.ic_menu_save,
                    "반영",
                    broadcast(context, NotificationActionReceiver.ACTION_APPROVE, decisionId, notificationId + 2)
                ).build()
            )
        }

        if (replyDraft.isNotBlank()) {
            val replyIntent = Intent(context, ReplyShareActivity::class.java).apply {
                putExtra(NotificationActionReceiver.EXTRA_DECISION_ID, decisionId)
                putExtra(ReplyShareActivity.EXTRA_PREFILL, replyDraft)
            }
            val replyPending = PendingIntent.getActivity(
                context,
                notificationId + 3,
                replyIntent,
                PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_MUTABLE
            )
            val remoteInput = RemoteInput.Builder(ReplyShareActivity.KEY_REPLY_TEXT)
                .setLabel("답장 보내기")
                .build()
            val replyAction = Notification.Action.Builder(
                android.R.drawable.ic_menu_edit,
                "답장",
                replyPending
            ).addRemoteInput(remoteInput).build()
            builder.addAction(replyAction)
        }

        val manager = context.getSystemService(NotificationManager::class.java)
        manager?.notify(notificationId, builder.build())
    }

    fun postAutoAppliedNotification(
        context: Context,
        decisionId: String,
        summary: String
    ) {
        if (decisionId.isBlank()) return
        ensureAutoChannel(context)
        // Remove any stale proposal notification for the same decision.
        cancel(context, decisionId)

        val notificationId = notificationIdForAutoApplied(decisionId)
        val body = summary.ifBlank { "PulseRoute가 일정 변경을 자동으로 반영했습니다." }
        val openIntent = Intent(context, MainActivity::class.java).apply {
            flags = Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP
            putExtra(NotificationActionReceiver.EXTRA_DECISION_ID, decisionId)
        }
        val flags = PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        val contentIntent = PendingIntent.getActivity(context, notificationId, openIntent, flags)
        val undoIntent = broadcast(
            context,
            NotificationActionReceiver.ACTION_UNDO,
            decisionId,
            notificationId + 1
        )

        val builder = Notification.Builder(context, CHANNEL_ID_AUTO)
            .setSmallIcon(R.drawable.ic_pulseroute)
            .setColor(0xFFFF5A36.toInt())
            .setContentTitle("자동 반영됨 · 되돌리기 가능")
            .setContentText(body)
            .setStyle(Notification.BigTextStyle().bigText(body))
            .setContentIntent(contentIntent)
            .setAutoCancel(true)
            .setOnlyAlertOnce(false)
            .setCategory(Notification.CATEGORY_STATUS)
            .setVisibility(Notification.VISIBILITY_PUBLIC)
            .setPriority(Notification.PRIORITY_HIGH)
            .addAction(
                Notification.Action.Builder(
                    android.R.drawable.ic_menu_close_clear_cancel,
                    "되돌리기",
                    undoIntent
                ).build()
            )

        context.getSystemService(NotificationManager::class.java)
            ?.notify(notificationId, builder.build())
    }

    fun postProactiveAlertNotification(
        context: Context,
        alertId: String,
        title: String,
        body: String
    ) {
        if (alertId.isBlank()) return
        ensureProactiveChannel(context)

        val notificationId = notificationIdForAlert(alertId)
        val openIntent = Intent(context, MainActivity::class.java).apply {
            flags = Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP
        }
        val flags = PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        val contentIntent = PendingIntent.getActivity(context, notificationId, openIntent, flags)
        val resolvedTitle = title.ifBlank { "하루 알림" }
        val resolvedBody = body.ifBlank { "PulseRoute 알림이 도착했습니다." }

        val builder = Notification.Builder(context, CHANNEL_ID_PROACTIVE)
            .setSmallIcon(R.drawable.ic_pulseroute)
            .setColor(0xFFFF5A36.toInt())
            .setContentTitle(resolvedTitle)
            .setContentText(resolvedBody)
            .setStyle(Notification.BigTextStyle().bigText(resolvedBody))
            .setContentIntent(contentIntent)
            .setAutoCancel(true)
            .setOnlyAlertOnce(false)
            .setCategory(Notification.CATEGORY_REMINDER)
            .setVisibility(Notification.VISIBILITY_PUBLIC)
            .setPriority(Notification.PRIORITY_HIGH)

        context.getSystemService(NotificationManager::class.java)
            ?.notify(notificationId, builder.build())
    }

    fun notificationIdForAlert(alertId: String): Int =
        PROACTIVE_BASE + (alertId.hashCode() and RANGE_MASK)

    fun notificationIdForAutoApplied(decisionId: String): Int =
        AUTO_APPLIED_BASE + (decisionId.hashCode() and RANGE_MASK)

    fun cancel(context: Context, decisionId: String) {
        val notificationId = NOTIFICATION_BASE + (decisionId.hashCode() and 0xFFFF)
        context.getSystemService(NotificationManager::class.java)?.cancel(notificationId)
    }

    fun cancelAutoApplied(context: Context, decisionId: String) {
        context.getSystemService(NotificationManager::class.java)
            ?.cancel(notificationIdForAutoApplied(decisionId))
    }

    private fun broadcast(
        context: Context,
        action: String,
        decisionId: String,
        requestCode: Int
    ): PendingIntent {
        val intent = Intent(context, NotificationActionReceiver::class.java).apply {
            this.action = action
            putExtra(NotificationActionReceiver.EXTRA_DECISION_ID, decisionId)
        }
        return PendingIntent.getBroadcast(
            context,
            requestCode,
            intent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )
    }

    private fun ensureChannel(context: Context) {
        ensureChannel(
            context,
            CHANNEL_ID,
            "PulseRoute 일정 제안",
            "카카오톡·문자 알림을 분석한 일정 변경 제안과 답장"
        )
    }

    private fun ensureAutoChannel(context: Context) {
        ensureChannel(
            context,
            CHANNEL_ID_AUTO,
            "PulseRoute 자동 반영",
            "자동으로 반영된 일정 변경과 되돌리기"
        )
    }

    private fun ensureProactiveChannel(context: Context) {
        ensureChannel(
            context,
            CHANNEL_ID_PROACTIVE,
            "하루 알림",
            "아침 브리핑, 출발 안내, 하루 정리 등 백그라운드 알림"
        )
    }

    private fun ensureChannel(
        context: Context,
        channelId: String,
        name: String,
        description: String
    ) {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return
        val manager = context.getSystemService(NotificationManager::class.java) ?: return
        if (manager.getNotificationChannel(channelId) != null) return
        val channel = NotificationChannel(
            channelId,
            name,
            NotificationManager.IMPORTANCE_HIGH
        ).apply {
            this.description = description
            enableVibration(true)
            lockscreenVisibility = Notification.VISIBILITY_PUBLIC
        }
        manager.createNotificationChannel(channel)
    }
}
