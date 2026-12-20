package com.pulseroute.app

import android.Manifest
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.content.pm.ServiceInfo
import android.media.MediaRecorder
import android.os.Build
import android.os.Environment
import android.os.IBinder
import android.provider.MediaStore
import android.util.Log
import org.json.JSONObject
import java.io.ByteArrayOutputStream
import java.io.DataOutputStream
import java.io.File
import java.io.FileInputStream
import java.net.HttpURLConnection
import java.net.URL
import java.net.URLEncoder
import java.nio.charset.StandardCharsets
import java.util.concurrent.Executors

class CallRecordingService : Service() {

    private val executor = Executors.newSingleThreadExecutor { r ->
        Thread(r, "pulseroute-call-recorder")
    }
    private var mediaRecorder: MediaRecorder? = null
    private var activeOutputFile: File? = null
    private var recordingStartedAtMs: Long = 0L

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        val action = intent?.action.orEmpty()
        val callerExtra = intent?.getStringExtra(EXTRA_CALLER).orEmpty().trim()
        when (action) {
            ACTION_CALL_STARTED -> handleCallStarted(callerExtra)
            ACTION_CALL_ENDED -> handleCallEnded(callerExtra)
            ACTION_SCAN_LATEST -> handleScanLatest(callerExtra)
            else -> stopSelf()
        }
        return START_NOT_STICKY
    }

    private fun handleCallStarted(caller: String) {
        val prefs = getSharedPreferences(NotificationForwarderService.PREFS_NAME, Context.MODE_PRIVATE)
        val mode = prefs.getString(KEY_AUTO_CALL_MODE, MODE_AUTO) ?: MODE_AUTO
        val hasMic = checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED
        recordingStartedAtMs = System.currentTimeMillis()

        if (!startForegroundCompat(hasMic, "통화 감지 · 자동 녹음 준비 중")) {
            stopSelf()
            return
        }

        if ((mode == MODE_AUTO || mode == MODE_APP_MIC) && hasMic) {
            startMicRecording()
            updateNotification("통화 자동 녹음 중 (종료 시 바로 전사)")
        } else {
            updateNotification("통화 감지 중 (종료 시 시스템 녹음 자동 전사)")
        }
        if (caller.isNotEmpty()) {
            prefs.edit().putString(KEY_LAST_CALLER, caller).apply()
        }
    }

    private fun handleCallEnded(callerExtra: String) {
        val hasMic = checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED
        startForegroundCompat(hasMic, "통화 종료 · 자동 전사 처리 중...")

        val recordedFile = stopMicRecording()
        val prefs = getSharedPreferences(NotificationForwarderService.PREFS_NAME, Context.MODE_PRIVATE)
        val callStartedMs = if (recordingStartedAtMs > 0L) {
            recordingStartedAtMs
        } else {
            prefs.getLong(KEY_CALL_STARTED_MS, System.currentTimeMillis() - 30_000L)
        }
        val durationSec = ((System.currentTimeMillis() - callStartedMs) / 1000L).coerceAtLeast(1L).toInt()
        val mode = prefs.getString(KEY_AUTO_CALL_MODE, MODE_AUTO) ?: MODE_AUTO
        val callerHint = callerExtra.ifEmpty {
            prefs.getString(KEY_LAST_CALLER, "").orEmpty()
        }

        executor.execute {
            try {
                // 시스템 통화 녹음 앱이 파일을 flush할 시간을 확보
                Thread.sleep(1800L)
                var targetFile: File? = null
                var isSystemFile = false
                if (mode == MODE_AUTO || mode == MODE_SYSTEM_FOLDER) {
                    targetFile = findLatestSystemCallRecording(sinceMs = callStartedMs - 5_000L, ignoreUploaded = true)
                    isSystemFile = targetFile != null
                }
                if (targetFile == null && mode != MODE_SYSTEM_FOLDER && recordedFile != null && recordedFile.exists() && recordedFile.length() > 1500L) {
                    targetFile = recordedFile
                }

                if (targetFile == null) {
                    saveCallStatus("녹음 파일을 찾지 못했습니다 (마이크/저장소 권한 또는 기본 전화 자동 녹음 확인)")
                    return@execute
                }

                val inferredCaller = extractCallerFromFilename(targetFile.name, callerHint)
                val (ok, summary) = uploadCallRecording(this, targetFile, inferredCaller, durationSec)
                if (ok && isSystemFile) {
                    prefs.edit().putString(KEY_LAST_UPLOADED_FILE, targetFile.absolutePath).apply()
                }
                if (!isSystemFile) {
                    runCatching { recordedFile?.delete() }
                }
                saveCallStatus(if (ok) "자동 전사 완료 [$inferredCaller]: $summary" else "전사 실패: $summary")
            } catch (err: Exception) {
                Log.w(TAG, "통화 종료 후 전사 실패: ${err.message}", err)
                saveCallStatus("전사 오류: ${err.message}")
            } finally {
                stopForegroundAndSelf()
            }
        }
    }

    private fun handleScanLatest(callerExtra: String) {
        val hasMic = checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED
        startForegroundCompat(hasMic, "최근 통화 녹음 파일 스캔 중...")

        executor.execute {
            try {
                val twoHoursAgo = System.currentTimeMillis() - 2 * 60 * 60 * 1000L
                val targetFile = findLatestSystemCallRecording(sinceMs = twoHoursAgo, ignoreUploaded = false)
                if (targetFile == null) {
                    saveCallStatus("최근 2시간 내 시스템 통화 녹음 파일을 찾지 못했습니다")
                    return@execute
                }
                val inferredCaller = extractCallerFromFilename(targetFile.name, callerExtra)
                val (ok, summary) = uploadCallRecording(this, targetFile, inferredCaller, 0)
                if (ok) {
                    getSharedPreferences(NotificationForwarderService.PREFS_NAME, Context.MODE_PRIVATE)
                        .edit()
                        .putString(KEY_LAST_UPLOADED_FILE, targetFile.absolutePath)
                        .apply()
                }
                saveCallStatus(if (ok) "자동 전사 완료 [$inferredCaller]: $summary" else "전사 실패: $summary")
            } catch (err: Exception) {
                Log.w(TAG, "최근 통화 스캔 실패: ${err.message}", err)
                saveCallStatus("스캔 오류: ${err.message}")
            } finally {
                stopForegroundAndSelf()
            }
        }
    }

    private fun startMicRecording() {
        stopMicRecording()
        val outFile = File(cacheDir, "call_${System.currentTimeMillis()}.m4a")
        val sources = intArrayOf(
            MediaRecorder.AudioSource.VOICE_COMMUNICATION,
            MediaRecorder.AudioSource.VOICE_RECOGNITION,
            MediaRecorder.AudioSource.MIC
        )
        for (src in sources) {
            val recorder = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
                MediaRecorder(this)
            } else {
                @Suppress("DEPRECATION")
                MediaRecorder()
            }
            try {
                recorder.setAudioSource(src)
                recorder.setOutputFormat(MediaRecorder.OutputFormat.MPEG_4)
                recorder.setAudioEncoder(MediaRecorder.AudioEncoder.AAC)
                recorder.setAudioEncodingBitRate(64000)
                recorder.setAudioSamplingRate(16000)
                recorder.setOutputFile(outFile.absolutePath)
                recorder.prepare()
                recorder.start()
                mediaRecorder = recorder
                activeOutputFile = outFile
                Log.d(TAG, "통화 자동 녹음 시작: source=$src file=${outFile.name}")
                return
            } catch (err: Exception) {
                Log.w(TAG, "AudioSource=$src 녹음 시작 실패: ${err.message}")
                runCatching { recorder.reset() }
                runCatching { recorder.release() }
            }
        }
        activeOutputFile = null
    }

    private fun stopMicRecording(): File? {
        val recorder = mediaRecorder
        val file = activeOutputFile
        mediaRecorder = null
        activeOutputFile = null
        if (recorder != null) {
            runCatching { recorder.stop() }
            runCatching { recorder.reset() }
            runCatching { recorder.release() }
        }
        return file
    }

    private fun findLatestSystemCallRecording(sinceMs: Long, ignoreUploaded: Boolean): File? {
        val prefs = getSharedPreferences(NotificationForwarderService.PREFS_NAME, Context.MODE_PRIVATE)
        val lastUploaded = prefs.getString(KEY_LAST_UPLOADED_FILE, "").orEmpty()
        val candidates = mutableListOf<File>()

        val extRoot = Environment.getExternalStorageDirectory()
        val dirs = listOf(
            File(extRoot, "Recordings/Call"),
            File(extRoot, "Call"),
            File(extRoot, "Sounds/Call"),
            File(extRoot, "MIUI/sound_recorder/call_rec"),
            File(extRoot, "Recordings/Record/Call")
        )
        for (dir in dirs) {
            if (!dir.exists() || !dir.isDirectory) continue
            dir.listFiles()?.forEach { f ->
                if (f.isFile && f.length() > 1500L && f.lastModified() >= sinceMs && isAudioFile(f.name)) {
                    candidates.add(f)
                }
            }
        }

        // MediaStore fallback (Scoped Storage 환경)
        runCatching {
            val projection = arrayOf(
                MediaStore.Audio.Media.DATA,
                MediaStore.Audio.Media.DATE_MODIFIED,
                MediaStore.Audio.Media.SIZE
            )
            val selection = "${MediaStore.Audio.Media.DATE_MODIFIED} >= ?"
            val args = arrayOf((sinceMs / 1000L).toString())
            val sort = "${MediaStore.Audio.Media.DATE_MODIFIED} DESC"
            contentResolver.query(
                MediaStore.Audio.Media.EXTERNAL_CONTENT_URI,
                projection,
                selection,
                args,
                sort
            )?.use { cursor ->
                val dataIdx = cursor.getColumnIndex(MediaStore.Audio.Media.DATA)
                val sizeIdx = cursor.getColumnIndex(MediaStore.Audio.Media.SIZE)
                while (cursor.moveToNext()) {
                    if (dataIdx < 0) continue
                    val path = cursor.getString(dataIdx) ?: continue
                    val size = if (sizeIdx >= 0) cursor.getLong(sizeIdx) else 0L
                    val lower = path.lowercase()
                    if (size > 1500L && (lower.contains("/call/") || lower.contains("call_rec") || lower.contains("통화 녹음"))) {
                        val f = File(path)
                        if (f.exists() && f.isFile) candidates.add(f)
                    }
                }
            }
        }

        val sorted = candidates
            .distinctBy { it.absolutePath }
            .sortedByDescending { it.lastModified() }
        return sorted.firstOrNull { !ignoreUploaded || it.absolutePath != lastUploaded }
    }

    private fun isAudioFile(name: String): Boolean {
        val lower = name.lowercase()
        return lower.endsWith(".m4a") || lower.endsWith(".mp3") || lower.endsWith(".wav") ||
            lower.endsWith(".amr") || lower.endsWith(".3gp") || lower.endsWith(".ogg") || lower.endsWith(".aac")
    }

    private fun extractCallerFromFilename(filename: String, fallback: String): String {
        val clean = filename.substringBeforeLast(".")
            .removePrefix("통화 녹음 ")
            .removePrefix("Call recording ")
            .trim()
        val head = clean.substringBefore("_").trim()
        if (head.isNotEmpty() && !head.all { it.isDigit() }) {
            return head
        }
        return fallback.ifEmpty { "통화 상대" }
    }

    private fun startForegroundCompat(withMicType: Boolean, contentText: String): Boolean {
        ensureChannel()
        val notification = buildNotification(contentText)
        return try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R && withMicType) {
                startForeground(
                    NOTIFICATION_ID,
                    notification,
                    ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE
                )
            } else {
                startForeground(NOTIFICATION_ID, notification)
            }
            true
        } catch (err: Exception) {
            Log.w(TAG, "ForegroundService 시작 실패: ${err.message}", err)
            false
        }
    }

    private fun ensureChannel() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val nm = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
            val existing = nm.getNotificationChannel(CHANNEL_ID)
            if (existing == null) {
                val ch = NotificationChannel(
                    CHANNEL_ID,
                    "통화 자동 녹음 · 필사",
                    NotificationManager.IMPORTANCE_LOW
                ).apply {
                    description = "통화 시작/종료를 감지해 자동으로 녹음 및 전사합니다."
                }
                nm.createNotificationChannel(ch)
            }
        }
    }

    private fun buildNotification(text: String): Notification {
        val builder = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            Notification.Builder(this, CHANNEL_ID)
        } else {
            @Suppress("DEPRECATION")
            Notification.Builder(this)
        }
        return builder
            .setContentTitle("PulseRoute 통화 AI")
            .setContentText(text)
            .setSmallIcon(R.drawable.ic_pulseroute)
            .setOngoing(true)
            .build()
    }

    private fun updateNotification(text: String) {
        val nm = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        nm.notify(NOTIFICATION_ID, buildNotification(text))
    }

    private fun stopForegroundAndSelf() {
        runCatching {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.N) {
                stopForeground(STOP_FOREGROUND_REMOVE)
            } else {
                @Suppress("DEPRECATION")
                stopForeground(true)
            }
        }
        stopSelf()
    }

    private fun saveCallStatus(msg: String) {
        AppLogReporter.log(this, "CallRecordingService", "INFO", msg)
        getSharedPreferences(NotificationForwarderService.PREFS_NAME, Context.MODE_PRIVATE)
            .edit()
            .putString(KEY_LAST_CALL_STATUS, msg)
            .apply()
        val intent = Intent(ACTION_CALL_TRANSCRIBED).apply {
            setPackage(packageName)
            putExtra("status", msg)
        }
        sendBroadcast(intent)
    }

    override fun onDestroy() {
        stopMicRecording()
        executor.shutdown()
        super.onDestroy()
    }

    companion object {
        private const val TAG = "CallRecordingService"
        private const val CHANNEL_ID = "pulseroute_call_rec"
        private const val NOTIFICATION_ID = 2041

        const val ACTION_CALL_STARTED = "com.pulseroute.app.ACTION_CALL_STARTED"
        const val ACTION_CALL_ENDED = "com.pulseroute.app.ACTION_CALL_ENDED"
        const val ACTION_SCAN_LATEST = "com.pulseroute.app.ACTION_SCAN_LATEST"
        const val ACTION_CALL_TRANSCRIBED = "com.pulseroute.app.CALL_TRANSCRIBED"
        const val EXTRA_CALLER = "caller"

        const val KEY_AUTO_CALL_ENABLED = "auto_call_record_enabled"
        const val KEY_AUTO_CALL_MODE = "auto_call_record_mode"
        const val KEY_LAST_CALLER = "last_call_caller"
        const val KEY_CALL_STARTED_MS = "last_call_started_ms"
        const val KEY_LAST_CALL_STATUS = "last_call_status"
        const val KEY_LAST_UPLOADED_FILE = "last_uploaded_call_file"

        const val MODE_AUTO = "auto"
        const val MODE_SYSTEM_FOLDER = "system_folder"
        const val MODE_APP_MIC = "app_mic"

        fun uploadCallRecording(
            context: Context,
            file: File,
            caller: String,
            durationSec: Int
        ): Pair<Boolean, String> {
            val baseUrl = NotificationForwarderService.resolveBaseUrl(context)
            val endpoint = "$baseUrl/api/plugins/call/upload"
            val boundary = "----PulseRouteCallBoundary${System.currentTimeMillis()}"
            var conn: HttpURLConnection? = null
            return try {
                conn = (URL(endpoint).openConnection() as HttpURLConnection).apply {
                    requestMethod = "POST"
                    connectTimeout = 10000
                    readTimeout = 45000
                    doOutput = true
                    setRequestProperty("Content-Type", "multipart/form-data; boundary=$boundary")
                    NotificationForwarderService.resolveAuthToken(context)?.let {
                        setRequestProperty("Authorization", "Bearer $it")
                    }
                }

                val out = DataOutputStream(conn.outputStream)
                writeFormField(out, boundary, "caller", caller)
                writeFormField(out, boundary, "duration_sec", durationSec.toString())

                out.writeBytes("--$boundary\r\n")
                out.writeBytes(
                    "Content-Disposition: form-data; name=\"file\"; filename=\"${file.name}\"\r\n"
                )
                out.writeBytes("Content-Type: audio/mp4\r\n\r\n")
                FileInputStream(file).use { fis ->
                    val buf = ByteArray(8192)
                    while (true) {
                        val read = fis.read(buf)
                        if (read <= 0) break
                        out.write(buf, 0, read)
                    }
                }
                out.writeBytes("\r\n--$boundary--\r\n")
                out.flush()
                out.close()

                val code = conn.responseCode
                val stream = if (code in 200..299) conn.inputStream else conn.errorStream
                val baos = ByteArrayOutputStream()
                stream?.use { it.copyTo(baos) }
                val body = baos.toString(StandardCharsets.UTF_8.name())

                if (code in 200..299) {
                    var json = JSONObject(body)
                    if (json.optBoolean("pending", false)) {
                        val jobId = json.optString("job_id", "").trim()
                        if (jobId.isEmpty()) return false to "전사 작업 ID를 받지 못했습니다"
                        val resultJson = waitForCallJob(context, baseUrl, jobId)
                            ?: return false to "전사 시간 초과"
                        json = resultJson
                    }
                    val dec = json.optJSONObject("decision")
                    val tr = json.optJSONObject("transcript")
                    val summary = tr?.optString("extracted_summary").orEmpty()
                        .ifEmpty { tr?.optString("transcript_text").orEmpty() }
                        .ifEmpty { "전사 완료" }
                    if (dec != null) {
                        val decisionType = dec.optString("decision_type", "OK")
                        if (decisionType == "ACTION_PROPOSED" || decisionType == "HOLD") {
                            DecisionNotifier.postDecisionNotification(
                                context,
                                dec.optString("id", ""),
                                decisionType,
                                dec.optString("diff_summary", "").ifEmpty { summary },
                                dec.optString("reply_draft", "")
                            )
                        }
                    }
                    true to summary
                } else {
                    false to "HTTP $code: ${body.take(100)}"
                }
            } catch (err: Exception) {
                false to (err.message ?: "업로드 실패")
            } finally {
                conn?.disconnect()
            }
        }

        private fun waitForCallJob(
            context: Context,
            baseUrl: String,
            jobId: String
        ): JSONObject? {
            val encodedId = URLEncoder.encode(jobId, StandardCharsets.UTF_8.name())
            val endpoint = "$baseUrl/api/plugins/call/jobs/$encodedId"
            for (attempt in 0 until 360) {
                var conn: HttpURLConnection? = null
                try {
                    conn = (URL(endpoint).openConnection() as HttpURLConnection).apply {
                        requestMethod = "GET"
                        connectTimeout = 8000
                        readTimeout = 15000
                        setRequestProperty("Accept", "application/json")
                        NotificationForwarderService.resolveAuthToken(context)?.let {
                            setRequestProperty("Authorization", "Bearer $it")
                        }
                    }
                    val code = conn.responseCode
                    if (code in 200..299) {
                        val body = conn.inputStream.readBytes().toString(StandardCharsets.UTF_8)
                        val json = JSONObject(body)
                        when (json.optString("status", "")) {
                            "DONE" -> return json.optJSONObject("result") ?: json
                            "ERROR" -> throw RuntimeException(json.optString("error", "전사 실패"))
                        }
                    }
                } catch (err: Exception) {
                    if (err is RuntimeException && err.message?.contains("전사") == true) throw err
                } finally {
                    conn?.disconnect()
                }
                Thread.sleep(5000L)
            }
            return null
        }

        private fun writeFormField(
            out: DataOutputStream,
            boundary: String,
            name: String,
            value: String
        ) {
            out.writeBytes("--$boundary\r\n")
            out.writeBytes("Content-Disposition: form-data; name=\"$name\"\r\n\r\n")
            out.write(value.toByteArray(StandardCharsets.UTF_8))
            out.writeBytes("\r\n")
        }
    }
}
