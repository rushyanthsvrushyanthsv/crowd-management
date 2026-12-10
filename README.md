[README.md](https://github.com/user-attachments/files/36172200/README.md)
# Crowd Management System

A real-time public safety and crowd monitoring web application built with **Python**, **Flask**, **OpenCV**, **ONNX Runtime (DirectML GPU on Windows / ONNX Runtime CPU on Linux)**, **SQLite**, and a responsive **White & Navy-Blue** UI compatible with desktop, laptop, and mobile browsers.

---

## Core Features
1. **Covered-Head AI Engine (`cv_engine.py`):**
   - Combines **CrowdHuman Head-Only (`models/yolov11_phd_s.onnx`, strictly Class `1` Human Head — Class `0` Person/Body excluded)**, **YOLOv8 SCUT-HEAD (`models/yolo-head-nano.onnx`)**, and **OpenCV YuNet (`models/face_detection_yunet_2023mar.onnx`)** to detect both uncovered heads and heads wearing caps, helmets, hats, scarves, or hoodies as **1 head**.
   - Hardware-accelerated via `onnxruntime-directml` (`DmlExecutionProvider` on Windows GPUs) with automatic CPU fallback and singleton model loading at startup.
2. **Front Webcam, USB & RTSP Monitoring (`Live Monitoring`):**
   - Browser `getUserMedia` WebCam with automatic device selector (`#cameraDeviceSelect`), aligned bounding-box overlay (`object-fit: contain` scaling), native FPS preview, and OpenCV DSHOW/MSMF/RTSP backend support.
3. **Full Asynchronous Uploaded Video Analysis:**
   - Analyzes uploaded MP4/AVI/MOV/MKV/WEBM videos asynchronously (`async_mode=1`) with live progress & FPS polling (`/api/video/progress`), configurable frame intervals (`Every Frame — 100% Complete Video`, `5 FPS`, `2 FPS`, `1 FPS`, `0.5 FPS`), exact coverage disclosure, separate **Current Visible Heads** vs. **Peak Visible Heads** vs. **Unique Tracked**, and playable annotated `.webm` output video.
4. **Google Maps & OSIRIS CCTV Monitoring:**
   - Interactive Google Maps / Satellite / OSM location dashboard and live public OSIRIS CCTV monitoring across UK, Hong Kong, and Singapore feeds.
5. **Multi-Channel Crowd Alerts & Sound Presets:**
   - 5 Web Audio alert sound presets (`Dispatch Chime`, `Hi-Lo Security Klaxon`, `Control Sonar Ping`, `Digital Staccato Buzzer`, `Station Transit Bell`), 30-second repeating alerts, Gmail SMTP email alerts (Fernet-encrypted credentials), optional **ntfy** mobile push alerts, physical buzzer controls, and PDF/CSV reports.

> **Privacy:** Anonymous head detection and spatial counting only — zero facial recognition or biometric identity storage.

---

## Vercel & Separate Backend Compatibility

### What Runs on Vercel
- **Frontend UI & Static Assets:** `index.html`, `static/app.js`, `app.js`
- **API & Media Proxy (`vercel.json`):** Rewrites `/api/*` and `/uploads/*` to your hosted Python backend server.

### Features That Require Separate Backend Hosting (Cannot Run on Vercel Serverless Functions)
Vercel Serverless Functions have strict bundle-size ceilings (~250 MB unzipped), short request timeouts, no GPU access, and a read-only/ephemeral filesystem. Therefore, these backend workloads **must** run on a persistent server or container (such as **Render**, **Railway**, **Fly.io**, or a Linux/Windows **VPS**):
- **ONNX Runtime + OpenCV Covered-Head Inference (`cv_engine.py`)** and ONNX weights (`~50 MB` models + CV libraries).
- **Live Webcam Frame Processing (`/api/camera/process-frame`), OpenCV USB Capture (`/api/camera/start`), and Continuous MJPEG Streams (`/api/camera/stream`, `/api/osiris/stream`).**
- **Continuous OSIRIS / RTSP CCTV Background Monitors (`camera_manager.py`, `osiris_cctv.py`).**
- **Full Asynchronous Video Analysis & WebM Video Encoding (`/api/video/upload`, `/api/video/progress`).**
- **Persistent SQLite Storage (`crowd_telemetry.db`), Uploaded Media (`/uploads/`), PDF Report Generation, and Background Alert Dispatch.**

---

## Project Deployment Setup

### 1. Verify / Prepare Model Weights (`models/`)
Included weights (all under GitHub's 100 MB per-file limit):
- `models/yolov11_phd_s.onnx` (~36.1 MB)
- `models/yolo-head-nano.onnx` (~11.7 MB)
- `models/face_detection_yunet_2023mar.onnx` (~227 KB)

Run the model verification script at any time:
```powershell
python scripts/download_models.py
```

### 2. Local Installation & Verification (Windows / VS Code)
```powershell
cd "C:\Users\ASUS\crowd management"
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
copy .env.example .env
python test_system.py
python app.py
```
Open **`http://localhost:5000/`** in Google Chrome or Microsoft Edge (`localhost` or `HTTPS` is required by browsers for `Browser WebCam` permissions).

### 3. Deploy Persistent Python Backend (Render / Railway / Fly.io / VPS)
Using the included **`Dockerfile`** or **`Procfile`** (`gunicorn`):
1. Deploy the repository root as a Python Web Service (single worker with 8 threads so singleton ONNX sessions stay loaded in memory):
   ```text
   gunicorn app:app --workers 1 --threads 8 --timeout 180 --bind 0.0.0.0:$PORT
   ```
2. Set environment variables from `.env.example`:
   - `CROWDMS_SECRET_KEY`: generate a 32-byte Fernet key (`python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`).
   - `CROWDMS_CORS_ORIGINS`: set to your Vercel domain (e.g. `https://your-app.vercel.app`) or `*`.
3. Note the deployed backend HTTPS URL (for example `https://crowd-backend.onrender.com`).

### 4. Push to GitHub & Deploy Frontend on Vercel
1. Edit **`vercel.json`** and replace `https://REPLACE_WITH_YOUR_BACKEND_HOST` with your live backend URL in both `/api/(.*)` and `/uploads/(.*)` rewrite destinations.
2. Push clean code (never commit `.env`, `.email_secret.key`, `crowd_telemetry.db`, `.venv/`, `__pycache__/`, or `uploads/` — `.gitignore` excludes them automatically):
   ```bash
   git init
   git add .
   git commit -m "Deploy Crowd Management System (Vercel frontend + Python AI backend)"
   git branch -M main
   git remote add origin https://github.com/<your-username>/<repo-name>.git
   git push -u origin main
   ```
3. Import the GitHub repository in **Vercel** (Framework Preset: **Other**, Build Command: *(empty)*, Output Directory: `.`) and click **Deploy**.
