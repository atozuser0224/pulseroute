package com.pulseroute.app

import android.content.Context
import android.content.pm.ApplicationInfo
import android.os.Build
import android.util.Log
import org.json.JSONObject
import java.io.OutputStreamWriter
import java.net.HttpURLConnection
import java.net.URL
import java.nio.charset.StandardCharsets
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.concurrent.Executors

object AppLogReporter {

    private const val TAG = "AppLogReporter"
    private val executor = Executors.newSingleThreadExecutor { r ->
        Thread(r, "pulseroute-log-reporter")
    }
    private val tsFormat = SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss.SSS", Locale.KOREA)
    private var crashHandlerInstalled = false
    private val recentMessages = object : LinkedHashMap<String, Long>(32, 0.75f, true) {
        override fun removeEldestEntry(eldest: MutableMap.MutableEntry<String, Long>?): Boolean = size > 64
    }
    private val recentLock = Any()

    private fun redactSecrets(raw: String): String =
        Regex("([?&]token=)[^&\\s]+", RegexOption.IGNORE_CASE).replace(raw) { m ->
            m.groupValues[1] + "***"
        }

    private fun shouldSendDeduped(tag: String, level: String, message: String): Boolean {
        val now = System.currentTimeMillis()
        val key = "$tag|$level|$message"
        synchronized(recentLock) {
            val last = recentMessages[key]
            if (last != null && now - last < 60_000L) return false
            recentMessages[key] = now
            return true
        }
    }

    fun log(
        context: Context,
        tag: String,
        level: String,
        message: String,
        source: String = "android"
    ) {
        val appCtx = context.applicationContext
        if (level.equals("DEBUG", ignoreCase = true) &&
            (appCtx.applicationInfo.flags and ApplicationInfo.FLAG_DEBUGGABLE) == 0
        ) {
            return
        }
        val cleanMessage = redactSecrets(message)
        if (!shouldSendDeduped(tag, level, cleanMessage)) return
        val ts = tsFormat.format(Date())
        val deviceInfo = "${Build.MANUFACTURER} ${Build.MODEL} (SDK ${Build.VERSION.SDK_INT})"
        val body = JSONObject().apply {
            put("ts", ts)
            put("source", source)
            put("level", level)
            put("tag", tag)
            put("message", cleanMessage.take(2000))
            put("device", deviceInfo)
        }.toString()

        executor.execute {
            sendJson(appCtx, body)
        }
    }

    fun installCrashHandler(context: Context) {
        if (crashHandlerInstalled) return
        crashHandlerInstalled = true
        val appCtx = context.applicationContext
        val prev = Thread.getDefaultUncaughtExceptionHandler()
        Thread.setDefaultUncaughtExceptionHandler { thread, throwable ->
            val stack = Log.getStackTraceString(throwable)
            val compactStack = if (stack.length > 1800) {
                stack.take(800) + "\n...\n" + stack.takeLast(1000)
            } else {
                stack
            }
            val ts = tsFormat.format(Date())
            val body = JSONObject().apply {
                put("ts", ts)
                put("source", "android")
                put("level", "FATAL")
                put("tag", "UncaughtException")
                put("message", redactSecrets("Thread=${thread.name}: ${throwable.message}\n$compactStack").take(2000))
                put("device", "${Build.MANUFACTURER} ${Build.MODEL} (SDK ${Build.VERSION.SDK_INT})")
            }.toString()
            runCatching {
                val t = Thread { sendJson(appCtx, body) }
                t.start()
                t.join(1500L)
            }
            prev?.uncaughtException(thread, throwable)
        }
    }

    private fun sendJson(context: Context, jsonBody: String) {
        var conn: HttpURLConnection? = null
        try {
            val baseUrl = NotificationForwarderService.resolveBaseUrl(context)
            conn = (URL("$baseUrl/api/app-logs").openConnection() as HttpURLConnection).apply {
                requestMethod = "POST"
                connectTimeout = 4000
                readTimeout = 4000
                doOutput = true
                setRequestProperty("Content-Type", "application/json; charset=UTF-8")
                NotificationForwarderService.resolveAuthToken(context)?.let {
                    setRequestProperty("Authorization", "Bearer $it")
                }
            }
            OutputStreamWriter(conn.outputStream, StandardCharsets.UTF_8).use {
                it.write(jsonBody)
                it.flush()
            }
            conn.responseCode
        } catch (err: Exception) {
            Log.d(TAG, "로그 전송 스킵: ${err.message}")
        } finally {
            conn?.disconnect()
        }
    }
}
