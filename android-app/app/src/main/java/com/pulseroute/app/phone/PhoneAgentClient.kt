package com.pulseroute.app.phone

import android.content.Context
import android.util.Base64
import com.pulseroute.app.NotificationForwarderService
import io.github.colonelpanic8.freefall.skydive.SkydiveDisplay
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.buildJsonArray
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.doubleOrNull
import kotlinx.serialization.json.intOrNull
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.put
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.withTimeout
import java.io.IOException
import java.util.concurrent.TimeUnit

internal data class PhoneAgentRequest(
    val goal: String,
    val step: Int,
    val maxSteps: Int,
    val display: SkydiveDisplay,
    val jpeg: ByteArray?,
    val history: List<PhoneAgentHistoryEntry>,
    val followUps: List<String>,
    val previousReply: String?,
    val effort: String,
    val installedApps: List<String> = emptyList(),
    val uiNodes: List<UiNodeCandidate> = emptyList(),
    val foregroundApp: String = "",
    val plan: List<String> = emptyList(),
    val completed: List<String> = emptyList(),
)

/** HTTP client for PulseRoute's DeepSeek phone-agent backend. */
internal class PhoneAgentClient(
    context: Context,
) {
    private val app = context.applicationContext
    private val json = Json { ignoreUnknownKeys = true }
    private val http =
        OkHttpClient
            .Builder()
            .connectTimeout(8, TimeUnit.SECONDS)
            .readTimeout(75, TimeUnit.SECONDS)
            .writeTimeout(25, TimeUnit.SECONDS)
            .callTimeout(95, TimeUnit.SECONDS)
            .retryOnConnectionFailure(false)
            .build()

    private val baseUrl: String
        get() = NotificationForwarderService.resolveBaseUrl(app)

    suspend fun health(): PhoneAgentHealth =
        withContext(Dispatchers.IO) {
            val request =
                Request
                    .Builder()
                    .url("$baseUrl/api/phone/agent/health")
                    .header("Accept", "application/json")
                    .applyAuthToken()
                    .get()
                    .build()
            try {
                http.newCall(request).execute().use { response ->
                    val text = response.body?.string().orEmpty()
                    if (!response.isSuccessful) {
                        throw PhoneAgentException(errorMessage(response.code, text))
                    }
                    val obj = json.parseToJsonElement(text).jsonObject
                    PhoneAgentHealth(
                        ok = obj.booleanOr("ok") ?: false,
                        provider = obj.stringOr("provider") ?: "deepseek",
                        model = obj.stringOr("model") ?: "",
                        configured = obj.booleanOr("configured") ?: false,
                        error = obj.stringOr("error") ?: "",
                    )
                }
            } catch (error: PhoneAgentException) {
                throw error
            } catch (error: IOException) {
                throw PhoneAgentException("PulseRoute 서버에 연결하지 못했습니다. 서버 주소와 실행 상태를 확인하세요.")
            }
        }

    @Volatile
    private var activeSocket: WebSocket? = null
    @Volatile
    private var pendingReply: CompletableDeferred<String>? = null

    fun openStream() {
        if (activeSocket != null) return
        val wsUrl =
            baseUrl
                .replaceFirst("https://", "wss://")
                .replaceFirst("http://", "ws://") + "/ws/phone/agent"
        val req = Request.Builder().url(wsUrl).applyAuthToken().build()
        activeSocket =
            http.newWebSocket(
                req,
                object : WebSocketListener() {
                    override fun onMessage(
                        webSocket: WebSocket,
                        text: String,
                    ) {
                        pendingReply?.complete(text)
                    }

                    override fun onFailure(
                        webSocket: WebSocket,
                        t: Throwable,
                        response: Response?,
                    ) {
                        pendingReply?.completeExceptionally(IOException(t.message ?: "ws_failed"))
                        if (activeSocket === webSocket) activeSocket = null
                    }

                    override fun onClosed(
                        webSocket: WebSocket,
                        code: Int,
                        reason: String,
                    ) {
                        pendingReply?.completeExceptionally(IOException("ws_closed"))
                        if (activeSocket === webSocket) activeSocket = null
                    }
                },
            )
    }

    fun closeStream() {
        pendingReply?.cancel()
        pendingReply = null
        activeSocket?.close(1000, "done")
        activeSocket = null
    }

    suspend fun plan(request: PhoneAgentRequest): PhoneAgentPlan =
        withContext(Dispatchers.IO) {
            val payloadStr = buildPayload(request).toString()
            val ws = activeSocket
            if (ws != null) {
                val deferred = CompletableDeferred<String>()
                pendingReply = deferred
                if (ws.send(payloadStr)) {
                    val wsText = runCatching { withTimeout(32_000L) { deferred.await() } }.getOrNull()
                    if (wsText != null) {
                        val root = runCatching { json.parseToJsonElement(wsText).jsonObject }.getOrNull()
                        if (root != null && root["plan"] != null) {
                            return@withContext parsePlan(wsText)
                        }
                    }
                }
                pendingReply = null
            }
            val payload = payloadStr.toRequestBody(JSON_MEDIA)
            val callRequest =
                Request
                    .Builder()
                    .url("$baseUrl/api/phone/agent/step")
                    .header("Accept", "application/json")
                    .applyAuthToken()
                    .post(payload)
                    .build()
            var lastError: Exception? = null
            for (attempt in 0 until 2) {
                try {
                    val text = execute(callRequest)
                    return@withContext parsePlan(text)
                } catch (error: PhoneAgentException) {
                    throw error
                } catch (error: IOException) {
                    lastError = error
                    if (attempt == 0) delay(650)
                }
            }
            throw PhoneAgentException(
                "하루 서버에 연결하지 못했습니다: ${lastError?.message ?: "네트워크 오류"}",
            )
        }

    private suspend fun execute(request: Request): String =
        suspendCancellableCoroutine { continuation ->
            val call = http.newCall(request)
            continuation.invokeOnCancellation { call.cancel() }
            try {
                call.execute().use { response ->
                    val text = response.body?.string().orEmpty()
                    if (!response.isSuccessful) {
                        continuation.resumeWith(Result.failure(PhoneAgentException(errorMessage(response.code, text))))
                    } else {
                        continuation.resumeWith(Result.success(text))
                    }
                }
            } catch (error: IOException) {
                if (continuation.isActive) continuation.resumeWith(Result.failure(error))
            } catch (error: Exception) {
                if (continuation.isActive) continuation.resumeWith(Result.failure(error))
            }
        }

    private fun buildPayload(request: PhoneAgentRequest): JsonObject =
        buildJsonObject {
            put("goal", request.goal)
            put("step", request.step)
            put("max_steps", request.maxSteps)
            put("effort", request.effort)
            put(
                "screen",
                buildJsonObject {
                    put("width", request.display.width)
                    put("height", request.display.height)
                    put("screen_width", request.display.screenWidth)
                    put("screen_height", request.display.screenHeight)
                    put("mime_type", "image/jpeg")
                    put("image_base64", if (request.jpeg != null) Base64.encodeToString(request.jpeg, Base64.NO_WRAP) else "")
                },
            )
            if (request.foregroundApp.isNotBlank()) {
                put("foreground_app", request.foregroundApp)
            }
            if (request.uiNodes.isNotEmpty()) {
                put(
                    "ui_nodes",
                    buildJsonArray {
                        request.uiNodes.forEach { n ->
                            add(
                                buildJsonObject {
                                    put("id", n.id)
                                    put("label", n.label)
                                    if (n.viewId.isNotEmpty()) put("view_id", n.viewId)
                                    put("clickable", n.clickable)
                                    put("editable", n.editable)
                                    put("scrollable", n.scrollable)
                                    put("x", n.nx)
                                    put("y", n.ny)
                                },
                            )
                        }
                    },
                )
            }
            put(
                "history",
                buildJsonArray {
                    request.history.forEach { entry ->
                        add(
                            buildJsonObject {
                                put("step", entry.step)
                                put("action", entry.action)
                                put("result", entry.result)
                                put("status", entry.status)
                            },
                        )
                    }
                },
            )
            put(
                "follow_ups",
                buildJsonArray {
                    request.followUps.forEach { add(JsonPrimitive(it)) }
                },
            )
            if (request.installedApps.isNotEmpty()) {
                put(
                    "installed_apps",
                    buildJsonArray {
                        request.installedApps.take(120).forEach { add(JsonPrimitive(it)) }
                    },
                )
            }
            request.previousReply?.takeIf { it.isNotBlank() }?.let { put("previous_reply", it) }
            if (request.plan.isNotEmpty()) {
                put(
                    "plan",
                    buildJsonArray { request.plan.take(12).forEach { add(JsonPrimitive(it)) } },
                )
            }
            if (request.completed.isNotEmpty()) {
                put(
                    "completed",
                    buildJsonArray { request.completed.take(12).forEach { add(JsonPrimitive(it)) } },
                )
            }
        }

    private fun Request.Builder.applyAuthToken(): Request.Builder {
        NotificationForwarderService.resolveAuthToken(app)?.let {
            header("Authorization", "Bearer $it")
        }
        return this
    }

    private fun parsePlan(text: String): PhoneAgentPlan {
        val root =
            try {
                json.parseToJsonElement(text).jsonObject
            } catch (_: Exception) {
                throw PhoneAgentException("하루 AI 응답을 해석하지 못했습니다.")
            }
        val plan = root["plan"] as? JsonObject ?: throw PhoneAgentException("하루 AI 응답에 plan이 없습니다.")
        val done = plan.booleanOr("done") ?: false
        val status = plan.stringOr("status").orEmpty()
        val reply = plan.stringOr("reply").orEmpty()
        val goal = plan.stringOr("goal").orEmpty()
        val sentence = plan.stringOr("sentence").orEmpty()
        val sentenceDone = plan.booleanOr("sentence_done") ?: false
        val planSentences =
            (plan["plan"] as? JsonArray)
                ?.mapNotNull { element ->
                    val text =
                        when (element) {
                            is JsonPrimitive -> element.contentOrNull
                            is JsonObject -> element.stringOr("text") ?: element.stringOr("sentence")
                            else -> null
                        }
                    text?.trim()?.takeIf { it.isNotEmpty() }
                }
                .orEmpty()
        val completed =
            (plan["completed"] as? JsonArray)
                ?.mapNotNull { element -> (element as? JsonPrimitive)?.contentOrNull?.trim()?.takeIf { it.isNotEmpty() } }
                .orEmpty()
        val actions =
            (plan["actions"] as? JsonArray)
                ?.mapNotNull { element -> runCatching { parseAction(element as JsonObject) }.getOrNull() }
                .orEmpty()
        return PhoneAgentPlan(
            goal = goal,
            plan = if (planSentences.isNotEmpty()) planSentences else listOfNotNull(sentence.takeIf { it.isNotBlank() }),
            sentence = sentence,
            sentenceDone = sentenceDone,
            completed = completed,
            status = status,
            reply = reply,
            done = done,
            actions = actions,
        )
    }

    suspend fun startTask(taskId: String): Boolean =
        withContext(Dispatchers.IO) {
            if (taskId.isBlank()) return@withContext true
            val request =
                Request
                    .Builder()
                    .url("$baseUrl/api/phone/use/tasks/${java.net.URLEncoder.encode(taskId, "UTF-8")}/start")
                    .header("Accept", "application/json")
                    .applyAuthToken()
                    .post("{}".toRequestBody(JSON_MEDIA))
                    .build()
            runCatching { execute(request) }.isSuccess
        }

    suspend fun submitPhoneResult(
        taskId: String?,
        goal: String,
        source: String,
        status: String,
        outcome: String,
        reply: String,
        summary: String,
        steps: List<PhoneActionStep>,
        plan: List<PhonePlanItem>,
    ): String? =
        withContext(Dispatchers.IO) {
            val payload =
                buildJsonObject {
                    put("task_id", taskId ?: "")
                    put("goal", goal)
                    put("source", source)
                    put("status", status)
                    put("outcome", outcome)
                    put("reply", reply)
                    put("summary", summary)
                    put(
                        "steps",
                        buildJsonArray {
                            steps.forEach { step ->
                                add(
                                    buildJsonObject {
                                        put("number", step.number)
                                        put("kind", step.kind)
                                        put("detail", step.detail)
                                        put("status", step.status)
                                        put("duration_ms", step.durationMs)
                                    },
                                )
                            }
                        },
                    )
                    put(
                        "plan",
                        buildJsonArray {
                            plan.forEach { item ->
                                add(
                                    buildJsonObject {
                                        put("text", item.text)
                                        put("status", item.status.name.lowercase())
                                    },
                                )
                            }
                        },
                    )
                }.toString()
            val url =
                if (!taskId.isNullOrBlank()) {
                    "$baseUrl/api/phone/use/tasks/${java.net.URLEncoder.encode(taskId, "UTF-8")}/result"
                } else {
                    "$baseUrl/api/phone/use/result"
                }
            val request =
                Request
                    .Builder()
                    .url(url)
                    .header("Accept", "application/json")
                    .applyAuthToken()
                    .post(payload.toRequestBody(JSON_MEDIA))
                    .build()
            runCatching {
                val text = execute(request)
                val root = json.parseToJsonElement(text).jsonObject
                root.stringOr("analysis")
                    ?: ((root["message"] as? JsonObject)?.stringOr("content"))
                    ?: ((root["task"] as? JsonObject)?.stringOr("analysis"))
            }.getOrNull()
        }

    private fun parseAction(obj: JsonObject): PhoneAgentAction? {
        val type = obj.stringOr("type")?.lowercase() ?: return null
        fun d(key: String): Float = obj[key].numberOrNull()?.toFloat() ?: error("missing $key")
        return when (type) {
            "tap" -> PhoneAgentAction.Tap(d("x"), d("y"))
            "long_press" -> PhoneAgentAction.LongPress(d("x"), d("y"))
            "swipe" ->
                PhoneAgentAction.Swipe(
                    d("x1"),
                    d("y1"),
                    d("x2"),
                    d("y2"),
                    (obj["duration_ms"].intOrNull() ?: 350).coerceIn(120, 1800),
                )
            "scroll" ->
                PhoneAgentAction.Scroll(
                    obj["x"].numberOrNull()?.toFloat() ?: 500f,
                    obj["y"].numberOrNull()?.toFloat() ?: 500f,
                    obj.stringOr("direction") ?: "down",
                    (obj["amount"].numberOrNull()?.toFloat() ?: 0.5f).coerceIn(0.1f, 1.0f),
                )
            "type" -> PhoneAgentAction.TypeText(obj.stringOr("text").orEmpty(), obj.booleanOr("clear") ?: false)
            "key" -> PhoneAgentAction.Key(obj.stringOr("key") ?: return null)
            "open_app", "launch_app", "launch" -> PhoneAgentAction.OpenApp(obj.stringOr("app") ?: obj.stringOr("name") ?: return null)
            "click_node", "tap_node" -> {
                val id = obj["node_id"].intOrNull() ?: obj["id"].intOrNull() ?: return null
                PhoneAgentAction.ClickNode(id)
            }
            "need_screen", "screenshot" -> PhoneAgentAction.NeedScreen
            "wait" -> PhoneAgentAction.Wait((obj["ms"].intOrNull() ?: 500).toLong().coerceIn(80, 5000))
            "draw" -> {
                val points =
                    (obj["points"] as? JsonArray)
                        ?.mapNotNull { point ->
                            val arr = point as? JsonArray ?: return@mapNotNull null
                            if (arr.size != 2) return@mapNotNull null
                            val x = arr[0].numberOrNull()?.toFloat() ?: return@mapNotNull null
                            val y = arr[1].numberOrNull()?.toFloat() ?: return@mapNotNull null
                            x to y
                        }
                        .orEmpty()
                if (points.isEmpty()) return null
                PhoneAgentAction.Draw(
                    points = points,
                    label = obj.stringOr("label")?.takeIf { it.isNotBlank() },
                    color = obj.stringOr("color") ?: "cyan",
                    size = (obj["size"].numberOrNull()?.toFloat() ?: 5f).coerceIn(1f, 64f),
                )
            }
            "clear_ink" -> PhoneAgentAction.ClearInk
            else -> null
        }
    }

    private fun errorMessage(
        code: Int,
        body: String,
    ): String {
        val detail =
            runCatching {
                val root = json.parseToJsonElement(body).jsonObject
                val raw = root["detail"]
                when (raw) {
                    is JsonPrimitive -> raw.content
                    else -> raw?.toString().orEmpty()
                }
            }.getOrDefault("")
        if (detail.isNotBlank()) return detail.take(260)
        return when (code) {
            503 -> "하루 화면 비서 설정이 서버에 준비되지 않았습니다."
            401 -> "PulseRoute 서버 인증에 실패했습니다."
            404 -> "서버에 화면 제어 API가 없습니다. 서버를 최신 코드로 재시작하세요."
            429 -> "요청 한도에 도달했습니다. 잠시 후 다시 시도하세요."
            else -> "화면 제어 요청 실패 (HTTP $code)"
        }
    }

    private companion object {
        val JSON_MEDIA = "application/json; charset=utf-8".toMediaType()
    }
}

private fun JsonObject.stringOr(key: String): String? =
    (this[key] as? JsonPrimitive)?.takeIf { it.isString }?.content

private fun JsonObject.booleanOr(key: String): Boolean? =
    (this[key] as? JsonPrimitive)?.booleanOrNull

private fun kotlinx.serialization.json.JsonElement?.numberOrNull(): Double? =
    (this as? JsonPrimitive)?.doubleOrNull

private fun kotlinx.serialization.json.JsonElement?.intOrNull(): Int? =
    (this as? JsonPrimitive)?.intOrNull
