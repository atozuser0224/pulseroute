package com.pulseroute.app

import android.app.Notification
import android.content.Context
import android.content.Intent
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.service.notification.NotificationListenerService
import android.service.notification.StatusBarNotification
import android.util.Log
import org.json.JSONArray
import org.json.JSONObject
import java.io.IOException
import java.net.HttpURLConnection
import java.net.URL
import java.net.URLEncoder
import java.nio.charset.StandardCharsets
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.concurrent.ExecutorService
import java.util.concurrent.Executors
import java.util.concurrent.ScheduledExecutorService
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import com.pulseroute.app.phone.PhoneAgentAccessibilityService
import com.pulseroute.app.phone.PhoneAgentRuntime
import io.github.colonelpanic8.freefall.skydive.overlay.overlayPermissionGranted

class NotificationForwarderService : NotificationListenerService() {

    private val executor: ExecutorService = Executors.newSingleThreadExecutor { runnable ->
        Thread(runnable, "pulseroute-notification-forwarder")
    }

    @Volatile
    private var pollScheduler: ScheduledExecutorService? = null
    private val pollInFlight = AtomicBoolean(false)

    private val timestampFormat = SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss", Locale.KOREA)

    private val recentNotifications =
        object : LinkedHashMap<String, Long>(DEDUP_MAP_CAPACITY, 0.75f, true) {
            override fun removeEldestEntry(
                eldest: MutableMap.MutableEntry<String, Long>?
            ): Boolean = size > MAX_DEDUP_ENTRIES
        }

    override fun onNotificationPosted(sbn: StatusBarNotification?) {
        val statusBarNotification = sbn ?: return
        val packageName = statusBarNotification.packageName ?: return
        if (packageName !in WHITELISTED_PACKAGES) return

        val notification = statusBarNotification.notification ?: return
        if ((notification.flags and Notification.FLAG_GROUP_SUMMARY) != 0) return

        val extras = notification.extras ?: return
        val title = cleanText(extras.getCharSequence(Notification.EXTRA_TITLE))
        val bigText = cleanText(extras.getCharSequence(Notification.EXTRA_BIG_TEXT))
        val directText = cleanText(extras.getCharSequence(Notification.EXTRA_TEXT))
        val messagingText = extractMessagingStyleText(extras)
        val text = bigText.ifEmpty { directText }.ifEmpty { messagingText }
        if (text.isBlank()) return

        val conversationTitle =
            cleanText(extras.getCharSequence(Notification.EXTRA_CONVERSATION_TITLE))
        val isGroupChat = conversationTitle.isNotEmpty()
        val sender = title.ifEmpty { conversationTitle }.ifEmpty { "알 수 없는 발신자" }
        val roomTitle = if (isGroupChat) conversationTitle else sender

        val timestamp = timestampFormat.format(Date(statusBarNotification.postTime))
        val dedupKey = contentHash(packageName, roomTitle, sender, text)
        if (isDuplicate(dedupKey, System.currentTimeMillis())) {
            Log.d(TAG, "중복 알림 무시: package=$packageName room=$roomTitle")
            return
        }

        val payload = JSONObject().apply {
            put("package_name", packageName)
            put("room_title", roomTitle)
            put("sender", sender)
            put("text", text)
            put("timestamp", timestamp)
        }.toString()

        val endpoint = resolveIngestEndpoint(this)
        Log.d(TAG, "알림 수신 -> $endpoint : [$roomTitle/$sender] $text")
        executor.execute { postAndBroadcast(this, endpoint, payload, sender) }
    }

    override fun onCreate() {
        super.onCreate()
        startProactivePolling()
    }

    override fun onListenerConnected() {
        super.onListenerConnected()
        startProactivePolling()
    }

    override fun onDestroy() {
        stopProactivePolling()
        executor.shutdown()
        super.onDestroy()
    }

