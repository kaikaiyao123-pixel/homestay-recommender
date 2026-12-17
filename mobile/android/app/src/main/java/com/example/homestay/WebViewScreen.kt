package com.example.homestay

import android.annotation.SuppressLint
import android.webkit.JavascriptInterface
import android.webkit.WebView
import android.webkit.WebViewClient
import androidx.compose.runtime.Composable
import androidx.compose.runtime.remember
import androidx.compose.ui.viewinterop.AndroidView

/**
 * WebView 复用现有页面：地图（腾讯 GL JS）与 Mock 收银台同一套实现，端上不重复造轮子。
 * 原生 JWT 通过 JS 桥注入 WebView 的 localStorage（受应用沙箱保护），让页面走同一鉴权。
 */
@SuppressLint("SetJavaScriptEnabled")
@Composable
fun WebViewScreen(path: String, title: String = "") {
    AndroidView(factory = { ctx ->
        WebView(ctx).apply {
            settings.javaScriptEnabled = true
            settings.domStorageEnabled = true
            settings.loadWithOverviewMode = true
            settings.useWideViewPort = true
            webViewClient = WebViewClient()
            addJavascriptInterface(object {
                @JavascriptInterface
                fun getToken(): String = TokenStore.get().orEmpty()
                @JavascriptInterface
                fun getClientType(): String = "android"
            }, "NativeBridge")
            val token = TokenStore.get().orEmpty()
            val host = "http://" + BuildConfig.WEB_HOST
            val full = if (path.startsWith("http")) path else host + path
            // 先把原生 token 注入同源 localStorage，页面 fetch 包装即带上 Bearer
            evaluateJavascript(
                "localStorage.setItem('homestay_token', '$token');" +
                    "window.__NATIVE_CLIENT__='android'; null"
            ) { loadUrl(full) }
        }
    }, update = { web ->
        if (web.url == null) {
            val token = TokenStore.get().orEmpty()
            val full = "http://" + BuildConfig.WEB_HOST + path
            web.evaluateJavascript("localStorage.setItem('homestay_token', '$token'); null") { web.loadUrl(full) }
        }
    })
}
