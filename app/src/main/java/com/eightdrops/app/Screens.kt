package com.eightdrops.app

import android.os.SystemClock
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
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
import androidx.compose.material3.Checkbox
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.delay
import org.json.JSONArray
import org.json.JSONObject

val LANGUAGES = listOf(
    "English" to "English", "Hindi" to "हिन्दी", "Telugu" to "తెలుగు", "Tamil" to "தமிழ்",
    "Kannada" to "ಕನ್ನಡ", "Marathi" to "मराठी", "Bengali" to "বাংলা", "Malayalam" to "മലയാളം",
    "Gujarati" to "ગુજરાતી", "Urdu" to "اردو",
)
val GROUPS = listOf("O+", "O-", "A+", "A-", "B+", "B-", "AB+", "AB-")

@Composable
fun Logo(size: Int = 40) {
    Image(painterResource(R.mipmap.ic_launcher), contentDescription = "8Drops",
        modifier = Modifier.size(size.dp).clip(RoundedCornerShape((size / 4).dp)))
}

@Composable
fun Title(text: String) {
    Text(text, fontSize = 24.sp, fontWeight = FontWeight.Bold, modifier = Modifier.padding(bottom = 10.dp))
}

@Composable
fun Section(text: String) {
    Text(text, color = Muted, fontSize = 13.sp, fontWeight = FontWeight.SemiBold, modifier = Modifier.padding(top = 14.dp, bottom = 6.dp))
}

@Composable
fun WhiteCard(modifier: Modifier = Modifier, color: Color = Color.White, content: @Composable () -> Unit) {
    Card(colors = CardDefaults.cardColors(containerColor = color), modifier = modifier.fillMaxWidth().padding(vertical = 5.dp)) {
        Column(Modifier.padding(14.dp)) { content() }
    }
}

@Composable
fun StatusPill(state: String, held: Int) {
    val (bg, fg) = when (state) {
        "fully_covered", "accepted_closed" -> LightGreen to Green
        "escalated" -> Tint to Red
        "cancelled" -> Color(0xFFEEEEEE) to Color(0xFF777777)
        else -> AmberTint to Amber
    }
    Text(stateLabel(state, held), color = fg, fontSize = 12.sp, fontWeight = FontWeight.SemiBold,
        modifier = Modifier.background(bg, RoundedCornerShape(50)).padding(horizontal = 10.dp, vertical = 3.dp))
}

@Composable
fun ContactCard(title: String, subtitle: String) {
    WhiteCard(color = LightGreen) {
        Text(title, fontWeight = FontWeight.Bold, fontSize = 16.sp)
        Text(subtitle, fontSize = 13.sp)
        Text("Donation happens at a licensed blood centre after screening. No payment may be asked for or offered.",
            fontSize = 11.sp, color = Muted)
    }
}

// ----------------------------------------------------------------- onboarding