    private fun startProactivePolling() {
        if (pollScheduler?.isShutdown == false) return
        val context = applicationContext ?: this
        val scheduler = Executors.newSingleThreadScheduledExecutor { runnable ->
            Thread(runnable, "pulseroute-proactive-poll").apply { isDaemon = true }
        }
        pollScheduler = scheduler
        try {
            scheduler.scheduleWithFixedDelay(
                { runProactivePollSafely(context) },
                PROACTIVE_INITIAL_DELAY_MS,
                PROACTIVE_POLL_INTERVAL_MS,
                TimeUnit.MILLISECONDS
            )
        } catch (error: Exception) {
            Log.w(TAG, "proactive poll scheduler start failed: ${error.message}")
        }
    }

    private fun stopProactivePolling() {
        pollScheduler?.shutdownNow()
        pollScheduler = null
    }

    private fun runProactivePollSafely(context: Context) {
        if (!pollInFlight.compareAndSet(false, true)) return
        try {
            pollProactiveAlerts(context)
            pollPendingPhoneUseTask(context)
        } catch (error: Exception) {
            Log.w(TAG, "proactive poll failed: ${error.message}")
        } finally {
            pollInFlight.set(false)
        }
    }

    private fun pollPendingPhoneUseTask(context: Context) {
        if (PhoneAgentRuntime.backgroundSince.value == null) return
        val controller = PhoneAgentRuntime.controller(context)
        if (controller.isSessionActive()) return
        if (!PhoneAgentAccessibilityService.isConnected()) return
        if (!overlayPermissionGranted(context)) return
        val endpoint = "${resolveBaseUrl(context).trimEnd('/')}/api/phone/use/tasks/pending?limit=1"
        var connection: HttpURLConnection? = null
        try {
            connection = URL(endpoint).openConnection() as HttpURLConnection
            connection.requestMethod = "GET"
            connection.connectTimeout = POLL_CONNECT_TIMEOUT_MS
            connection.readTimeout = POLL_READ_TIMEOUT_MS
            connection.setRequestProperty("Accept", "application/json")
            resolveAuthToken(context)?.let {
                connection.setRequestProperty("Authorization", "Bearer $it")
            }
            val code = connection.responseCode
            if (code !in 200..299) return
            val body = connection.inputStream.readBytes().toString(StandardCharsets.UTF_8)
            val task = JSONObject(body).optJSONArray("tasks")?.optJSONObject(0) ?: return
            val taskId = task.optString("id", "").trim()
            val goal = task.optString("goal", "").trim()
            if (taskId.isEmpty() || goal.isEmpty()) return
            val source = task.optString("source", "automation").trim().ifEmpty { "automation" }
            Handler(Looper.getMainLooper()).post {
                try {
                    val started = controller.startOrFollowUp(goal, taskId, source)
                    if (!started) {
                        Log.w(TAG, "phone use task $taskId could not start: ${controller.state.value.errorBanner}")
                    }
                } catch (error: Exception) {
                    Log.w(TAG, "phone use task $taskId start failed: ${error.message}")
                }
            }
        } catch (error: Exception) {
            Log.w(TAG, "phone use poll failed: ${error.message}")
        } finally {
            connection?.disconnect()
        }
    }

    private fun appVersionName(context: Context): String =
        try {
            context.packageManager.getPackageInfo(context.packageName, 0).versionName.orEmpty()
        } catch (_: Exception) {
            ""
        }

