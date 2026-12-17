package com.example.homestay

import android.content.Context
import androidx.security.crypto.EncryptedSharedPreferences
import androidx.security.crypto.MasterKey

/** JWT 只存在 Keystore 加密的 SharedPreferences，绝不写明文。 */
object TokenStore {
    private const val NAME = "homestay_secure"
    private const val KEY = "jwt"
    @Volatile private var prefs: android.content.SharedPreferences? = null

    fun init(context: Context) {
        if (prefs != null) return
        val masterKey = MasterKey.Builder(context)
            .setKeyScheme(MasterKey.KeyScheme.AES256_GCM).build()
        prefs = EncryptedSharedPreferences.create(
            context, NAME, masterKey,
            EncryptedSharedPreferences.PrefKeyEncryptionScheme.AES256_SIV,
            EncryptedSharedPreferences.PrefValueEncryptionScheme.AES256_GCM,
        )
    }
    fun get(): String? = prefs?.getString(KEY, null)
    fun set(token: String) { prefs?.edit()?.putString(KEY, token)?.apply() }
    fun clear() { prefs?.edit()?.remove(KEY)?.apply() }
}
