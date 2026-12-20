package com.pulseroute.app

import android.Manifest
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.content.pm.ServiceInfo
import android.location.Location
import android.location.LocationListener
import android.location.LocationManager
import android.os.Build
import android.os.Bundle
import android.os.IBinder
import android.os.Looper
import android.util.Log
import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.URL
import java.util.concurrent.Executors

/**
 * Foreground service that keeps collecting GPS/network location and posting it to
 * `/api/location` even while the WebView is closed.
 */
class LocationTrackerService : Service() {

    private var locationManager: LocationManager? = null
    private val requestedProviders = mutableListOf<String>()
    private var trackingStarted = false
    private val uploadExecutor = Executors.newSingleThreadExecutor()
    private val throttleLock = Any()
    private var lastSentAtMs = 0L
    private var lastSentLat = Double.NaN
    private var lastSentLng = Double.NaN

    private val locationListener = object : LocationListener {
        override fun onLocationChanged(location: Location) {
            maybeUpload(location)
        }

        @Deprecated("Deprecated in Java")
        override fun onStatusChanged(provider: String?, status: Int, extras: Bundle?) {}

        override fun onProviderEnabled(provider: String) {}

        override fun onProviderDisabled(provider: String) {}
    }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (!hasLocationPermission()) {
            isRunning = false
            stopSelf()
            return START_NOT_STICKY
        }
        if (!startForegroundTracking()) {
            stopSelf()
            return START_NOT_STICKY
        }
        startLocationUpdates()
        return START_STICKY
    }

    private fun hasLocationPermission(): Boolean =
        checkSelfPermission(Manifest.permission.ACCESS_FINE_LOCATION) == PackageManager.PERMISSION_GRANTED ||
            checkSelfPermission(Manifest.permission.ACCESS_COARSE_LOCATION) == PackageManager.PERMISSION_GRANTED

    private fun startForegroundTracking(): Boolean {
        ensureChannel()
        val notification = buildNotification()
        return try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                startForeground(
                    NOTIFICATION_ID,
                    notification,
                    ServiceInfo.FOREGROUND_SERVICE_TYPE_LOCATION
                )
            } else {
                startForeground(NOTIFICATION_ID, notification)
            }
            isRunning = true
            true
        } catch (err: Exception) {
            Log.w(TAG, "위치 추적 포그라운드 시작 실패: ${err.message}")
            isRunning = false
            false
        }
    }

    private fun ensureChannel() {
        val nm = getSystemService(Context.NOTIFICATION_SERVICE) as? NotificationManager ?: return
        if (nm.getNotificationChannel(CHANNEL_ID) == null) {
            val channel = NotificationChannel(
                CHANNEL_ID,
                "실시간 위치 추적",
                NotificationManager.IMPORTANCE_LOW
            ).apply {
                description = "앱이 닫혀 있어도 출발 시간과 동선을 자동으로 맞춥니다."
            }
            nm.createNotificationChannel(channel)
        }
    }

    private fun buildNotification(): Notification {
        val contentIntent = PendingIntent.getActivity(
            this,
            0,
            Intent(this, MainActivity::class.java).apply {
                addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP)
            },
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )
        return Notification.Builder(this, CHANNEL_ID)
            .setContentTitle("하루가 위치를 확인하고 있어요")
            .setContentText("앱이 닫혀 있어도 출발 시간과 동선을 자동으로 맞춰요")
            .setSmallIcon(R.drawable.ic_pulseroute)
            .setOngoing(true)
            .setContentIntent(contentIntent)
            .setCategory(Notification.CATEGORY_SERVICE)
            .build()
    }

    private fun startLocationUpdates() {
        if (trackingStarted) return
        if (!hasLocationPermission()) {
            isRunning = false
            stopSelf()
            return
        }
        val manager = getSystemService(Context.LOCATION_SERVICE) as? LocationManager
        if (manager == null) {
            isRunning = false
            stopSelf()
            return
        }
        locationManager = manager
        val candidates = mutableListOf<String>()
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
            candidates.add(LocationManager.FUSED_PROVIDER)
        }
        candidates.add(LocationManager.NETWORK_PROVIDER)
        candidates.add(LocationManager.GPS_PROVIDER)
        val providers = candidates.filter {
            runCatching { manager.isProviderEnabled(it) }.getOrDefault(false)
        }
        if (providers.isEmpty()) {
            Log.w(TAG, "사용 가능한 위치 제공자가 없습니다")
        }
        try {
            val lastKnown = providers
                .mapNotNull { name -> runCatching { manager.getLastKnownLocation(name) }.getOrNull() }
                .maxByOrNull { it.time }
            if (lastKnown != null) maybeUpload(lastKnown)
            for (provider in providers) {
                manager.requestLocationUpdates(
                    provider,
                    LOCATION_INTERVAL_MS,
                    LOCATION_MIN_DISTANCE_M,
                    locationListener,
                    Looper.getMainLooper()
                )
                requestedProviders.add(provider)
            }
            trackingStarted = true
        } catch (err: SecurityException) {
            Log.w(TAG, "위치 업데이트 권한 없음: ${err.message}")
            isRunning = false
            stopSelf()
        } catch (err: Exception) {
            Log.w(TAG, "위치 업데이트 요청 실패: ${err.message}")
            isRunning = false
            stopSelf()
        }
    }

    private fun maybeUpload(location: Location) {
        val now = System.currentTimeMillis()
        val lat = location.latitude
        val lng = location.longitude
        synchronized(throttleLock) {
            val first = lastSentAtMs == 0L
            val sameFix = !first && lat == lastSentLat && lng == lastSentLng
            if (sameFix && now - lastSentAtMs < 5_000L) return
            val moved = if (first || lastSentLat.isNaN() || lastSentLng.isNaN()) {
                true
            } else {
                distanceMeters(lastSentLat, lastSentLng, lat, lng) >= MOVED_THRESHOLD_M
            }
            val elapsed = now - lastSentAtMs
            if (!first && !moved && elapsed < MIN_UPLOAD_INTERVAL_MS) return
            lastSentAtMs = now
            lastSentLat = lat
            lastSentLng = lng
        }
        uploadLocation(location)
    }

    private fun distanceMeters(lat1: Double, lng1: Double, lat2: Double, lng2: Double): Float {
        val results = FloatArray(1)
        Location.distanceBetween(lat1, lng1, lat2, lng2, results)
        return results[0]
    }

    private fun uploadLocation(location: Location) {
        val appContext = applicationContext
        val lat = location.latitude
        val lng = location.longitude
        val accuracy = location.accuracy.toDouble()
        try {
            uploadExecutor.execute {
                var connection: HttpURLConnection? = null
                try {
                    val payload = JSONObject().apply {
                        put("lat", lat)
                        put("lng", lng)
                        put("accuracy", accuracy)
                    }.toString()
                    val baseUrl = NotificationForwarderService.resolveBaseUrl(appContext)
                    val token = NotificationForwarderService.resolveAuthToken(appContext)
                    connection = URL("$baseUrl/api/location").openConnection() as HttpURLConnection
                    connection.requestMethod = "POST"
                    connection.connectTimeout = 4000
                    connection.readTimeout = 4000
                    connection.doOutput = true
                    connection.setRequestProperty("Content-Type", "application/json; charset=utf-8")
                    if (token != null) {
                        connection.setRequestProperty("Authorization", "Bearer $token")
                    }
                    connection.outputStream.use { it.write(payload.toByteArray(Charsets.UTF_8)) }
                    val code = connection.responseCode
                    if (code == HttpURLConnection.HTTP_OK) {
                        connection.inputStream?.close()
                    } else {
                        connection.errorStream?.close()
                        Log.w(TAG, "위치 업로드 응답 코드: $code")
                    }
                } catch (err: Exception) {
                    Log.w(TAG, "위치 업로드 실패: ${err.message}")
                } finally {
                    connection?.disconnect()
                }
            }
        } catch (err: Exception) {
            Log.w(TAG, "위치 업로드 실행 실패: ${err.message}")
        }
    }

    override fun onDestroy() {
        isRunning = false
        val manager = locationManager
        if (manager != null) {
            runCatching { manager.removeUpdates(locationListener) }
        }
        requestedProviders.clear()
        if (!uploadExecutor.isShutdown) {
            uploadExecutor.shutdown()
        }
        runCatching { stopForeground(STOP_FOREGROUND_REMOVE) }
        super.onDestroy()
    }

    companion object {
        private const val TAG = "LocationTrackerService"
        const val PREFS_NAME = NotificationForwarderService.PREFS_NAME
        const val KEY_BG_LOCATION_ENABLED = "bg_location_enabled"
        const val CHANNEL_ID = "pulseroute_location"
        const val NOTIFICATION_ID = 300001
        private const val LOCATION_INTERVAL_MS = 15_000L
        private const val LOCATION_MIN_DISTANCE_M = 10f
        private const val MOVED_THRESHOLD_M = 25.0f
        private const val MIN_UPLOAD_INTERVAL_MS = 30_000L

        @Volatile
        var isRunning = false

        fun isEnabled(context: Context): Boolean = context
            .getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
            .getBoolean(KEY_BG_LOCATION_ENABLED, true)

        fun start(context: Context) {
            try {
                val intent = Intent(context, LocationTrackerService::class.java)
                context.startForegroundService(intent)
            } catch (err: Exception) {
                isRunning = false
                Log.w(TAG, "위치 추적 서비스 시작 실패: ${err.message}")
            }
        }
    }
}