    private fun pollProactiveAlerts(context: Context) {
        val prefs = context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
        val cursor = prefs.getString(KEY_PROACTIVE_CURSOR, null)?.trim().orEmpty()
        val version = appVersionName(context)
        val endpoint = buildString {
            append(resolveBaseUrl(context))
            append("/api/proactive/alerts?run_tick=1&limit=20&client=android")
            if (version.isNotEmpty()) {
                append("&app_version=")
                append(URLEncoder.encode(version, StandardCharsets.UTF_8.name()))
            }
            if (cursor.isNotEmpty()) {
                append("&since=")
                append(URLEncoder.encode(cursor, StandardCharsets.UTF_8.name()))
            }
        }
        var connection: HttpURLConnection? = null
        try {
            connection = URL(endpoint).openConnection() as HttpURLConnection
            connection.requestMethod = "GET"
            connection.connectTimeout = POLL_CONNECT_TIMEOUT_MS
            connection.readTimeout = POLL_READ_TIMEOUT_MS
            connection.setRequestProperty("Accept", "application/json")
            resolveAuthToken(context)?.let {
                connection.setRequestProperty("Authorization", "Bearer $it")
            }

            val statusCode = connection.responseCode
            if (statusCode !in 200..299) {
                val errBody = connection.errorStream
                    ?.readBytes()
                    ?.toString(StandardCharsets.UTF_8)
                    .orEmpty()
                Log.w(TAG, "proactive poll HTTP $statusCode: ${errBody.take(120)}")
                return
            }

            val body = connection.inputStream.readBytes().toString(StandardCharsets.UTF_8)
            val json = JSONObject(body)
            val returnedCursor = json.optString("cursor", "").trim()
            val alerts = json.optJSONArray("alerts") ?: JSONArray()
            val seen = readSeenAlertIds(context)
            val newlySeen = ArrayList<String>()
            for (index in 0 until alerts.length()) {
                val alert = alerts.optJSONObject(index) ?: continue
                val id = alert.optString("id", "").trim()
                if (id.isEmpty() || id in seen) continue
                try {
                    handleProactiveAlert(context, alert, id)
                    seen.add(id)
                    newlySeen.add(id)
                    val decisionId = alert.optString("decision_id", "").trim()
                    if (decisionId.isNotEmpty() && decisionId !in seen) {
                        seen.add(decisionId)
                        newlySeen.add(decisionId)
                    }
                } catch (error: Exception) {
                    Log.w(TAG, "proactive alert $id failed: ${error.message}")
                }
            }
            if (newlySeen.isNotEmpty()) markAlertIdsSeen(context, newlySeen)
            if (returnedCursor.isNotEmpty()) {
                prefs.edit().putString(KEY_PROACTIVE_CURSOR, returnedCursor).apply()
            }
        } finally {
            connection?.disconnect()
        }
    }

    private fun handleProactiveAlert(context: Context, alert: JSONObject, id: String) {
        val kind = alert.optString("kind", "").trim().uppercase(Locale.ROOT)
        val decisionId = alert.optString("decision_id", "").trim().ifEmpty { id }
        val decisionType = alert.optString("decision_type", "").trim()
        val title = alert.optString("title", "").trim()
        val body = alert.optString("body", "").trim()
        val replyDraft = alert.optString("reply_draft", "").trim()
        when (kind) {
            "ACTION_PROPOSED", "HOLD" -> {
                val type = if (decisionType == "ACTION_PROPOSED" || decisionType == "HOLD") {
                    decisionType
                } else {
                    kind
                }
                DecisionNotifier.postDecisionNotification(context, decisionId, type, body, replyDraft)
            }
            "AUTO_APPLIED" -> {
                DecisionNotifier.postAutoAppliedNotification(context, decisionId, body)
            }
            else -> {
                val fallbackTitle = when (kind) {
                    "BRIEFING" -> "아침 브리핑"
                    "EVENING_REVIEW" -> "하루 정리"
                    "TRANSIT_GUIDANCE" -> "출발 안내"
                    "DEPARTURE_NUDGE" -> "지각 방어"
                    "PERSONA_ASK" -> "하루의 질문"
                    else -> "하루 알림"
                }
                DecisionNotifier.postProactiveAlertNotification(
                    context,
                    id,
                    title.ifBlank { fallbackTitle },
                    body
                )
            }
        }
    }

    @Suppress("DEPRECATION")
    private fun extractMessagingStyleText(extras: Bundle): String {
        val raw = extras.getParcelableArray(Notification.EXTRA_MESSAGES) ?: return ""
        val messages = raw.mapNotNull { it as? Bundle }
        for (message in messages.asReversed()) {
            val candidate = cleanText(message.getCharSequence("text"))
            if (candidate.isNotEmpty()) return candidate
        }
        return ""
    }

    private fun cleanText(value: CharSequence?): String = value?.toString()?.trim().orEmpty()

    private fun contentHash(
        packageName: String,
        roomTitle: String,
        sender: String,
        text: String
    ): String = "$packageName|$roomTitle|$sender|$text".hashCode().toString()

