package com.eightdrops.app

import android.Manifest
import android.app.NotificationChannel
import android.app.NotificationManager
import android.content.Context
import android.content.pm.PackageManager
import android.os.Build
import android.os.Bundle
import android.os.SystemClock
import androidx.activity.ComponentActivity
import androidx.activity.compose.BackHandler
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.compose.setContent
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.NavigationBar
import androidx.compose.material3.NavigationBarItem
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.core.app.NotificationCompat
import androidx.core.content.ContextCompat
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject

val Red = Color(0xFFB3122E)
val Green = Color(0xFF1F7A4D)
val LightGreen = Color(0xFFE7F4EC)
val Tint = Color(0xFFFBECEE)
val Amber = Color(0xFF9A6200)
val AmberTint = Color(0xFFFFF4DE)
val Muted = Color(0xFF5A5F67)
val Page = Color(0xFFF6F6F8)

data class LogLine(val who: String, val text: String)

/** All screen state. Written on the main thread only. */
class AppState {
    val log = mutableStateListOf<LogLine>()
    private val partial = mutableMapOf<String, Int>()
    var status by mutableStateOf("Ready")
    var latency by mutableStateOf("")
    var inCall by mutableStateOf(false)
    var inDonorCall by mutableStateOf(false)
    var confirmPhrase by mutableStateOf<String?>(null)
    var confirmInfo by mutableStateOf("")
    var confirmDone by mutableStateOf(false)
    var confirmUntil by mutableStateOf(0L)
    var requests by mutableStateOf(JSONArray())
    var detail by mutableStateOf<JSONObject?>(null)
    var network by mutableStateOf(JSONArray())
    var me by mutableStateOf<JSONObject?>(null)
    var invites by mutableStateOf(JSONArray())
    var profile by mutableStateOf(JSONObject())
    var online by mutableStateOf(true)
    var message by mutableStateOf("")

    fun add(who: String, text: String) {
        log.add(LogLine(who, text))
        if (log.size > 300) log.removeAt(0)
        partial.clear()
    }

    fun caption(key: String, who: String, text: String, finished: Boolean) {
        val idx = partial[key]
        if (idx != null && idx < log.size && log[idx].who == who) {
            log[idx] = LogLine(who, if (finished) text else log[idx].text + text)
        } else {
            log.add(LogLine(who, text))
            if (!finished) partial[key] = log.size - 1
        }
        if (finished) partial.remove(key)
    }
}

class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        Api.load(this)
        setContent {
            MaterialTheme(colorScheme = lightColorScheme(primary = Red, secondary = Green, background = Page)) {
                Root()
            }
        }
    }
}

