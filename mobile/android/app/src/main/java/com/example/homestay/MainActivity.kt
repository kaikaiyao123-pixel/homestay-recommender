package com.example.homestay

import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.navigation.NavType
import androidx.navigation.compose.*
import androidx.navigation.navArgument
import kotlinx.serialization.json.jsonPrimitive

class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        TokenStore.init(applicationContext)
        val ws = WsClient { _, _ -> }
        setContent {
            MaterialTheme {
                val nav = rememberNavController()
                val logged = remember { mutableStateOf(TokenStore.get() != null) }
                LaunchedEffect(intent.data) {
                    when (val target = DeepLinks.parse(intent.data)) {
                        is DeepLinks.Target.Pay -> nav.navigate("pay/${target.paymentNo}")
                        is DeepLinks.Target.Orders -> nav.navigate("orders")
                        is DeepLinks.Target.Listing -> nav.navigate("listing/${target.id}")
                        else -> Unit
                    }
                }
                NavHost(nav, startDestination = if (logged.value) "home" else "auth") {
                    composable("auth") {
                        AuthScreen(onDone = { logged.value = true; nav.navigate("home") {
                            popUpTo("auth") { inclusive = true } } })
                    }
                    composable("home") {
                        Scaffold(bottomBar = { BottomBar(nav) }) { pad ->
                            Box(Modifier.padding(pad)) {
                                when (nav.currentBackStackEntryAsState().value?.destination?.route) {
                                    "recommend" -> RecommendScreen { id -> nav.navigate("listing/$id") }
                                    "orders" -> OrdersScreen { no -> nav.navigate("pay/$no") }
                                    "im" -> ImScreen(ws)
                                    "ops" -> OperationsScreen()
                                    else -> RecommendScreen { id -> nav.navigate("listing/$id") }
                                }
                            }
                        }
                    }
                    composable("listing/{id}") { back ->
                        WebViewScreen(Api.Path.WEB_MAP + "?listing=" +
                            back.arguments?.getString("id").orEmpty())
                    }
                    composable("pay/{no}") { back ->
                        WebViewScreen(Api.Path.WEB_PAY + back.arguments?.getString("no").orEmpty())
                    }
                }
            }
        }
    }
}

@Composable
private fun BottomBar(nav: androidx.navigation.NavHostController) {
    val current = nav.currentBackStackEntryAsState().value?.destination?.route
    NavigationBar {
        listOf("recommend" to "推荐", "orders" to "订单", "im" to "客服", "ops" to "运营").forEach { (route, label) ->
            NavigationBarItem(selected = current == route, onClick = { nav.navigate(route) },
                icon = { Text("·") }, label = { Text(label) })
        }
    }
}