@Composable
fun OnboardingScreen(onDone: (String, String, String, String, String) -> Unit,
                     testServer: (String, (Boolean) -> Unit) -> Unit) {
    var step by remember { mutableStateOf(0) }
    var language by remember { mutableStateOf("") }
    var name by remember { mutableStateOf("") }
    var phone by remember { mutableStateOf("") }
    var city by remember { mutableStateOf("Hyderabad") }
    var server by remember { mutableStateOf(Api.base) }
    var serverMsg by remember { mutableStateOf("") }
    Column(Modifier.fillMaxSize().background(Page).verticalScroll(rememberScrollState()).padding(20.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Logo(52)
            Spacer(Modifier.width(12.dp))
            Column {
                Text("Welcome to 8Drops", fontSize = 24.sp, fontWeight = FontWeight.Bold)
                Text("Blood, fast. In your language.", color = Muted)
            }
        }
        Spacer(Modifier.height(20.dp))
        when (step) {
            0 -> {
                Text("Which language are you most comfortable with?", fontSize = 18.sp, fontWeight = FontWeight.SemiBold)
                Spacer(Modifier.height(10.dp))
                LANGUAGES.chunked(2).forEach { pair ->
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp), modifier = Modifier.padding(vertical = 4.dp)) {
                        pair.forEach { (en, native) ->
                            OutlinedButton(onClick = { language = en; step = 1 }, modifier = Modifier.weight(1f).height(56.dp)) {
                                Text(if (en == native) en else "$native · $en", fontSize = 15.sp)
                            }
                        }
                        if (pair.size == 1) Spacer(Modifier.weight(1f))
                    }
                }
            }
            1 -> {
                Text("A few details so we can keep you updated", fontSize = 18.sp, fontWeight = FontWeight.SemiBold)
                OutlinedTextField(name, { name = it }, label = { Text("Your name") }, singleLine = true, modifier = Modifier.fillMaxWidth())
                OutlinedTextField(phone, { phone = it }, label = { Text("Phone") }, singleLine = true, modifier = Modifier.fillMaxWidth())
                OutlinedTextField(city, { city = it }, label = { Text("City") }, singleLine = true, modifier = Modifier.fillMaxWidth())
                Spacer(Modifier.height(10.dp))
                Button(onClick = { if (name.isNotBlank()) step = 2 }, modifier = Modifier.fillMaxWidth().height(52.dp)) { Text("Continue") }
                Text("Language: $language", color = Muted, fontSize = 12.sp, modifier = Modifier.clickable { step = 0 }.padding(top = 8.dp))
            }
            else -> {
                Text("Connect to the 8Drops server", fontSize = 18.sp, fontWeight = FontWeight.SemiBold)
                Text("Enter the address shown on the 8Drops server computer, for example http://192.168.1.23:5050",
                    color = Muted, fontSize = 13.sp)
                OutlinedTextField(server, { server = it }, label = { Text("Server address") }, singleLine = true,
                    modifier = Modifier.fillMaxWidth())
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp), modifier = Modifier.padding(top = 8.dp)) {
                    OutlinedButton(onClick = { serverMsg = "Checking…"; testServer(server.trim()) { ok -> serverMsg = if (ok) "✓ Connected" else "✗ Cannot reach it. Same Wi-Fi? Correct address?" } }) { Text("Test connection") }
                }
                if (serverMsg.isNotEmpty()) Text(serverMsg, color = if (serverMsg.startsWith("✓")) Green else Muted, modifier = Modifier.padding(top = 6.dp))
                Spacer(Modifier.height(12.dp))
                Button(onClick = { onDone(name.trim(), phone.trim(), city.trim(), language, server) },
                    modifier = Modifier.fillMaxWidth().height(52.dp)) { Text("Start using 8Drops") }
            }
        }
    }
}

// ----------------------------------------------------------------- home

@Composable
fun RequestCard(r: JSONObject, onOpen: (String) -> Unit) {
    WhiteCard(modifier = Modifier.clickable { onOpen(r.optString("id")) }) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text("${r.optString("group")} · ${r.optString("component")} × ${r.optInt("prescribed")}",
                fontWeight = FontWeight.Bold, fontSize = 17.sp, modifier = Modifier.weight(1f))
            StatusPill(r.optString("state"), r.optInt("held"))
        }
        Text("${r.optString("hospital")} · by ${r.optString("deadline")}", color = Muted, fontSize = 13.sp)
        val p = if (r.optInt("prescribed") > 0) r.optInt("covered").toFloat() / r.optInt("prescribed") else 0f
        LinearProgressIndicator(progress = { p }, color = Green, trackColor = Page,
            modifier = Modifier.fillMaxWidth().padding(vertical = 8.dp).height(8.dp).clip(RoundedCornerShape(50)))
        Text("${r.optInt("covered")} allocated · ${r.optInt("held")} blocked · ${r.optInt("outstanding")} still needed" +
            (if (r.optInt("donors") > 0) " · ${r.optInt("donors")} donor(s)" else ""), color = Muted, fontSize = 12.sp)
    }
}

