# 8Drops v4: voice-first blood coordination (website + Android app)

**What's new in v4:**
- **Language first.** On first use you pick your language, and 8Drops greets you and talks in it. If you skip it, the agent asks which language you prefer.
- **Any hospital.** Say any hospital name. Partner hospitals are matched; other hospitals are accepted as destinations outside the network.
- **Automatic network blocking.** As soon as the request is complete, 8Drops searches every connected blood centre and hospital, picks the best tested units, and **blocks them network-wide** so nobody else can take them (15 minutes).
  - To turn the block into a firm allocation, say the short code, for example "confirm reserve four seven".
  - The code is kept on purpose: Google's feedback asked for spoken confirmation before reservations.
- **Dashboard.** "My requests" shows status, a progress bar, allocated and blocked units, donors, contact cards and a full timeline. You can cancel a request, which releases its units.
- **Network view.** Live available and blocked stock for each partner blood centre and hospital.
- **Personal info.** Name, phone, email, city, age, gender, blood group, language and emergency contact. You can also register as a donor.
- **Android app 1.0.** Real 8Drops icon, onboarding, bottom navigation, notifications and a signed release build.

---

## Step by step on Windows

### 1. Open PowerShell in this folder
In File Explorer, open the `8drops-v3` folder. Click the address bar, type `powershell` and press Enter.

### 2. Add your key (once)
```powershell
copy .env.example .env
notepad .env
```
1. Replace `paste-your-key-here` with your Gemini API key.
2. Add this line at the end:
   ```
   DB_PATH=C:\Users\kunre\8drops-data\8drops.db
   ```
3. Save and close Notepad.

### 3. Check the packages are installed (once)
```powershell
python -c "import google.adk, fastapi, uvicorn; print('READY')"
```
If it doesn't print `READY`, run `python -m pip install -r requirements.txt`.

### 4. Run the tests (no key needed)
```powershell
python -m unittest -v
```
It should finish with `Ran 45 tests ... OK`.

### 5. Start the app
```powershell
python -m uvicorn main:app --host 0.0.0.0 --port 5050
```
(`0.0.0.0` lets your phone app connect over Wi-Fi. Allow it if Windows Firewall asks.)
Wait for `Application startup complete`, then open **http://127.0.0.1:5050** in Chrome or Edge.

If you get a "forbidden by its access permissions" error, Windows has blocked that port. Use a different number, such as 5173 or 8765, in both the command and the browser address.

---

## Demo script (about 4 minutes)
1. Open **Advanced → Reset demo data**. Then click **Start voice call**, allow the microphone, and use headphones.
2. Say:
   > "34 year old patient, B negative, two units red cells, Demo Children's and Maternity Hospital, planned surgery, tomorrow 8 AM."

   8Drops reads it back and searches stock right away.
3. **Show the safety check.** 8Drops offers a unit and says *"just say: confirm reserve X Y"*.
   1. Say "yes". It asks for the phrase.
   2. Say the phrase. The card turns green, the unit is reserved, and **still needed** drops to 1.
4. **Show an interruption.** Start talking while 8Drops is speaking. It stops and listens.
5. **Show donors.**
   1. Say "find donors nearby".
   2. When asked "may we share your number with donors who agree?", say "yes".
   3. Say the code "confirm donors X Y".
6. **Show the donor call.** In **Donor phones**, click **Answer by voice** next to Ravi and answer as Ravi: "Haan, I can come. Yes, share my number." You can also do this on the Android phone.
7. **Show direct connect.** A green **contact card** appears for the family, and 8Drops tells the family it is connected. Donors still aren't counted as units until blood is tested.
8. **Show code-switching.** Try a request in Hindi or Telugu, or with a fan or TV noise in the background.

Optional: **Advanced** has buttons for a crossmatch failure, a recall, blood arranged elsewhere, and the audit log.

## Test without voice: http://127.0.0.1:5050/docs
Set the `x-demo-token` header to `demo-8drops` on every request.
1. **POST /tool** with `create_blood_request`. The request comes back `active` (auto-verified).
2. `prepare_reservation` gives you an `aid` and a challenge.
3. **POST /confirm/{aid}/text** with the phrase, then `execute_confirmed_action`.
4. For direct connect:
   1. `set_contact_sharing`.
   2. `prepare_donor_outreach`, then confirm and execute it.
   3. **GET /donor/invitations**, then **POST /donor/reply/{appointment_id}**.
   4. **GET /state** shows `connections`.

## Noise tests
See `noise_test.py` (the instructions are at the top of the file) and `recordings/cases.csv`, which now uses 2-digit codes. Record clips with **Advanced → Record test clip**.

## Settings (`.env`)
| Setting | What it does |
|---|---|
| `LIVE_MODEL`, `TRANSCRIPTION_MODEL` | The Gemini models used |
| `AUTO_VERIFY` | `true` (default) or `false` |
| `INLINE_CONFIRM` | `true` (default) |
| `CODE_DIGITS` | Length of the confirmation code (default 2) |
| `CHALLENGE_TTL_S` | How long a code is valid (default 90 s) |
| `DONOR_RESPONSE_WINDOW_S` | How long donors have to reply (default 600 s) |
| VAD settings | Voice activity detection: how the agent decides when you start and stop speaking |
