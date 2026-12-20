package com.pulseroute.app

import android.Manifest
import android.annotation.SuppressLint
import android.app.NotificationManager
import android.content.BroadcastReceiver
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.ApplicationInfo
import android.content.pm.PackageManager
import android.graphics.Color
import android.graphics.Typeface
import android.location.Location
import android.location.LocationListener
import android.location.LocationManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.provider.Settings
import android.text.TextUtils
import android.util.TypedValue
import android.view.Gravity
import android.view.View
import android.view.WindowInsets
import android.webkit.ConsoleMessage
import android.webkit.GeolocationPermissions
import android.webkit.JavascriptInterface
import android.webkit.PermissionRequest
import android.webkit.ValueCallback
import android.webkit.WebChromeClient
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.view.inputmethod.InputMethodManager
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.TextView
import android.widget.Toast
import android.app.Activity
import org.json.JSONObject
import org.json.JSONTokener
import java.net.HttpURLConnection
import java.net.URL
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.concurrent.Executors
import com.pulseroute.app.phone.PhoneAgentActivity

class MainActivity : Activity() {

    private lateinit var webView: WebView
    private lateinit var settingsPanel: LinearLayout
    private lateinit var urlInput: EditText
    private lateinit var statusDot: View
    private lateinit var statusLabel: TextView
    private lateinit var permStatusText: TextView
    private lateinit var lastForwardText: TextView

    private val ioExecutor = Executors.newSingleThreadExecutor()
    private var filePathCallback: ValueCallback<Array<Uri>>? = null
    private var pendingFileChooserIntent: Intent? = null
    private var locationListener: LocationListener? = null
    private val locationHandler = Handler(Looper.getMainLooper())
    private val locationTick = object : Runnable {
        override fun run() {
            if (LocationTrackerService.isRunning) return
            if (hasLocationPermission()) requestLocationUpdate()
            locationHandler.postDelayed(this, LOCATION_REFRESH_MS)
        }
    }
    private var bgLocationPermissionRequested = false
    private var permissionRequestInFlight = false
    private var lastRuntimePermissionAt = 0L
    private var lastCallPermissionAt = 0L

    private fun hasPermission(permission: String): Boolean =
        checkSelfPermission(permission) == PackageManager.PERMISSION_GRANTED

    private fun hasLocationPermission(): Boolean =
        hasPermission(Manifest.permission.ACCESS_FINE_LOCATION) ||
            hasPermission(Manifest.permission.ACCESS_COARSE_LOCATION)