fun notifyUser(ctx: Context, id: Int, title: String, text: String) {
    val nm = ctx.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
    nm.createNotificationChannel(NotificationChannel("updates", "Request updates", NotificationManager.IMPORTANCE_DEFAULT))
    if (Build.VERSION.SDK_INT >= 33 &&
        ContextCompat.checkSelfPermission(ctx, Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) return
    val n = NotificationCompat.Builder(ctx, "updates")
        .setSmallIcon(R.mipmap.ic_launcher)
        .setContentTitle(title)
        .setContentText(text)
        .setAutoCancel(true)
        .build()
    nm.notify(id, n)
}

@Composable
fun Root() {
    val context = LocalContext.current
    val activity = context as ComponentActivity
    val app = remember { AppState() }
    val scope = rememberCoroutineScope()
    var onboarded by remember { mutableStateOf(Api.onboarded) }
    var tab by remember { mutableStateOf(0) }
    var selectedRid by remember { mutableStateOf<String?>(null) }
    var voice by remember { mutableStateOf<VoiceClient?>(null) }
    var donorVoice by remember { mutableStateOf<VoiceClient?>(null) }
    var pending by remember { mutableStateOf<(() -> Unit)?>(null) }
    val lastStates = remember { mutableMapOf<String, String>() }

    val micPermission = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
        if (granted) pending?.invoke() else app.message = "Microphone permission is needed for voice calls."
        pending = null
    }
    val notifPermission = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { }

    fun withMic(action: () -> Unit) {
        if (ContextCompat.checkSelfPermission(context, Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED) action()
        else { pending = action; micPermission.launch(Manifest.permission.RECORD_AUDIO) }
    }

    fun refreshDetail() {
        val rid = selectedRid ?: return
        scope.launch {
            val d = withContext(Dispatchers.IO) { try { JSONObject(Api.get("/requests/${Api.enc(rid)}")) } catch (e: Exception) { null } }
            if (d != null && d.optString("status") == "ok") app.detail = d
        }
    }

    fun handle(m: JSONObject, donor: Boolean) {
        val me = if (donor) "Donor (you)" else "You"
        val agent = if (donor) "8Drops → donor" else "8Drops"
        when (m.optString("type")) {
            "open" -> app.status = if (donor) "Donor call" else "On call"
            "user_caption" -> app.caption(if (donor) "du" else "u", me, m.optString("text"), m.optBoolean("finished"))
            "agent_caption" -> app.caption(if (donor) "da" else "a", agent, m.optString("text"), m.optBoolean("finished"))
            "latency" -> app.latency = "${m.optInt("ms")} ms"
            "tool_result" -> refreshDetail()
            "confirm_needed" -> {
                app.confirmPhrase = m.optString("phrase")
                app.confirmInfo = ""
                app.confirmDone = false
                app.confirmUntil = SystemClock.elapsedRealtime() + m.optInt("expires_in_seconds", 90) * 1000L
                voice?.confirmPending = true
            }
            "confirm_result" -> {
                val heard = m.optString("heard")
                when (m.optString("status")) {
                    "confirmed" -> { app.confirmDone = true; app.confirmInfo = "Approved · heard \"$heard\""; voice?.confirmPending = false }
                    "cancelled" -> { app.confirmInfo = "Cancelled. Nothing was done."; app.confirmPhrase = null; voice?.confirmPending = false }
                    else -> app.confirmInfo = "Not accepted (${m.optString("reason")}) · heard \"$heard\""
                }
            }
            "error" -> app.add("•", "Error: ${m.optString("message")}")
        }
    }

    fun startCall() = withMic {
        if (donorVoice != null) { app.message = "End the donor call first."; return@withMic }
        val id = "call-" + System.currentTimeMillis().toString(36)
        val lang = app.profile.optString("language")
        val v = VoiceClient(context,
            onEvent = { m -> activity.runOnUiThread { handle(m, false) } },
            onClosed = { why -> activity.runOnUiThread { app.inCall = false; app.status = "Ready"; voice = null; if (why.startsWith("Connection")) app.message = why } })
        voice = v
        app.inCall = true
        app.status = "Connecting…"
        tab = 1
        v.start(Api.wsUrl("/ws/$id?user=${Api.enc(Api.user)}&lang=${Api.enc(lang)}"))
    }

    fun startDonorCall(appointmentId: String) = withMic {
        if (voice != null) { app.message = "End your 8Drops call first."; return@withMic }
        val id = "dcall-" + System.currentTimeMillis().toString(36)
        val v = VoiceClient(context,
            onEvent = { m -> activity.runOnUiThread { handle(m, true) } },
            onClosed = { _ -> activity.runOnUiThread { app.inDonorCall = false; app.status = "Ready"; donorVoice = null } })
        donorVoice = v
        app.inDonorCall = true
        app.status = "Connecting…"
        tab = 1
        v.start(Api.wsUrl("/ws/donor/$id?appointment=${Api.enc(appointmentId)}"))
    }

    fun post(path: String, body: JSONObject? = null, after: (String) -> Unit = {}) {
        scope.launch {
            val r = withContext(Dispatchers.IO) { try { Api.post(path, body) } catch (e: Exception) { "" } }
            after(r)
        }
    }

    // Live updates: poll the server every 3 seconds and notify on status changes.
    LaunchedEffect(onboarded) {
        if (!onboarded) return@LaunchedEffect
        try { app.profile = withContext(Dispatchers.IO) { JSONObject(Api.get("/profile")) } } catch (e: Exception) { }
        var tick = 0
        while (true) {
            val data = withContext(Dispatchers.IO) {
                try {
                    val reqs = JSONArray(Api.get("/requests"))
                    val me = JSONObject(Api.get("/me/donor"))
                    val inv = JSONArray(Api.get("/donor/invitations"))
                    val net = if (tick % 5 == 0) JSONArray(Api.get("/network")) else null
                    arrayOf<Any?>(reqs, me, inv, net)
                } catch (e: Exception) { null }
            }
            if (data == null) {
                app.online = false
            } else {
                app.online = true
                val reqs = data[0] as JSONArray
                app.requests = reqs
                app.me = data[1] as JSONObject
                app.invites = data[2] as JSONArray
                (data[3] as JSONArray?)?.let { app.network = it }
                for (i in 0 until reqs.length()) {
                    val r = reqs.getJSONObject(i)
                    val id = r.optString("id")
                    val st = r.optString("state")
                    val before = lastStates[id]
                    if (before != null && before != st) {
                        notifyUser(context, id.hashCode(), "8Drops · ${r.optString("group")} ${r.optString("component")}",
                            "Status: ${stateLabel(st, 0)} · ${r.optInt("covered")} of ${r.optInt("prescribed")} allocated")
                    }
                    lastStates[id] = st
                }
                val myInv = (data[1] as JSONObject).optJSONArray("invitations")
                if (myInv != null && myInv.length() > 0 && lastStates["__inv"] != myInv.length().toString()) {
                    notifyUser(context, 8, "Someone needs your blood group", "Open 8Drops to answer.")
                }
                lastStates["__inv"] = (myInv?.length() ?: 0).toString()
                refreshDetail()
            }
            tick++
            delay(3000)
        }
    }

    if (!onboarded) {
        OnboardingScreen(onDone = { name, phone, city, language, server ->
            Api.base = server.trim().ifEmpty { Api.base }
            Api.save(context)
            post("/profile", JSONObject().put("name", name).put("phone", phone).put("city", city).put("language", language)) {
                activity.runOnUiThread {
                    Api.onboarded = true
                    Api.save(context)
                    onboarded = true
                    if (Build.VERSION.SDK_INT >= 33) notifPermission.launch(Manifest.permission.POST_NOTIFICATIONS)
                }
            }
        }, testServer = { url, done ->
            scope.launch {
                val ok = withContext(Dispatchers.IO) { Api.ping(url) }
                done(ok)
            }
        })
        return
    }

    BackHandler(enabled = selectedRid != null || tab != 0) {
        if (selectedRid != null) { selectedRid = null; app.detail = null } else tab = 0
    }

    Scaffold(bottomBar = {
        NavigationBar {
            listOf("🏠" to "Home", "🎙" to "Talk", "📋" to "Requests", "🩸" to "Donate", "👤" to "Profile")
                .forEachIndexed { i, (icon, label) ->
                    NavigationBarItem(selected = tab == i, onClick = { tab = i; if (i != 2) selectedRid = null },
                        icon = { Text(icon) }, label = { Text(label) })
                }
        }
    }) { padding ->
        Box(Modifier.fillMaxSize().padding(padding)) {
            when (tab) {
                0 -> HomeScreen(app, onTalk = { startCall() }, onOpen = { rid -> selectedRid = rid; tab = 2; refreshDetail() })
                1 -> TalkScreen(app, onStart = { startCall() }, onEnd = { voice?.stop(); donorVoice?.stop() },
                    onSend = { t -> voice?.sendText(t); app.add("You (typed)", t) })
                2 -> if (selectedRid == null) RequestsScreen(app, onOpen = { rid -> selectedRid = rid; app.detail = null; refreshDetail() })
                     else RequestDetailScreen(app, onBack = { selectedRid = null; app.detail = null },
                        onCancel = { rid -> post("/requests/${Api.enc(rid)}/cancel") { activity.runOnUiThread { refreshDetail() } } })
                3 -> DonateScreen(app, onAnswer = { startDonorCall(it) },
                    onReply = { apt, will, share -> post("/donor/reply/$apt?will_donate=$will&share_contact=$share") })
                4 -> ProfileScreen(app, onSave = { body ->
                    post("/profile", body) { r -> activity.runOnUiThread {
                        try { app.profile = JSONObject(r); app.message = app.profile.optString("warning").ifEmpty { "Saved" } } catch (e: Exception) { app.message = "Could not save" }
                    } }
                }, onServer = { url -> Api.base = url.trim(); Api.save(context); app.message = "Server saved" },
                    onReset = { post("/demo/reset") { activity.runOnUiThread {
                        Api.newUser(); Api.onboarded = false; Api.save(context); onboarded = false; tab = 0
                    } } })
            }
        }
    }
}

fun stateLabel(state: String, held: Int): String = when {
    held > 0 && state in listOf("active", "reopened", "partially_covered") -> "Units blocked · approve"
    state == "active" -> "Searching"
    state == "partially_covered" -> "Partly covered"
    state == "fully_covered" -> "Fully covered"
    state == "reopened" -> "Needs more"
    state == "escalated" -> "Escalated"
    state == "cancelled" -> "Cancelled"
    state == "accepted_closed" -> "Completed"
    else -> state.replace('_', ' ')
}
