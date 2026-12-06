package com.eightdrops.app

import android.Manifest
import android.content.pm.PackageManager
import android.os.Bundle
import android.os.SystemClock
import androidx.activity.ComponentActivity
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.compose.setContent
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Surface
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
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.core.content.ContextCompat
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject

private val Red = Color(0xFFB3122E)
private val Green = Color(0xFF1F7A4D)
private val LightGreen = Color(0xFFE7F4EC)
private val Tint = Color(0xFFFBECEE)
private val Muted = Color(0xFF5A5F67)

data class LogLine(val who: String, val text: String)

/** All screen state. Written on the main thread only. */
class AppState {
    val log = mutableStateListOf<LogLine>()
    private val partial = mutableMapOf<String, Int>()
    var status by mutableStateOf("Not in a call")
    var latency by mutableStateOf("–")
    var inCall by mutableStateOf(false)
    var inDonorCall by mutableStateOf(false)
    var confirmPhrase by mutableStateOf<String?>(null)
    var confirmInfo by mutableStateOf("")
    var confirmDone by mutableStateOf(false)
    var confirmUntil by mutableStateOf(0L)
    var state by mutableStateOf<JSONObject?>(null)
    var invites by mutableStateOf(JSONArray())
    var donorView by mutableStateOf<JSONObject?>(null)
    var message by mutableStateOf("")

    fun add(who: String, text: String) {
        log.add(LogLine(who, text))
        if (log.size > 200) log.removeAt(0)
        partial.clear()
    }

    /** Partial caption pieces are appended; the finished event replaces them with the full text. */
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
        val prefs = getSharedPreferences("8drops", MODE_PRIVATE)
        Api.base = prefs.getString("base", Api.base) ?: Api.base
        Api.token = prefs.getString("token", Api.token) ?: Api.token
        Api.user = prefs.getString("user", Api.user) ?: Api.user
        setContent {
            MaterialTheme(colorScheme = lightColorScheme(primary = Red, secondary = Green)) {
                Surface(modifier = Modifier.fillMaxSize()) { App() }
            }
        }
    }
}

