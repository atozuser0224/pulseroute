package com.pulseroute.collector

import android.app.Notification
import android.content.Context
import android.service.notification.NotificationListenerService
import android.service.notification.StatusBarNotification
import android.util.Log
import org.json.JSONObject
import java.io.IOException
import java.net.HttpURLConnection
import java.net.URL
import java.nio.charset.StandardCharsets
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.concurrent.ExecutorService
import java.util.concurrent.Executors

/**
 * PulseRoute Android notification collector.
 *
 * Listens for KakaoTalk and Samsung Messages notifications, normalizes them into
 * `{ package_name, room_title, sender, text, timestamp }`, and forwards each one to the
 * PulseRoute ingest endpoint on a single background thread. No third-party networking
 * library is required: the payload is sent with [HttpURLConnection].
 *
 * ### Server URL configuration
 * The ingest endpoint is read from `SharedPreferences("pulseroute_collector")` under the
 * `server_url` key. When the key is absent or blank, [DEFAULT_INGEST_URL] is used. Set it
 * once after installation (for example from a small settings screen, or from your app's
 * `Application.onCreate`):
 *
 * ```kotlin
 * getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
 *     .edit()
 *     .putString(KEY_SERVER_URL, "http://192.168.0.10:8000/api/notifications/ingest")
 *     .apply()
 * ```
 *
 * For an Oracle Cloud deployment this becomes
 * `https://your-domain/api/notifications/ingest` (put the domain or public IP in place of
 * the placeholder inside [DEFAULT_INGEST_URL] if you prefer a compile-time default).
 *
 * ### AndroidManifest.xml
 * ```xml
 * <?xml version="1.0" encoding="utf-8"?>
 * <manifest xmlns:android="http://schemas.android.com/apk/res/android">
 *
 *     <uses-permission android:name="android.permission.INTERNET" />
 *
 *     <application
 *         android:allowBackup="true"
 *         android:label="PulseRoute Collector"
 *         android:usesCleartextTraffic="true">
 *
 *         <!--
 *             usesCleartextTraffic is only for local HTTP development. Remove it (or use a
 *             network security config limited to your dev host) when the server speaks HTTPS.
 *         -->
 *         <service
 *             android:name="com.pulseroute.collector.NotificationForwarderService"
 *             android:exported="true"
 *             android:label="PulseRoute Notification Forwarder"
 *             android:permission="android.permission.BIND_NOTIFICATION_LISTENER_SERVICE">
 *             <intent-filter>
 *                 <action android:name="android.service.notification.NotificationListenerService" />
 *             </intent-filter>
 *         </service>
 *
 *     </application>
 * </manifest>
 * ```
 *
 * After installing, the user must grant notification access in
 * Settings > Apps > Special app access > Notification access. Android only delivers
 * notifications posted after that grant; messages sent by the device owner are never
 * delivered as notifications.
 */
class NotificationForwarderService : NotificationListenerService() {

    /**
     * Single worker thread: notification callbacks stay fast, and HTTP requests are
     * serialized so a burst of notifications cannot spawn an unbounded number of sockets.
     */
    private val executor: ExecutorService = Executors.newSingleThreadExecutor { runnable ->
        Thread(runnable, "pulseroute-notification-forwarder")
    }

    /** Only touched from [onNotificationPosted], which Android invokes on the main thread. */
    private val timestampFormat = SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss", Locale.KOREA)

    /**
     * Bounded LRU map of `contentHash -> lastSeenElapsedMillis`. Android occasionally
     * re-posts the same notification within a few milliseconds; forwarding it again would
     * create a duplicate decision upstream.
     */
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
        val text = bigText.ifEmpty {
            cleanText(extras.getCharSequence(Notification.EXTRA_TEXT))
        }
        if (text.isBlank()) return

        val conversationTitle =
            cleanText(extras.getCharSequence(Notification.EXTRA_CONVERSATION_TITLE))
        val subText = cleanText(extras.getCharSequence(Notification.EXTRA_SUB_TEXT))

        // KakaoTalk exposes the room name via EXTRA_CONVERSATION_TITLE for group chats and
        // leaves it empty for 1:1 DMs. Samsung Messages uses EXTRA_SUB_TEXT in group threads.
        val isGroupChat = conversationTitle.isNotEmpty() || subText.isNotEmpty()
        val unknownName = "알 수 없는 대화"
        val sender = title.ifEmpty { unknownName }
        val roomTitle = if (isGroupChat) {
            conversationTitle.ifEmpty { subText.ifEmpty { title } }.ifEmpty { sender }
        } else {
            // 1:1 DM: the notification title is the other person's name, so room == sender.
            sender
        }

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