    private fun hasBackgroundLocationPermission(): Boolean =
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            hasPermission(Manifest.permission.ACCESS_BACKGROUND_LOCATION)
        } else {
            true
        }

    private fun isBgLocationPrefEnabled(): Boolean = LocationTrackerService.isEnabled(this)

    private fun startBackgroundLocationTracking() {
        if (!isBgLocationPrefEnabled()) return
        if (!hasLocationPermission()) return
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q &&
            !hasBackgroundLocationPermission() &&
            !bgLocationPermissionRequested
        ) {
            bgLocationPermissionRequested = true
            try {
                requestPermissions(
                    arrayOf(Manifest.permission.ACCESS_BACKGROUND_LOCATION),
                    BG_LOCATION_PERMISSION_REQUEST_CODE
                )
            } catch (err: Exception) {
                AppLogReporter.log(this, "Location", "WARN", "백그라운드 위치 권한 요청 실패: ${err.message}")
            }
        }
        LocationTrackerService.start(this)
    }

    private fun hasCallPhonePermission(): Boolean =
        hasPermission(Manifest.permission.READ_PHONE_STATE)

    private fun hasMicPermission(): Boolean =
        hasPermission(Manifest.permission.RECORD_AUDIO)

    private fun hasMediaImagesPermission(): Boolean =
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            hasPermission(Manifest.permission.READ_MEDIA_IMAGES)
        } else {
            hasPermission(Manifest.permission.READ_EXTERNAL_STORAGE)
        }

    private fun hasMediaAudioPermission(): Boolean =
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            hasPermission(Manifest.permission.READ_MEDIA_AUDIO)
        } else {
            hasPermission(Manifest.permission.READ_EXTERNAL_STORAGE)
        }

    private fun requestCallPermissionsInternal() {
        val now = SystemClock.elapsedRealtime()
        if (permissionRequestInFlight || now - lastCallPermissionAt < 5_000L) return
        val missing = mutableListOf<String>()
        if (!hasCallPhonePermission()) missing.add(Manifest.permission.READ_PHONE_STATE)
        if (!hasMicPermission()) missing.add(Manifest.permission.RECORD_AUDIO)
        if (!hasMediaAudioPermission()) {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                missing.add(Manifest.permission.READ_MEDIA_AUDIO)
            } else {
                missing.add(Manifest.permission.READ_EXTERNAL_STORAGE)
            }
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
            !hasPermission(Manifest.permission.POST_NOTIFICATIONS)
        ) {
            missing.add(Manifest.permission.POST_NOTIFICATIONS)
        }
        if (missing.isNotEmpty()) {
            lastCallPermissionAt = now
            permissionRequestInFlight = true
            requestPermissions(missing.toTypedArray(), CALL_PERMISSION_REQUEST_CODE)
        }
    }

    private fun requestRuntimePermissions() {
        val now = SystemClock.elapsedRealtime()
        if (permissionRequestInFlight || now - lastRuntimePermissionAt < 5_000L) return
        val missing = mutableListOf<String>()
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
            !hasPermission(Manifest.permission.POST_NOTIFICATIONS)
        ) {
            missing.add(Manifest.permission.POST_NOTIFICATIONS)
        }
        if (!hasLocationPermission()) {
            missing.add(Manifest.permission.ACCESS_FINE_LOCATION)
            missing.add(Manifest.permission.ACCESS_COARSE_LOCATION)
        }
        if (!hasMediaImagesPermission()) {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                missing.add(Manifest.permission.READ_MEDIA_IMAGES)
            } else {
                missing.add(Manifest.permission.READ_EXTERNAL_STORAGE)
            }
        }
        if (!hasCallPhonePermission()) missing.add(Manifest.permission.READ_PHONE_STATE)
        if (!hasMicPermission()) missing.add(Manifest.permission.RECORD_AUDIO)
        if (!hasMediaAudioPermission()) {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                missing.add(Manifest.permission.READ_MEDIA_AUDIO)
            } else if (!missing.contains(Manifest.permission.READ_EXTERNAL_STORAGE)) {
                missing.add(Manifest.permission.READ_EXTERNAL_STORAGE)
            }
        }
        if (missing.isNotEmpty()) {
            lastRuntimePermissionAt = now
            permissionRequestInFlight = true
            AppLogReporter.log(this, "Permissions", "INFO", "런타임 권한 요청: ${missing.joinToString(",")}")
            requestPermissions(missing.toTypedArray(), PERMISSION_REQUEST_CODE)
        }
    }

    override fun onRequestPermissionsResult(
        requestCode: Int,
        permissions: Array<out String>,
        grantResults: IntArray
    ) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (requestCode == PERMISSION_REQUEST_CODE ||
            requestCode == CALL_PERMISSION_REQUEST_CODE ||
            requestCode == BG_LOCATION_PERMISSION_REQUEST_CODE ||
            requestCode == BG_LOCATION_ENABLE_REQUEST_CODE ||
            requestCode == FILE_PERMISSION_REQUEST_CODE
        ) {
            permissionRequestInFlight = false
        }
        if (requestCode == PERMISSION_REQUEST_CODE) {
            updateStatusIndicators()
            if (hasLocationPermission()) {
                requestLocationUpdate()
                startBackgroundLocationTracking()
            }
            AppLogReporter.log(
                this,
                "Permissions",
                "INFO",
                "권한 응답: img=${hasMediaImagesPermission()} mic=${hasMicPermission()} phone=${hasCallPhonePermission()} loc=${hasLocationPermission()}"
            )
            webView.evaluateJavascript("window.PulseCallConfigRefresh && window.PulseCallConfigRefresh();", null)
        } else if (requestCode == BG_LOCATION_PERMISSION_REQUEST_CODE) {
            AppLogReporter.log(
                this,
                "Location",
                "INFO",
                "백그라운드 위치 권한 응답: granted=${hasBackgroundLocationPermission()}"
            )
            startBackgroundLocationTracking()
        } else if (requestCode == BG_LOCATION_ENABLE_REQUEST_CODE) {
            if (hasLocationPermission()) startBackgroundLocationTracking()
        } else if (requestCode == CALL_PERMISSION_REQUEST_CODE) {
            updateStatusIndicators()
            AppLogReporter.log(this, "Permissions", "INFO", "통화 권한 응답: phone=${hasCallPhonePermission()} mic=${hasMicPermission()} audio=${hasMediaAudioPermission()}")
            webView.evaluateJavascript("window.PulseCallConfigRefresh && window.PulseCallConfigRefresh();", null)
        } else if (requestCode == FILE_PERMISSION_REQUEST_CODE) {
            val intent = pendingFileChooserIntent
            pendingFileChooserIntent = null
            if (intent != null) {
                launchFileChooserInternal(intent)
            }
        }
    }

    private fun requestLocationUpdate() {
        if (!hasLocationPermission()) {
            requestRuntimePermissions()
            return
        }
        val manager = getSystemService(Context.LOCATION_SERVICE) as? LocationManager ?: return
        val candidates = mutableListOf<String>()
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
            candidates.add(LocationManager.FUSED_PROVIDER)
        }
        candidates.add(LocationManager.NETWORK_PROVIDER)
        candidates.add(LocationManager.GPS_PROVIDER)
        val providers = candidates
            .filter { runCatching { manager.isProviderEnabled(it) }.getOrDefault(false) }
        if (providers.isEmpty()) return
        val provider = providers.first()

        try {
            val lastKnown = providers
                .mapNotNull { name ->
                    runCatching { manager.getLastKnownLocation(name) }.getOrNull()
                }
                .maxByOrNull { it.time }
            if (lastKnown != null) sendLocationToServer(lastKnown)

            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
                manager.getCurrentLocation(provider, null, mainExecutor) { location ->
                    if (location != null) sendLocationToServer(location)
                }
            } else {
                locationListener?.let { manager.removeUpdates(it) }
                val listener = object : LocationListener {
                    override fun onLocationChanged(location: Location) {
                        sendLocationToServer(location)
                        manager.removeUpdates(this)
                    }

                    @Deprecated("Deprecated in Java")
                    override fun onStatusChanged(provider: String?, status: Int, extras: Bundle?) {}

                    override fun onProviderEnabled(provider: String) {}

                    override fun onProviderDisabled(provider: String) {}
                }
                locationListener = listener
                manager.requestLocationUpdates(provider, 0L, 0f, listener, Looper.getMainLooper())
            }
        } catch (_: SecurityException) {
        } catch (_: Exception) {
        }
    }

    private fun sendLocationToServer(location: Location) {
        val baseUrl = NotificationForwarderService.resolveBaseUrl(this)
        val payload = JSONObject().apply {
            put("lat", location.latitude)
            put("lng", location.longitude)
            put("accuracy", location.accuracy.toDouble())
            put("label", "현재 위치")
        }.toString()
        ioExecutor.execute {
            var connection: HttpURLConnection? = null
            try {
                connection = URL("$baseUrl/api/location").openConnection() as HttpURLConnection
                connection.requestMethod = "POST"
                connection.connectTimeout = 4000
                connection.readTimeout = 4000
                connection.doOutput = true
                connection.setRequestProperty("Content-Type", "application/json; charset=utf-8")
                NotificationForwarderService.resolveAuthToken(this@MainActivity)?.let {
                    connection.setRequestProperty("Authorization", "Bearer $it")
                }
                connection.outputStream.use { it.write(payload.toByteArray(Charsets.UTF_8)) }
                connection.responseCode
                connection.inputStream?.close()
            } catch (_: Exception) {
            } finally {
                connection?.disconnect()
            }
        }
    }

    private inner class NativeBridge {
        @JavascriptInterface
        fun shareText(text: String?) {
            val payload = text?.trim().orEmpty()
            if (payload.isEmpty()) return
            runOnUiThread { shareTextInternal(payload) }
        }

        @JavascriptInterface
        fun requestLocation() {
            runOnUiThread { requestLocationUpdate() }
        }

        @JavascriptInterface
        fun isBackgroundLocationEnabled(): Boolean = isBgLocationPrefEnabled()

        @JavascriptInterface
        fun setBackgroundLocationEnabled(enabled: Boolean) {
            getSharedPreferences(NotificationForwarderService.PREFS_NAME, Context.MODE_PRIVATE)
                .edit()
                .putBoolean(LocationTrackerService.KEY_BG_LOCATION_ENABLED, enabled)
                .apply()
            runOnUiThread {
                if (enabled) {
                    if (!hasLocationPermission()) {
                        val missing = mutableListOf(
                            Manifest.permission.ACCESS_FINE_LOCATION,
                            Manifest.permission.ACCESS_COARSE_LOCATION
                        )
                        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
                            !hasPermission(Manifest.permission.POST_NOTIFICATIONS)
                        ) {
                            missing.add(Manifest.permission.POST_NOTIFICATIONS)
                        }
                        requestPermissions(missing.toTypedArray(), BG_LOCATION_ENABLE_REQUEST_CODE)
                    } else {
                        startBackgroundLocationTracking()
                    }
                } else {
                    stopService(Intent(this@MainActivity, LocationTrackerService::class.java))
                    val nm = getSystemService(Context.NOTIFICATION_SERVICE) as? NotificationManager
                    nm?.cancel(LocationTrackerService.NOTIFICATION_ID)
                }
            }
        }

        @JavascriptInterface
        fun isNotificationListenerEnabled(): Boolean =
            this@MainActivity.isNotificationListenerEnabled()

        @JavascriptInterface
        fun openNotificationListenerSettings() {
            runOnUiThread {
                runCatching {
                    startActivity(Intent(Settings.ACTION_NOTIFICATION_LISTENER_SETTINGS))
                }.onFailure {
                    runCatching {
                        startActivity(Intent("android.settings.ACTION_NOTIFICATION_LISTENER_SETTINGS"))
                    }.onFailure { startActivity(Intent(Settings.ACTION_SETTINGS)) }
                }
                Toast.makeText(
                    this@MainActivity,
                    "PulseRoute 알림 AI 수집기를 켜주세요.",
                    Toast.LENGTH_LONG
                ).show()
            }
        }

        @JavascriptInterface
        fun getCaptureStatus(): String {
            val prefs = getSharedPreferences(
                NotificationForwarderService.PREFS_NAME,
                Context.MODE_PRIVATE
            )
            return JSONObject().apply {
                put("notificationListener", isNotificationListenerEnabled())
                put(
                    "accessibility",
                    com.pulseroute.app.phone.PhoneAgentAccessibilityService.isConnected()
                )
                put("backgroundLocation", LocationTrackerService.isRunning)
                put(
                    "lastStatus",
                    prefs.getString(NotificationForwarderService.KEY_LAST_STATUS, "").orEmpty()
                )
            }.toString()
        }

        @JavascriptInterface
        fun reportCaptureStatus() {
            this@MainActivity.reportCaptureStatus()
        }

        @JavascriptInterface
        fun openExternalUrl(url: String?) {
            val raw = url?.trim().orEmpty()
            if (raw.isEmpty()) return
            runOnUiThread { handleExternalUri(raw) }
        }

        @JavascriptInterface
        fun getCallRecordConfig(): String {
            val prefs = getSharedPreferences(NotificationForwarderService.PREFS_NAME, Context.MODE_PRIVATE)
            return JSONObject().apply {
                put("isNative", true)
                put("enabled", prefs.getBoolean(CallRecordingService.KEY_AUTO_CALL_ENABLED, true))
                put("mode", prefs.getString(CallRecordingService.KEY_AUTO_CALL_MODE, CallRecordingService.MODE_AUTO))
                put("hasPhonePerm", hasCallPhonePermission())
                put("hasMicPerm", hasMicPermission())
                put("hasMediaAudioPerm", hasMediaAudioPermission())
                put("lastStatus", prefs.getString(CallRecordingService.KEY_LAST_CALL_STATUS, "아직 자동 전사된 통화가 없어요.").orEmpty())
            }.toString()
        }

        @JavascriptInterface
        fun setAutoCallEnabled(enabled: Boolean) {
            getSharedPreferences(NotificationForwarderService.PREFS_NAME, Context.MODE_PRIVATE)
                .edit()
                .putBoolean(CallRecordingService.KEY_AUTO_CALL_ENABLED, enabled)
                .apply()
            runOnUiThread {
                if (enabled) requestCallPermissionsInternal()
                webView.evaluateJavascript("window.PulseCallConfigRefresh && window.PulseCallConfigRefresh();", null)
            }
        }

        @JavascriptInterface
        fun setAutoCallMode(mode: String?) {
            val clean = when (mode?.trim()) {
                CallRecordingService.MODE_SYSTEM_FOLDER -> CallRecordingService.MODE_SYSTEM_FOLDER
                CallRecordingService.MODE_APP_MIC -> CallRecordingService.MODE_APP_MIC
                else -> CallRecordingService.MODE_AUTO
            }
            getSharedPreferences(NotificationForwarderService.PREFS_NAME, Context.MODE_PRIVATE)
                .edit()
                .putString(CallRecordingService.KEY_AUTO_CALL_MODE, clean)
                .apply()
            runOnUiThread {
                webView.evaluateJavascript("window.PulseCallConfigRefresh && window.PulseCallConfigRefresh();", null)
            }
        }

        @JavascriptInterface
        fun requestCallPermissions() {
            runOnUiThread { requestCallPermissionsInternal() }
        }

        @JavascriptInterface
        fun openPhoneAgent() {
            runOnUiThread {
                startActivity(Intent(this@MainActivity, PhoneAgentActivity::class.java))
            }
        }

        @JavascriptInterface
        fun getPhoneAgentConfig(): String {
            val hasAccess = com.pulseroute.app.phone.PhoneAgentAccessibilityService.isConnected()
            val hasOverlay = io.github.colonelpanic8.freefall.skydive.overlay.overlayPermissionGranted(this@MainActivity)
            val hasMic = checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED
            return JSONObject().apply {
                put("isNative", true)
                put("hasAccessibility", hasAccess)
                put("hasOverlay", hasOverlay)
                put("hasMic", hasMic)
            }.toString()
        }

        @JavascriptInterface
        fun requestPhoneAgentPermissions() {
            runOnUiThread {
                val hasMic = checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED
                if (!hasMic) {
                    requestPermissions(arrayOf(Manifest.permission.RECORD_AUDIO), 4401)
                    return@runOnUiThread
                }
                val hasOverlay = io.github.colonelpanic8.freefall.skydive.overlay.overlayPermissionGranted(this@MainActivity)
                if (!hasOverlay) {
                    runCatching {
                        startActivity(Intent(Settings.ACTION_MANAGE_OVERLAY_PERMISSION, Uri.parse("package:$packageName")))
                    }.onFailure {
                        runCatching { startActivity(Intent(Settings.ACTION_MANAGE_OVERLAY_PERMISSION)) }
                    }
                    return@runOnUiThread
                }
                if (!com.pulseroute.app.phone.PhoneAgentAccessibilityService.isConnected()) {
                    startActivity(Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS))
                    Toast.makeText(this@MainActivity, "PulseRoute 화면 제어 접근성 서비스를 켜주세요.", Toast.LENGTH_LONG).show()
                }
            }
        }

        @JavascriptInterface
        fun openPhoneAgentAccessibility() {
            runOnUiThread {
                startActivity(Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS))
                Toast.makeText(this@MainActivity, "PulseRoute 화면 제어 접근성 서비스를 켜주세요.", Toast.LENGTH_LONG).show()
            }
        }

        @JavascriptInterface
        fun openPhoneAgentOverlay() {
            runOnUiThread {
                runCatching {
                    startActivity(Intent(Settings.ACTION_MANAGE_OVERLAY_PERMISSION, Uri.parse("package:$packageName")))
                }.onFailure {
                    runCatching { startActivity(Intent(Settings.ACTION_MANAGE_OVERLAY_PERMISSION)) }
                }
            }
        }

        @JavascriptInterface
        fun startPhoneAgent(goal: String): String = startPhoneUse(goal, "", "chat")

        @JavascriptInterface
        fun startPhoneUse(goal: String, taskId: String?, source: String?): String {
            val cleanGoal = goal.trim()
            if (cleanGoal.isEmpty()) return "지시를 입력해 주세요."
            if (!com.pulseroute.app.phone.PhoneAgentAccessibilityService.isConnected()) {
                openPhoneAgentAccessibility()
                return "접근성 서비스를 먼저 켜주세요."
            }
            if (!io.github.colonelpanic8.freefall.skydive.overlay.overlayPermissionGranted(this@MainActivity)) {
                openPhoneAgentOverlay()
                return "다른 앱 위에 표시 권한을 허용해 주세요."
            }
            val ctrl = com.pulseroute.app.phone.PhoneAgentRuntime.controller(this@MainActivity)
            val ok =
                ctrl.startOrFollowUp(
                    goal = cleanGoal,
                    taskId = taskId?.trim()?.takeIf { it.isNotEmpty() },
                    source = source?.trim()?.takeIf { it.isNotEmpty() } ?: "chat",
                )
            if (ok) {
                runOnUiThread {
                    com.pulseroute.app.phone.PhoneAgentRuntime.onHostPaused()
                    moveTaskToBack(true)
                }
                return "OK"
            }
            return ctrl.state.value.errorBanner ?: "세션을 시작하지 못했습니다."
        }

        @JavascriptInterface
        fun stopPhoneAgent() {
            runOnUiThread {
                com.pulseroute.app.phone.PhoneAgentRuntime.controller(this@MainActivity).endSession()
            }
        }

        @JavascriptInterface
        fun scanLatestSystemCallRecording() {
            runOnUiThread {
                val svcIntent = Intent(this@MainActivity, CallRecordingService::class.java).apply {
                    action = CallRecordingService.ACTION_SCAN_LATEST
                }
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                    startForegroundService(svcIntent)
                } else {
                    startService(svcIntent)
                }
                Toast.makeText(this@MainActivity, "최근 통화 녹음 파일을 찾아 전사 중...", Toast.LENGTH_SHORT).show()
            }
        }

        @JavascriptInterface
        fun showKeyboard() {
            runOnUiThread {
                webView.requestFocus()
                val imm = getSystemService(Context.INPUT_METHOD_SERVICE) as? InputMethodManager ?: return@runOnUiThread
                webView.post {
                    imm.showSoftInput(webView, InputMethodManager.SHOW_IMPLICIT)
                }
            }
        }
    }

    private fun handleExternalUri(url: String): Boolean {
        try {
            val uri = Uri.parse(url)
            if (uri.scheme.equals("http", ignoreCase = true) || uri.scheme.equals("https", ignoreCase = true)) {
                startActivity(Intent(Intent.ACTION_VIEW, uri))
                return true
            } else if (url.startsWith("intent://")) {
                val intent = Intent.parseUri(url, Intent.URI_INTENT_SCHEME)
                if (intent.resolveActivity(packageManager) != null) {
                    startActivity(intent)
                    return true
                }
                val fallback = intent.getStringExtra("browser_fallback_url")
                if (!fallback.isNullOrEmpty()) {
                    startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(fallback)))
                    return true
                }
            } else {
                startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url)))
                return true
            }
        } catch (_: Exception) {
        }
        return true
    }

    private fun isTrustedOrigin(uri: Uri): Boolean {
        val base = Uri.parse(NotificationForwarderService.resolveBaseUrl(this))
        val scheme = uri.scheme?.lowercase(Locale.ROOT) ?: return false
        val baseScheme = base.scheme?.lowercase(Locale.ROOT) ?: return false
        if (scheme != "http" && scheme != "https") return false
        val host = uri.host ?: return false
        val baseHost = base.host ?: return false
        if (scheme != baseScheme || !host.equals(baseHost, ignoreCase = true)) return false
        fun Uri.effectivePort(): Int = port.takeIf { it >= 0 } ?: when (this.scheme?.lowercase(Locale.ROOT)) {
            "http" -> 80
            "https" -> 443
            else -> -1
        }
        return uri.effectivePort() == base.effectivePort()
    }

    private fun syncAuthTokenFromWebView() {
        if (!::webView.isInitialized) return
        if (!trustedPageLoaded) return
        val currentUrl = webView.url ?: return
        if (!runCatching { isTrustedOrigin(Uri.parse(currentUrl)) }.getOrDefault(false)) return
        webView.evaluateJavascript("localStorage.getItem('haru_auth_token')") { result ->
            val token = runCatching { JSONTokener(result ?: "null").nextValue() as? String }
                .getOrNull()
                ?.trim()
            getSharedPreferences(NotificationForwarderService.PREFS_NAME, Context.MODE_PRIVATE)
                .edit()
                .apply {
                    if (token.isNullOrEmpty()) remove(NotificationForwarderService.KEY_AUTH_TOKEN)
                    else putString(NotificationForwarderService.KEY_AUTH_TOKEN, token)
                }
                .apply()
        }
    }

    private fun shareTextInternal(text: String) {
        val sendIntent = Intent(Intent.ACTION_SEND).apply {
            type = "text/plain"
            putExtra(Intent.EXTRA_TEXT, text)
        }
        startActivity(Intent.createChooser(sendIntent, "답장 보내기"))
    }

    private val ingestReceiver = object : BroadcastReceiver() {
        override fun onReceive(context: Context?, intent: Intent?) {
            if (intent?.action == CallRecordingService.ACTION_CALL_TRANSCRIBED) {
                val status = intent.getStringExtra("status").orEmpty()
                if (status.isNotEmpty()) {
                    Toast.makeText(this@MainActivity, status, Toast.LENGTH_SHORT).show()
                }
                webView.evaluateJavascript("window.PulseAppRefresh && window.PulseAppRefresh();", null)
                webView.evaluateJavascript("window.PulseCallConfigRefresh && window.PulseCallConfigRefresh();", null)
                return
            }
            val decType = intent?.getStringExtra("decision_type").orEmpty()
            val sender = intent?.getStringExtra("sender").orEmpty()
            updateStatusIndicators()
            if (decType == "ACTION_PROPOSED" || decType == "HOLD") {
                Toast.makeText(this@MainActivity, "[$sender] 일정 확인 제안이 도착했어요.", Toast.LENGTH_SHORT).show()
                webView.evaluateJavascript("window.PulseAppRefresh && window.PulseAppRefresh();", null)
            }
        }
    }

    private var safeTopDp = 0
    private var safeBottomDp = 0
    private var trustedPageLoaded = false
    private var pendingPhoneResultNotify = false

    private fun notifyPendingPhoneResult() {
        if (!pendingPhoneResultNotify || !::webView.isInitialized || !trustedPageLoaded) return
        pendingPhoneResultNotify = false
        webView.evaluateJavascript(
            "window.PulsePhoneResult ? window.PulsePhoneResult() : (window.PulseAppRefresh && window.PulseAppRefresh());",
            null,
        )
    }

    private fun pushSafeAreaToWeb() {
        if (!::webView.isInitialized) return
        val js =
            "(function(){var e=document.documentElement;if(e&&e.style){" +
                "e.style.setProperty('--safe-top','${safeTopDp}px');" +
                "e.style.setProperty('--safe-bottom','${safeBottomDp}px');}})();"
        webView.evaluateJavascript(js, null)
    }

    private fun redactUrl(raw: String?): String {
        val value = raw.orEmpty()
        return Regex("([?&]token=)[^&]+", RegexOption.IGNORE_CASE).replace(value) { m ->
            m.groupValues[1] + "***"
        }
    }

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        AppLogReporter.installCrashHandler(this)
        AppLogReporter.log(this, "MainActivity", "INFO", "앱 시작 (onCreate)")

        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            window.setDecorFitsSystemWindows(false)
        } else {
            @Suppress("DEPRECATION")
            window.decorView.systemUiVisibility = (
                View.SYSTEM_UI_FLAG_LAYOUT_STABLE or
                View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN or
                View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION
            )
        }
        window.statusBarColor = Color.TRANSPARENT
        window.navigationBarColor = Color.TRANSPARENT

        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setBackgroundColor(Color.parseColor("#F3EFE7"))
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.MATCH_PARENT
            )
        }

        // Compact native top bar (hidden for clean full-screen app feel)
        val topBar = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            visibility = View.GONE
            setBackgroundColor(Color.parseColor("#17140F"))
            setPadding(dp(14), dp(8), dp(10), dp(8))
        }

        root.setOnApplyWindowInsetsListener { _, insets ->
            val bars = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
                insets.getInsets(WindowInsets.Type.systemBars() or WindowInsets.Type.displayCutout())
            } else {
                @Suppress("DEPRECATION")
                android.graphics.Insets.of(
                    insets.systemWindowInsetLeft,
                    insets.systemWindowInsetTop,
                    insets.systemWindowInsetRight,
                    insets.systemWindowInsetBottom
                )
            }
            val density = resources.displayMetrics.density
            safeTopDp = (bars.top / density).toInt()
            safeBottomDp = (bars.bottom / density).toInt()
            root.setPadding(0, 0, 0, 0)
            pushSafeAreaToWeb()
            insets
        }

        statusDot = View(this).apply {
            layoutParams = LinearLayout.LayoutParams(dp(8), dp(8)).apply {
                marginEnd = dp(8)
            }
            setBackgroundColor(Color.parseColor("#FF5A36"))
        }

        val titleText = TextView(this).apply {
            text = "PulseRoute"
            setTextColor(Color.WHITE)
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 14f)
            setTypeface(Typeface.DEFAULT_BOLD)
        }

        statusLabel = TextView(this).apply {
            text = "연결 확인 중"
            setTextColor(Color.parseColor("#C7BFB3"))
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 11f)
            setPadding(dp(8), 0, 0, 0)
            layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
        }

        val reloadBtn = makeTopButton("새로고침") {
            webView.reload()
            checkServerHealth()
        }

        val toggleSettingsBtn = makeTopButton("연결·알림") {
            settingsPanel.visibility =
                if (settingsPanel.visibility == View.VISIBLE) View.GONE else View.VISIBLE
            updateStatusIndicators()
        }

        topBar.addView(statusDot)
        topBar.addView(titleText)
        topBar.addView(statusLabel)
        topBar.addView(reloadBtn)
        topBar.addView(toggleSettingsBtn)
        root.addView(topBar)

        // Collapsible native settings & real-device test panel
        settingsPanel = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            visibility = View.GONE
            setBackgroundColor(Color.parseColor("#FAF7F1"))
            setPadding(dp(14), dp(12), dp(14), dp(12))
        }

        val urlLabel = TextView(this).apply {
            text = "서버 주소 (USB: 127.0.0.1:8000 / Wi-Fi: 192.168.0.5:8000)"
            setTextColor(Color.parseColor("#6A6157"))
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 11f)
        }
        settingsPanel.addView(urlLabel)

        urlInput = EditText(this).apply {
            setText(NotificationForwarderService.resolveBaseUrl(this@MainActivity))
            setTextColor(Color.parseColor("#17140F"))
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 13f)
            isSingleLine = true
            setBackgroundColor(Color.WHITE)
            setPadding(dp(10), dp(8), dp(10), dp(8))
        }
        settingsPanel.addView(urlInput, LinearLayout.LayoutParams(
            LinearLayout.LayoutParams.MATCH_PARENT,
            LinearLayout.LayoutParams.WRAP_CONTENT
        ).apply { topMargin = dp(6) })

        val presetRow = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            setPadding(0, dp(6), 0, dp(6))
        }
        presetRow.addView(makeActionButton("USB 기본값", "#E6DFD2", "#17140F") {
            urlInput.setText("http://127.0.0.1:8000")
        }, LinearLayout.LayoutParams(0, dp(34), 1f).apply { marginEnd = dp(6) })
        presetRow.addView(makeActionButton("Oracle 서버", "#E6DFD2", "#17140F") {
            urlInput.setText("https://pulseroute.168-107-20-114.sslip.io")
        }, LinearLayout.LayoutParams(0, dp(34), 1f).apply { marginEnd = dp(6) })
        presetRow.addView(makeActionButton("저장 · 연결", "#17140F", "#FFFFFF") {
            val cleaned = urlInput.text.toString().trim().trimEnd('/')
            if (cleaned.isNotEmpty()) {
                getSharedPreferences(NotificationForwarderService.PREFS_NAME, Context.MODE_PRIVATE)
                    .edit()
                    .putString(NotificationForwarderService.KEY_BASE_URL, cleaned)
                    .apply()
                webView.loadUrl(cleaned)
                checkServerHealth()
                settingsPanel.visibility = View.GONE
            }
        }, LinearLayout.LayoutParams(0, dp(34), 1.2f))
        settingsPanel.addView(presetRow)

        permStatusText = TextView(this).apply {
            setTextColor(Color.parseColor("#17140F"))
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 12f)
            setPadding(0, dp(4), 0, dp(6))
        }
        settingsPanel.addView(permStatusText)

        val actionRow = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
        }
        actionRow.addView(makeActionButton("알림 접근 권한 설정", "#1F4BFF", "#FFFFFF") {
            startActivity(Intent(Settings.ACTION_NOTIFICATION_LISTENER_SETTINGS))
        }, LinearLayout.LayoutParams(0, dp(38), 1f).apply { marginEnd = dp(6) })

        actionRow.addView(makeActionButton("실시간 AI 테스트 전송", "#FF5A36", "#FFFFFF") {
            sendTestNotificationToServer()
        }, LinearLayout.LayoutParams(0, dp(38), 1f))
        settingsPanel.addView(actionRow)

        val locationRow = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            setPadding(0, dp(6), 0, 0)
        }
        locationRow.addView(makeActionButton("위치 권한 · GPS 전송", "#0E7355", "#FFFFFF") {
            requestRuntimePermissions()
            requestLocationUpdate()
            Toast.makeText(this@MainActivity, "현재 위치를 서버로 전송합니다.", Toast.LENGTH_SHORT).show()
        }, LinearLayout.LayoutParams(0, dp(38), 1f).apply { marginEnd = dp(6) })
        locationRow.addView(makeActionButton("알림 권한 요청", "#9A5B00", "#FFFFFF") {
            requestRuntimePermissions()
        }, LinearLayout.LayoutParams(0, dp(38), 1f))
        settingsPanel.addView(locationRow)

        lastForwardText = TextView(this).apply {
            setTextColor(Color.parseColor("#6A6157"))
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 11f)
            setPadding(0, dp(8), 0, 0)
        }
        settingsPanel.addView(lastForwardText)

        root.addView(settingsPanel)

        // WebView hosting the PulseRoute real-time UI
        webView = WebView(this).apply {
            settings.javaScriptEnabled = true
            settings.domStorageEnabled = true
            settings.databaseEnabled = true
            settings.useWideViewPort = true
            settings.loadWithOverviewMode = true
            @Suppress("DEPRECATION")
            settings.setGeolocationEnabled(true)
            settings.mixedContentMode = if ((applicationInfo.flags and ApplicationInfo.FLAG_DEBUGGABLE) != 0) {
                WebSettings.MIXED_CONTENT_ALWAYS_ALLOW
            } else {
                WebSettings.MIXED_CONTENT_NEVER_ALLOW
            }
            settings.userAgentString = settings.userAgentString.replace("; wv", "")
            webChromeClient = object : WebChromeClient() {
                override fun onGeolocationPermissionsShowPrompt(
                    origin: String?,
                    callback: GeolocationPermissions.Callback?
                ) {
                    if (callback == null) return
                    if (hasLocationPermission()) {
                        requestLocationUpdate()
                        callback.invoke(origin, true, false)
                    } else {
                        requestRuntimePermissions()
                        callback.invoke(origin, false, false)
                    }
                }

                override fun onPermissionRequest(request: PermissionRequest?) {
                    if (request == null) return
                    runOnUiThread {
                        if (PermissionRequest.RESOURCE_AUDIO_CAPTURE in request.resources && !hasMicPermission()) {
                            requestPermissions(arrayOf(Manifest.permission.RECORD_AUDIO), CALL_PERMISSION_REQUEST_CODE)
                            request.deny()
                        } else {
                            request.grant(request.resources)
                        }
                    }
                }

                override fun onShowFileChooser(
                    webView: WebView?,
                    filePathCallback: ValueCallback<Array<Uri>>?,
                    fileChooserParams: FileChooserParams?
                ): Boolean {
                    this@MainActivity.filePathCallback?.onReceiveValue(null)
                    this@MainActivity.filePathCallback = filePathCallback

                    val accept = fileChooserParams?.acceptTypes?.filter { it.isNotBlank() }.orEmpty()
                    val wantsMultiple = fileChooserParams?.mode == FileChooserParams.MODE_OPEN_MULTIPLE
                    AppLogReporter.log(
                        this@MainActivity,
                        "FileChooser",
                        "INFO",
                        "onShowFileChooser 호출 accept=${accept.joinToString(",")} multi=$wantsMultiple imgPerm=${hasMediaImagesPermission()}"
                    )

                    val chooserIntent = Intent(Intent.ACTION_GET_CONTENT).apply {
                        addCategory(Intent.CATEGORY_OPENABLE)
                        type = if (accept.size == 1 && accept[0].contains("/")) accept[0] else "*/*"
                        if (accept.size > 1) {
                            putExtra(Intent.EXTRA_MIME_TYPES, accept.toTypedArray())
                        }
                        if (wantsMultiple) {
                            putExtra(Intent.EXTRA_ALLOW_MULTIPLE, true)
                        }
                    }
                    val wrapped = Intent.createChooser(chooserIntent, "파일 선택")

                    if (!hasMediaImagesPermission()) {
                        pendingFileChooserIntent = wrapped
                        val reqPerm = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                            arrayOf(Manifest.permission.READ_MEDIA_IMAGES, Manifest.permission.READ_MEDIA_AUDIO)
                        } else {
                            arrayOf(Manifest.permission.READ_EXTERNAL_STORAGE)
                        }
                        requestPermissions(reqPerm, FILE_PERMISSION_REQUEST_CODE)
                        return true
                    }

                    return launchFileChooserInternal(wrapped)
                }

                override fun onConsoleMessage(consoleMessage: ConsoleMessage?): Boolean {
                    val msg = consoleMessage ?: return false
                    if (msg.messageLevel() == ConsoleMessage.MessageLevel.ERROR ||
                        msg.messageLevel() == ConsoleMessage.MessageLevel.WARNING
                    ) {
                        AppLogReporter.log(
                            this@MainActivity,
                            "WebConsole",
                            msg.messageLevel().name,
                            redactUrl("${msg.message()} (${msg.sourceId()}:${msg.lineNumber()})"),
                            source = "webview"
                        )
                    }
                    return false
                }
            }
            webViewClient = object : WebViewClient() {
                override fun shouldOverrideUrlLoading(
                    view: WebView?,
                    request: WebResourceRequest?
                ): Boolean {
                    val target = request?.url?.toString().orEmpty()
                    if (target.isEmpty()) return false
                    val uri = Uri.parse(target)
                    return if (uri.scheme.equals("http", ignoreCase = true) || uri.scheme.equals("https", ignoreCase = true)) {
                        if (isTrustedOrigin(uri)) false else handleExternalUri(target)
                    } else {
                        handleExternalUri(target)
                    }
                }

                override fun onPageStarted(view: WebView?, url: String?, favicon: android.graphics.Bitmap?) {
                    super.onPageStarted(view, url, favicon)
                    trustedPageLoaded = false
                }

                override fun onPageFinished(view: WebView?, url: String?) {
                    super.onPageFinished(view, url)
                    statusDot.setBackgroundColor(Color.parseColor("#0E7355"))
                    updateStatusIndicators()
                    pushSafeAreaToWeb()
                    if (runCatching { isTrustedOrigin(Uri.parse(url)) }.getOrDefault(false)) {
                        trustedPageLoaded = true
                        syncAuthTokenFromWebView()
                        notifyPendingPhoneResult()
                        webView.evaluateJavascript(
                            "window.PulseCaptureRefresh && window.PulseCaptureRefresh();",
                            null
                        )
                        reportCaptureStatus()
                    }
                }

                override fun onReceivedError(
                    view: WebView?,
                    request: WebResourceRequest?,
                    error: WebResourceError?
                ) {
                    if (request?.isForMainFrame == true) {
                        AppLogReporter.log(
                            this@MainActivity,
                            "WebViewError",
                            "ERROR",
                            "url=${redactUrl(request.url?.toString())} main=true err=${error?.description}"
                        )
                        statusDot.setBackgroundColor(Color.parseColor("#FF5A36"))
                        statusLabel.text = "서버 미연결 (연결·알림 탭)"
                    }
                }
            }
        }
        webView.addJavascriptInterface(NativeBridge(), "PulseNative")
        root.addView(webView, LinearLayout.LayoutParams(
            LinearLayout.LayoutParams.MATCH_PARENT,
            0,
            1f
        ))

        setContentView(root)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            window.insetsController?.setSystemBarsAppearance(
                android.view.WindowInsetsController.APPEARANCE_LIGHT_STATUS_BARS or
                android.view.WindowInsetsController.APPEARANCE_LIGHT_NAVIGATION_BARS,
                android.view.WindowInsetsController.APPEARANCE_LIGHT_STATUS_BARS or
                android.view.WindowInsetsController.APPEARANCE_LIGHT_NAVIGATION_BARS
            )
        }
        pendingPhoneResultNotify = intent?.getBooleanExtra(com.pulseroute.app.phone.EXTRA_PHONE_RESULT, false) == true
        webView.loadUrl(NotificationForwarderService.resolveBaseUrl(this))
        updateStatusIndicators()
        requestRuntimePermissions()
        requestLocationUpdate()
        checkServerHealth()
        if (intent?.action == ACTION_OPEN_PHONE_AGENT) {
            startActivity(Intent(this, PhoneAgentActivity::class.java))
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        if (intent.getBooleanExtra(com.pulseroute.app.phone.EXTRA_PHONE_RESULT, false)) {
            pendingPhoneResultNotify = true
            notifyPendingPhoneResult()
        }
        if (intent.action == ACTION_OPEN_PHONE_AGENT) {
            startActivity(Intent(this, PhoneAgentActivity::class.java))
        }
    }

    override fun onResume() {
        super.onResume()
        updateStatusIndicators()
        syncAuthTokenFromWebView()
        notifyPendingPhoneResult()
        requestLocationUpdate()
        webView.evaluateJavascript(
            "window.PulseCaptureRefresh && window.PulseCaptureRefresh();",
            null
        )
        reportCaptureStatus()
        locationHandler.removeCallbacks(locationTick)
        if (!LocationTrackerService.isRunning) {
            locationHandler.postDelayed(locationTick, LOCATION_REFRESH_MS)
        }
        startBackgroundLocationTracking()
        val filter = IntentFilter(NotificationForwarderService.ACTION_NOTIFICATION_INGESTED).apply {
            addAction(CallRecordingService.ACTION_CALL_TRANSCRIBED)
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            registerReceiver(ingestReceiver, filter, Context.RECEIVER_NOT_EXPORTED)
        } else {
            @Suppress("DEPRECATION")
            registerReceiver(ingestReceiver, filter)
        }
    }

    override fun onPause() {
        super.onPause()
        locationHandler.removeCallbacks(locationTick)
        try {
            unregisterReceiver(ingestReceiver)
        } catch (_: Exception) {}
    }

    @Deprecated("Deprecated in Java")
    override fun onBackPressed() {
        if (settingsPanel.visibility == View.VISIBLE) {
            settingsPanel.visibility = View.GONE
            return
        }
        webView.evaluateJavascript("window.PulseHandleBack ? window.PulseHandleBack() : false;") { result ->
            if (result == "true") return@evaluateJavascript
            runOnUiThread {
                if (webView.canGoBack()) {
                    webView.goBack()
                } else {
                    finish()
                }
            }
        }
    }

    private fun isNotificationListenerEnabled(): Boolean {
        val flat = Settings.Secure.getString(contentResolver, "enabled_notification_listeners")
            ?: return false
        val cn = ComponentName(this, NotificationForwarderService::class.java).flattenToString()
        return TextUtils.split(flat, ":").any { it.equals(cn, ignoreCase = true) }
    }

    private fun updateStatusIndicators() {
        val enabled = isNotificationListenerEnabled()
        val notificationText = if (enabled) {
            "알림 수신 권한: 허용됨 (카카오톡·문자·DM 자동 감지 활성)"
        } else {
            "알림 수신 권한: 미허용 (아래 버튼을 눌러 PulseRoute를 켜주세요)"
        }
        val locationText = if (hasLocationPermission()) {
            "위치 권한: 허용됨 (GPS 현재 위치 → 다음 약속 경로)"
        } else {
            "위치 권한: 미허용 (GPS 동선 계산 불가)"
        }
        permStatusText.text = "$notificationText\n$locationText"
        statusLabel.text = if (enabled) "실시간 감지 중" else "알림 권한 필요"
        statusDot.setBackgroundColor(
            Color.parseColor(if (enabled) "#0E7355" else "#FF5A36")
        )
        val last = getSharedPreferences(NotificationForwarderService.PREFS_NAME, Context.MODE_PRIVATE)
            .getString(NotificationForwarderService.KEY_LAST_STATUS, "아직 전송된 알림이 없습니다.")
        lastForwardText.text = "최근 전송: $last"
    }

    private fun reportCaptureStatus() {
        val baseUrl = NotificationForwarderService.resolveBaseUrl(this)
        val prefs = getSharedPreferences(
            NotificationForwarderService.PREFS_NAME,
            Context.MODE_PRIVATE
        )
        val appVersion = runCatching {
            packageManager.getPackageInfo(packageName, 0).versionName ?: ""
        }.getOrDefault("")
        val payload = JSONObject().apply {
            put("notification_listener", isNotificationListenerEnabled())
            put(
                "accessibility",
                com.pulseroute.app.phone.PhoneAgentAccessibilityService.isConnected()
            )
            put("background_location", LocationTrackerService.isRunning)
            put(
                "last_status",
                prefs.getString(NotificationForwarderService.KEY_LAST_STATUS, "").orEmpty()
            )
            put("device", "${Build.MANUFACTURER} ${Build.MODEL}")
            put("app_version", appVersion)
        }.toString()
        ioExecutor.execute {
            try {
                val conn = URL("$baseUrl/api/device/capture-status").openConnection() as HttpURLConnection
                conn.requestMethod = "POST"
                conn.connectTimeout = 3000
                conn.readTimeout = 3000
                conn.doOutput = true
                conn.setRequestProperty("Content-Type", "application/json")
                NotificationForwarderService.resolveAuthToken(this)?.let {
                    conn.setRequestProperty("Authorization", "Bearer $it")
                }
                conn.outputStream.use { it.write(payload.toByteArray(Charsets.UTF_8)) }
                conn.responseCode
                conn.disconnect()
            } catch (_: Exception) {}
        }
    }

    private fun checkServerHealth() {
        val baseUrl = NotificationForwarderService.resolveBaseUrl(this)
        ioExecutor.execute {
            var ok = false
            try {
                val conn = URL("$baseUrl/api/state").openConnection() as HttpURLConnection
                conn.connectTimeout = 3000
                conn.readTimeout = 3000
                NotificationForwarderService.resolveAuthToken(this@MainActivity)?.let {
                    conn.setRequestProperty("Authorization", "Bearer $it")
                }
                ok = conn.responseCode in 200..299
                conn.disconnect()
            } catch (_: Exception) {}
            runOnUiThread {
                if (ok) {
                    updateStatusIndicators()
                } else {
                    statusDot.setBackgroundColor(Color.parseColor("#FF5A36"))
                    statusLabel.text = "서버 응답 없음"
                }
            }
        }
    }

    private fun sendTestNotificationToServer() {
        val endpoint = NotificationForwarderService.resolveIngestEndpoint(this)
        val ts = SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss", Locale.KOREA).format(Date())
        val payload = JSONObject().apply {
            put("package_name", "com.kakao.talk")
            put("room_title", "민수")
            put("sender", "민수")
            put("text", "오늘 7시 저녁 약속 천안역 말고 신부동 터미널 앞 식당으로 바꿀 수 있어?")
            put("timestamp", ts)
        }.toString()

        Toast.makeText(this, "서버로 알림 전송 · AI 분석 요청 중...", Toast.LENGTH_SHORT).show()
        ioExecutor.execute {
            val (ok, msg) = NotificationForwarderService.postAndBroadcast(this, endpoint, payload, "민수")
            runOnUiThread {
                updateStatusIndicators()
                Toast.makeText(this, if (ok) msg else "실패: $msg", Toast.LENGTH_LONG).show()
                if (ok) {
                    settingsPanel.visibility = View.GONE
                    webView.evaluateJavascript("window.PulseAppRefresh && window.PulseAppRefresh();", null)
                }
            }
        }
    }

    private fun makeTopButton(label: String, onClick: () -> Unit): Button {
        return Button(this).apply {
            text = label
            setTextColor(Color.WHITE)
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 11f)
            setBackgroundColor(Color.parseColor("#2A251E"))
            setPadding(dp(10), 0, dp(10), 0)
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.WRAP_CONTENT,
                dp(30)
            ).apply { marginStart = dp(6) }
            setOnClickListener { onClick() }
        }
    }

    private fun makeActionButton(
        label: String,
        bgHex: String,
        fgHex: String,
        onClick: () -> Unit
    ): Button {
        return Button(this).apply {
            text = label
            setBackgroundColor(Color.parseColor(bgHex))
            setTextColor(Color.parseColor(fgHex))
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 11.5f)
            setTypeface(Typeface.DEFAULT_BOLD)
            setPadding(dp(8), 0, dp(8), 0)
            setOnClickListener { onClick() }
        }
    }

    private fun launchFileChooserInternal(intent: Intent): Boolean {
        return try {
            @Suppress("DEPRECATION")
            startActivityForResult(intent, FILE_CHOOSER_REQUEST_CODE)
            true
        } catch (err: Exception) {
            AppLogReporter.log(this, "FileChooser", "ERROR", "파일 선택창 실행 실패: ${err.message}")
            filePathCallback?.onReceiveValue(null)
            filePathCallback = null
            false
        }
    }

    @Suppress("DEPRECATION")
    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        super.onActivityResult(requestCode, resultCode, data)
        if (requestCode != FILE_CHOOSER_REQUEST_CODE) return
        val cb = filePathCallback
        filePathCallback = null
        if (cb == null) return

        val uris = mutableListOf<Uri>()
        if (resultCode == RESULT_OK && data != null) {
            val clip = data.clipData
            if (clip != null) {
                for (i in 0 until clip.itemCount) {
                    clip.getItemAt(i)?.uri?.let { uris.add(it) }
                }
            } else {
                data.data?.let { uris.add(it) }
            }
        }
        AppLogReporter.log(
            this,
            "FileChooser",
            "INFO",
            "파일 선택 결과 resultCode=$resultCode count=${uris.size}"
        )
        cb.onReceiveValue(if (uris.isNotEmpty()) uris.toTypedArray() else null)
    }

    private fun dp(v: Int): Int =
        TypedValue.applyDimension(TypedValue.COMPLEX_UNIT_DIP, v.toFloat(), resources.displayMetrics).toInt()

    companion object {
        const val ACTION_OPEN_PHONE_AGENT = "com.pulseroute.app.OPEN_PHONE_AGENT"
        private const val PERMISSION_REQUEST_CODE = 1001
        private const val CALL_PERMISSION_REQUEST_CODE = 1002
        private const val FILE_PERMISSION_REQUEST_CODE = 1003
        private const val BG_LOCATION_PERMISSION_REQUEST_CODE = 1004
        private const val BG_LOCATION_ENABLE_REQUEST_CODE = 1005
        private const val FILE_CHOOSER_REQUEST_CODE = 2001
        private const val LOCATION_REFRESH_MS = 60_000L
    }
}
