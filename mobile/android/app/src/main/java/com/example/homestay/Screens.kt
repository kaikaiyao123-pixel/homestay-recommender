package com.example.homestay

import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.launch
import kotlinx.serialization.json.*

/** 登录/注册：成功后 JWT 存 Keystore，失败显示服务端 detail。 */
@Composable
fun AuthScreen(onDone: () -> Unit) {
    var name by remember { mutableStateOf("") }
    var pwd by remember { mutableStateOf("") }
    var mode by remember { mutableStateOf("login") }
    var error by remember { mutableStateOf("") }
    val scope = rememberCoroutineScope()
    Column(Modifier.padding(20.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
        Text("民宿房源智能推荐", style = MaterialTheme.typography.headlineMedium)
        SegmentedControl(mode, onMode = { mode = it })
        OutlinedTextField(name, { name = it }, label = { Text("用户名") }, singleLine = true)
        OutlinedTextField(pwd, { pwd = it }, label = { Text("密码") },
            singleLine = true, visualTransformation = PasswordVisualTransformation())
        if (error.isNotEmpty()) Text(error, color = MaterialTheme.colorScheme.error)
        Button(onClick = {
            scope.launch {
                try {
                    val path = if (mode == "login") Api.Path.LOGIN else Api.Path.REGISTER
                    val body = buildJsonObject { put("username", name); put("password", pwd) }
                    val d = Api.post(path, body).jsonObject
                    TokenStore.set(d["access_token"]?.jsonPrimitive?.content.orEmpty())
                    error = ""; onDone()
                } catch (e: Exception) { error = Api.errorMessage(e) }
            }
        }, modifier = Modifier.fillMaxWidth()) { Text(if (mode == "login") "登录" else "注册") }
    }
}

@Composable
private fun SegmentedControl(mode: String, onMode: (String) -> Unit) {
    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        listOf("login" to "登录", "register" to "注册").forEach { (key, label) ->
            FilterChip(selected = mode == key, onClick = { onMode(key) }, label = { Text(label) })
        }
    }
}

/** 推荐：调 /api/recommend，展示标题/价格/理由，点卡片进详情 WebView。 */
@Composable
fun RecommendScreen(onOpen: (String) -> Unit) {
    var items by remember { mutableStateOf(listOf<JsonObject>()) }
    var error by remember { mutableStateOf("") }
    LaunchedEffect(Unit) {
        try {
            val body = buildJsonObject {
                put("preference", buildJsonObject {
                    put("destination", ""); put("max_price", 2000); put("tags", buildJsonArray { })
                })
                put("limit", 20); put("client_id", "native")
            }
            val arr = Api.post(Api.Path.RECOMMEND, body) as? JsonArray ?: JsonArray(emptyList())
            items = arr.mapNotNull { it as? JsonObject }
        } catch (e: Exception) { error = Api.errorMessage(e) }
    }
    Column(Modifier.padding(16.dp)) {
        Text("为你推荐", style = MaterialTheme.typography.titleLarge)
        if (error.isNotEmpty()) Text(error, color = MaterialTheme.colorScheme.error)
        LazyColumn(verticalArrangement = Arrangement.spacedBy(10.dp)) {
            items(items) { rec ->
                val l = rec["listing"]?.jsonObject ?: rec
                val title = l["title"]?.jsonPrimitive?.content.orEmpty()
                val price = l["price_per_night"]?.jsonPrimitive?.content.orEmpty()
                val reason = rec["reason"]?.jsonPrimitive?.content.orEmpty()
                Card(onClick = { onOpen(l["id"]?.jsonPrimitive?.content.orEmpty()) },
                    modifier = Modifier.fillMaxWidth()) {
                    Column(Modifier.padding(14.dp)) {
                        Text(title, style = MaterialTheme.typography.titleMedium)
                        Text("¥$price/晚 · $reason", style = MaterialTheme.typography.bodySmall)
                    }
                }
            }
        }
    }
}

