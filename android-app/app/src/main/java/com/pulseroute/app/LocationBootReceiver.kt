package com.pulseroute.app

import android.Manifest
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.util.Log

class LocationBootReceiver : BroadcastReceiver() {

    override fun onReceive(context: Context, intent: Intent?) {
        if (intent?.action != Intent.ACTION_BOOT_COMPLETED) return
        if (!LocationTrackerService.isEnabled(context)) return
        if (!hasLocationPermission(context)) return
        try {
            LocationTrackerService.start(context)
        } catch (err: Exception) {
            Log.w(TAG, "부팅 후 위치 추적 시작 실패: ${err.message}")
        }
    }

    private fun hasLocationPermission(context: Context): Boolean =
        context.checkSelfPermission(Manifest.permission.ACCESS_FINE_LOCATION) == PackageManager.PERMISSION_GRANTED ||
            context.checkSelfPermission(Manifest.permission.ACCESS_COARSE_LOCATION) == PackageManager.PERMISSION_GRANTED

    companion object {
        private const val TAG = "LocationBootReceiver"
    }
}