    private fun isDuplicate(dedupKey: String, now: Long): Boolean =
        synchronized(recentNotifications) {
            val lastSeen = recentNotifications[dedupKey]
            val duplicate = lastSeen != null && now - lastSeen < DEDUP_WINDOW_MS
            recentNotifications[dedupKey] = now
            duplicate
        }

    companion object {
        private const val TAG = "PulseRouteCollector"

        const val PREFS_NAME = "pulseroute_collector"
        const val KEY_BASE_URL = "base_url"
        const val KEY_AUTH_TOKEN = "auth_token"
        const val KEY_LAST_STATUS = "last_status"
        const val KEY_PROACTIVE_CURSOR = "proactive_cursor"
        const val KEY_PROACTIVE_SEEN_IDS = "proactive_seen_ids"
        const val DEFAULT_BASE_URL = "https://pulseroute.168-107-20-114.sslip.io"
        const val ACTION_NOTIFICATION_INGESTED = "com.pulseroute.app.NOTIFICATION_INGESTED"

        // Messaging + DM apps. Non-chat packages (banks, delivery, ads) stay excluded.
        private val WHITELISTED_PACKAGES = setOf(
            "com.kakao.talk",
            "com.samsung.android.messaging",
            "com.google.android.apps.messaging",
            "com.instagram.android",
            "com.instagram.barcelona",
            "com.facebook.orca",
            "com.facebook.mlite",
            "org.telegram.messenger",
            "org.telegram.messenger.web",
            "org.telegram.plus",
            "com.whatsapp",
            "com.whatsapp.w4b",
            "com.discord",
            "jp.naver.line.android",
            "com.nhn.android.band",
            "com.twitter.android",
            "com.google.android.apps.dynamite",
            "com.microsoft.teams",
            "com.Slack",
            "com.slack"
        )

        private const val MAX_DEDUP_ENTRIES = 100
        private const val DEDUP_MAP_CAPACITY = 128
        private const val DEDUP_WINDOW_MS = 3_000L
        private const val CONNECT_TIMEOUT_MS = 5_000
        private const val READ_TIMEOUT_MS = 35_000
        private const val POLL_CONNECT_TIMEOUT_MS = 8_000
        private const val POLL_READ_TIMEOUT_MS = 8_000
        private const val PROACTIVE_INITIAL_DELAY_MS = 5_000L
        private const val PROACTIVE_POLL_INTERVAL_MS = 60_000L
        private const val MAX_SEEN_IDS = 100
        private val SEEN_LOCK = Any()

        fun readSeenAlertIds(context: Context): LinkedHashSet<String> {
            synchronized(SEEN_LOCK) {
                val seen = LinkedHashSet<String>()
                val raw = context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
                    .getString(KEY_PROACTIVE_SEEN_IDS, null)
                if (raw.isNullOrBlank()) return seen
                try {
                    val array = JSONArray(raw)
                    for (index in 0 until array.length()) {
                        val id = array.optString(index, "").trim()
                        if (id.isNotEmpty()) seen.add(id)
                    }
                } catch (error: Exception) {
                    Log.w(TAG, "seen ids parse failed: ${error.message}")
                }
                return seen
            }
        }

        fun markAlertIdsSeen(context: Context, ids: Collection<String>) {
            if (ids.isEmpty()) return
            synchronized(SEEN_LOCK) {
                val seen = readSeenAlertIds(context)
                for (rawId in ids) {
                    val id = rawId.trim()
                    if (id.isEmpty()) continue
                    seen.remove(id)
                    seen.add(id)
                }
                while (seen.size > MAX_SEEN_IDS) {
                    val iterator = seen.iterator()
                    if (!iterator.hasNext()) break
                    iterator.next()
                    iterator.remove()
                }
                val array = JSONArray()
                for (id in seen) array.put(id)
                context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
                    .edit()
                    .putString(KEY_PROACTIVE_SEEN_IDS, array.toString())
                    .apply()
            }
        }

        fun resolveBaseUrl(context: Context): String {
            val prefs = context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
            val raw = prefs.getString(KEY_BASE_URL, null)?.trim().orEmpty()
            return (if (raw.isNotEmpty()) raw else DEFAULT_BASE_URL).trimEnd('/')
        }

        fun resolveAuthToken(context: Context): String? = context
            .getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
            .getString(KEY_AUTH_TOKEN, null)
            ?.trim()
            ?.takeIf { it.isNotEmpty() }

        fun resolveIngestEndpoint(context: Context): String {
            return "${resolveBaseUrl(context)}/api/notifications/ingest"
        }

        fun postAndBroadcast(
            context: Context,
            endpoint: String,
            payload: String,
            sender: String
        ): Pair<Boolean, String> {
            var connection: HttpURLConnection? = null
            return try {
                connection = URL(endpoint).openConnection() as HttpURLConnection
                connection.requestMethod = "POST"
                connection.connectTimeout = CONNECT_TIMEOUT_MS
                connection.readTimeout = READ_TIMEOUT_MS
                connection.doOutput = true
                connection.setRequestProperty("Content-Type", "application/json; charset=utf-8")
                connection.setRequestProperty("Accept", "application/json")
                resolveAuthToken(context)?.let { connection.setRequestProperty("Authorization", "Bearer $it") }
                connection.outputStream.use { stream ->
                    stream.write(payload.toByteArray(StandardCharsets.UTF_8))
                }

                val statusCode = connection.responseCode
                val bodyStream = if (statusCode in 200..299) connection.inputStream else connection.errorStream
                val body = bodyStream?.readBytes()?.toString(StandardCharsets.UTF_8).orEmpty()

                if (statusCode in 200..299) {
                    var decisionType = "OK"
                    var summary = ""
                    var decisionId = ""
                    var replyDraft = ""
                    var approvalStatus = ""
                    try {
                        val json = JSONObject(body)
                        val dec = json.optJSONObject("decision")
                        if (dec != null) {
                            decisionType = dec.optString("decision_type", "OK")
                            decisionId = dec.optString("id", "")
                            summary = dec.optString("diff_summary", "").ifEmpty {
                                dec.optString("reason", "")
                            }
                            replyDraft = dec.optString("reply_draft", "")
                            approvalStatus = dec.optString("approval_status", "")
                        }
                    } catch (_: Exception) {}

                    if (decisionType == "ACTION_PROPOSED" || decisionType == "HOLD") {
                        if (approvalStatus == "APPROVED") {
                            DecisionNotifier.postAutoAppliedNotification(
                                context,
                                decisionId,
                                summary
                            )
                        } else {
                            DecisionNotifier.postDecisionNotification(
                                context,
                                decisionId,
                                decisionType,
                                summary,
                                replyDraft
                            )
                        }
                        if (decisionId.isNotBlank()) {
                            markAlertIdsSeen(context, listOf(decisionId))
                        }
                    }

                    val statusMsg = "전송 성공 [$sender] → $decisionType"
                    context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
                        .edit()
                        .putString(KEY_LAST_STATUS, statusMsg)
                        .apply()

                    val intent = Intent(ACTION_NOTIFICATION_INGESTED).apply {
                        setPackage(context.packageName)
                        putExtra("decision_type", decisionType)
                        putExtra("summary", summary)
                        putExtra("sender", sender)
                        putExtra("decision_id", decisionId)
                        putExtra("reply_draft", replyDraft)
                        putExtra("approval_status", approvalStatus)
                    }
                    context.sendBroadcast(intent)
                    Log.d(TAG, statusMsg)
                    true to statusMsg
                } else {
                    val err = "HTTP $statusCode: ${body.take(120)}"
                    context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
                        .edit()
                        .putString(KEY_LAST_STATUS, "전송 실패: $err")
                        .apply()
                    Log.w(TAG, "알림 전송 실패: $err")
                    false to err
                }
            } catch (error: IOException) {
                val err = "연결 실패: ${error.message}"
                context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
                    .edit()
                    .putString(KEY_LAST_STATUS, err)
                    .apply()
                Log.w(TAG, err, error)
                false to err
            } finally {
                connection?.disconnect()
            }
        }
    }
}