/** 订单：状态徽章 + 代办动作（与 Web 同一状态机），详情深链可跳收银台。 */
@Composable
fun OrdersScreen(onPay: (String) -> Unit) {
    var items by remember { mutableStateOf(listOf<JsonObject>()) }
    var error by remember { mutableStateOf("") }
    val scope = rememberCoroutineScope()
    suspend fun load() {
        try { val arr = Api.get(Api.Path.ORDERS) as? JsonArray ?: JsonArray(emptyList())
            items = arr.mapNotNull { it as? JsonObject }
        } catch (e: Exception) { error = Api.errorMessage(e) }
    }
    LaunchedEffect(Unit) { load() }
    Column(Modifier.padding(16.dp)) {
        Text("我的订单", style = MaterialTheme.typography.titleLarge)
        if (error.isNotEmpty()) Text(error, color = MaterialTheme.colorScheme.error)
        LazyColumn(verticalArrangement = Arrangement.spacedBy(10.dp)) {
            items(items) { o ->
                val status = o["status"]?.jsonPrimitive?.content.orEmpty()
                val no = o["payment_no"]?.jsonPrimitive?.content.orEmpty()
                val title = o["title"]?.jsonPrimitive?.content.orEmpty()
                Card(modifier = Modifier.fillMaxWidth()) {
                    Column(Modifier.padding(14.dp)) {
                        Text("$title · $status", style = MaterialTheme.typography.titleMedium)
                        if (o["can_check_in"]?.jsonPrimitive?.boolean == true)
                            Button(onClick = { scope.launch {
                                try { Api.post(Api.Path.ORDERS + "/" + o["id"]?.jsonPrimitive?.content + "/check-in", buildJsonObject { }); load() }
                                catch (e: Exception) { error = Api.errorMessage(e) }
                            } }) { Text("办理入住") }
                        if (o["can_check_out"]?.jsonPrimitive?.boolean == true)
                            Button(onClick = { scope.launch {
                                try { Api.post(Api.Path.ORDERS + "/" + o["id"]?.jsonPrimitive?.content + "/check-out", buildJsonObject { }); load() }
                                catch (e: Exception) { error = Api.errorMessage(e) }
                            } }) { Text("办理退房") }
                        if (no.isNotEmpty()) TextButton(onClick = { onPay(no) }) { Text("去支付") }
                    }
                }
            }
        }
    }
}

/** 即时通讯：原生 WS 帧驱动，消息一律 Text 渲染。 */
@Composable
fun ImScreen(ws: WsClient) {
    var conv by remember { mutableStateOf("") }
    var messages by remember { mutableStateOf(listOf<Pair<String, String>>()) }
    var text by remember { mutableStateOf("") }
    val scope = rememberCoroutineScope()
    LaunchedEffect(Unit) {
        try {
            val d = Api.post(Api.Path.IM_TICKET, buildJsonObject { }).jsonObject
            val c = d["conversation"]?.jsonObject
            conv = c?.get("id")?.jsonPrimitive?.content.orEmpty()
            ws.connect()
            if (conv.isNotEmpty()) ws.subscribe(conv)
        } catch (e: Exception) { /* 离线：允许下次重试 */ }
    }
    LaunchedEffect(Unit) {
        ws.incoming.collect { raw ->
            runCatching {
                val f = Api.json.parseToJsonElement(raw).jsonObject
                if (f["type"]?.jsonPrimitive?.content == "message") {
                    val m = f["message"]?.jsonObject ?: return@runCatching
                    val type = m["sender_type"]?.jsonPrimitive?.content.orEmpty()
                    val content = m["content"]?.jsonPrimitive?.content.orEmpty()
                    messages = messages + (type to content)
                }
            }
        }
    }
    Column(Modifier.padding(16.dp)) {
        Text("人工客服", style = MaterialTheme.typography.titleLarge)
        LazyColumn(Modifier.weight(1f)) {
            items(messages) { (who, body) ->
                Text("[$who] $body", modifier = Modifier.padding(4.dp))
            }
        }
        Row {
            OutlinedTextField(text, { text = it }, modifier = Modifier.weight(1f), singleLine = true)
            Button(onClick = { if (text.isNotBlank() && conv.isNotEmpty()) {
                ws.sendSend(conv, text); messages = messages + ("user" to text); text = ""
            } }) { Text("发送") }
        }
    }
}

/** 运营后台：调用现有 /api/admin/*，按角色隐藏写操作（viewer 只读）。 */
@Composable
fun OperationsScreen() {
    var overview by remember { mutableStateOf<JsonObject?>(null) }
    var role by remember { mutableStateOf("user") }
    var error by remember { mutableStateOf("") }
    LaunchedEffect(Unit) {
        try {
            role = Api.get(Api.Path.ME).jsonObject["role"]?.jsonPrimitive?.content.orEmpty()
            overview = Api.get(Api.Path.ADMIN_PREFIX + "overview").jsonObject
        } catch (e: Exception) { error = Api.errorMessage(e) }
    }
    Column(Modifier.padding(16.dp)) {
        Text("运营后台", style = MaterialTheme.typography.titleLarge)
        Text("当前角色：$role", style = MaterialTheme.typography.bodySmall)
        if (error.isNotEmpty()) Text(error, color = MaterialTheme.colorScheme.error)
        overview?.let { ov ->
            val cards = listOf("用户" to "users", "房源" to "online_listings", "订单" to "orders", "营收" to "revenue")
            cards.forEach { (label, key) ->
                Text("$label: ${ov[key]?.jsonPrimitive?.content.orEmpty()}",
                    style = MaterialTheme.typography.bodyLarge, modifier = Modifier.padding(4.dp))
            }
        }
        Text("房源编辑、库存日历、订单代办、用户角色、审计与即时通讯工作台，与 Web 后台共用同一套 /api/admin/* 接口。",
            style = MaterialTheme.typography.bodySmall)
    }
}