@Composable
fun App() {
    val context = LocalContext.current
    val app = remember { AppState() }
    val scope = rememberCoroutineScope()
    var tab by remember { mutableStateOf(0) }
    var donorId by remember { mutableStateOf("D-001") }
    var voice by remember { mutableStateOf<VoiceClient?>(null) }
    var donorVoice by remember { mutableStateOf<VoiceClient?>(null) }
    var pendingAction by remember { mutableStateOf<(() -> Unit)?>(null) }

    val micPermission = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
        if (granted) pendingAction?.invoke() else app.message = "Microphone permission is needed for voice calls."
        pendingAction = null
    }

    fun withMic(action: () -> Unit) {
        if (ContextCompat.checkSelfPermission(context, Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED) {
            action()
        } else {
            pendingAction = action
            micPermission.launch(Manifest.permission.RECORD_AUDIO)
        }
    }

    fun handle(m: JSONObject, donor: Boolean) {
        val me = if (donor) "Donor (you)" else "You"
        val agent = if (donor) "8Drops → donor" else "8Drops"
        when (m.optString("type")) {
            "open" -> app.status = if (donor) "Donor call in progress" else "In call with 8Drops"
            "user_caption" -> app.caption(if (donor) "du" else "u", me, m.optString("text"), m.optBoolean("finished"))
            "agent_caption" -> app.caption(if (donor) "da" else "a", agent, m.optString("text"), m.optBoolean("finished"))
            "interrupted" -> app.add("•", "interrupted (barge-in)")
            "latency" -> app.latency = "${m.optInt("ms")} ms"
            "tool_call" -> app.add("•", "→ ${m.optString("name")}")
            "tool_result" -> {
                val r = m.optJSONObject("response")
                val ok = r?.optString("status") == "ok"
                app.add("•", "← ${m.optString("name")} ${if (ok) "✓" else "✗ " + (r?.optString("error_code") ?: "")}")
            }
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
                    "confirmed" -> { app.confirmDone = true; app.confirmInfo = "✓ Approved · heard \"$heard\""; voice?.confirmPending = false }
                    "cancelled" -> { app.confirmInfo = "Cancelled: nothing was done"; app.confirmPhrase = null; voice?.confirmPending = false }
                    else -> app.confirmInfo = "✗ ${m.optString("reason")} · heard \"$heard\""
                }
            }
            "error" -> app.add("•", "Error: ${m.optString("message")}")
        }
    }

    fun startCall() = withMic {
        if (donorVoice != null) { app.message = "End the donor call first."; return@withMic }
        val id = "call-" + System.currentTimeMillis().toString(36)
        val v = VoiceClient(context,
            onEvent = { m -> (context as ComponentActivity).runOnUiThread { handle(m, false) } },
            onClosed = { why -> (context as ComponentActivity).runOnUiThread { app.inCall = false; app.status = why; voice = null } })
        voice = v
        app.inCall = true
        app.status = "Connecting…"
        v.start(Api.wsUrl("/ws/$id?user=${Api.enc(Api.user)}"))
    }

    fun startDonorCall(appointmentId: String) = withMic {
        if (voice != null) { app.message = "End your 8Drops call first (or answer on another device)."; return@withMic }
        val id = "dcall-" + System.currentTimeMillis().toString(36)
        val v = VoiceClient(context,
            onEvent = { m -> (context as ComponentActivity).runOnUiThread { handle(m, true) } },
            onClosed = { why -> (context as ComponentActivity).runOnUiThread { app.inDonorCall = false; app.status = why; donorVoice = null } })
        donorVoice = v
        app.inDonorCall = true
        app.status = "Connecting donor call…"
        tab = 0
        v.start(Api.wsUrl("/ws/donor/$id?appointment=${Api.enc(appointmentId)}"))
    }

    fun post(path: String, body: JSONObject? = null) {
        scope.launch {
            val r = withContext(Dispatchers.IO) { try { Api.post(path, body) } catch (e: Exception) { "Error: ${e.message}" } }
            app.message = r.take(300)
        }
    }

    // Poll the server every 2 seconds.
    LaunchedEffect(Unit) {
        while (true) {
            val result = withContext(Dispatchers.IO) {
                try {
                    Triple(JSONObject(Api.get("/state")), JSONArray(Api.get("/donor/invitations")),
                        JSONObject(Api.get("/donor/${Api.enc(donorId)}")))
                } catch (e: Exception) { null }
            }
            if (result != null) {
                app.state = result.first
                app.invites = result.second
                app.donorView = result.third
                val lat = result.first.optJSONObject("latency_ms")
                if (lat != null && !lat.isNull("median")) app.latency = "${lat.optInt("last")} ms (median ${lat.optInt("median")})"
            } else if (app.message.isEmpty()) {
                app.message = "Cannot reach the server at ${Api.base}. Check Settings."
            }
            delay(2000)
        }
    }

    Column(Modifier.fillMaxSize().padding(12.dp)) {
        Row(verticalAlignment = androidx.compose.ui.Alignment.CenterVertically) {
            Text("8", color = Red, fontSize = 24.sp, fontWeight = FontWeight.Bold)
            Text("Drops", fontSize = 24.sp, fontWeight = FontWeight.Bold)
            Spacer(Modifier.padding(6.dp))
            Text("${app.status} · ${app.latency}", color = Muted, fontSize = 12.sp)
        }
        Text("Prototype · synthetic data only", color = Red, fontSize = 11.sp)
        Row(Modifier.fillMaxWidth().padding(vertical = 6.dp), horizontalArrangement = Arrangement.spacedBy(4.dp)) {
            listOf("Talk", "Status", "Donor", "Settings").forEachIndexed { i, label ->
                if (tab == i) Button(onClick = { tab = i }) { Text(label, fontSize = 12.sp) }
                else OutlinedButton(onClick = { tab = i }) { Text(label, fontSize = 12.sp) }
            }
        }
        if (app.message.isNotEmpty()) {
            Text(app.message, color = Muted, fontSize = 12.sp, modifier = Modifier.padding(bottom = 4.dp))
        }
        when (tab) {
            0 -> TalkScreen(app, onStart = { startCall() },
                onEnd = { voice?.stop(); donorVoice?.stop() },
                onSend = { t -> voice?.sendText(t); app.add("You (typed)", t) })
            1 -> StatusScreen(app)
            2 -> DonorScreen(app, donorId, onDonorId = { donorId = it },
                onAnswer = { startDonorCall(it) },
                onReply = { apt, will, share -> post("/donor/reply/$apt?will_donate=$will&share_contact=$share") })
            3 -> SettingsScreen(app, onSave = { base, token, user ->
                Api.base = base.trim(); Api.token = token.trim(); Api.user = user.trim()
                context.getSharedPreferences("8drops", android.content.Context.MODE_PRIVATE).edit()
                    .putString("base", Api.base).putString("token", Api.token).putString("user", Api.user).apply()
                app.message = "Saved."
            }, onProfile = { name, phone -> post("/profile", JSONObject().put("name", name).put("phone", phone)) },
                onReset = { post("/demo/reset") })
        }
    }
}

