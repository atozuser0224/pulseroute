package com.pulseroute.app.phone

import android.accessibilityservice.AccessibilityService
import android.accessibilityservice.AccessibilityService.ScreenshotResult
import android.accessibilityservice.AccessibilityService.TakeScreenshotCallback
import android.accessibilityservice.GestureDescription
import android.annotation.SuppressLint
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Bitmap
import android.graphics.Path
import android.graphics.Rect
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.provider.Settings
import android.view.Display
import android.view.accessibility.AccessibilityEvent
import android.view.accessibility.AccessibilityNodeInfo
import android.view.accessibility.AccessibilityWindowInfo
import androidx.annotation.RequiresApi
import io.github.colonelpanic8.freefall.control.CaptureRejected
import io.github.colonelpanic8.freefall.skydive.ScreenFrame
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import kotlin.coroutines.resume
import kotlin.coroutines.resumeWithException

/**
 * Screen capture and input backend for DeepSeek Phone Agent.
 *
 * Uses AccessibilityService.takeScreenshot (Android 11+) and dispatchGesture so no
 * Shizuku, Portal or root access is required.
 */
class PhoneAgentAccessibilityService : AccessibilityService() {
    private val main = Handler(Looper.getMainLooper())
    val screenVersion = MutableStateFlow(0L)

    override fun onServiceConnected() {
        super.onServiceConnected()
        instance = this
        PhoneAgentRuntime.appendLog(this, "접근성 서비스 연결됨")
    }

    override fun onAccessibilityEvent(event: AccessibilityEvent?) {
        val pkg = event?.packageName?.toString()
        if (pkg != null && pkg == packageName) return
        val type = event?.eventType ?: return
        if (
            type == AccessibilityEvent.TYPE_WINDOW_STATE_CHANGED ||
            type == AccessibilityEvent.TYPE_WINDOW_CONTENT_CHANGED ||
            type == AccessibilityEvent.TYPE_VIEW_FOCUSED
        ) {
            screenVersion.value = screenVersion.value + 1L
        }
    }

    suspend fun awaitScreenChange(
        since: Long,
        timeoutMs: Long,
    ): Boolean =
        withTimeoutOrNull(timeoutMs) {
            screenVersion.first { it > since }
            true
        } ?: false

    override fun onInterrupt() = Unit

    override fun onUnbind(intent: Intent?): Boolean {
        if (instance === this) instance = null
        return super.onUnbind(intent)
    }

    override fun onDestroy() {
        if (instance === this) instance = null
        super.onDestroy()
    }

    @RequiresApi(Build.VERSION_CODES.R)
    internal suspend fun captureFrame(): ScreenFrame {
        var attempt = 0
        while (true) {
            try {
                val bitmap = captureBitmap()
                return withContext(Dispatchers.Default) { ScreenFrame.scaled(bitmap) }
            } catch (error: CaptureRejected) {
                if (error.secure || ++attempt >= 3) throw error
                delay(180L)
            }
        }
    }

    @RequiresApi(Build.VERSION_CODES.R)
    private suspend fun captureBitmap(): Bitmap =
        withContext(Dispatchers.Main.immediate) {
            suspendCancellableCoroutine { continuation ->
                captureRaw { bitmap, code ->
                    if (!continuation.isActive) {
                        bitmap?.recycle()
                        return@captureRaw
                    }
                    if (bitmap != null) {
                        continuation.resume(bitmap)
                    } else {
                        continuation.resumeWithException(CaptureRejected(secure = code == 5))
                    }
                }
            }
        }