@Composable
fun HomeScreen(app: AppState, onTalk: () -> Unit, onOpen: (String) -> Unit) {
    val reqs = app.requests
    var allocated = 0; var held = 0; var open = 0
    for (i in 0 until reqs.length()) {
        val r = reqs.getJSONObject(i)
        allocated += r.optInt("covered"); held += r.optInt("held")
        if (r.optString("state") !in listOf("cancelled", "accepted_closed")) open++
    }
    var netUnits = 0
    for (i in 0 until app.network.length()) netUnits += app.network.getJSONObject(i).optInt("available_units")
    Column(Modifier.fillMaxSize().background(Page).verticalScroll(rememberScrollState()).padding(16.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Logo(36); Spacer(Modifier.width(8.dp))
            Text("8", color = Red, fontSize = 22.sp, fontWeight = FontWeight.ExtraBold)
            Text("Drops", fontSize = 22.sp, fontWeight = FontWeight.ExtraBold, modifier = Modifier.weight(1f))
            Text(if (app.online) "● Live" else "● Offline", color = if (app.online) Green else Red, fontSize = 12.sp)
        }
        if (!app.online) Text("Cannot reach the server at ${Api.base}. Check Profile → Server.", color = Red, fontSize = 12.sp)
        Spacer(Modifier.height(12.dp))
        Card(colors = CardDefaults.cardColors(containerColor = Red), modifier = Modifier.fillMaxWidth()) {
            Column(Modifier.padding(18.dp)) {
                val first = app.profile.optString("name").split(" ").firstOrNull().orEmpty()
                Text(if (first.isNotEmpty()) "Namaste, $first" else "Namaste", color = Color.White, fontSize = 22.sp, fontWeight = FontWeight.Bold)
                Text("Tell 8Drops what the doctor prescribed. We check every connected blood bank and block the best units for you.",
                    color = Color.White, fontSize = 14.sp)
                Spacer(Modifier.height(12.dp))
                Button(onClick = onTalk, colors = ButtonDefaults.buttonColors(containerColor = Color.White, contentColor = Red),
                    modifier = Modifier.fillMaxWidth().height(52.dp)) { Text("🎙  Request blood by voice", fontWeight = FontWeight.Bold, fontSize = 16.sp) }
            }
        }
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp), modifier = Modifier.padding(top = 10.dp)) {
            Stat("$open", "open requests", Modifier.weight(1f))
            Stat("$allocated", "units allocated", Modifier.weight(1f))
        }
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Stat("$held", "blocked for you", Modifier.weight(1f))
            Stat("$netUnits", "units in network", Modifier.weight(1f))
        }
        if (reqs.length() > 0) {
            Section("Latest request")
            RequestCard(reqs.getJSONObject(0), onOpen)
        }
        Section("Connected network")
        for (i in 0 until app.network.length()) {
            val f = app.network.getJSONObject(i)
            Row(Modifier.fillMaxWidth().padding(vertical = 4.dp)) {
                Text("${f.optString("name")}, ${f.optString("branch")}", fontSize = 13.sp, modifier = Modifier.weight(1f))
                Text("${f.optInt("available_units")} available", fontSize = 13.sp, color = Muted)
            }
        }
        Text("In an emergency, alert hospital staff or call 108.", color = Muted, fontSize = 11.sp, modifier = Modifier.padding(top = 12.dp))
    }
}

@Composable
fun Stat(value: String, label: String, modifier: Modifier = Modifier) {
    Card(colors = CardDefaults.cardColors(containerColor = Color.White), modifier = modifier.padding(vertical = 4.dp)) {
        Column(Modifier.padding(12.dp)) {
            Text(value, color = Red, fontSize = 26.sp, fontWeight = FontWeight.Bold)
            Text(label, color = Muted, fontSize = 12.sp)
        }
    }
}

// ----------------------------------------------------------------- talk