@Composable
fun TalkScreen(app: AppState, onStart: () -> Unit, onEnd: () -> Unit, onSend: (String) -> Unit) {
    var typed by remember { mutableStateOf("") }
    var now by remember { mutableStateOf(SystemClock.elapsedRealtime()) }
    LaunchedEffect(app.confirmUntil) {
        while (SystemClock.elapsedRealtime() < app.confirmUntil + 1000) { now = SystemClock.elapsedRealtime(); delay(500) }
    }
    Column(Modifier.fillMaxSize()) {
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            if (!app.inCall && !app.inDonorCall) {
                Button(onClick = onStart, modifier = Modifier.height(52.dp)) { Text("🎙  Start voice call", fontSize = 16.sp) }
            } else {
                Button(onClick = onEnd, colors = ButtonDefaults.buttonColors(containerColor = Color.DarkGray),
                    modifier = Modifier.height(52.dp)) { Text("End call", fontSize = 16.sp) }
            }
        }
        Text("Use headphones if you can. Speak English, Hindi, Telugu or a mix.", color = Muted, fontSize = 11.sp)
        val phrase = app.confirmPhrase
        if (phrase != null) {
            val left = ((app.confirmUntil - now) / 1000).coerceAtLeast(0)
            Card(colors = CardDefaults.cardColors(containerColor = if (app.confirmDone) LightGreen else Tint),
                modifier = Modifier.fillMaxWidth().padding(vertical = 8.dp)) {
                Column(Modifier.padding(12.dp)) {
                    Text(if (app.confirmDone) "Approved" else "Needs your approval · ${left}s", color = Muted, fontSize = 12.sp)
                    if (!app.confirmDone) Text("Just say:", fontSize = 14.sp)
                    Text("\"$phrase\"", fontSize = 22.sp, fontWeight = FontWeight.Bold,
                        color = if (app.confirmDone) Green else Red)
                    if (app.confirmInfo.isNotEmpty()) Text(app.confirmInfo, fontSize = 12.sp, color = Muted)
                }
            }
        }
        val listState = rememberLazyListState()
        LaunchedEffect(app.log.size) { if (app.log.isNotEmpty()) listState.animateScrollToItem(app.log.size - 1) }
        LazyColumn(state = listState, modifier = Modifier.weight(1f).fillMaxWidth()
            .background(Color(0xFFF5F6F8), RoundedCornerShape(10.dp)).padding(8.dp)) {
            items(app.log) { line ->
                val color = when {
                    line.who == "•" -> Muted
                    line.who.startsWith("8Drops") -> Red
                    else -> Color.Black
                }
                Text(if (line.who == "•") line.text else "${line.who}: ${line.text}", color = color,
                    fontSize = if (line.who == "•") 11.sp else 15.sp, modifier = Modifier.padding(vertical = 3.dp))
            }
        }
        Row(Modifier.fillMaxWidth().padding(top = 6.dp), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            OutlinedTextField(value = typed, onValueChange = { typed = it }, modifier = Modifier.weight(1f),
                placeholder = { Text("…or type") }, singleLine = true)
            Button(onClick = { if (typed.isNotBlank() && app.inCall) { onSend(typed); typed = "" } }) { Text("Send") }
        }
    }
}

