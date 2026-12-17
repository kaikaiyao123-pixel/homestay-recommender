package com.example.homestay

import android.net.Uri

/** 深链语义与 Web 对齐：homestay://orders/{id}、pay/{no}、listing/{id}。 */
object DeepLinks {
    const val SCHEME = "homestay"
    fun parse(uri: Uri?): Target? {
        val u = uri ?: return null
        if (u.scheme != SCHEME) return null
        return when (u.host) {
            "orders" -> Target.Orders(u.lastPathSegment.orEmpty())
            "pay" -> Target.Pay(u.lastPathSegment.orEmpty())
            "listing" -> Target.Listing(u.lastPathSegment.orEmpty())
            else -> null
        }
    }
    sealed class Target {
        data class Orders(val id: String) : Target()
        data class Pay(val paymentNo: String) : Target()
        data class Listing(val id: String) : Target()
    }
}
