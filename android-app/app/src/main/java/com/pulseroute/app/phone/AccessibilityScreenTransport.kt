package com.pulseroute.app.phone

import android.util.Base64
import io.github.colonelpanic8.freefall.control.CaptureRejected
import io.github.colonelpanic8.freefall.control.PortalCommand
import io.github.colonelpanic8.freefall.control.PortalCommandFailure
import io.github.colonelpanic8.freefall.control.ScreenTransport
import io.github.colonelpanic8.freefall.skydive.ScreenFrame
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.boolean
import kotlinx.serialization.json.int
import kotlinx.serialization.json.jsonPrimitive

/** Executes normalized phone actions through the accessibility service. */
internal class AccessibilityScreenTransport : ScreenTransport {
    override suspend fun command(command: PortalCommand) {
        val service = PhoneAgentAccessibilityService.instance
            ?: throw PortalCommandFailure("접근성 서비스가 연결되어 있지 않습니다.")
        val params = command.params
        when (command.method) {
            "tap" -> {
                if (!service.runTap(params.int("x"), params.int("y"))) {
                    throw PortalCommandFailure("시스템이 탭을 거부했습니다.")
                }
            }

            "swipe" -> {
                val ok =
                    service.runSwipe(
                        params.int("startX"),
                        params.int("startY"),
                        params.int("endX"),
                        params.int("endY"),
                        params.int("duration").toLong(),
                    )
                if (!ok) throw PortalCommandFailure("시스템이 스와이프를 거부했습니다.")
            }

            "pinch" -> {
                val ok =
                    service.runPinch(
                        params.int("startAX"),
                        params.int("startAY"),
                        params.int("endAX"),
                        params.int("endAY"),
                        params.int("startBX"),
                        params.int("startBY"),
                        params.int("endBX"),
                        params.int("endBY"),
                        params.int("duration").toLong(),
                    )
                if (!ok) throw PortalCommandFailure("시스템이 핀치 제스처를 거부했습니다.")
            }

            "global" -> {
                if (!service.runGlobal(params.int("action"))) {
                    throw PortalCommandFailure("시스템이 전역 동작을 거부했습니다.")
                }
            }

            "keyboard/key" -> {
                val code = params.int("key_code")
                if (!service.runKey(code)) {
                    throw IllegalArgumentException("이 기기에서는 키 코드 $code 입력을 지원하지 않습니다.")
                }
            }

            "keyboard/input" -> {
                val encoded = params.str("base64_text")
                val clear = params["clear"]?.jsonPrimitive?.boolean ?: false
                val text = String(Base64.decode(encoded, Base64.DEFAULT), Charsets.UTF_8)
                if (!service.runInput(text, clear)) {
                    throw IllegalArgumentException("입력창을 찾지 못해 텍스트를 입력할 수 없습니다.")
                }
            }

            else -> throw IllegalArgumentException("지원하지 않는 제어 명령: ${command.method}")
        }
    }

    override suspend fun screenshot(): ByteArray = error("직접 캡처 경로를 사용합니다.")
}

internal suspend fun captureAccessibilityFrame(): ScreenFrame {
    val service = PhoneAgentAccessibilityService.instance ?: throw CaptureRejected(secure = false)
    if (android.os.Build.VERSION.SDK_INT < android.os.Build.VERSION_CODES.R) {
        throw CaptureRejected(secure = false)
    }
    return service.captureFrame()
}

private fun JsonObject.int(key: String): Int = getValue(key).jsonPrimitive.int

private fun JsonObject.str(key: String): String = getValue(key).jsonPrimitive.content