@Composable
fun TalkScreen(app: AppState, onStart: () -> Unit, onEnd: () -> Unit, onSend: (String) -> Unit) {
    var typed by remember { mutableStateOf("") }
    var now by remember { mutableStateOf(SystemClock.elapsedRealtime()) }
    LaunchedEffect(app.confirmUntil) {
        while (SystemClock.elapsedRealtime() < app.confirmUntil + 1000) { now = SystemClock.elapsedRealtime(); delay(500) }
    }
    Column(Modifier.fillMaxSize().background(Page).padding(16.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            if (!app.inCall && !app.inDonorCall) {
                Button(onClick = onStart, modifier = Modifier.height(52.dp)) { Text("🎙  Start voice call", fontSize = 16.sp) }
            } else {
                Button(onClick = onEnd, colors = ButtonDefaults.buttonColors(containerColor = Color.DarkGray),
                    modifier = Modifier.height(52.dp)) { Text("End call", fontSize = 16.sp) }
            }
            Spacer(Modifier.width(10.dp))
            Column {
                Text(app.status, fontSize = 13.sp)
                Text("Language: ${app.profile.optString("language").ifEmpty { "ask me" }}" +
                    (if (app.latency.isNotEmpty()) " · ${app.latency}" else ""), color = Muted, fontSize = 12.sp)
            }
        }
        if (app.message.isNotEmpty()) Text(app.message, color = Muted, fontSize = 12.sp)
        val phrase = app.confirmPhrase
        if (phrase != null) {
            val left = ((app.confirmUntil - now) / 1000).coerceAtLeast(0)
            WhiteCard(color = if (app.confirmDone) LightGreen else Tint) {
                Text(if (app.confirmDone) "Approved" else "Needs your approval · ${left}s", color = Muted, fontSize = 12.sp)
                if (!app.confirmDone) Text("Just say:", fontSize = 14.sp)
                Text("\"$phrase\"", fontSize = 22.sp, fontWeight = FontWeight.Bold, color = if (app.confirmDone) Green else Red)
                if (app.confirmInfo.isNotEmpty()) Text(app.confirmInfo, fontSize = 12.sp, color = Muted)
            }
        }
        val listState = rememberLazyListState()
        LaunchedEffect(app.log.size) { if (app.log.isNotEmpty()) listState.animateScrollToItem(app.log.size - 1) }
        LazyColumn(state = listState, modifier = Modifier.weight(1f).fillMaxWidth().padding(top = 8.dp)
            .background(Color.White, RoundedCornerShape(12.dp)).padding(10.dp)) {
            if (app.log.isEmpty()) item { Text("Tap Start voice call. 8Drops will greet you in your language.", color = Muted) }
            items(app.log) { line ->
                val color = when { line.who == "•" -> Muted; line.who.startsWith("8Drops") -> Red; else -> Color.Black }
                Text(if (line.who == "•") line.text else "${line.who}: ${line.text}", color = color,
                    fontSize = if (line.who == "•") 11.sp else 15.sp, modifier = Modifier.padding(vertical = 4.dp))
            }
        }
        Row(Modifier.fillMaxWidth().padding(top = 6.dp), verticalAlignment = Alignment.CenterVertically) {
            OutlinedTextField(typed, { typed = it }, modifier = Modifier.weight(1f), placeholder = { Text("…or type") }, singleLine = true)
            Spacer(Modifier.width(6.dp))
            Button(onClick = { if (typed.isNotBlank() && app.inCall) { onSend(typed); typed = "" } }) { Text("Send") }
        }
    }
}

// ----------------------------------------------------------------- requests

@Composable
fun RequestsScreen(app: AppState, onOpen: (String) -> Unit) {
    Column(Modifier.fillMaxSize().background(Page).verticalScroll(rememberScrollState()).padding(16.dp)) {
        Title("My requests")
        if (app.requests.length() == 0) Text("No requests yet. Use Talk to request blood by voice.", color = Muted)
        for (i in 0 until app.requests.length()) RequestCard(app.requests.getJSONObject(i), onOpen)
    }
}