@Composable
fun StatusScreen(app: AppState) {
    val s = app.state
    val reqs = s?.optJSONArray("requests") ?: JSONArray()
    Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState())) {
        if (reqs.length() == 0) Text("No requests yet. Start a voice call and describe what is needed.", color = Muted)
        for (i in 0 until reqs.length()) {
            val r = reqs.getJSONObject(i)
            Card(Modifier.fillMaxWidth().padding(vertical = 6.dp)) {
                Column(Modifier.padding(12.dp)) {
                    Text("${r.optString("group")} ${r.optString("component")} × ${r.optInt("prescribed")}",
                        fontWeight = FontWeight.Bold, fontSize = 18.sp)
                    Text("${r.optString("id")} · ${r.optString("state").replace('_', ' ')} · by ${r.optString("deadline_local")}",
                        color = Muted, fontSize = 12.sp)
                    Row(horizontalArrangement = Arrangement.spacedBy(16.dp), modifier = Modifier.padding(vertical = 6.dp)) {
                        Stat("covered", r.optInt("covered"))
                        Stat("still needed", r.optInt("outstanding"))
                    }
                    val allocs = r.optJSONArray("allocations") ?: JSONArray()
                    for (j in 0 until allocs.length()) {
                        val a = allocs.getJSONObject(j)
                        Text("Unit ${a.optString("unit_id")}: ${a.optString("status")}", fontSize = 13.sp)
                    }
                    val appts = r.optJSONArray("appointments") ?: JSONArray()
                    for (j in 0 until appts.length()) {
                        val a = appts.getJSONObject(j)
                        Text("Donor ${a.optString("first_name")}: ${a.optString("state")}", fontSize = 13.sp)
                    }
                    val cons = r.optJSONArray("connections") ?: JSONArray()
                    for (j in 0 until cons.length()) {
                        val c = cons.getJSONObject(j)
                        ContactCard("${c.optString("donor_name")} · ${c.optString("donor_phone")}",
                            "Donor ${c.optString("donor_id")} agreed to donate and to share contacts.")
                    }
                }
            }
        }
    }
}

@Composable
fun Stat(label: String, value: Int) {
    Column {
        Text("$value", color = Red, fontSize = 24.sp, fontWeight = FontWeight.Bold)
        Text(label, color = Muted, fontSize = 11.sp)
    }
}

@Composable
fun ContactCard(title: String, subtitle: String) {
    Card(colors = CardDefaults.cardColors(containerColor = LightGreen), modifier = Modifier.fillMaxWidth().padding(vertical = 4.dp)) {
        Column(Modifier.padding(10.dp)) {
            Text(title, fontWeight = FontWeight.Bold, fontSize = 16.sp)
            Text(subtitle, fontSize = 12.sp)
            Text("Donation happens at a licensed blood centre after screening. No payment may be asked for or offered.",
                fontSize = 11.sp, color = Muted)
        }
    }
}