        val endpoint = resolveEndpoint()
        Log.d(TAG, "알림 수신: package=$packageName room=$roomTitle sender=$sender")
        executor.execute { postJson(endpoint, payload) }
    }

    override fun onDestroy() {
        executor.shutdown()
        super.onDestroy()
    }

    /**
     * Resolves the ingest URL.
     *
     * Configure it without recompiling by writing the `server_url` preference:
     * `getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE).edit()`
     * `.putString(KEY_SERVER_URL, "http://192.168.0.10:8000/api/notifications/ingest")`
     * `.apply()`.
     * The value must be the full ingest endpoint, including the `/api/notifications/ingest`
     * path and scheme (`http://` for local development, `https://` in production).
     */
    private fun resolveEndpoint(): String {
        // Configure without rebuilding: SharedPreferences("pulseroute_collector")
        //   .edit().putString("server_url", "http://192.168.0.10:8000/api/notifications/ingest").apply()
        // The preference holds the full ingest URL; DEFAULT_INGEST_URL is only the fallback.
        val prefs = getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
        return prefs.getString(KEY_SERVER_URL, null)
            ?.trim()
            ?.takeIf { it.isNotEmpty() }
            ?: DEFAULT_INGEST_URL
    }

    private fun postJson(endpoint: String, payload: String) {
        var connection: HttpURLConnection? = null
        try {
            connection = URL(endpoint).openConnection() as HttpURLConnection
            connection.requestMethod = "POST"
            connection.connectTimeout = TIMEOUT_MS
            connection.readTimeout = TIMEOUT_MS
            connection.doOutput = true
            connection.setRequestProperty("Content-Type", "application/json; charset=utf-8")
            connection.setRequestProperty("Accept", "application/json")
            connection.outputStream.use { stream ->
                stream.write(payload.toByteArray(StandardCharsets.UTF_8))
            }

            val statusCode = connection.responseCode
            if (statusCode in 200..299) {
                Log.d(TAG, "알림 전송 성공: HTTP $statusCode")
            } else {
                val errorBody = connection.errorStream
                    ?.readBytes()
                    ?.toString(StandardCharsets.UTF_8)
                    .orEmpty()
                Log.w(TAG, "알림 전송 실패: HTTP $statusCode ${errorBody.take(300)}")
            }
        } catch (error: IOException) {
            Log.w(TAG, "알림 전송 실패: ${error.message}", error)
        } catch (error: IllegalArgumentException) {
            Log.w(TAG, "잘못된 서버 URL: $endpoint", error)
        } finally {
            connection?.disconnect()
        }
    }

    private fun cleanText(value: CharSequence?): String = value?.toString()?.trim().orEmpty()

    private fun contentHash(
        packageName: String,
        roomTitle: String,
        sender: String,
        text: String
    ): String = "$packageName|$roomTitle|$sender|$text".hashCode().toString()

    /**
     * Returns true when the same content was forwarded less than [DEDUP_WINDOW_MS] ago.
     * Recording a hash also refreshes its LRU position.
     */
    private fun isDuplicate(dedupKey: String, now: Long): Boolean =
        synchronized(recentNotifications) {
            val lastSeen = recentNotifications[dedupKey]
            val duplicate = lastSeen != null && now - lastSeen < DEDUP_WINDOW_MS
            recentNotifications[dedupKey] = now
            duplicate
        }

    companion object {
        private const val TAG = "PulseRouteCollector"

        /** SharedPreferences file and key used by the host app to configure the endpoint. */
        const val PREFS_NAME = "pulseroute_collector"
        const val KEY_SERVER_URL = "server_url"

        /** Replace the host with your Oracle Cloud public IP or domain before shipping. */
        const val DEFAULT_INGEST_URL =
            "http://YOUR_ORACLE_SERVER_IP:8000/api/notifications/ingest"

        private val WHITELISTED_PACKAGES = setOf(
            "com.kakao.talk",
            "com.samsung.android.messaging"
        )

        private const val MAX_DEDUP_ENTRIES = 100
        private const val DEDUP_MAP_CAPACITY = 128
        private const val DEDUP_WINDOW_MS = 3_000L
        private const val TIMEOUT_MS = 5_000
    }
}
