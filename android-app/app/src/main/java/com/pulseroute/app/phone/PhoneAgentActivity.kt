package com.pulseroute.app.phone

import android.Manifest
import android.app.Activity
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Color
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.provider.Settings
import android.speech.RecognizerIntent
import android.text.InputType
import android.text.SpannableStringBuilder
import android.text.Spanned
import android.text.style.ForegroundColorSpan
import android.text.style.StyleSpan
import android.util.TypedValue
import android.view.Gravity
import android.view.View
import android.view.WindowInsets
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.Switch
import android.widget.TextView
import android.widget.Toast
import com.pulseroute.app.AppLogReporter
import com.pulseroute.app.NotificationForwarderService
import io.github.colonelpanic8.freefall.data.FreefallSettings
import io.github.colonelpanic8.freefall.data.OverlayRestMode
import io.github.colonelpanic8.freefall.skydive.overlay.overlayPermissionGranted
import kotlin.math.roundToInt

/** Control panel for the DeepSeek-powered phone screen agent. */
class PhoneAgentActivity : Activity() {
    private val main = Handler(Looper.getMainLooper())
    private lateinit var controller: PhoneAgentController
    private var demo: PhoneAgentOverlayDemo? = null
    private var bindingSettings = false

    private lateinit var backendStatus: TextView
    private lateinit var accessStatus: TextView
    private lateinit var overlayStatus: TextView
    private lateinit var micStatus: TextView
    private lateinit var sessionStatus: TextView
    private lateinit var goalView: TextView
    private lateinit var replyText: TextView
    private lateinit var stepsText: TextView
    private lateinit var logView: TextView
    private lateinit var goalInput: EditText
    private lateinit var followupInput: EditText
    private lateinit var sendButton: Button
    private lateinit var voiceButton: Button
    private lateinit var startButton: Button
    private lateinit var stopButton: Button
    private lateinit var effortButton: Button
    private lateinit var restButton: Button
    private val settingSwitches = mutableListOf<Pair<Switch, () -> Boolean>>()

