package com.example.homestay

import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.SharedFlow
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import java.util.UUID
import java.util.concurrent.TimeUnit

/** 原生 WebSocket：一次性票据握手、帧协议与断线重连由外层调度。 */
class WsClient(
    private val onEvent: (String, String) -> Unit,
) {
    private val frames = MutableSharedFlow<String>(extraBufferCapacity = 64)
    val incoming: SharedFlow<String> = frames
    private var socket: WebSocket? = null
    private var retry = 0
    private var closed = false

    private val client = OkHttpClient.Builder()
        .pingInterval(30, TimeUnit.SECONDS)
        .addInterceptor { chain ->
            val b = chain.request().newBuilder().header("X-Client-Type", "android")
            TokenStore.get()?.let { b.header("Authorization", "Bearer $it") }
            chain.proceed(b.build())
        }.build()

    fun connect() {
        val token = TokenStore.get() ?: return
        val req = Request.Builder().header("Authorization", "Bearer $token")
            .url(Api.BASE + "/api/im/ticket").post(okhttp3.RequestBody.create(null, byteArrayOf())).build()
        client.newCall(req).enqueue(object : okhttp3.Callback {
            override fun onFailure(call: okhttp3.Call, e: java.io.IOException) = scheduleReconnect()
            override fun onResponse(call: okhttp3.Call, response: Response) {
                response.use {
                    if (!it.isSuccessful) { scheduleReconnect(); return }
                    val ticket = Api.json.parseToJsonElement(it.body?.string().orEmpty())
                        .jsonObject["ticket"]?.jsonPrimitive?.content ?: return
                    val url = Api.BASE + "/api/im/ws?ticket=$ticket"
                    val wsReq = Request.Builder().url(
                        if (Api.BASE.startsWith("http")) Api.BASE.replace("http", "ws") + "/api/im/ws?ticket=$ticket"
                        else "ws://" + currentHost() + url
                    ).build()
                    socket = client.newWebSocket(wsReq, listener)
                }
            }
        })
    }

    private fun currentHost(): String = "localhost:8080"   // 构建时可替换为部署域名

    private val listener = object : WebSocketListener() {
        override fun onOpen(webSocket: WebSocket, response: Response) { retry = 0 }
        override fun onMessage(webSocket: WebSocket, text: String) {
            frames.tryEmit(text)
            runCatching {
                val obj = Api.json.parseToJsonElement(text).jsonObject
                val type = obj["type"]?.jsonPrimitive?.content.orEmpty()
                onEvent(type, text)
            }
        }
        override fun onClosed(webSocket: WebSocket, code: Int, reason: String) = scheduleReconnect()
        override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) = scheduleReconnect()
    }

    fun sendSend(conv: String, text: String) = send(
        "send", "conversation_id" to conv, "client_msg_id" to clientMsgId(), "content" to text
    )
    fun sendTyping(conv: String) = send("typing", "conversation_id" to conv)
    fun sendRead(conv: String, lastId: Long) = send(
        "read", "conversation_id" to conv, "last_id" to lastId.toString()
    )
    fun subscribe(conv: String) = send("subscribe", "conversation_id" to conv)
    fun ping() = send("ping")

    private fun send(type: String, vararg pairs: Pair<String, String>) {
        val body = buildMap { put("type", type); pairs.forEach { put(it.first, it.second) } }
        val text = Api.json.stringify(kotlinx.serialization.serializer(), body)
        socket?.send(text)
    }

    private fun clientMsgId() = "a-" + System.currentTimeMillis().toString(36) + "-" + UUID.randomUUID().toString().take(7)

    private fun scheduleReconnect() {
        if (closed) return
        retry += 1
        val delay = minOf(30_000L, 1000L * (1L shl minOf(retry, 5)))
        java.util.Timer().schedule(object : java.util.TimerTask() { override fun run() { connect() } }, delay)
    }

    fun close() { closed = true; socket?.close(1000, "bye") }
}