@Composable
fun RequestDetailScreen(app: AppState, onBack: () -> Unit, onCancel: (String) -> Unit) {
    val d = app.detail
    var sure by remember { mutableStateOf(false) }
    Column(Modifier.fillMaxSize().background(Page).verticalScroll(rememberScrollState()).padding(16.dp)) {
        Text("‹ Back", color = Red, fontSize = 16.sp, modifier = Modifier.clickable { onBack() }.padding(vertical = 6.dp))
        if (d == null) { Text("Loading…", color = Muted); return@Column }
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text("${d.optString("group")} ${d.optString("component")} × ${d.optInt("prescribed")}",
                fontSize = 22.sp, fontWeight = FontWeight.Bold, modifier = Modifier.weight(1f))
            StatusPill(d.optString("state"), d.optJSONArray("holds")?.length() ?: 0)
        }
        Text("${d.optString("id")} · ${d.optString("hospital")}", color = Muted, fontSize = 13.sp)
        Text("Patient age ${d.optInt("age")} · ${d.optString("reason")} · needed by ${d.optString("deadline")}", color = Muted, fontSize = 13.sp)
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp), modifier = Modifier.padding(top = 8.dp)) {
            Stat("${d.optInt("covered")}", "allocated", Modifier.weight(1f))
            Stat("${d.optInt("outstanding")}", "still needed", Modifier.weight(1f))
        }
        d.optJSONObject("pending_approval")?.let { p ->
            WhiteCard(color = Tint) {
                Text("Waiting for your approval", fontWeight = FontWeight.Bold)
                Text("In the voice call, say: \"${p.optString("phrase")}\"", color = Red)
            }
        }
        Section("Allocated units")
        listRows(d.optJSONArray("allocations"), "None yet") { "✅ ${it.optString("unit_id")} at ${it.optString("facility")}" }
        Section("Blocked for you in the network")
        listRows(d.optJSONArray("holds"), "None") { "🔒 ${it.optString("unit_id")} at ${it.optString("facility")} · until ${it.optString("expires")}" }
        Section("Donors")
        listRows(d.optJSONArray("appointments"), "None") {
            "${it.optString("first_name")} · ${it.optString("state")}" + (if (it.optInt("share_consent") == 1) " · shares contact" else "")
        }
        val cards = d.optJSONArray("connection_cards") ?: JSONArray()
        if (cards.length() > 0) Section("Your donor connections")
        for (i in 0 until cards.length()) {
            val c = cards.getJSONObject(i)
            ContactCard("${c.optString("donor_name")} · ${c.optString("donor_phone")}", "Agreed to donate and to share contacts.")
        }
        Section("Timeline")
        val tl = d.optJSONArray("timeline") ?: JSONArray()
        for (i in tl.length() - 1 downTo 0) {
            val t = tl.getJSONObject(i)
            Column(Modifier.padding(vertical = 4.dp)) {
                Text(t.optString("text"), fontSize = 14.sp)
                Text(t.optString("local"), color = Muted, fontSize = 11.sp)
            }
        }
        if (d.optBoolean("can_cancel")) {
            Spacer(Modifier.height(12.dp))
            OutlinedButton(onClick = { if (sure) { onCancel(d.optString("id")); sure = false } else sure = true }) {
                Text(if (sure) "Tap again to cancel and release all units" else "Cancel this request")
            }
        }
    }
}

@Composable
fun field(label: String, v: String, set: (String) -> Unit) {
    OutlinedTextField(v, set, label = { Text(label) }, singleLine = true, modifier = Modifier.fillMaxWidth().padding(vertical = 2.dp))
}

@Composable
fun listRows(arr: JSONArray?, empty: String, text: (JSONObject) -> String) {
    if (arr == null || arr.length() == 0) { Text(empty, color = Muted, fontSize = 13.sp); return }
    for (i in 0 until arr.length()) Text(text(arr.getJSONObject(i)), fontSize = 14.sp, modifier = Modifier.padding(vertical = 2.dp))
}

// ----------------------------------------------------------------- donate