    @RequiresApi(Build.VERSION_CODES.R)
    private fun captureRaw(callback: (Bitmap?, Int?) -> Unit) {
        val executor = java.util.concurrent.Executor { command -> main.post(command) }
        main.post {
            try {
                takeScreenshot(
                    Display.DEFAULT_DISPLAY,
                    executor,
                    object : TakeScreenshotCallback {
                        override fun onSuccess(result: ScreenshotResult) {
                            var bitmap: Bitmap? = null
                            try {
                                val hardwareBuffer = result.hardwareBuffer
                                try {
                                    val wrapped = Bitmap.wrapHardwareBuffer(hardwareBuffer, result.colorSpace)
                                    if (wrapped != null) {
                                        bitmap = wrapped.copy(Bitmap.Config.ARGB_8888, false)
                                    }
                                } finally {
                                    hardwareBuffer.close()
                                }
                            } catch (_: Exception) {
                                bitmap = null
                            }
                            callback(bitmap, null)
                        }

                        override fun onFailure(errorCode: Int) {
                            callback(null, errorCode)
                        }
                    },
                )
            } catch (_: Exception) {
                callback(null, -1)
            }
        }
    }

    suspend fun runTap(
        x: Int,
        y: Int,
    ): Boolean {
        val path = Path().apply { moveTo(x.toFloat(), y.toFloat()) }
        return dispatchStroke(path, 50L)
    }

    suspend fun runSwipe(
        startX: Int,
        startY: Int,
        endX: Int,
        endY: Int,
        durationMs: Long,
    ): Boolean {
        val path =
            Path().apply {
                moveTo(startX.toFloat(), startY.toFloat())
                if (startX != endX || startY != endY) {
                    lineTo(endX.toFloat(), endY.toFloat())
                }
            }
        return dispatchStroke(path, durationMs.coerceIn(1L, 2_000L))
    }

    suspend fun runPinch(
        startAX: Int,
        startAY: Int,
        endAX: Int,
        endAY: Int,
        startBX: Int,
        startBY: Int,
        endBX: Int,
        endBY: Int,
        durationMs: Long,
    ): Boolean {
        val duration = durationMs.coerceIn(1L, 2_000L)
        val pathA =
            Path().apply {
                moveTo(startAX.toFloat(), startAY.toFloat())
                if (startAX != endAX || startAY != endAY) lineTo(endAX.toFloat(), endAY.toFloat())
            }
        val pathB =
            Path().apply {
                moveTo(startBX.toFloat(), startBY.toFloat())
                if (startBX != endBX || startBY != endBY) lineTo(endBX.toFloat(), endBY.toFloat())
            }
        val gesture =
            GestureDescription.Builder()
                .addStroke(GestureDescription.StrokeDescription(pathA, 0L, duration))
                .addStroke(GestureDescription.StrokeDescription(pathB, 0L, duration))
                .build()
        return dispatchGestureSuspending(gesture)
    }

    private suspend fun dispatchStroke(
        path: Path,
        durationMs: Long,
    ): Boolean {
        val gesture =
            GestureDescription.Builder()
                .addStroke(GestureDescription.StrokeDescription(path, 0L, durationMs))
                .build()
        return dispatchGestureSuspending(gesture)
    }

    private suspend fun dispatchGestureSuspending(gesture: GestureDescription): Boolean =
        withContext(Dispatchers.Main.immediate) {
            suspendCancellableCoroutine { continuation ->
                val callback =
                    object : GestureResultCallback() {
                        override fun onCompleted(gestureDescription: GestureDescription?) {
                            if (continuation.isActive) continuation.resume(true)
                        }

                        override fun onCancelled(gestureDescription: GestureDescription?) {
                            if (continuation.isActive) continuation.resume(false)
                        }
                    }
                val accepted =
                    try {
                        dispatchGesture(gesture, callback, null)
                    } catch (_: Exception) {
                        false
                    }
                if (!accepted && continuation.isActive) continuation.resume(false)
            }
        }

