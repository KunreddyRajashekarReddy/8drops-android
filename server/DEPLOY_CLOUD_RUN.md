# Deploy 8Drops to Google Cloud Run

Run these in **Google Cloud Shell** (console.cloud.google.com → the `>_` icon, top right).
It is already signed in to your Google account, so nothing needs installing.

```bash
# 1. Choose your project (replace with your project id)
gcloud config set project YOUR_PROJECT_ID

# 2. Turn on the services Cloud Run needs (once)
gcloud services enable run.googleapis.com cloudbuild.googleapis.com artifactregistry.googleapis.com

# 3. Get the code
git clone https://github.com/KunreddyRajashekarReddy/8drops-android.git
cd 8drops-android/server

# 4. Deploy (Mumbai region). Replace the two values in CAPITALS.
gcloud run deploy eightdrops \
  --source . \
  --region asia-south1 \
  --allow-unauthenticated \
  --timeout 3600 \
  --session-affinity \
  --min-instances 1 --max-instances 1 \
  --memory 1Gi \
  --set-env-vars "GOOGLE_API_KEY=YOUR_GEMINI_API_KEY,DEMO_TOKEN=YOUR_DEMO_TOKEN"
```

When it finishes it prints **Service URL: https://eightdrops-….run.app**. Open it.

Why these flags:
- `--timeout 3600`: a voice call is one long WebSocket; the default 5 minutes would cut it.
- `--min/max-instances 1`: the demo keeps its data in one instance (SQLite), so every visitor sees the
  same requests and stock. min 1 keeps it warm (small ongoing cost; set 0 after the evaluation).
- `--allow-unauthenticated`: evaluators can open it without a Google login.

Update after code changes: run step 4 again from the `server` folder (after `git pull`).
Turn it off: `gcloud run services delete eightdrops --region asia-south1`.