@Composable
fun InvitationCard(inv: JSONObject, onAnswer: (String) -> Unit, onReply: (String, Boolean, Boolean) -> Unit) {
    val apt = inv.optString("appointment_id")
    WhiteCard(color = Tint) {
        Text("📞 8Drops is calling ${inv.optString("first_name")}", fontWeight = FontWeight.Bold, fontSize = 17.sp)
        Text("Someone nearby needs ${inv.optString("abo_rh")} blood (${inv.optString("request_id")})", fontSize = 13.sp)
        Button(onClick = { onAnswer(apt) }, colors = ButtonDefaults.buttonColors(containerColor = Green),
            modifier = Modifier.fillMaxWidth().padding(top = 6.dp)) { Text("Answer by voice") }
        Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            OutlinedButton(onClick = { onReply(apt, true, true) }) { Text("Yes + share", fontSize = 12.sp) }
            OutlinedButton(onClick = { onReply(apt, true, false) }) { Text("Yes", fontSize = 12.sp) }
            OutlinedButton(onClick = { onReply(apt, false, false) }) { Text("Can't", fontSize = 12.sp) }
        }
    }
}

@Composable
fun DonateScreen(app: AppState, onAnswer: (String) -> Unit, onReply: (String, Boolean, Boolean) -> Unit) {
    var showOthers by remember { mutableStateOf(false) }
    Column(Modifier.fillMaxSize().background(Page).verticalScroll(rememberScrollState()).padding(16.dp)) {
        Title("Donate")
        val me = app.me
        val did = me?.optString("donor_id").orEmpty()
        if (me == null || did.isEmpty() || did == "null") {
            WhiteCard {
                Text("Become a donor", fontWeight = FontWeight.Bold, fontSize = 17.sp)
                Text("Turn on \"I want to be a blood donor\" in Profile with your blood group. 8Drops calls you only when someone nearby needs your group, and you can always say no.",
                    color = Muted, fontSize = 13.sp)
            }
        } else {
            WhiteCard(color = LightGreen) { Text("You are registered as donor $did", fontWeight = FontWeight.Bold) }
            val inv = me.optJSONArray("invitations") ?: JSONArray()
            if (inv.length() == 0) Text("No one needs your group right now. Thank you for being ready.", color = Muted)
            for (i in 0 until inv.length()) InvitationCard(inv.getJSONObject(i), onAnswer, onReply)
            val contacts = me.optJSONArray("contacts") ?: JSONArray()
            if (contacts.length() > 0) Section("Families you are connected with")
            for (i in 0 until contacts.length()) {
                val c = contacts.getJSONObject(i)
                ContactCard("${c.optString("requester_name")} · ${c.optString("requester_phone")}", "For ${c.optString("request_id")} at ${c.optString("hospital")}")
            }
        }
        Spacer(Modifier.height(12.dp))
        Text(if (showOthers) "Hide demo donor phones" else "Demo: other donors' phones (${app.invites.length()})", color = Red,
            modifier = Modifier.clickable { showOthers = !showOthers }.padding(vertical = 6.dp))
        if (showOthers) for (i in 0 until app.invites.length()) InvitationCard(app.invites.getJSONObject(i), onAnswer, onReply)
    }
}

// ----------------------------------------------------------------- profile