    private val refresher =
        object : Runnable {
            override fun run() {
                refreshUi()
                main.postDelayed(this, 450L)
            }
        }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        try {
            controller = PhoneAgentRuntime.controller(this)
            window.statusBarColor = Color.parseColor("#F6F5F2")
            window.navigationBarColor = Color.parseColor("#F6F5F2")
            setContentView(buildContent())
        } catch (error: Exception) {
            AppLogReporter.log(
                this,
                "PhoneAgentActivity",
                "ERROR",
                "onCreate 실패: ${error.javaClass.simpleName}: ${error.message}",
                source = "android",
            )
            Toast.makeText(this, "화면 제어 화면을 열지 못했어요: ${error.message ?: "알 수 없는 오류"}", Toast.LENGTH_LONG).show()
            finish()
            return
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            window.decorView.post {
                runCatching {
                    window.insetsController?.setSystemBarsAppearance(
                        android.view.WindowInsetsController.APPEARANCE_LIGHT_STATUS_BARS or
                            android.view.WindowInsetsController.APPEARANCE_LIGHT_NAVIGATION_BARS,
                        android.view.WindowInsetsController.APPEARANCE_LIGHT_STATUS_BARS or
                            android.view.WindowInsetsController.APPEARANCE_LIGHT_NAVIGATION_BARS,
                    )
                }
            }
        } else {
            @Suppress("DEPRECATION")
            window.decorView.systemUiVisibility =
                View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR or View.SYSTEM_UI_FLAG_LIGHT_NAVIGATION_BAR
        }
        refreshUi()
    }

    override fun onResume() {
        super.onResume()
        PhoneAgentRuntime.onHostResumed()
        main.removeCallbacks(refresher)
        main.post(refresher)
        if (!controller.state.value.backendChecked) {
            controller.checkBackend()
        }
    }

    override fun onPause() {
        PhoneAgentRuntime.onHostPaused()
        main.removeCallbacks(refresher)
        super.onPause()
    }

    override fun onDestroy() {
        main.removeCallbacks(refresher)
        if (isFinishing) {
            demo?.stop()
            demo = null
        }
        super.onDestroy()
    }

    override fun onRequestPermissionsResult(
        requestCode: Int,
        permissions: Array<out String>,
        grantResults: IntArray,
    ) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        refreshUi()
        if (requestCode == MIC_REQUEST_CODE) {
            val granted = grantResults.firstOrNull() == PackageManager.PERMISSION_GRANTED
            Toast.makeText(this, if (granted) "마이크 권한이 허용되었습니다. 음성 버튼을 눌러 지시하세요." else "마이크 권한이 필요합니다.", Toast.LENGTH_SHORT).show()
        }
    }

    @Deprecated("Deprecated in Java")
    override fun onActivityResult(
        requestCode: Int,
        resultCode: Int,
        data: Intent?,
    ) {
        super.onActivityResult(requestCode, resultCode, data)
        if (requestCode != VOICE_REQUEST_CODE) return
        if (resultCode != RESULT_OK) {
            Toast.makeText(this, "음성 입력이 취소되었습니다.", Toast.LENGTH_SHORT).show()
            return
        }
        val text =
            data?.getStringArrayListExtra(RecognizerIntent.EXTRA_RESULTS)
                ?.firstOrNull()
                ?.trim()
                .orEmpty()
        if (text.isEmpty()) {
            Toast.makeText(this, "음성을 인식하지 못했습니다.", Toast.LENGTH_SHORT).show()
            return
        }
        if (controller.isSessionActive()) {
            controller.sendFollowUp(text)
            followupInput.setText("")
            Toast.makeText(this, "추가 지시 전달: $text", Toast.LENGTH_SHORT).show()
            main.postDelayed({ moveTaskToBack(true) }, 450L)
        } else {
            goalInput.setText(text)
            goalInput.setSelection(goalInput.text.length)
            Toast.makeText(this, "음성 인식 완료 · 세션 시작을 누르세요.", Toast.LENGTH_SHORT).show()
        }
    }

    private fun buildContent(): View {
        val root =
            LinearLayout(this).apply {
                orientation = LinearLayout.VERTICAL
                setBackgroundColor(Color.parseColor("#F6F5F2"))
            }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            window.setDecorFitsSystemWindows(false)
            root.setOnApplyWindowInsetsListener { view, insets ->
                val bars = insets.getInsets(WindowInsets.Type.systemBars() or WindowInsets.Type.displayCutout())
                view.setPadding(0, bars.top, 0, bars.bottom)
                insets
            }
        }
        val header =
            LinearLayout(this).apply {
                orientation = LinearLayout.HORIZONTAL
                gravity = Gravity.CENTER_VERTICAL
                setPadding(dp(16), dp(12), dp(16), dp(12))
                setBackgroundColor(Color.parseColor("#F6F5F2"))
            }
        header.addView(
            TextView(this).apply {
                text = "‹"
                setTextColor(Color.parseColor("#17140F"))
                setTextSize(TypedValue.COMPLEX_UNIT_SP, 24f)
                setPadding(dp(4), 0, dp(12), 0)
                setOnClickListener { finish() }
            },
        )
        header.addView(
            TextView(this).apply {
                text = "하루 화면 자동 제어"
                setTextColor(Color.parseColor("#17140F"))
                setTextSize(TypedValue.COMPLEX_UNIT_SP, 18f)
                typeface = Typeface.DEFAULT_BOLD
                layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
            },
        )
        header.addView(
            TextView(this).apply {
                text = "하루 AI"
                setTextColor(Color.parseColor("#047857"))
                setTextSize(TypedValue.COMPLEX_UNIT_SP, 11f)
                typeface = Typeface.DEFAULT_BOLD
                background = roundRect(0xFFE6F6EF.toInt(), 99f, 0xFFB8E6D1.toInt())
                setPadding(dp(10), dp(4), dp(10), dp(4))
            },
        )
        root.addView(header)

        val scroll =
            ScrollView(this).apply {
                layoutParams =
                    LinearLayout.LayoutParams(
                        LinearLayout.LayoutParams.MATCH_PARENT,
                        0,
                        1f,
                    )
            }
        val content =
            LinearLayout(this).apply {
                orientation = LinearLayout.VERTICAL
                setPadding(dp(16), dp(6), dp(16), dp(28))
            }

        // 1. Session Hero Card (Top Priority)
        val sessionCard = card()
        sessionCard.addView(sectionTitle("지금 시킬 작업"))
        goalInput =
            EditText(this).apply {
                hint = "예: 설정에서 다크 모드를 켜줘"
                setTextColor(Color.parseColor("#17140F"))
                setHintTextColor(Color.parseColor("#98918A"))
                setTextSize(TypedValue.COMPLEX_UNIT_SP, 14f)
                background = roundRect(0xFFF6F5F2.toInt(), 13f, 0xFFE6E2DA.toInt())
                setPadding(dp(14), dp(12), dp(14), dp(12))
                isSingleLine = true
                inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_FLAG_CAP_SENTENCES
            }
        sessionCard.addView(
            goalInput,
            LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT,
            ),
        )
        val sessionRow = row()
        startButton = actionButton("시작하기", "#17140F", Color.WHITE)
        stopButton = actionButton("중지", "#FDECEC", Color.parseColor("#D93025"))
        val demoButton = actionButton("HUD 미리보기", "#EFECE6", Color.parseColor("#17140F"))
        sessionRow.addView(startButton, rowWeight(1.05f, end = 6))
        sessionRow.addView(stopButton, rowWeight(0.65f, end = 6))
        sessionRow.addView(demoButton, rowWeight(1.0f))
        sessionCard.addView(sessionRow, fullWidth(dp(44)).apply { topMargin = dp(10) })
        startButton.setOnClickListener { startSession() }
        stopButton.setOnClickListener { controller.endSession() }
        demoButton.setOnClickListener { startDemo() }

        val followRow = row()
        followupInput =
            EditText(this).apply {
                hint = "실행 중 추가 지시"
                setTextColor(Color.parseColor("#17140F"))
                setHintTextColor(Color.parseColor("#98918A"))
                setTextSize(TypedValue.COMPLEX_UNIT_SP, 13.5f)
                background = roundRect(0xFFF6F5F2.toInt(), 13f, 0xFFE6E2DA.toInt())
                setPadding(dp(12), dp(10), dp(12), dp(10))
                isSingleLine = true
            }
        followRow.addView(
            followupInput,
            LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f).apply {
                marginEnd = dp(6)
            },
        )
        voiceButton = actionButton("음성", "#EFECE6", Color.parseColor("#17140F"))
        voiceButton.setOnClickListener { startVoiceInput() }
        followRow.addView(voiceButton, LinearLayout.LayoutParams(dp(58), dp(42)).apply { marginEnd = dp(6) })
        sendButton = actionButton("전송", "#17140F", Color.WHITE)
        sendButton.setOnClickListener {
            val text = followupInput.text.toString().trim()
            if (text.isEmpty()) return@setOnClickListener
            controller.sendFollowUp(text)
            followupInput.setText("")
            main.postDelayed({ moveTaskToBack(true) }, 420L)
        }
        followRow.addView(sendButton, LinearLayout.LayoutParams(dp(64), dp(42)))
        sessionCard.addView(followRow, fullWidth(dp(42)).apply { topMargin = dp(10) })
        sessionCard.addView(
            note("채팅창에서 바로 시킬 수 있어요. 비밀번호·결제·OTP 화면은 자동으로 멈춰요."),
        )
        content.addView(sessionCard)

        // 2. Live Status Card
        val statusCard = card()
        statusCard.addView(sectionTitle("진행 상태"))
        goalView =
            TextView(this).apply {
                setTextColor(Color.parseColor("#17140F"))
                setTextSize(TypedValue.COMPLEX_UNIT_SP, 15.5f)
                typeface = Typeface.DEFAULT_BOLD
                setLineSpacing(0f, 1.25f)
                setPadding(0, 0, 0, dp(4))
            }
        statusCard.addView(goalView)
        sessionStatus =
            TextView(this).apply {
                setTextColor(Color.parseColor("#17140F"))
                setTextSize(TypedValue.COMPLEX_UNIT_SP, 13.5f)
                typeface = Typeface.DEFAULT_BOLD
            }
        statusCard.addView(sessionStatus)
        replyText =
            TextView(this).apply {
                setTextColor(Color.parseColor("#17140F"))
                setTextSize(TypedValue.COMPLEX_UNIT_SP, 13f)
                setPadding(dp(12), dp(10), dp(12), dp(10))
                background = roundRect(0xFFF6F5F2.toInt(), 12f, 0xFFE6E2DA.toInt())
                setLineSpacing(0f, 1.2f)
                visibility = View.GONE
            }
        statusCard.addView(
            replyText,
            LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT).apply {
                topMargin = dp(8)
            },
        )
        stepsText =
            TextView(this).apply {
                setTextColor(Color.parseColor("#5A534A"))
                setTextSize(TypedValue.COMPLEX_UNIT_SP, 13f)
                setPadding(0, dp(8), 0, 0)
                setLineSpacing(0f, 1.25f)
                visibility = View.GONE
            }
        statusCard.addView(stepsText)
        logView =
            TextView(this).apply {
                setTextColor(Color.parseColor("#7A7167"))
                setTextSize(TypedValue.COMPLEX_UNIT_SP, 11f)
                setPadding(0, dp(8), 0, 0)
                setTextIsSelectable(true)
                setLineSpacing(0f, 1.15f)
            }
        statusCard.addView(logView)
        content.addView(statusCard)

        // 3. Permissions & Connection Card
        val permCard = card()
        permCard.addView(sectionTitle("권한 및 연결"))
        backendStatus = bodyText()
        permCard.addView(backendStatus)
        val checkBackendBtn = actionButton("연결 상태 확인", "#EFECE6", Color.parseColor("#17140F"))
        checkBackendBtn.setOnClickListener { controller.checkBackend() }
        permCard.addView(checkBackendBtn, fullWidth(dp(42)).apply { topMargin = dp(8) })

        accessStatus = bodyText().apply { setPadding(0, dp(12), 0, 0) }
        permCard.addView(accessStatus)
        val accessBtn = actionButton("접근성 서비스 설정", "#17140F", Color.WHITE)
        accessBtn.setOnClickListener {
            startActivity(Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS))
            Toast.makeText(this, "PulseRoute 화면 제어 서비스를 켜주세요.", Toast.LENGTH_LONG).show()
        }
        permCard.addView(accessBtn, fullWidth(dp(42)).apply { topMargin = dp(8) })

        overlayStatus = bodyText().apply { setPadding(0, dp(12), 0, 0) }
        permCard.addView(overlayStatus)
        val overlayBtn = actionButton("다른 앱 위에 표시 허용", "#EFECE6", Color.parseColor("#17140F"))
        overlayBtn.setOnClickListener { openOverlaySettings() }
        permCard.addView(overlayBtn, fullWidth(dp(42)).apply { topMargin = dp(8) })

        micStatus = bodyText().apply { setPadding(0, dp(12), 0, 0) }
        permCard.addView(micStatus)
        val permRow = row()
        val micBtn = actionButton("마이크 권한", "#EFECE6", Color.parseColor("#17140F"))
        micBtn.setOnClickListener {
            requestPermissions(arrayOf(Manifest.permission.RECORD_AUDIO), MIC_REQUEST_CODE)
        }
        val testBtn = actionButton("화면 진단", "#EFECE6", Color.parseColor("#17140F"))
        testBtn.setOnClickListener { controller.runDiagnostics() }
        permRow.addView(micBtn, rowWeight(1f, end = 6))
        permRow.addView(testBtn, rowWeight(1f))
        permCard.addView(permRow, fullWidth(dp(42)).apply { topMargin = dp(8) })
        content.addView(permCard)

        // 4. Overlay settings
        val settingsCard = card()
        settingsCard.addView(sectionTitle("동작 옵션"))
        settingsCard.addView(
            settingSwitch("음성 입력 버튼 사용", { controller.settings.current.liveMic }) {
                controller.settings.setLiveMic(it)
            },
        )
        settingsCard.addView(
            settingSwitch("플로팅 HUD 표시", { controller.settings.current.floatingPill }) {
                controller.settings.setFloatingPill(it)
            },
        )
        settingsCard.addView(
            settingSwitch("탭·스와이프 시각 피드백", { controller.settings.current.tapFeedback }) {
                controller.settings.setTapFeedback(it)
            },
        )
        settingsCard.addView(
            settingSwitch("잉크와 답변 카드 표시", { controller.settings.current.showInk }) {
                controller.settings.setShowInk(it)
            },
        )
        val modeRow = row()
        effortButton = actionButton("추론 강도: low", "#EFECE6", Color.parseColor("#17140F"))
        restButton = actionButton("HUD 휴식: BEAD", "#EFECE6", Color.parseColor("#17140F"))
        effortButton.setOnClickListener {
            val efforts = FreefallSettings.EFFORTS
            val next = efforts[(efforts.indexOf(controller.settings.current.effort) + 1) % efforts.size]
            controller.settings.setEffort(next)
            refreshUi()
        }
        restButton.setOnClickListener {
            val next =
                if (controller.settings.current.restMode == OverlayRestMode.BEAD) {
                    OverlayRestMode.PILL
                } else {
                    OverlayRestMode.BEAD
                }
            controller.settings.setRestMode(next)
            refreshUi()
        }
        modeRow.addView(effortButton, rowWeight(1f, end = 6))
        modeRow.addView(restButton, rowWeight(1f))
        settingsCard.addView(modeRow, fullWidth(dp(42)).apply { topMargin = dp(10) })
        settingsCard.addView(note("세션 중에도 HUD를 길게 누르면 같은 설정을 바꿀 수 있어요."))
        content.addView(settingsCard)

        scroll.addView(content)
        root.addView(scroll)
        return root
    }

    private fun warningCard(): View =
        LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(14), dp(12), dp(14), dp(12))
            background = roundRect(0xFFE9F3FF.toInt(), 16f, 0xFFB9D4F5.toInt())
            addView(
                TextView(this@PhoneAgentActivity).apply {
                    text = "하루 AI 기반 Android 화면 제어"
                    setTextColor(Color.parseColor("#123B6B"))
                    setTextSize(TypedValue.COMPLEX_UNIT_SP, 13f)
                    typeface = Typeface.DEFAULT_BOLD
                },
            )
            addView(
                note(
                    "세션 중 화면 캡처가 PulseRoute 서버를 거쳐 DeepSeek로 전송되고, 접근성 서비스가 탭·스와이프·입력·키를 실행합니다. " +
                        "DeepSeek에는 실시간 음성 스트림이 없어 음성은 기기 음성인식(STT)으로 텍스트 변환해 전달합니다. " +
                        "비밀번호·결제·OTP·민감한 화면에서는 즉시 중지하세요.",
                ),
            )
            layoutParams =
                LinearLayout.LayoutParams(
                    LinearLayout.LayoutParams.MATCH_PARENT,
                    LinearLayout.LayoutParams.WRAP_CONTENT,
                ).apply { bottomMargin = dp(12) }
        }

    private fun startSession() {
        controller.clearErrorBanner()
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.R) {
            Toast.makeText(this, "화면 캡처는 Android 11 이상에서 지원됩니다.", Toast.LENGTH_LONG).show()
            return
        }
        if (!PhoneAgentAccessibilityService.isConnected()) {
            Toast.makeText(this, "먼저 접근성 서비스에서 하루 화면 제어를 켜주세요.", Toast.LENGTH_LONG).show()
            startActivity(Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS))
            return
        }
        if (!overlayPermissionGranted(this)) {
            Toast.makeText(this, "HUD와 잉크 표시를 위해 '다른 앱 위에 표시' 권한을 허용하세요.", Toast.LENGTH_LONG).show()
            openOverlaySettings()
            return
        }
        val goal = goalInput.text.toString().trim()
        if (goal.isEmpty()) {
            Toast.makeText(this, "지시를 입력하거나 음성 버튼으로 말하세요.", Toast.LENGTH_LONG).show()
            if (controller.settings.current.liveMic && hasMicPermission()) startVoiceInput()
            return
        }
        if (controller.startOrFollowUp(goal)) {
            Toast.makeText(this, "하루 화면 제어 시작 · 플로팅바의 중지로 종료", Toast.LENGTH_SHORT).show()
            main.postDelayed({ moveTaskToBack(true) }, 650L)
        } else {
            val message = controller.state.value.errorBanner ?: "화면 제어 세션을 시작하지 못했습니다."
            Toast.makeText(this, message, Toast.LENGTH_LONG).show()
            refreshUi()
        }
    }

    private fun startVoiceInput() {
        if (!controller.settings.current.liveMic) {
            Toast.makeText(this, "설정에서 음성 입력을 켜주세요.", Toast.LENGTH_SHORT).show()
            return
        }
        if (!hasMicPermission()) {
            requestPermissions(arrayOf(Manifest.permission.RECORD_AUDIO), MIC_REQUEST_CODE)
            return
        }
        val intent =
            Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH).apply {
                putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL, RecognizerIntent.LANGUAGE_MODEL_FREE_FORM)
                putExtra(RecognizerIntent.EXTRA_LANGUAGE, "ko-KR")
                putExtra(RecognizerIntent.EXTRA_PROMPT, "하루에게 할 지시를 말하세요")
                putExtra(RecognizerIntent.EXTRA_MAX_RESULTS, 1)
            }
        try {
            @Suppress("DEPRECATION")
            startActivityForResult(intent, VOICE_REQUEST_CODE)
        } catch (_: Exception) {
            Toast.makeText(this, "이 기기에서 음성 인식을 사용할 수 없습니다. 텍스트로 지시하세요.", Toast.LENGTH_LONG).show()
        }
    }

    private fun startDemo() {
        if (controller.isSessionActive()) {
            Toast.makeText(this, "세션 실행 중에는 데모를 시작할 수 없습니다.", Toast.LENGTH_SHORT).show()
            return
        }
        if (!overlayPermissionGranted(this)) {
            Toast.makeText(this, "오버레이 데모에는 '다른 앱 위에 표시' 권한이 필요합니다.", Toast.LENGTH_LONG).show()
            openOverlaySettings()
            return
        }
        demo?.stop()
        val created = PhoneAgentOverlayDemo(applicationContext, controller.settings)
        demo = created
        created.onStopped = {
            runOnUiThread {
                if (demo === created) demo = null
            }
        }
        val started =
            created.start { error ->
                runOnUiThread {
                    if (demo === created) demo = null
                    Toast.makeText(this, error, Toast.LENGTH_LONG).show()
                }
            }
        if (started) {
            Toast.makeText(this, "하루 플로팅바 미리보기 · 중지 버튼으로 종료", Toast.LENGTH_SHORT).show()
            moveTaskToBack(true)
        }
    }

    private fun refreshUi() {
        val state = controller.state.value
        val baseUrl = NotificationForwarderService.resolveBaseUrl(this)
        backendStatus.text =
            when {
                !state.backendChecked -> "하루 화면 비서: 확인 중…\n서버: $baseUrl"
                state.backendReady == true -> "하루 화면 비서: 연결 정상\n서버: $baseUrl"
                else -> "하루 화면 비서: 확인 필요 · ${state.backendError ?: "점검 중"}\n서버: $baseUrl"
            }
        backendStatus.setTextColor(
            when {
                !state.backendChecked -> Color.parseColor("#17140F")
                state.backendReady == true -> Color.parseColor("#0E7355")
                else -> Color.parseColor("#B42318")
            },
        )

        val access = PhoneAgentAccessibilityService.isConnected()
        accessStatus.text =
            if (access) {
                "접근성 서비스: 켜짐 · 화면 캡처와 제스처 주입 준비됨"
            } else {
                "접근성 서비스: 꺼짐 · 설정에서 하루 화면 제어를 켜세요"
            }
        val overlay = overlayPermissionGranted(this)
        overlayStatus.text =
            if (overlay) {
                "다른 앱 위에 표시: 허용됨 · HUD와 클릭스루 잉크 사용 가능"
            } else {
                "다른 앱 위에 표시: 꺼짐 · HUD와 잉크를 보려면 허용하세요"
            }
        val mic = hasMicPermission()
        micStatus.text =
            if (mic) "마이크: 허용됨 · 음성 인식 버튼 사용 가능" else "마이크: 꺼짐 · 텍스트 지시만 가능"

        val settings = controller.settings.current
        bindingSettings = true
        settingSwitches.forEach { (switch, getter) -> switch.isChecked = getter() }
        bindingSettings = false
        effortButton.text = "추론 강도: ${settings.effort}"
        restButton.text = "HUD 휴식: ${settings.restMode.name}"

        goalView.text = state.goal?.takeIf { it.isNotBlank() } ?: "아직 수행할 목표가 없어요."
        sessionStatus.text = (if (state.active) "● " else "○ ") + state.statusLine
        sessionStatus.setTextColor(
            when {
                state.errorBanner != null -> Color.parseColor("#B42318")
                state.active -> Color.parseColor("#0E7355")
                else -> Color.parseColor("#17140F")
            },
        )
        val reply = state.latestReply?.takeIf { it.isNotBlank() }
        replyText.visibility = if (reply == null) View.GONE else View.VISIBLE
        if (reply != null) replyText.text = "답변 · ${reply.trim()}"

        val plan = state.plan
        stepsText.visibility = if (plan.isEmpty()) View.GONE else View.VISIBLE
        if (plan.isNotEmpty()) {
            val builder = SpannableStringBuilder()
            plan.forEachIndexed { index, item ->
                val marker =
                    when (item.status) {
                        PhonePlanStatus.DONE -> "✓ "
                        PhonePlanStatus.ACTIVE -> "• "
                        PhonePlanStatus.FAILED -> "✕ "
                        PhonePlanStatus.PENDING -> "○ "
                    }
                val color =
                    when (item.status) {
                        PhonePlanStatus.DONE -> "#0E7355"
                        PhonePlanStatus.ACTIVE -> "#17140F"
                        PhonePlanStatus.FAILED -> "#B42318"
                        PhonePlanStatus.PENDING -> "#7A7167"
                    }
                val start = builder.length
                builder.append(marker + item.text)
                builder.setSpan(
                    ForegroundColorSpan(Color.parseColor(color)),
                    start,
                    builder.length,
                    Spanned.SPAN_EXCLUSIVE_EXCLUSIVE,
                )
                if (item.status == PhonePlanStatus.ACTIVE) {
                    builder.setSpan(
                        StyleSpan(Typeface.BOLD),
                        start,
                        builder.length,
                        Spanned.SPAN_EXCLUSIVE_EXCLUSIVE,
                    )
                }
                if (index < plan.lastIndex) builder.append("\n")
            }
            stepsText.text = builder
        }
        val phaseLabel =
            when (state.phase) {
                SessionPhase.CONNECTING -> "연결 중"
                SessionPhase.LISTENING -> "대기"
                SessionPhase.ACTING -> "조작 중"
                SessionPhase.THINKING -> "생각 중"
            }
        if (state.active && !sessionStatus.text.contains(phaseLabel)) {
            sessionStatus.text = "${sessionStatus.text} · $phaseLabel"
        }
        logView.text = state.log.ifBlank { "로그가 없습니다." }

        startButton.isEnabled = !state.active
        startButton.alpha = if (startButton.isEnabled) 1f else 0.45f
        stopButton.isEnabled = state.active
        stopButton.alpha = if (stopButton.isEnabled) 1f else 0.45f
        followupInput.isEnabled = state.active
        sendButton.isEnabled = state.active
        sendButton.alpha = if (sendButton.isEnabled) 1f else 0.45f
        voiceButton.isEnabled = settings.liveMic && mic
        voiceButton.alpha = if (voiceButton.isEnabled) 1f else 0.45f
        goalInput.isEnabled = !state.active
        goalInput.alpha = if (goalInput.isEnabled) 1f else 0.55f
    }

    private fun hasMicPermission(): Boolean =
        checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED

    private fun settingSwitch(
        label: String,
        getter: () -> Boolean,
        setter: (Boolean) -> Unit,
    ): Switch =
        Switch(this).apply {
            text = label
            setTextColor(Color.parseColor("#17140F"))
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 13f)
            setPadding(0, dp(6), 0, dp(2))
            isChecked = getter()
            setOnCheckedChangeListener { _, checked ->
                if (!bindingSettings) setter(checked)
            }
            settingSwitches += this to getter
        }

    private fun openOverlaySettings() {
        runCatching {
            startActivity(
                Intent(
                    Settings.ACTION_MANAGE_OVERLAY_PERMISSION,
                    Uri.parse("package:$packageName"),
                ),
            )
        }.onFailure {
            runCatching { startActivity(Intent(Settings.ACTION_MANAGE_OVERLAY_PERMISSION)) }
        }
    }

    private fun sectionTitle(text: String): TextView =
        TextView(this).apply {
            this.text = text
            setTextColor(Color.parseColor("#6A6157"))
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 11f)
            typeface = Typeface.DEFAULT_BOLD
            setPadding(0, 0, 0, dp(8))
        }

    private fun bodyText(): TextView =
        TextView(this).apply {
            setTextColor(Color.parseColor("#17140F"))
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 13f)
            setLineSpacing(0f, 1.15f)
        }

    private fun note(text: String): TextView =
        TextView(this).apply {
            this.text = text
            setTextColor(Color.parseColor("#6A6157"))
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 11f)
            setLineSpacing(0f, 1.2f)
            setPadding(0, dp(8), 0, 0)
        }

    private fun card(): LinearLayout =
        LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(16), dp(16), dp(16), dp(16))
            background = roundRect(0xFFFFFFFF.toInt(), 20f, 0xFFEAE6DF.toInt())
            layoutParams =
                LinearLayout.LayoutParams(
                    LinearLayout.LayoutParams.MATCH_PARENT,
                    LinearLayout.LayoutParams.WRAP_CONTENT,
                ).apply { bottomMargin = dp(12) }
        }

    private fun row(): LinearLayout =
        LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
        }

    private fun actionButton(
        label: String,
        backgroundHex: String,
        textColor: Int,
    ): Button =
        Button(this).apply {
            text = label
            isAllCaps = false
            setTextColor(textColor)
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 12.5f)
            typeface = Typeface.DEFAULT_BOLD
            background = roundRect(Color.parseColor(backgroundHex), 12f, Color.parseColor(backgroundHex))
            setPadding(dp(6), 0, dp(6), 0)
            minHeight = dp(42)
            stateListAnimator = null
        }

    private fun rowWeight(
        weight: Float,
        end: Int = 0,
    ): LinearLayout.LayoutParams =
        LinearLayout.LayoutParams(0, dp(42), weight).apply {
            marginEnd = dp(end)
        }

    private fun fullWidth(height: Int): LinearLayout.LayoutParams =
        LinearLayout.LayoutParams(
            LinearLayout.LayoutParams.MATCH_PARENT,
            height,
        )

    private fun roundRect(
        fill: Int,
        radiusDp: Float,
        stroke: Int,
    ): GradientDrawable =
        GradientDrawable().apply {
            setColor(fill)
            cornerRadius = dp(radiusDp.roundToInt()).toFloat()
            setStroke(dp(1).coerceAtLeast(1), stroke)
        }

    private fun dp(value: Int): Int = (value * resources.displayMetrics.density).roundToInt()

    companion object {
        const val EXTRA_OPEN_SETTINGS = "open_settings"
        private const val MIC_REQUEST_CODE = 7301
        private const val VOICE_REQUEST_CODE = 7302
    }
}