@Composable
fun DonorScreen(app: AppState, donorId: String, onDonorId: (String) -> Unit, onAnswer: (String) -> Unit,
                onReply: (String, Boolean, Boolean) -> Unit) {
    Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState())) {
        Text("Use this tab on the donor's phone.", color = Muted, fontSize = 12.sp)
        OutlinedTextField(value = donorId, onValueChange = onDonorId, label = { Text("I am donor (e.g. D-001)") },
            singleLine = true, modifier = Modifier.fillMaxWidth())
        var ringing = 0
        for (i in 0 until app.invites.length()) {
            val inv = app.invites.getJSONObject(i)
            if (inv.optString("donor_id") != donorId.trim()) continue
            ringing++
            val apt = inv.optString("appointment_id")
            Card(colors = CardDefaults.cardColors(containerColor = Tint), modifier = Modifier.fillMaxWidth().padding(vertical = 6.dp)) {
                Column(Modifier.padding(12.dp)) {
                    Text("📞 8Drops is calling ${inv.optString("first_name")}", fontWeight = FontWeight.Bold, fontSize = 18.sp)
                    Text("Someone needs ${inv.optString("abo_rh")} blood (${inv.optString("request_id")})", fontSize = 13.sp)
                    Button(onClick = { onAnswer(apt) }, colors = ButtonDefaults.buttonColors(containerColor = Green),
                        modifier = Modifier.fillMaxWidth().padding(top = 6.dp)) { Text("Answer by voice") }
                    Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                        OutlinedButton(onClick = { onReply(apt, true, true) }) { Text("Yes + share", fontSize = 12.sp) }
                        OutlinedButton(onClick = { onReply(apt, true, false) }) { Text("Yes only", fontSize = 12.sp) }
                        OutlinedButton(onClick = { onReply(apt, false, false) }) { Text("No", fontSize = 12.sp) }
                    }
                }
            }
        }
        if (ringing == 0) Text("No invitations for $donorId right now.", color = Muted, modifier = Modifier.padding(vertical = 8.dp))
        val contacts = app.donorView?.optJSONArray("contacts") ?: JSONArray()
        if (contacts.length() > 0) Text("Families you are connected with", fontWeight = FontWeight.Bold, modifier = Modifier.padding(top = 8.dp))
        for (i in 0 until contacts.length()) {
            val c = contacts.getJSONObject(i)
            ContactCard("${c.optString("requester_name")} · ${c.optString("requester_phone")}",
                "For ${c.optString("request_id")} at ${c.optString("hospital")}")
        }
    }
}

@Composable
fun SettingsScreen(app: AppState, onSave: (String, String, String) -> Unit, onProfile: (String, String) -> Unit,
                   onReset: () -> Unit) {
    var base by remember { mutableStateOf(Api.base) }
    var token by remember { mutableStateOf(Api.token) }
    var user by remember { mutableStateOf(Api.user) }
    val prof = app.state?.optJSONObject("profile")
    var name by remember { mutableStateOf(prof?.optString("contact_name") ?: "") }
    var phone by remember { mutableStateOf(prof?.optString("contact_phone") ?: "") }
    Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(6.dp)) {
        Text("Server", fontWeight = FontWeight.Bold)
        OutlinedTextField(value = base, onValueChange = { base = it }, label = { Text("Server URL") }, singleLine = true,
            modifier = Modifier.fillMaxWidth())
        Text("Emulator: http://10.0.2.2:5050 · Phone: http://<PC Wi-Fi IP>:5050", color = Muted, fontSize = 11.sp)
        OutlinedTextField(value = token, onValueChange = { token = it }, label = { Text("Demo token") }, singleLine = true,
            modifier = Modifier.fillMaxWidth())
        OutlinedTextField(value = user, onValueChange = { user = it }, label = { Text("User id") }, singleLine = true,
            modifier = Modifier.fillMaxWidth())
        Button(onClick = { onSave(base, token, user) }) { Text("Save settings") }
        Spacer(Modifier.height(8.dp))
        Text("My contact card (shared only if I and the donor both agree)", fontWeight = FontWeight.Bold)
        OutlinedTextField(value = name, onValueChange = { name = it }, label = { Text("Name") }, singleLine = true,
            modifier = Modifier.fillMaxWidth())
        OutlinedTextField(value = phone, onValueChange = { phone = it }, label = { Text("Phone (use a test number)") },
            singleLine = true, modifier = Modifier.fillMaxWidth())
        Button(onClick = { onProfile(name, phone) }) { Text("Save contact card") }
        Spacer(Modifier.height(8.dp))
        OutlinedButton(onClick = onReset) { Text("Reset demo data") }
    }
}