@Composable
fun ProfileScreen(app: AppState, onSave: (JSONObject) -> Unit, onServer: (String) -> Unit, onReset: () -> Unit) {
    val p = app.profile
    var name by remember(p) { mutableStateOf(p.optString("name")) }
    var phone by remember(p) { mutableStateOf(p.optString("phone")) }
    var email by remember(p) { mutableStateOf(p.optString("email")) }
    var city by remember(p) { mutableStateOf(p.optString("city")) }
    var age by remember(p) { mutableStateOf(p.optString("age")) }
    var gender by remember(p) { mutableStateOf(p.optString("gender")) }
    var group by remember(p) { mutableStateOf(p.optString("blood_group")) }
    var language by remember(p) { mutableStateOf(p.optString("language")) }
    var emergency by remember(p) { mutableStateOf(p.optString("emergency_contact")) }
    var lastDonation by remember(p) { mutableStateOf(p.optString("last_donation_date")) }
    var isDonor by remember(p) { mutableStateOf(p.optBoolean("is_donor")) }
    var confirmed by remember(p) { mutableStateOf(p.optBoolean("group_confirmed")) }
    var server by remember { mutableStateOf(Api.base) }
    var sure by remember { mutableStateOf(false) }
    Column(Modifier.fillMaxSize().background(Page).verticalScroll(rememberScrollState()).padding(16.dp)) {
        Title("Personal info")
        field("Full name", name) { name = it }
        field("Phone", phone) { phone = it }
        field("Email", email) { email = it }
        field("City", city) { city = it }
        field("Age", age) { age = it.filter { c -> c.isDigit() }.take(3) }
        field("Gender", gender) { gender = it }
        field("Emergency contact (name and phone)", emergency) { emergency = it }
        field("Last blood donation (YYYY-MM-DD)", lastDonation) { lastDonation = it }
        Section("Preferred language")
        LANGUAGES.chunked(3).forEach { row ->
            Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                row.forEach { (en, native) ->
                    val on = language == en
                    OutlinedButton(onClick = { language = en }, modifier = Modifier.weight(1f),
                        colors = ButtonDefaults.outlinedButtonColors(containerColor = if (on) Tint else Color.Transparent)) {
                        Text(native, fontSize = 12.sp, color = if (on) Red else Color.Black)
                    }
                }
                repeat(3 - row.size) { Spacer(Modifier.weight(1f)) }
            }
        }
        Section("Your blood group")
        GROUPS.chunked(4).forEach { row ->
            Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                row.forEach { g ->
                    val on = group == g
                    OutlinedButton(onClick = { group = g }, modifier = Modifier.weight(1f),
                        colors = ButtonDefaults.outlinedButtonColors(containerColor = if (on) Tint else Color.Transparent)) {
                        Text(g, color = if (on) Red else Color.Black)
                    }
                }
            }
        }
        Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.padding(top = 8.dp)) {
            Checkbox(isDonor, { isDonor = it }); Text("I want to be a blood donor", fontSize = 14.sp)
        }
        Row(verticalAlignment = Alignment.CenterVertically) {
            Checkbox(confirmed, { confirmed = it }); Text("My blood group is confirmed by a lab report", fontSize = 14.sp)
        }
        Button(onClick = {
            onSave(JSONObject().put("name", name).put("phone", phone).put("email", email).put("city", city)
                .put("age", age).put("gender", gender).put("blood_group", group).put("language", language)
                .put("emergency_contact", emergency).put("last_donation_date", lastDonation)
                .put("is_donor", isDonor).put("group_confirmed", confirmed))
        }, modifier = Modifier.fillMaxWidth().height(52.dp).padding(top = 4.dp)) { Text("Save") }
        if (app.message.isNotEmpty()) Text(app.message, color = Muted, fontSize = 12.sp)
        Text("Your name and phone are shared with a donor only when you and the donor both agree.", color = Muted, fontSize = 12.sp,
            modifier = Modifier.padding(top = 6.dp))
        Section("Server")
        OutlinedTextField(server, { server = it }, label = { Text("8Drops server address") }, singleLine = true, modifier = Modifier.fillMaxWidth())
        OutlinedButton(onClick = { onServer(server) }, modifier = Modifier.padding(top = 4.dp)) { Text("Save server") }
        Section("Demo")
        OutlinedButton(onClick = { if (sure) { onReset(); sure = false } else sure = true }) {
            Text(if (sure) "Tap again: reload demo data and sign out" else "Reset demo data")
        }
        Text("8Drops ${BuildConfig.VERSION_NAME} · demo network with simulated stock", color = Muted, fontSize = 11.sp,
            modifier = Modifier.padding(top = 12.dp))
    }
}
