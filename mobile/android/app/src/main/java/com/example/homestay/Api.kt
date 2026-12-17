package com.example.homestay

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import java.util.concurrent.TimeUnit

/**
 * 网络层：Bearer 身份、401 统一清理凭证、服务端错误 detail 透传。
 * 所有路径来自 mobile/contract/openapi.json；禁止在页面里手写 URL。
 */
object Api {
    const val BASE: String = BuildConfig.API_BASE   // 空串 = 同源 /api，由 Nginx 反代
    val json = Json { ignoreUnknownKeys = true; coerceInputErrors = true }

    val client = OkHttpClient.Builder()
        .connectTimeout(15, TimeUnit.SECONDS)
        .readTimeout(30, TimeUnit.SECONDS)
        .addInterceptor { chain ->
            val b = chain.request().newBuilder()
                .header("X-Client-Type", "android")
                .header("Accept", "application/json")
            TokenStore.get()?.let { b.header("Authorization", "Bearer $it") }
            chain.proceed(b.build())
        }
        .authenticator { _, response ->
            if (response.code == 401) TokenStore.clear()   // 凭证失效：清 token，界面跳登录
            null
        }
        .build()

    suspend fun get(path: String): JsonElement = call("GET", path, null)
    suspend fun post(path: String, body: JsonObject): JsonElement = call("POST", path, body)
    suspend fun patch(path: String, body: JsonObject): JsonElement = call("PATCH", path, body)
    suspend fun put(path: String, body: JsonObject): JsonElement = call("PUT", path, body)
    suspend fun delete(path: String, body: JsonObject? = null): JsonElement = call("DELETE", path, body)

    private suspend fun call(method: String, path: String, body: JsonObject?): JsonElement =
        withContext(Dispatchers.IO) {
            val req = Request.Builder().url(BASE + path).method(
                method,
                body?.toString()?.toRequestBody("application/json".toMediaType()),
            ).build()
            client.newCall(req).execute().use { resp ->
                val text = resp.body?.string().orEmpty()
                if (!resp.isSuccessful) throw ApiException(resp.code, text)
                if (text.isEmpty()) JsonObject(emptyMap()) else json.parseToJsonElement(text)
            }
        }

    class ApiException(val code: Int, raw: String) : Exception(raw)

    fun errorMessage(e: Exception): String = if (e is ApiException) {
        runCatching { json.parseToJsonElement(e.message.orEmpty()).jsonObject["detail"].toString() }
            .getOrDefault("请求失败 (${e.code})")
    } else e.message ?: "网络异常"

    // 契约路径常量（由 export_mobile_contract.py 导出校验）
    object Path {
        const val CONFIG = "/api/mobile/config"
        const val DEVICE = "/api/mobile/device"
        const val LOGIN = "/api/login"
        const val REGISTER = "/api/register"
        const val ME = "/api/me"
        const val RECOMMEND = "/api/recommend"
        const val LISTINGS = "/api/listings"
        const val MAP_LISTINGS = "/api/map/listings"
        const val BOOKINGS = "/api/bookings"
        const val ORDERS = "/api/orders"
        const val PAYMENT = "/api/payments/{payment_no}"
        const val IM_TICKET = "/api/im/ticket"
        const val IM_CONVERSATIONS = "/api/im/conversations"
        const val ADMIN_PREFIX = "/api/admin/"
        const val WEB_PAY = "/pay.html?payment_no="
        const val WEB_MAP = "/index.html"
        const val WEB_ADMIN = "/admin.html"
    }
}
