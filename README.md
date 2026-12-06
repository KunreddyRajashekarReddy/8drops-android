# 8Drops Android prototype

GitHub Actions builds the APK on every push to `main`. Download `8Drops.apk` from the `apk` branch or from the workflow run's artifacts.

The app talks to the 8Drops server (FastAPI) running on your PC:
`python -m uvicorn main:app --host 0.0.0.0 --port 5050`, then in the app's Settings tab set
`http://<PC Wi-Fi IPv4 address>:5050`. Synthetic data only; not for patient use.