    suspend fun runGlobal(action: Int): Boolean =
        withContext(Dispatchers.Main.immediate) {
            val global =
                when (action) {
                    1 -> GLOBAL_ACTION_BACK
                    2 -> GLOBAL_ACTION_HOME
                    3 -> GLOBAL_ACTION_RECENTS
                    4 -> GLOBAL_ACTION_NOTIFICATIONS
                    5 -> GLOBAL_ACTION_QUICK_SETTINGS
                    8 -> if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) GLOBAL_ACTION_LOCK_SCREEN else return@withContext false
                    else -> return@withContext false
                }
            performGlobalAction(global)
        }

    suspend fun runKey(code: Int): Boolean =
        withContext(Dispatchers.Main.immediate) {
            when (code) {
                66 -> pressEnter()
                67 -> pressBackspace()
                else -> false
            }
        }

    suspend fun runInput(
        text: String,
        clear: Boolean,
    ): Boolean =
        withContext(Dispatchers.Main.immediate) {
            if (clear && text.isEmpty()) clearText() else typeText(text, clear)
        }

    fun installedApps(): List<Pair<String, String>> {
        val pm = packageManager
        val launcherIntent = Intent(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_LAUNCHER)
        val resolved =
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                pm.queryIntentActivities(launcherIntent, PackageManager.ResolveInfoFlags.of(0L))
            } else {
                @Suppress("DEPRECATION")
                pm.queryIntentActivities(launcherIntent, 0)
            }
        val seen = HashSet<String>()
        val list = ArrayList<Pair<String, String>>(resolved.size)
        for (info in resolved) {
            val pkg = info.activityInfo?.packageName ?: continue
            if (!seen.add(pkg)) continue
            val label = runCatching { info.loadLabel(pm).toString().trim() }.getOrDefault("").ifEmpty { pkg }
            list += label to pkg
        }
        return list.sortedBy { it.first.lowercase() }
    }

    suspend fun openApp(query: String): Boolean =
        withContext(Dispatchers.Main.immediate) {
            val raw = query.trim()
            if (raw.isEmpty()) return@withContext false
            val pm = packageManager
            // 1) If query looks like a direct package name, try launching it immediately
            if (raw.contains('.') && !raw.contains(' ')) {
                pm.getLaunchIntentForPackage(raw)?.let { intent ->
                    intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                    if (runCatching { startActivity(intent); true }.getOrDefault(false)) return@withContext true
                }
            }
            val apps = installedApps()
            val normQuery = raw.lowercase().replace(Regex("[\\s._-]+"), "")
            val romanQuery = romanizeKorean(normQuery)
            val tokens = raw.lowercase().split(Regex("[\\s._-]+")).filter { it.length >= 2 }

            fun score(label: String, pkg: String): Int {
                val normLabel = label.lowercase().replace(Regex("[\\s._-]+"), "")
                val romanLabel = romanizeKorean(normLabel)
                val normPkg = pkg.lowercase()
                val pkgTail = normPkg.substringAfterLast('.')
                if (normLabel == normQuery || normPkg == raw.lowercase()) return 100
                if (pkgTail == normQuery) return 90
                if (normLabel.startsWith(normQuery) || (normQuery.length >= 2 && normLabel.contains(normQuery))) return 80
                if (normLabel.length >= 2 && normQuery.contains(normLabel)) return 70
                if (normQuery.length >= 2 && normPkg.contains(normQuery)) return 60
                if (tokens.isNotEmpty() && tokens.all { t -> normLabel.contains(t) || normPkg.contains(t) }) return 55
                // Generic Korean-to-Latin phonetic matching (no hardcoded app table)
                if (romanQuery.length >= 3) {
                    if (romanLabel == romanQuery || pkgTail == romanQuery) return 85
                    if (romanLabel.contains(romanQuery) || normPkg.contains(romanQuery)) return 65
                    if (subsequenceMatch(romanQuery, romanLabel) || subsequenceMatch(romanQuery, pkgTail)) return 50
                }
                return 0
            }

            val best =
                apps
                    .map { (label, pkg) -> Triple(label, pkg, score(label, pkg)) }
                    .filter { it.third > 0 }
                    .maxByOrNull { it.third }

            if (best != null) {
                pm.getLaunchIntentForPackage(best.second)?.let { intent ->
                    intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                    if (runCatching { startActivity(intent); true }.getOrDefault(false)) return@withContext true
                }
            }
            if (normQuery in setOf("설정", "settings", "setting", "환경설정")) {
                return@withContext runCatching {
                    startActivity(Intent(Settings.ACTION_SETTINGS).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
                    true
                }.getOrDefault(false)
            }
            false
        }

    private fun typeText(
        text: String,
        clear: Boolean,
    ): Boolean {
        if (text.isEmpty()) return true
        val node = inputFocus() ?: return false
        if (!node.isEditable) return false
        node.performAction(AccessibilityNodeInfo.ACTION_FOCUS)
        val showingHint = Build.VERSION.SDK_INT >= Build.VERSION_CODES.O && node.isShowingHintText
        val rawText = node.text?.toString().orEmpty()
        val hintText = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) node.hintText?.toString().orEmpty() else ""
        val existing = if (clear || showingHint || (hintText.isNotEmpty() && rawText == hintText)) "" else rawText
        val arguments =
            Bundle().apply {
                putCharSequence(
                    AccessibilityNodeInfo.ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE,
                    existing + text,
                )
            }
        if (node.performAction(AccessibilityNodeInfo.ACTION_SET_TEXT, arguments)) return true
        return pasteViaClipboard(text, node)
    }

    private fun clearText(): Boolean {
        val node = inputFocus() ?: return false
        if (!node.isEditable) return false
        val arguments =
            Bundle().apply {
                putCharSequence(AccessibilityNodeInfo.ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE, "")
            }
        return node.performAction(AccessibilityNodeInfo.ACTION_SET_TEXT, arguments)
    }

    private fun pressEnter(): Boolean {
        val node = inputFocus()
        if (node != null && Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            if (node.performAction(AccessibilityNodeInfo.AccessibilityAction.ACTION_IME_ENTER.id)) {
                return true
            }
        }
        // Fallback: look for IME search/go/enter key in keyboard window
        val imeRoot =
            runCatching {
                windows?.firstOrNull { it.type == AccessibilityWindowInfo.TYPE_INPUT_METHOD }?.root
            }.getOrNull()
        if (imeRoot != null) {
            val imeKeys = ArrayList<AccessibilityNodeInfo>()
            fun findImeEnter(n: AccessibilityNodeInfo, depth: Int) {
                if (depth > 12) return
                val desc = n.contentDescription?.toString()?.lowercase().orEmpty()
                val txt = n.text?.toString()?.lowercase().orEmpty()
                if (n.isClickable && (desc.contains("search") || desc.contains("검색") || desc.contains("이동") || desc.contains("enter") || desc.contains("완료") || desc.contains("done") || desc.contains("go") || txt == "검색" || txt == "이동")) {
                    imeKeys += n
                }
                for (i in 0 until n.childCount) {
                    n.getChild(i)?.let { findImeEnter(it, depth + 1) }
                }
            }
            findImeEnter(imeRoot, 0)
            for (k in imeKeys) {
                if (k.performAction(AccessibilityNodeInfo.ACTION_CLICK)) return true
            }
        }
        return false
    }

    private fun pressBackspace(): Boolean {
        val node = inputFocus() ?: return false
        if (!node.isEditable) return false
        val current = node.text?.toString().orEmpty()
        if (current.isEmpty()) return true
        val arguments =
            Bundle().apply {
                putCharSequence(
                    AccessibilityNodeInfo.ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE,
                    current.dropLast(1),
                )
            }
        return node.performAction(AccessibilityNodeInfo.ACTION_SET_TEXT, arguments)
    }

    private fun pasteViaClipboard(
        text: String,
        node: AccessibilityNodeInfo,
    ): Boolean {
        val clipboard = getSystemService(ClipboardManager::class.java) ?: return false
        clipboard.setPrimaryClip(ClipData.newPlainText("Haru", text))
        return node.performAction(AccessibilityNodeInfo.ACTION_PASTE)
    }

    fun foregroundApp(): String {
        val pkg =
            rootInActiveWindow?.packageName?.toString()
                ?: runCatching {
                    windows
                        ?.firstOrNull { it.type == AccessibilityWindowInfo.TYPE_APPLICATION && it.isActive }
                        ?.root?.packageName?.toString()
                }.getOrNull()
                ?: return ""
        val label =
            runCatching {
                val ai = packageManager.getApplicationInfo(pkg, 0)
                packageManager.getApplicationLabel(ai).toString().trim()
            }.getOrDefault("")
        return if (label.isNotEmpty()) "$label ($pkg)" else pkg
    }

    @SuppressLint("Recycle")
    fun dumpUiNodes(
        screenWidth: Int,
        screenHeight: Int,
        maxNodes: Int = 32,
    ): List<UiNodeCandidate> {
        val candidates = mutableListOf<AccessibilityNodeInfo>()
        rootInActiveWindow?.let { candidates += it }
        runCatching {
            windows
                ?.sortedByDescending {
                    (if (it.isFocused) 2 else 0) + (if (it.isActive) 1 else 0) +
                        if (it.type == AccessibilityWindowInfo.TYPE_APPLICATION) 1 else 0
                }
                ?.forEach { win ->
                    win.root?.let { root ->
                        if (candidates.none { it == root }) candidates += root
                    }
                }
        }
        if (candidates.isEmpty()) return emptyList()
        val out = ArrayList<UiNodeCandidate>(maxNodes)
        val seenCoords = HashSet<String>()
        val seenTexts = HashSet<String>()
        var textOnlyCount = 0
        val rect = Rect()

        fun collectLabels(node: AccessibilityNodeInfo, depth: Int, acc: LinkedHashSet<String>) {
            if (depth > 3 || acc.size >= 4) return
            node.text?.toString()?.trim()?.takeIf { it.isNotEmpty() }?.let { acc += it.take(40) }
            node.contentDescription?.toString()?.trim()?.takeIf { it.isNotEmpty() }?.let { acc += it.take(40) }
            for (i in 0 until node.childCount) {
                val child = node.getChild(i) ?: continue
                if (child.isVisibleToUser) collectLabels(child, depth + 1, acc)
            }
        }

        fun walk(node: AccessibilityNodeInfo, depth: Int) {
            if (depth > 28 || out.size >= maxNodes) return
            if (!node.isVisibleToUser) return
            val interactive = node.isClickable || node.isEditable || node.isScrollable
            val ownText = node.text?.toString()?.trim().orEmpty()
            val ownDesc = node.contentDescription?.toString()?.trim().orEmpty()
            val isContextText = !interactive && textOnlyCount < 8 && (ownText.length >= 2 || ownDesc.length >= 2)
            if (interactive || isContextText) {
                node.getBoundsInScreen(rect)
                val w = rect.width()
                val h = rect.height()
                if (w > 8 && h > 8 && rect.right > 0 && rect.bottom > 0 && rect.left < screenWidth && rect.top < screenHeight) {
                    val cx = rect.centerX().coerceIn(0, screenWidth - 1)
                    val cy = rect.centerY().coerceIn(0, screenHeight - 1)
                    val nx = (cx * 1000f / screenWidth).toInt().coerceIn(0, 1000)
                    val ny = (cy * 1000f / screenHeight).toInt().coerceIn(0, 1000)
                    val label =
                        if (interactive) {
                            val labels = LinkedHashSet<String>()
                            collectLabels(node, 0, labels)
                            labels.joinToString(" · ").take(64)
                        } else {
                            (ownText.ifEmpty { ownDesc }).take(64)
                        }
                    val viewId = node.viewIdResourceName?.substringAfterLast('/')?.take(28).orEmpty()
                    if (label.isNotEmpty() || node.isEditable || viewId.isNotEmpty()) {
                        val dedupeOk =
                            if (interactive) {
                                seenCoords.add("${nx / 15}_${ny / 15}_${label.take(12)}")
                            } else {
                                seenTexts.add(label)
                            }
                        if (dedupeOk) {
                            if (!interactive) textOnlyCount++
                            out +=
                                UiNodeCandidate(
                                    id = out.size,
                                    label = label.ifEmpty { if (node.isEditable) "입력창" else viewId },
                                    viewId = viewId,
                                    clickable = node.isClickable,
                                    editable = node.isEditable,
                                    scrollable = node.isScrollable,
                                    nx = nx,
                                    ny = ny,
                                    px = cx,
                                    py = cy,
                                )
                        }
                    }
                }
            }
            for (i in 0 until node.childCount) {
                val child = node.getChild(i) ?: continue
                walk(child, depth + 1)
                if (out.size >= maxNodes) break
            }
        }

        for (root in candidates) {
            if (root.packageName?.toString() == packageName) continue
            walk(root, 0)
            if (out.size >= maxNodes) break
        }
        if (out.isEmpty()) {
            candidates.firstOrNull()?.let { walk(it, 0) }
        }
        return out
    }

    private fun romanizeKorean(input: String): String {
        val cho = arrayOf("g", "kk", "n", "d", "tt", "r", "m", "b", "pp", "s", "ss", "", "j", "jj", "ch", "k", "t", "p", "h")
        val jung = arrayOf("a", "ae", "ya", "yae", "eo", "e", "yeo", "ye", "o", "wa", "wae", "oe", "yo", "u", "wo", "we", "wi", "yu", "eu", "ui", "i")
        val jong = arrayOf("", "k", "k", "k", "n", "n", "n", "t", "l", "k", "m", "p", "l", "l", "l", "l", "m", "p", "p", "s", "ss", "ng", "j", "ch", "k", "t", "p", "h")
        val sb = StringBuilder(input.length * 2)
        for (ch in input) {
            if (ch in '\uAC00'..'\uD7A3') {
                val code = ch.code - 0xAC00
                sb.append(cho[code / 588])
                sb.append(jung[(code % 588) / 28])
                sb.append(jong[code % 28])
            } else if (ch.isLetterOrDigit()) {
                sb.append(ch.lowercaseChar())
            }
        }
        return sb.toString()
    }

    private fun subsequenceMatch(needle: String, haystack: String): Boolean {
        if (needle.length < 3 || haystack.length < needle.length) return false
        val consonants = needle.filter { it !in "aeiou" }
        val hConsonants = haystack.filter { it !in "aeiou" }
        if (consonants.length < 2) return false
        var idx = 0
        for (c in hConsonants) {
            if (c == consonants[idx]) {
                idx++
                if (idx == consonants.length) return true
            }
        }
        return false
    }

    private fun inputFocus(): AccessibilityNodeInfo? {
        val candidates = mutableListOf<AccessibilityNodeInfo>()
        rootInActiveWindow?.let { candidates += it }
        runCatching {
            windows
                ?.sortedByDescending {
                    (if (it.isFocused) 2 else 0) + (if (it.isActive) 1 else 0) +
                        if (it.type == AccessibilityWindowInfo.TYPE_APPLICATION) 1 else 0
                }
                ?.forEach { win ->
                    win.root?.let { root ->
                        if (candidates.none { it == root }) candidates += root
                    }
                }
        }
        for (root in candidates) {
            val focused =
                root.findFocus(AccessibilityNodeInfo.FOCUS_INPUT)
                    ?: root.findFocus(AccessibilityNodeInfo.FOCUS_ACCESSIBILITY)
            if (focused?.isEditable == true) return focused
        }
        for (root in candidates) {
            findEditable(root, 0)?.let { return it }
        }
        return null
    }

    @SuppressLint("Recycle")
    private fun findEditable(
        node: AccessibilityNodeInfo,
        depth: Int,
    ): AccessibilityNodeInfo? {
        if (depth > 24) return null
        if (node.isEditable && node.isVisibleToUser) return node
        for (index in 0 until node.childCount) {
            val child = node.getChild(index) ?: continue
            findEditable(child, depth + 1)?.let { return it }
        }
        return null
    }

    companion object {
        @Volatile
        var instance: PhoneAgentAccessibilityService? = null
            private set

        fun isConnected(): Boolean = instance != null
    }
}
