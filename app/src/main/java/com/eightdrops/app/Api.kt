package com.eightdrops.app

import android.content.Context
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONObject
import java.net.URLEncoder
import java.util.UUID
import java.util.concurrent.TimeUnit

/** Small blocking HTTP helper. Call it only from a background thread (Dispatchers.IO). */
object Api {
    // Emulator: http://10.0.2.2:5050 reaches the PC. Real phone: http://<PC Wi-Fi IP>:5050
    @Volatile var base = "http://10.0.2.2:5050"
    @Volatile var token = "demo-8drops"
    @Volatile var user = ""
    @Volatile var onboarded = false

    private val http = OkHttpClient.Builder()
        .connectTimeout(5, TimeUnit.SECONDS)
        .readTimeout(15, TimeUnit.SECONDS)
        .build()
    private val jsonType = "application/json".toMediaType()

    fun load(ctx: Context) {
        val p = ctx.getSharedPreferences("8drops", Context.MODE_PRIVATE)
        base = p.getString("base", base) ?: base
        token = p.getString("token", token) ?: token
        user = p.getString("user", "") ?: ""
        onboarded = p.getBoolean("onboarded", false)
        if (user.isEmpty()) { newUser(); save(ctx) }
    }

    fun save(ctx: Context) {
        ctx.getSharedPreferences("8drops", Context.MODE_PRIVATE).edit()
            .putString("base", base).putString("token", token).putString("user", user)
            .putBoolean("onboarded", onboarded).apply()
    }

    fun newUser() { user = "android-" + UUID.randomUUID().toString().take(8) }

    private fun builder(path: String): Request.Builder =
        Request.Builder().url(base.trimEnd('/') + path)
            .header("x-demo-token", token)
            .header("x-session-id", user)

    fun get(path: String): String =
        http.newCall(builder(path).get().build()).execute().use { it.body?.string() ?: "" }

    fun post(path: String, body: JSONObject? = null): String =
        http.newCall(builder(path).post((body?.toString() ?: "{}").toRequestBody(jsonType)).build())
            .execute().use { it.body?.string() ?: "" }

    fun ping(url: String): Boolean = try {
        http.newCall(Request.Builder().url(url.trimEnd('/') + "/config").build()).execute().use { it.isSuccessful }
    } catch (e: Exception) { false }

    fun enc(s: String): String = URLEncoder.encode(s, "UTF-8")

    fun wsUrl(path: String): String {
        val b = base.trimEnd('/').replaceFirst("https://", "wss://").replaceFirst("http://", "ws://")
        val sep = if (path.contains('?')) "&" else "?"
        return b + path + sep + "token=" + enc(token)
    }
}
