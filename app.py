import os
import time
import json
import base64
import sqlite3
import smtplib
import socket
import ssl
import threading
import csv
import io
import re
import urllib.request
import urllib.error
from datetime import datetime
from pathlib import Path
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from flask import Flask, jsonify, request, send_from_directory, Response
from werkzeug.utils import secure_filename
import cv2
import numpy as np

from cv_engine import vision_engine
from camera_manager import CameraManager
from hardware_manager import hardware_mgr
from osiris_cctv import osiris_service, OsirisLiveMonitor

BASE_DIR = Path(__file__).resolve().parent
DB_NAME = str(BASE_DIR / "crowd_telemetry.db")
UPLOAD_DIR = BASE_DIR / "uploads"
UPLOAD_ORIGINAL = UPLOAD_DIR / "original"
UPLOAD_PROCESSED = UPLOAD_DIR / "processed"

# Ensure directories exist
UPLOAD_ORIGINAL.mkdir(parents=True, exist_ok=True)
UPLOAD_PROCESSED.mkdir(parents=True, exist_ok=True)

app = Flask(__name__, static_folder=None)
app.config["MAX_CONTENT_LENGTH"] = 120 * 1024 * 1024  # 120 MB safety upload limit


@app.after_request
def _add_cors_headers(resp):
    """Enables split Vercel frontend -> Python backend API & media calls safely."""
    allowed = (os.environ.get("CROWDMS_CORS_ORIGINS") or "*").strip()
    origin = request.headers.get("Origin") or ""
    if allowed == "*":
        resp.headers["Access-Control-Allow-Origin"] = "*"
    elif origin and origin in [o.strip() for o in allowed.split(",") if o.strip()]:
        resp.headers["Access-Control-Allow-Origin"] = origin
        resp.headers["Vary"] = "Origin"
    resp.headers["Access-Control-Allow-Methods"] = "GET, POST, PUT, DELETE, OPTIONS"
    resp.headers["Access-Control-Allow-Headers"] = "Content-Type, Authorization"
    return resp
LOCATION_ALERT_COOLDOWNS = {}
LOCATION_PUSH_COOLDOWNS = {}
_EMAIL_LOCK = threading.Lock()
_PUSH_LOCK = threading.Lock()
_VIDEO_PROGRESS_LOCK = threading.Lock()
_VIDEO_PROGRESS = {}
EMAIL_SECRET_KEY_PATH = BASE_DIR / ".email_secret.key"


def _get_email_fernet():
    """Returns server-side Fernet cipher using CROWDMS_SECRET_KEY env or local server keyfile."""
    from cryptography.fernet import Fernet
    key_env = (os.environ.get("CROWDMS_SECRET_KEY") or "").strip()
    if key_env:
        key_bytes = key_env.encode("utf-8")
    elif EMAIL_SECRET_KEY_PATH.exists():
        key_bytes = EMAIL_SECRET_KEY_PATH.read_bytes().strip()
    else:
        key_bytes = Fernet.generate_key()
        EMAIL_SECRET_KEY_PATH.write_bytes(key_bytes)
    return Fernet(key_bytes)


def _encrypt_secret(plain_text):
    if not plain_text:
        return ""
    f = _get_email_fernet()
    token = f.encrypt(plain_text.encode("utf-8")).decode("utf-8")
    return f"enc:v1:{token}"


def _decrypt_secret(stored_val):
    if not stored_val:
        return ""
    if stored_val.startswith("enc:v1:"):
        try:
            f = _get_email_fernet()
            return f.decrypt(stored_val[7:].encode("utf-8")).decode("utf-8")
        except Exception:
            return ""
    return stored_val


def _resolve_backend_smtp_config(email_addr, settings=None):
    """Resolves SMTP host & port strictly on the backend (never shown or configurable in UI)."""
    env_host = (os.environ.get("CROWDMS_SMTP_HOST") or "").strip()
    env_port = (os.environ.get("CROWDMS_SMTP_PORT") or "").strip()
    if env_host:
        try:
            return env_host, int(env_port or 587)
        except Exception:
            return env_host, 587
    domain = email_addr.split("@", 1)[1].lower() if "@" in email_addr else ""
    if domain in ("outlook.com", "hotmail.com", "live.com", "office365.com"):
        return "smtp-mail.outlook.com", 587
    if domain in ("yahoo.com", "ymail.com"):
        return "smtp.mail.yahoo.com", 465
    return "smtp.gmail.com", 465


def _open_smtp_connection(smtp_host, smtp_port, timeout=6.5):
    """
    Resilient SMTP TLS connector: tests resolved IPv6/IPv4 endpoints and falls back
    between SSL (465) and STARTTLS (587) so throttled IPv4 NAT paths do not stall TLS handshakes.
    """
    port_order = [smtp_port]
    if smtp_host == "smtp.gmail.com":
        port_order = [465, 587] if smtp_port != 587 else [587, 465]

    ctx = ssl.create_default_context()
    last_err = None

    for try_port in port_order:
        try:
            infos = socket.getaddrinfo(smtp_host, try_port, socket.AF_UNSPEC, socket.SOCK_STREAM)
        except Exception as e:
            last_err = e
            continue

        # Try up to 3 resolved endpoints for this port
        seen_ips = set()
        for fam, _, _, _, sockaddr in infos:
            ip = sockaddr[0]
            if ip in seen_ips:
                continue
            seen_ips.add(ip)
            if len(seen_ips) > 3:
                break
            raw_sock = None
            try:
                raw_sock = socket.create_connection((ip, try_port), timeout=timeout)
                if try_port == 465:
                    tls_sock = ctx.wrap_socket(raw_sock, server_hostname=smtp_host)
                    srv = smtplib.SMTP_SSL(timeout=timeout)
                    srv.sock = tls_sock
                    srv.file = tls_sock.makefile("rb")
                    srv._host = smtp_host
                    code, _ = srv.getreply()
                    if code != 220:
                        srv.close()
                        raise smtplib.SMTPConnectError(code, "Unexpected SSL greeting")
                    srv.ehlo()
                    return srv
                else:
                    srv = smtplib.SMTP(timeout=timeout)
                    srv.sock = raw_sock
                    srv.file = raw_sock.makefile("rb")
                    srv._host = smtp_host
                    code, _ = srv.getreply()
                    if code != 220:
                        srv.close()
                        raise smtplib.SMTPConnectError(code, "Unexpected STARTTLS greeting")
                    srv.ehlo()
                    srv.starttls(context=ctx)
                    srv.ehlo()
                    return srv
            except Exception as e:
                last_err = e
                if raw_sock is not None:
                    try:
                        raw_sock.close()
                    except Exception:
                        pass

    if last_err is not None:
        raise last_err
    raise smtplib.SMTPConnectError(421, f"Unable to connect to {smtp_host}")


def _verify_smtp_credentials(smtp_host, smtp_port, smtp_user, smtp_pass):
    """Verifies SMTP authentication on backend with bounded timeout."""
    if smtp_host == "smtp.gmail.com":
        clean_pw = (smtp_pass or "").replace(" ", "")
        if len(clean_pw) != 16 or not clean_pw.isalnum():
            return (
                False,
                f"Gmail requires a 16-character Google App Password (entered {len(clean_pw)} chars). Ordinary Gmail login passwords are blocked by Google — create one at myaccount.google.com/apppasswords."
            )
        smtp_pass = clean_pw
    try:
        server = _open_smtp_connection(smtp_host, smtp_port, timeout=7.0)
        server.login(smtp_user, smtp_pass)
        server.quit()
        return True, None
    except (smtplib.SMTPAuthenticationError, smtplib.SMTPServerDisconnected) as e:
        code = getattr(e, "smtp_code", "disconnected")
        return False, f"Gmail/SMTP rejected authentication ({code}). Enable 2-Step Verification and use a valid 16-character Google App Password."
    except Exception as e:
        return False, f"Connection failed ({type(e).__name__}): {e}"


def _on_live_camera_alert(alert_payload):
    """Non-blocking callback invoked when live Camera/RTSP/Webcam/OSIRIS triggers or repeats an alert."""
    try:
        sev = alert_payload.get("density_level", "High")
        hardware_mgr.trigger_physical_buzzer(severity=sev)
        res = send_email_alert(alert_payload)
        try:
            send_mobile_push_alert(alert_payload)
        except Exception:
            pass
        alert_id = alert_payload.get("alert_id")
        if alert_id:
            conn = get_db_connection()
            conn.execute(
                "UPDATE alerts SET email_status = ?, recipient_email = ?, email_error = ? WHERE id = ?",
                (
                    res.get("status", "FAILED"),
                    ", ".join(res.get("recipients", [])),
                    res.get("error") or res.get("message"),
                    alert_id,
                ),
            )
            conn.commit()
            conn.close()
    except Exception:
        pass


camera_mgr = CameraManager(DB_NAME, alert_callback=_on_live_camera_alert)
osiris_mgr = OsirisLiveMonitor(DB_NAME, alert_callback=_on_live_camera_alert)

@app.errorhandler(413)
def handle_file_too_large(e):
    return jsonify({"error": "Uploaded file exceeds maximum allowed size (Image max 25 MB, Video max 100 MB)."}), 413

ALLOWED_EXTENSIONS = {"jpg", "jpeg", "png"}
ALLOWED_VIDEO_EXTENSIONS = {"mp4", "avi", "mov", "mkv", "webm"}

def allowed_file(filename):
    return "." in filename and filename.rsplit(".", 1)[1].lower() in ALLOWED_EXTENSIONS

def allowed_video_file(filename):
    return "." in filename and filename.rsplit(".", 1)[1].lower() in ALLOWED_VIDEO_EXTENSIONS

# Zone simulator definitions removed - strictly real-world crowd monitoring

def get_db_connection():
    conn = sqlite3.connect(DB_NAME, timeout=8.0)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    """Initializes all SQLite tables and runs safe column migrations."""
    conn = get_db_connection()
    cursor = conn.cursor()

    # 1. Preserved: Zone spatial telemetry
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS zone_telemetry (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            zone_id TEXT NOT NULL,
            headcount INTEGER NOT NULL,
            density REAL NOT NULL,
            velocity_variance REAL NOT NULL,
            kinetic_pressure REAL NOT NULL,
            predicted_5min_density REAL NOT NULL,
            risk_level TEXT NOT NULL,
            timestamp DATETIME DEFAULT CURRENT_TIMESTAMP
        )
    """)

    # 2. Preserved: Autonomous Rerouting Ledger
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS autonomous_actions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_zone TEXT NOT NULL,
            target_zone TEXT NOT NULL,
            trigger_pressure REAL NOT NULL,
            action_directive TEXT NOT NULL,
            status TEXT DEFAULT 'ACTIVE',
            timestamp DATETIME DEFAULT CURRENT_TIMESTAMP
        )
    """)

    # 3. Locations (Enhanced for Multi-Camera & Physical Dimensions)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS locations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            area TEXT,
            city TEXT,
            latitude REAL NOT NULL,
            longitude REAL NOT NULL,
            area_sqm REAL DEFAULT 150.0,
            address TEXT,
            monitoring_source TEXT DEFAULT 'None Connected',
            last_monitored_at DATETIME,
            camera_count INTEGER DEFAULT 0,
            contact_phone TEXT,
            supervisor_phone TEXT,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )
    """)

    for col, col_def in [
        ("area_sqm", "REAL DEFAULT 150.0"),
        ("address", "TEXT"),
        ("monitoring_source", "TEXT DEFAULT 'None Connected'"),
        ("last_monitored_at", "DATETIME"),
        ("camera_count", "INTEGER DEFAULT 0"),
        ("contact_phone", "TEXT"),
        ("supervisor_phone", "TEXT")
    ]:
        try:
            cursor.execute(f"ALTER TABLE locations ADD COLUMN {col} {col_def}")
        except Exception:
            pass

    # 4. Cameras (Multiple Cameras per Location - Built-in Webcam, USB, RTSP, DVR/NVR)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS cameras (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            location_id INTEGER NOT NULL,
            camera_name TEXT NOT NULL,
            camera_type TEXT DEFAULT 'webcam',
            stream_url TEXT DEFAULT '0',
            status TEXT DEFAULT 'ACTIVE',
            fps REAL DEFAULT 30.0,
            resolution TEXT DEFAULT '1280x720',
            position_desc TEXT,
            connection_state TEXT DEFAULT 'NOT_TESTED',
            last_checked_at DATETIME,
            last_error TEXT,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(location_id) REFERENCES locations(id) ON DELETE CASCADE
        )
    """)
    for col, col_def in [
        ("position_desc", "TEXT"),
        ("connection_state", "TEXT DEFAULT 'NOT_TESTED'"),
        ("last_checked_at", "DATETIME"),
        ("last_error", "TEXT")
    ]:
        try:
            cursor.execute(f"ALTER TABLE cameras ADD COLUMN {col} {col_def}")
        except Exception:
            pass

    # 4B. Real Email Notification Delivery Audit Log
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS email_notifications (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            alert_id INTEGER,
            location_id INTEGER,
            location_name TEXT,
            severity TEXT,
            headcount INTEGER DEFAULT 0,
            source TEXT,
            recipients TEXT,
            subject TEXT,
            status TEXT NOT NULL,
            error_message TEXT,
            is_test INTEGER DEFAULT 0,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )
    """)

    # 5. Camera Monitoring Sessions
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS camera_sessions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            location_id INTEGER,
            session_name TEXT NOT NULL,
            status TEXT DEFAULT 'STOPPED',
            started_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            ended_at DATETIME,
            peak_count INTEGER DEFAULT 0,
            latest_count INTEGER DEFAULT 0,
            latest_density_level TEXT DEFAULT 'Low',
            FOREIGN KEY(location_id) REFERENCES locations(id) ON DELETE SET NULL
        )
    """)

    # 6. Image Analysis Records (with Side-by-Side & Head Count)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS image_records (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            location_id INTEGER,
            file_name TEXT NOT NULL,
            original_path TEXT,
            processed_path TEXT,
            side_by_side_path TEXT,
            estimated_count INTEGER NOT NULL,
            density_level TEXT NOT NULL,
            density_per_sqm REAL DEFAULT 0.0,
            roi_json TEXT,
            accuracy_note TEXT,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(location_id) REFERENCES locations(id) ON DELETE SET NULL
        )
    """)
    try:
        cursor.execute("ALTER TABLE image_records ADD COLUMN side_by_side_path TEXT")
        cursor.execute("ALTER TABLE image_records ADD COLUMN density_per_sqm REAL DEFAULT 0.0")
    except Exception:
        pass

    # 7. Video Analysis Records
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS video_records (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            location_id INTEGER,
            file_name TEXT NOT NULL,
            original_path TEXT,
            peak_processed_path TEXT,
            duration_seconds REAL DEFAULT 0.0,
            total_frames INTEGER DEFAULT 0,
            sampled_frames INTEGER DEFAULT 0,
            average_count REAL DEFAULT 0.0,
            peak_count INTEGER DEFAULT 0,
            peak_density_level TEXT DEFAULT 'Low',
            peak_density_per_sqm REAL DEFAULT 0.0,
            annotated_video_path TEXT,
            timeline_json TEXT,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(location_id) REFERENCES locations(id) ON DELETE SET NULL
        )
    """)
    try:
        cursor.execute("ALTER TABLE video_records ADD COLUMN annotated_video_path TEXT")
    except Exception:
        pass

    # 8. Unified Telemetry Logs
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS telemetry_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_type TEXT NOT NULL,
            source_id INTEGER,
            location_id INTEGER,
            headcount INTEGER NOT NULL,
            density_level TEXT NOT NULL,
            density_per_sqm REAL DEFAULT 0.0,
            details TEXT,
            timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(location_id) REFERENCES locations(id) ON DELETE SET NULL
        )
    """)
    try:
        cursor.execute("ALTER TABLE telemetry_logs ADD COLUMN density_per_sqm REAL DEFAULT 0.0")
    except Exception:
        pass

    # 9. Real-time Alerts & Incident Ledger
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS alerts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            location_id INTEGER,
            location_name TEXT,
            source TEXT NOT NULL,
            density_level TEXT NOT NULL,
            severity TEXT DEFAULT 'Warning',
            message TEXT NOT NULL,
            headcount INTEGER NOT NULL,
            density_per_sqm REAL DEFAULT 0.0,
            recommended_action TEXT,
            recipient_email TEXT,
            email_status TEXT DEFAULT 'NOT_SENT',
            email_error TEXT,
            is_acknowledged INTEGER DEFAULT 0,
            acknowledged_at DATETIME,
            acknowledged_by TEXT,
            is_resolved INTEGER DEFAULT 0,
            resolved_at DATETIME,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(location_id) REFERENCES locations(id) ON DELETE SET NULL
        )
    """)
    for col, col_def in [
        ("location_name", "TEXT"),
        ("severity", "TEXT DEFAULT 'Warning'"),
        ("density_per_sqm", "REAL DEFAULT 0.0"),
        ("recommended_action", "TEXT"),
        ("recipient_email", "TEXT"),
        ("email_status", "TEXT DEFAULT 'NOT_SENT'"),
        ("email_error", "TEXT"),
        ("is_acknowledged", "INTEGER DEFAULT 0"),
        ("acknowledged_at", "DATETIME"),
        ("acknowledged_by", "TEXT"),
        ("resolved_at", "DATETIME")
    ]:
        try:
            cursor.execute(f"ALTER TABLE alerts ADD COLUMN {col} {col_def}")
        except Exception:
            pass

    # 10. System Settings (Thresholds, SMTP & Emergency Call Contacts)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS system_settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        )
    """)

    defaults = {
        "threshold_crowd_alert": "3",
        "threshold_critical_alert": "6",
        "threshold_low": "2",
        "threshold_medium": "3",
        "threshold_high": "6",
        "email_enabled": "0",
        "email_admin": "",
        "email_recipients": "",
        "smtp_host": "smtp.gmail.com",
        "smtp_port": "587",
        "smtp_username": "",
        "smtp_password": "",
        "email_triggers": "HIGH,CRITICAL",
        "email_repeat_seconds": "30",
        "ntfy_enabled": "0",
        "ntfy_topic": "",
        "ntfy_server": "https://ntfy.sh",
        "push_connection_status": "NOT_CONFIGURED",
        "push_connection_error": "",
        "alert_cooldown_minutes": "0.5",
        "perf_frame_skip": "2",
        "perf_max_width": "640",
        "perf_sensitivity": "normal",
        "buzzer_mode": "none",
        "buzzer_serial_port": "",
        "buzzer_baud_rate": "9600",
        "buzzer_http_url": "",
        "server_speaker_enabled": "0",
        "emergency_phone": "112",
        "security_phone": "+91 98765 43210",
        "supervisor_phone": "+91 98765 43211",
        "emergency_template": "EMERGENCY CROWD ALERT: Safety threshold exceeded at {location}. Estimated headcount: {count} ({density} persons/sqm). Action: {action}. Dashboard: http://localhost:5000"
    }
    try:
        cursor.execute("PRAGMA journal_mode=WAL")
    except Exception:
        pass
    for k, v in defaults.items():
        cursor.execute("INSERT OR IGNORE INTO system_settings (key, value) VALUES (?, ?)", (k, v))
    cursor.execute("INSERT OR IGNORE INTO system_settings (key, value) VALUES ('threshold_crowd_alert', '3')")
    cursor.execute("INSERT OR IGNORE INTO system_settings (key, value) VALUES ('threshold_critical_alert', '6')")
    cursor.execute("INSERT OR IGNORE INTO system_settings (key, value) VALUES ('emergency_phone', '112')")
    cursor.execute("SELECT value FROM system_settings WHERE key = 'threshold_low'")
    t_row = cursor.fetchone()
    if t_row and t_row[0] == "15":
        cursor.execute("UPDATE system_settings SET value = '2' WHERE key = 'threshold_low'")
        cursor.execute("UPDATE system_settings SET value = '3' WHERE key = 'threshold_medium'")
        cursor.execute("UPDATE system_settings SET value = '5' WHERE key = 'threshold_high'")

    # Seed initial smart-city monitoring locations if empty
    cursor.execute("SELECT COUNT(*) FROM locations")
    if cursor.fetchone()[0] == 0:
        sample_locs = [
            ("City Center Mall", "Central Atrium", "Downtown Metro", 40.7580, -73.9855, 350.0, "100 Broadway Ave, Downtown Metro", "Surveillance Image", 2),
            ("North Gate Security Plaza", "Entry Gates", "North District", 40.7592, -73.9840, 180.0, "Gate 1, Transit Way, North District", "CCTV Camera 1", 1),
            ("West Open Amphitheater", "Public Park", "Civic Center", 40.7549, -73.9841, 500.0, "Civic Commons, Downtown", "None Connected", 0),
            ("East Transit Corridor", "Pedestrian Walkway", "Commercial Sector", 40.7562, -73.9870, 120.0, "Corridor B, Commercial Sector", "None Connected", 0),
            ("Harbor Ferry Terminal", "Waterfront Dock", "Bay Area", 40.7512, -73.9910, 220.0, "Pier 4, Bay Area", "None Connected", 0)
        ]
        cursor.executemany("""
            INSERT INTO locations (name, area, city, latitude, longitude, area_sqm, address, monitoring_source, camera_count)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, sample_locs)

    # Ensure Shivamogga, Karnataka is registered
    cursor.execute("SELECT id FROM locations WHERE name LIKE '%Shivamogga%'")
    if not cursor.fetchone():
        cursor.execute("""
            INSERT INTO locations (name, area, city, latitude, longitude, area_sqm, address, monitoring_source, camera_count)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, ("Shivamogga City Center", "Gandhi Park Concourse", "Shivamogga, Karnataka", 13.9326, 75.5750, 400.0, "Gandhi Park Road, Shivamogga, Karnataka 577201", "Webcam", 1))

    # Seed default local webcam entry if cameras table is empty (RTSP streams added explicitly by user)
    cursor.execute("SELECT COUNT(*) FROM cameras")
    if cursor.fetchone()[0] == 0:
        cursor.execute("SELECT id FROM locations LIMIT 2")
        loc_rows = cursor.fetchall()
        if loc_rows:
            sample_cams = [
                (loc_rows[0][0], "Primary Built-in Laptop Webcam", "webcam", "0", "ACTIVE", 30.0, "640x480", "Main Concourse Live View", "NOT_TESTED")
            ]
            cursor.executemany("""
                INSERT INTO cameras (location_id, camera_name, camera_type, stream_url, status, fps, resolution, position_desc, connection_state)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, sample_cams)

    conn.commit()
    conn.close()
    sync_runtime_config_from_db()


def sync_runtime_config_from_db():
    """Applies saved performance & hardware buzzer settings from SQLite at startup and on update."""
    try:
        conn = get_db_connection()
        rows = conn.execute("SELECT key, value FROM system_settings").fetchall()
        conn.close()
        s = {r["key"]: r["value"] for r in rows}
        frame_skip = int(s.get("perf_frame_skip", 2))
        max_width = int(s.get("perf_max_width", 640))
        sensitivity = s.get("perf_sensitivity", "normal")
        camera_mgr.update_performance_config(frame_skip=frame_skip, max_width=max_width, sensitivity=sensitivity)
        vision_engine.live_max_width = max_width
        hardware_mgr.configure_buzzer(
            mode=s.get("buzzer_mode", "none"),
            serial_port=s.get("buzzer_serial_port", ""),
            baud_rate=s.get("buzzer_baud_rate", 9600),
            http_url=s.get("buzzer_http_url", ""),
            server_speaker=s.get("server_speaker_enabled", "0") in ("1", "true", "True"),
        )
    except Exception:
        pass


def _log_email_notification(alert_id, location_id, location_name, severity, headcount, source, recipients, subject, status, error_msg=None, is_test=False):
    try:
        conn = get_db_connection()
        conn.execute("""
            INSERT INTO email_notifications
            (alert_id, location_id, location_name, severity, headcount, source, recipients, subject, status, error_message, is_test)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            alert_id,
            location_id if isinstance(location_id, int) else None,
            str(location_name or "Monitored Site"),
            str(severity or "HIGH"),
            int(headcount or 0),
            str(source or "Surveillance"),
            ", ".join(recipients) if isinstance(recipients, (list, tuple)) else str(recipients or ""),
            str(subject or ""),
            str(status),
            str(error_msg) if error_msg else None,
            1 if is_test else 0,
        ))
        conn.commit()
        conn.close()
    except Exception:
        pass


def send_email_alert(alert_data, force=False, is_test=False):
    """
    Sends automated email alerts via secure Gmail/SMTP when crowd thresholds are exceeded.
    Supports 30-second repeat notifications while the condition stays active and logs every delivery attempt.
    """
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT key, value FROM system_settings")
    settings = {r["key"]: r["value"] for r in cursor.fetchall()}
    conn.close()

    loc_id = alert_data.get("location_id") or "global"
    loc_name = alert_data.get("location_name", "Monitored Site")
    headcount = int(alert_data.get("headcount") or 0)
    alert_level = str(alert_data.get("density_level", "HIGH")).upper()
    source = alert_data.get("source", "Surveillance Camera")
    alert_id = alert_data.get("alert_id")

    recipients_str = (alert_data.get("override_recipient") or settings.get("email_recipients", "") or "").strip()
    recipients = [r.strip() for r in recipients_str.split(",") if r.strip()]
    if not recipients and settings.get("email_admin") and settings.get("email_admin") != "admin@crowdms.local":
        recipients = [settings.get("email_admin").strip()]

    if not force and settings.get("email_enabled", "0") not in ("1", "true", "True"):
        return {"sent": False, "status": "DISABLED", "recipients": recipients, "message": "Email alerts are disabled in Email Settings."}

    triggers = [t.strip().upper() for t in settings.get("email_triggers", "HIGH,CRITICAL").split(",")]
    if not force and alert_level not in triggers:
        return {"sent": False, "status": "LEVEL_FILTERED", "recipients": recipients, "message": f"Alert level {alert_level} excluded by trigger filter."}

    try:
        repeat_sec = max(15, int(float(settings.get("email_repeat_seconds", 30))))
    except Exception:
        repeat_sec = 30

    now = datetime.now()
    if not force and loc_id in LOCATION_ALERT_COOLDOWNS:
        elapsed = (now - LOCATION_ALERT_COOLDOWNS[loc_id]).total_seconds()
        if elapsed < repeat_sec - 1:
            remaining = int(repeat_sec - elapsed)
            return {"sent": False, "status": "COOLDOWN_SUPPRESSED", "recipients": recipients, "message": f"Next email repeat in {remaining}s."}

    if not recipients:
        err_msg = "No recipient email configured. Save a recipient address in Email Settings."
        if is_test or settings.get("email_enabled", "0") in ("1", "true", "True"):
            _log_email_notification(alert_id, loc_id, loc_name, alert_level, headcount, source, [], "Crowd Alert Notification", "NO_RECIPIENT", err_msg, is_test=is_test)
        return {"sent": False, "status": "NO_RECIPIENT", "recipients": [], "error": err_msg, "message": err_msg}

    smtp_user = (settings.get("smtp_username") or settings.get("email_admin") or "").strip()
    smtp_pass = _decrypt_secret(settings.get("smtp_password", "") or "")
    smtp_host, smtp_port = _resolve_backend_smtp_config(smtp_user, settings)
    if smtp_host == "smtp.gmail.com" and smtp_pass:
        smtp_pass = smtp_pass.replace(" ", "")

    if not smtp_host or not smtp_user or not smtp_pass:
        missing = []
        if not smtp_user:
            missing.append("Email Address")
        if not smtp_pass:
            missing.append("Email Password")
        err_msg = "Missing email credentials: " + ", ".join(missing) + ". Configure them in Email Settings."
        _log_email_notification(alert_id, loc_id, loc_name, alert_level, headcount, source, recipients, f"[{alert_level} CROWD ALERT] {loc_name}", "NOT_CONFIGURED", err_msg, is_test=is_test)
        return {"sent": False, "status": "NOT_CONFIGURED", "recipients": recipients, "error": err_msg, "message": err_msg}

    if smtp_host == "smtp.gmail.com" and (len(smtp_pass) != 16 or not smtp_pass.isalnum()):
        err_msg = (
            f"Gmail requires a 16-character Google App Password (saved password has {len(smtp_pass)} chars). "
            "Open myaccount.google.com/apppasswords, generate a 16-character App Password, and click Save Settings."
        )
        _log_email_notification(alert_id, loc_id, loc_name, alert_level, headcount, source, recipients, f"[{alert_level} CROWD ALERT] {loc_name}", "FAILED", err_msg, is_test=is_test)
        return {"sent": False, "status": "FAILED", "recipients": recipients, "error": err_msg, "message": err_msg}

    subject = f"{'[TEST] ' if is_test else ''}[{alert_level} CROWD ALERT] {loc_name} ({headcount} heads)"
    if alert_level == "CRITICAL":
        subject += " - Immediate Attention Required"

    badge_color = "#dc2626" if alert_level == "CRITICAL" else "#ea580c"
    actions_list = alert_data.get("recommended_actions", [])
    if isinstance(actions_list, str):
        actions_list = [actions_list]
    elif not actions_list:
        actions_list = ["Notify onsite security and assess crowd conditions.", "Keep exits clear and monitor entry flow."]

    html_content = f"""
    <!DOCTYPE html>
    <html>
    <head><style>
        body {{ font-family: 'Segoe UI', Arial, sans-serif; background: #f8fafc; color: #0f172a; padding: 20px; }}
        .card {{ background: #ffffff; border-radius: 8px; padding: 24px; border: 1px solid #cbd5e1; max-width: 600px; margin: auto; }}
        .badge {{ display: inline-block; padding: 5px 14px; border-radius: 4px; font-weight: bold; font-size: 13px; color: #fff; background: {badge_color}; }}
        .metric-box {{ background: #f1f5f9; border-radius: 6px; padding: 14px; margin: 14px 0; border: 1px solid #cbd5e1; }}
        ul {{ margin: 8px 0; padding-left: 20px; color: #334155; }}
        li {{ margin-bottom: 4px; }}
    </style></head>
    <body>
        <div class="card">
            <h2 style="color: #0f2957; margin-top: 0; font-size: 20px;">CROWD MANAGEMENT SYSTEM</h2>
            <div class="badge">{alert_level} CROWD ALERT {'(SMTP TEST)' if is_test else ''}</div>
            <p style="color: #475569; font-size: 14px;">Automated safety notification from head-based computer vision surveillance.</p>
            <div class="metric-box">
                <div style="margin-bottom: 6px;"><strong>Venue / Location:</strong> {loc_name}</div>
                <div style="margin-bottom: 6px;"><strong>Detected Headcount:</strong> <span style="font-size: 18px; color: #0f2957; font-weight: bold;">{headcount}</span> heads</div>
                <div style="margin-bottom: 6px;"><strong>Crowd Density:</strong> {alert_data.get('density_per_sqm', '--')} persons / m&sup2;</div>
                <div style="margin-bottom: 6px;"><strong>Source:</strong> {source}</div>
                <div style="margin-bottom: 6px;"><strong>Timestamp:</strong> {alert_data.get('timestamp', now.strftime('%Y-%m-%d %H:%M:%S'))}</div>
                <div><strong>Reference ID:</strong> #{alert_data.get('alert_ref_id', 'ALT-LIVE')}</div>
            </div>
            <h4 style="color: #0f172a; margin-bottom: 6px;">Recommended Action:</h4>
            <ul>{"".join(f"<li>{act}</li>" for act in actions_list)}</ul>
        </div>
    </body>
    </html>
    """

    with _EMAIL_LOCK:
        try:
            msg = MIMEMultipart("alternative")
            msg["Subject"] = subject
            msg["From"] = f"Crowd Management System <{smtp_user}>"
            msg["To"] = ", ".join(recipients)
            msg.attach(MIMEText(html_content, "html"))

            server = _open_smtp_connection(smtp_host, smtp_port, timeout=7.0)
            server.login(smtp_user, smtp_pass)
            server.sendmail(smtp_user, recipients, msg.as_string())
            server.quit()

            if not is_test:
                LOCATION_ALERT_COOLDOWNS[loc_id] = now
            _log_email_notification(alert_id, loc_id, loc_name, alert_level, headcount, source, recipients, subject, "SENT", None, is_test=is_test)
            return {"sent": True, "status": "SENT", "recipients": recipients}
        except (smtplib.SMTPAuthenticationError, smtplib.SMTPServerDisconnected) as e:
            code = getattr(e, "smtp_code", "disconnected")
            err_msg = f"Gmail/SMTP rejected authentication ({code}). For Gmail, enable 2-Step Verification and enter a 16-character Google App Password (not your ordinary Gmail password)."
            _log_email_notification(alert_id, loc_id, loc_name, alert_level, headcount, source, recipients, subject, "FAILED", err_msg, is_test=is_test)
            return {"sent": False, "status": "FAILED", "recipients": recipients, "error": err_msg}
        except Exception as e:
            err_msg = f"{type(e).__name__}: {e}"
            _log_email_notification(alert_id, loc_id, loc_name, alert_level, headcount, source, recipients, subject, "FAILED", err_msg, is_test=is_test)
            return {"sent": False, "status": "FAILED", "recipients": recipients, "error": err_msg}


def send_mobile_push_alert(alert_data, force=False, is_test=False):
    """
    Sends urgent mobile push notifications to the free ntfy Android/iPhone app
    (no email password or API key required). Respects 30-second repeat cooldown.
    """
    conn = get_db_connection()
    settings = {r["key"]: r["value"] for r in conn.execute("SELECT key, value FROM system_settings").fetchall()}
    conn.close()

    if not force and settings.get("ntfy_enabled", "0") not in ("1", "true", "True"):
        return {"sent": False, "status": "DISABLED", "message": "Mobile Push alerts not enabled."}

    topic_raw = (alert_data.get("override_topic") or settings.get("ntfy_topic") or "").strip()
    topic = re.sub(r"[^A-Za-z0-9_-]", "", topic_raw)
    if not topic:
        return {"sent": False, "status": "NOT_CONFIGURED", "error": "Enter a private Phone Channel Name first."}

    loc_id = alert_data.get("location_id") or "global"
    now = datetime.now()
    if not force and loc_id in LOCATION_PUSH_COOLDOWNS:
        elapsed = (now - LOCATION_PUSH_COOLDOWNS[loc_id]).total_seconds()
        if elapsed < 29.0:
            return {"sent": False, "status": "COOLDOWN_SUPPRESSED", "message": f"Next push in {int(30 - elapsed)}s."}

    ntfy_server = (settings.get("ntfy_server") or "https://ntfy.sh").strip().rstrip("/")
    loc_name = str(alert_data.get("location_name") or "Monitored Site")
    headcount = int(alert_data.get("headcount") or 0)
    level = str(alert_data.get("density_level") or "HIGH").upper()
    source = str(alert_data.get("source") or "Surveillance")
    prio = "urgent" if level == "CRITICAL" else "high"
    title_txt = f"{'[TEST] ' if is_test else ''}{level} CROWD ALERT ({headcount} heads)"
    body_txt = (
        f"Location: {loc_name}\n"
        f"Visible Heads: {headcount}\n"
        f"Source: {source}\n"
        f"Time: {now.strftime('%Y-%m-%d %H:%M:%S')}"
    )

    with _PUSH_LOCK:
        try:
            url = f"{ntfy_server}/{topic}"
            req = urllib.request.Request(
                url,
                data=body_txt.encode("utf-8"),
                headers={
                    "Title": title_txt.encode("ascii", "ignore").decode("ascii") or "CROWD ALERT",
                    "Priority": prio,
                    "Tags": "rotating_light,warning",
                },
            )
            with urllib.request.urlopen(req, timeout=8.0) as resp:
                if resp.status >= 400:
                    raise RuntimeError(f"ntfy HTTP {resp.status}")
            if not is_test:
                LOCATION_PUSH_COOLDOWNS[loc_id] = now
            return {"sent": True, "status": "SENT", "topic": topic, "server": ntfy_server}
        except Exception as e:
            return {"sent": False, "status": "FAILED", "topic": topic, "error": f"{type(e).__name__}: {e}"}

def generate_alerts_pdf(alerts_list, summary_stats):
    """
    Generates a high-quality PDF Municipal Crowd Telemetry & Incident Report.
    """
    from reportlab.lib.pagesizes import letter
    from reportlab.lib import colors
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, HRFlowable
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle

    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=letter, rightMargin=36, leftMargin=36, topMargin=36, bottomMargin=36)
    story = []
    styles = getSampleStyleSheet()

    title_style = ParagraphStyle(
        'DocTitle',
        parent=styles['Heading1'],
        fontName='Helvetica-Bold',
        fontSize=18,
        textColor=colors.HexColor('#0f172a'),
        spaceAfter=4
    )
    sub_style = ParagraphStyle(
        'DocSub',
        parent=styles['Normal'],
        fontName='Helvetica',
        fontSize=9,
        textColor=colors.HexColor('#64748b'),
        spaceAfter=14
    )
    cell_style = ParagraphStyle(
        'CellText',
        parent=styles['Normal'],
        fontName='Helvetica',
        fontSize=8,
        leading=10,
        textColor=colors.HexColor('#1e293b')
    )
    cell_bold = ParagraphStyle(
        'CellBold',
        parent=styles['Normal'],
        fontName='Helvetica-Bold',
        fontSize=8,
        leading=10,
        textColor=colors.HexColor('#0f172a')
    )
    header_cell = ParagraphStyle(
        'HeaderCell',
        parent=styles['Normal'],
        fontName='Helvetica-Bold',
        fontSize=8,
        leading=10,
        textColor=colors.white
    )

    story.append(Paragraph("CROWD MANAGEMENT SYSTEM", title_style))
    story.append(Paragraph(f"MUNICIPAL SURVEILLANCE & PUBLIC SAFETY COMPLIANCE REPORT &bull; Generated: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')} &bull; Operator: Officer Vance (Safety Operations Desk)", sub_style))
    story.append(HRFlowable(width="100%", thickness=1.5, color=colors.HexColor('#0284c7'), spaceAfter=14))

    total_alerts = summary_stats.get('total', len(alerts_list))
    crit_count = summary_stats.get('critical', sum(1 for a in alerts_list if str(a.get('density_level', '')).upper() == 'CRITICAL'))
    high_count = summary_stats.get('high', sum(1 for a in alerts_list if str(a.get('density_level', '')).upper() == 'HIGH'))
    resolved_count = summary_stats.get('resolved', sum(1 for a in alerts_list if a.get('is_resolved') == 1))

    summary_data = [
        [
            Paragraph("<b>Total Logged Incidents</b>", cell_bold),
            Paragraph("<b>Critical Alerts</b>", cell_bold),
            Paragraph("<b>High Alerts</b>", cell_bold),
            Paragraph("<b>Resolved Events</b>", cell_bold)
        ],
        [
            Paragraph(f"<font size=12 color='#0284c7'><b>{total_alerts}</b></font>", cell_style),
            Paragraph(f"<font size=12 color='#ef4444'><b>{crit_count}</b></font>", cell_style),
            Paragraph(f"<font size=12 color='#f97316'><b>{high_count}</b></font>", cell_style),
            Paragraph(f"<font size=12 color='#10b981'><b>{resolved_count}</b></font>", cell_style)
        ]
    ]
    sum_table = Table(summary_data, colWidths=[135, 135, 135, 135])
    sum_table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, -1), colors.HexColor('#f8fafc')),
        ('BOX', (0, 0), (-1, -1), 1, colors.HexColor('#cbd5e1')),
        ('INNERGRID', (0, 0), (-1, -1), 0.5, colors.HexColor('#e2e8f0')),
        ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 6),
        ('TOPPADDING', (0, 0), (-1, -1), 6)
    ]))
    story.append(sum_table)
    story.append(Spacer(1, 14))

    story.append(Paragraph("<b>INCIDENT & SAFETY ADVISORY LOGS</b>", styles['Heading3']))
    
    table_headers = [
        Paragraph("ID", header_cell),
        Paragraph("Date & Time", header_cell),
        Paragraph("Location / Monitored Site", header_cell),
        Paragraph("Headcount", header_cell),
        Paragraph("Density Level", header_cell),
        Paragraph("Source", header_cell),
        Paragraph("Email Status", header_cell),
        Paragraph("Resolution", header_cell)
    ]
    table_rows = [table_headers]

    for alt in alerts_list[:40]:
        level = str(alt.get('density_level', 'Low')).upper()
        level_color = '#ef4444' if level == 'CRITICAL' else ('#f97316' if level == 'HIGH' else ('#f59e0b' if level in ('MODERATE', 'MEDIUM') else '#10b981'))
        resolved_str = "Resolved" if alt.get('is_resolved') == 1 else "Active"
        ack_str = " (Ack)" if alt.get('is_acknowledged') == 1 else ""

        table_rows.append([
            Paragraph(f"#{alt.get('id', '')}", cell_style),
            Paragraph(str(alt.get('created_at', ''))[:19], cell_style),
            Paragraph(str(alt.get('location_name') or 'General Area'), cell_bold),
            Paragraph(f"<b>{alt.get('headcount', 0)}</b>", cell_style),
            Paragraph(f"<font color='{level_color}'><b>{level}</b></font>", cell_style),
            Paragraph(str(alt.get('source', '')), cell_style),
            Paragraph(str(alt.get('email_status', 'NOT_SENT')), cell_style),
            Paragraph(f"{resolved_str}{ack_str}", cell_style)
        ])

    alert_table = Table(table_rows, colWidths=[36, 85, 130, 48, 65, 54, 62, 60])
    alert_table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#0f172a')),
        ('BOX', (0, 0), (-1, -1), 1, colors.HexColor('#94a3b8')),
        ('INNERGRID', (0, 0), (-1, -1), 0.5, colors.HexColor('#e2e8f0')),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('TOPPADDING', (0, 0), (-1, -1), 4),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
        ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#f8fafc')])
    ]))
    story.append(alert_table)

    story.append(Spacer(1, 18))
    story.append(Paragraph(
        "<b>Notice of Compliance:</b> Crowd metrics derived from pure classical computer vision and OpenCV. "
        "No facial recognition, generative AI, or personal identity data is captured, analyzed, or stored. "
        "Report certified by Municipal Crowd Safety Telemetry Platform.", sub_style
    ))

    doc.build(story)
    buffer.seek(0)
    return buffer.getvalue()

def get_current_thresholds():
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT key, value FROM system_settings")
    rows = cursor.fetchall()
    conn.close()
    settings = {r["key"]: r["value"] for r in rows}
    alert_thresh = int(settings.get("threshold_crowd_alert", 3))
    crit_thresh = int(settings.get("threshold_critical_alert", max(alert_thresh + 1, int(settings.get("threshold_high", 6)))))
    return {
        "alert_threshold": alert_thresh,
        "critical_threshold": crit_thresh,
        "low": int(settings.get("threshold_low", max(1, alert_thresh - 1))),
        "medium": int(settings.get("threshold_medium", alert_thresh)),
        "high": int(settings.get("threshold_high", crit_thresh))
    }

# ----------------- Frontend & Static Routes -----------------

@app.route("/")
def index():
    resp = send_from_directory(BASE_DIR, "index.html")
    resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    return resp

@app.route("/static/<path:filename>")
def static_files(filename):
    static_dir = BASE_DIR / "static"
    if (static_dir / filename).exists():
        resp = send_from_directory(static_dir, filename)
    else:
        resp = send_from_directory(BASE_DIR, filename)
    resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    return resp

@app.route("/uploads/<path:filename>")
def uploaded_files(filename):
    return send_from_directory(UPLOAD_DIR, filename)

# ----------------- Live Camera Endpoints -----------------

@app.route("/api/camera/start", methods=["POST"])
def start_camera():
    data = request.json or {}
    location_id = data.get("location_id")
    session_name = data.get("session_name")
    use_sim = bool(data.get("use_simulation", False))
    device_index = data.get("device_index", 0)
    stream_url = data.get("stream_url")
    frame_skip = data.get("frame_skip")
    max_width = data.get("max_width")
    sensitivity = data.get("sensitivity")
    thresholds = get_current_thresholds()

    # If switch/restart requested, stop active feed first
    if camera_mgr.is_running and data.get("restart", False):
        camera_mgr.stop()

    result = camera_mgr.start(
        location_id=location_id,
        session_name=session_name,
        thresholds=thresholds,
        use_simulation=use_sim,
        device_index=device_index,
        stream_url=stream_url,
        frame_skip=frame_skip,
        max_width=max_width,
        sensitivity=sensitivity
    )
    if result.get("status") == "error":
        return jsonify(result), 400
    return jsonify(result)

@app.route("/api/camera/stop", methods=["POST"])
def stop_camera():
    result = camera_mgr.stop()
    return jsonify(result)

@app.route("/api/camera/status", methods=["GET"])
def camera_status():
    status = camera_mgr.get_status()
    return jsonify(status)

@app.route("/api/camera/stream")
def camera_stream():
    """MJPEG stream endpoint for real-time video display (stops cleanly when feed stops)."""
    def gen_frames():
        idle_ticks = 0
        while True:
            frame = camera_mgr.get_stream_frame()
            if frame is not None:
                yield (b"--frame\r\n"
                       b"Content-Type: image/jpeg\r\n\r\n" + frame + b"\r\n")
            if not camera_mgr.is_running:
                idle_ticks += 1
                if idle_ticks > 20:
                    break
            else:
                idle_ticks = 0
            time.sleep(0.035)

    return Response(gen_frames(), mimetype="multipart/x-mixed-replace; boundary=frame")

# ----------------- OSIRIS CCTV Global Monitoring Endpoints (Independent of Google Maps & Video Mode) -----------------

@app.route("/api/osiris/cameras", methods=["GET"])
def osiris_list_cameras():
    region = request.args.get("region", "default")
    force_refresh = request.args.get("refresh", "0").lower() in ("1", "true", "yes")
    custom_url = (request.args.get("custom_url") or "").strip() or None
    payload = osiris_service.fetch_cameras(
        region=region,
        force_refresh=force_refresh,
        custom_osiris_url=custom_url,
    )
    status_code = 200 if payload.get("success") or payload.get("cameras") else 502
    return jsonify(payload), status_code


@app.route("/api/osiris/start", methods=["POST"])
def osiris_start_camera():
    data = request.json or {}
    cam = data.get("camera") if isinstance(data.get("camera"), dict) else data
    if not cam or not isinstance(cam, dict):
        return jsonify({"status": "error", "error": "Camera selection payload is required."}), 400
    sensitivity = data.get("sensitivity", "normal")
    thresholds = get_current_thresholds()
    result = osiris_mgr.start(cam, thresholds=thresholds, sensitivity=sensitivity)
    if result.get("status") == "error":
        return jsonify(result), 400
    return jsonify(result)


@app.route("/api/osiris/stop", methods=["POST"])
def osiris_stop_camera():
    result = osiris_mgr.stop()
    return jsonify(result)


@app.route("/api/osiris/status", methods=["GET"])
def osiris_camera_status():
    return jsonify(osiris_mgr.get_status())


@app.route("/api/osiris/stream")
def osiris_camera_stream():
    """MJPEG live stream endpoint for OSIRIS CCTV head-detection overlay."""
    def gen_osiris_frames():
        while True:
            frame = osiris_mgr.get_stream_frame()
            if frame is not None:
                yield (b"--frame\r\n"
                       b"Content-Type: image/jpeg\r\n\r\n" + frame + b"\r\n")
            time.sleep(0.06)

    return Response(gen_osiris_frames(), mimetype="multipart/x-mixed-replace; boundary=frame")


@app.route("/api/osiris/test-feeds", methods=["POST"])
def osiris_test_feeds():
    data = request.json or {}
    cameras = data.get("cameras")
    limit = min(8, max(1, int(data.get("limit", 4))))
    if not cameras:
        region = data.get("region", "default")
        custom_url = (data.get("custom_url") or "").strip() or None
        reg = osiris_service.fetch_cameras(region=region, custom_osiris_url=custom_url)
        cameras = [c for c in reg.get("cameras", []) if c.get("accessible")]
    report = osiris_mgr.probe_sample_feeds(cameras, limit=limit)
    return jsonify(report)

@app.route("/api/camera/process-frame", methods=["POST"])
def process_browser_frame():
    """Endpoint for processing frames sent directly from client-side browser webcam."""
    img_bgr = None
    location_id = None
    sensitivity = "normal"
    area_sqm = None

    if request.is_json:
        data = request.json or {}
        frame_b64 = data.get("frame", "")
        location_id = data.get("location_id")
        sensitivity = data.get("sensitivity", "normal")
        area_sqm = data.get("area_sqm")
        if "," in frame_b64:
            frame_b64 = frame_b64.split(",")[1]
        try:
            raw_bytes = base64.b64decode(frame_b64)
            nparr = np.frombuffer(raw_bytes, np.uint8)
            img_bgr = cv2.imdecode(nparr, cv2.IMREAD_COLOR)
        except Exception:
            return jsonify({"error": "Failed to decode base64 frame"}), 400
    elif "frame" in request.files:
        f = request.files["frame"]
        raw_bytes = f.read()
        nparr = np.frombuffer(raw_bytes, np.uint8)
        img_bgr = cv2.imdecode(nparr, cv2.IMREAD_COLOR)
        loc_str = request.form.get("location_id")
        sensitivity = request.form.get("sensitivity", "normal")
        area_sqm = request.form.get("area_sqm")
        if loc_str:
            try:
                location_id = int(loc_str)
            except ValueError:
                pass

    if img_bgr is None:
        return jsonify({"error": "No valid frame received"}), 400

    thresholds = get_current_thresholds()
    result = camera_mgr.process_browser_frame(
        img_bgr, location_id=location_id, thresholds=thresholds,
        sensitivity=sensitivity, area_sqm=area_sqm
    )
    return jsonify(result)

# ----------------- Image Upload Monitoring Endpoints -----------------

@app.route("/api/image/upload", methods=["POST"])
def upload_image():
    """
    Handles image uploads (JPG, JPEG, PNG), runs OpenCV Head-Based Detection with ROI,
    generates Side-by-Side comparison, logs to database, and triggers automated email alerts.
    """
    if "image" not in request.files:
        return jsonify({"error": "No image file provided"}), 400

    file = request.files["image"]
    if file.filename == "":
        return jsonify({"error": "Empty file name"}), 400

    if not allowed_file(file.filename):
        return jsonify({"error": "Invalid format. Supported formats: JPG, JPEG, PNG"}), 400

    location_id = request.form.get("location_id")
    if location_id:
        try:
            location_id = int(location_id)
        except ValueError:
            location_id = None

    # Parse optional ROI JSON
    roi_json_str = request.form.get("roi")
    roi_dict = None
    if roi_json_str:
        try:
            roi_dict = json.loads(roi_json_str)
        except Exception:
            roi_dict = None

    conn = get_db_connection()
    cursor = conn.cursor()
    loc_name = "Selected Location"
    area_sqm = 150.0
    if location_id:
        loc_row = cursor.execute("SELECT name, area_sqm FROM locations WHERE id = ?", (location_id,)).fetchone()
        if loc_row:
            loc_name = loc_row["name"]
            area_sqm = float(loc_row["area_sqm"] or 150.0)

    # Allow manual area_sqm and sensitivity overrides from upload form
    area_override = request.form.get("area_sqm")
    if area_override:
        try:
            parsed_area = float(area_override)
            if parsed_area > 0:
                area_sqm = parsed_area
        except ValueError:
            pass
    sensitivity = (request.form.get("sensitivity") or "normal").strip().lower()
    if sensitivity not in ("normal", "sensitive", "strict"):
        sensitivity = "normal"

    # Save original image & validate size / corruption
    timestamp_prefix = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:21]
    safe_name = secure_filename(file.filename)
    orig_filename = f"{timestamp_prefix}_{safe_name}"
    orig_path = UPLOAD_ORIGINAL / orig_filename
    file.save(str(orig_path))

    fsize = os.path.getsize(str(orig_path)) if orig_path.exists() else 0
    if fsize <= 0:
        orig_path.unlink(missing_ok=True)
        conn.close()
        return jsonify({"error": "Uploaded image file is empty (0 bytes)."}), 400
    if fsize > 25 * 1024 * 1024:
        orig_path.unlink(missing_ok=True)
        conn.close()
        return jsonify({"error": "Image file exceeds 25 MB limit."}), 413

    # Read image with OpenCV
    img_bgr = cv2.imread(str(orig_path))
    if img_bgr is None or img_bgr.size == 0:
        orig_path.unlink(missing_ok=True)
        conn.close()
        return jsonify({"error": "Corrupted or unsupported image file. OpenCV could not decode pixels."}), 400

    thresholds = get_current_thresholds()
    # Run specialized Head-Based People Counting
    head_analysis = vision_engine.detect_heads(img_bgr, roi=roi_dict, thresholds=thresholds, sensitivity=sensitivity, area_sqm=area_sqm)
    if head_analysis.get("error"):
        conn.close()
        return jsonify({"error": head_analysis["error"]}), 500
    detected_count = head_analysis["head_count"]
    density_level = head_analysis["density_level"]
    density_per_sqm = head_analysis.get("density_per_sqm") or 0.0

    # Save annotated head-detection image
    proc_filename = f"{timestamp_prefix}_heads_{safe_name}"
    proc_path = UPLOAD_PROCESSED / proc_filename
    cv2.imwrite(str(proc_path), head_analysis["processed_image"])

    # Save side-by-side comparison image
    side_filename = f"{timestamp_prefix}_side_by_side_{safe_name}"
    side_path = UPLOAD_PROCESSED / side_filename
    cv2.imwrite(str(side_path), head_analysis["side_by_side_image"])

    # Insert into image_records
    cursor.execute("""
        INSERT INTO image_records 
        (location_id, file_name, original_path, processed_path, side_by_side_path, estimated_count, density_level, density_per_sqm, roi_json, accuracy_note)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        location_id,
        safe_name,
        f"/uploads/original/{orig_filename}",
        f"/uploads/processed/{proc_filename}",
        f"/uploads/processed/{side_filename}",
        detected_count,
        density_level,
        density_per_sqm,
        json.dumps(roi_dict) if roi_dict else None,
        head_analysis["limitations_note"]
    ))
    record_id = cursor.lastrowid

    # Update location monitoring status
    if location_id:
        cursor.execute("""
            UPDATE locations 
            SET monitoring_source = 'Surveillance Image',
                last_monitored_at = CURRENT_TIMESTAMP
            WHERE id = ?
        """, (location_id,))

    # Log to telemetry
    cursor.execute("""
        INSERT INTO telemetry_logs (source_type, source_id, location_id, headcount, density_level, density_per_sqm, details)
        VALUES ('IMAGE', ?, ?, ?, ?, ?, ?)
    """, (record_id, location_id, detected_count, density_level, density_per_sqm, f"Head Counting (ROI: {bool(roi_dict)})"))

    # Requirement 3 & 7: Trigger CROWD ALERT when 3 or more heads detected
    email_status = "NOT_SENT"
    alert_thresh = thresholds.get("alert_threshold", 3)
    crit_thresh = thresholds.get("critical_threshold", max(alert_thresh * 2, 6))
    is_crowd_alert = (detected_count >= alert_thresh)
    is_critical_alert = (detected_count >= crit_thresh)
    
    if is_crowd_alert:
        action_directive = "Notify onsite security and assess the crowd conditions."
        severity_label = "Critical" if is_critical_alert else "High"
        banner_prefix = "CRITICAL CROWD ALERT" if is_critical_alert else "CROWD ALERT"
        cursor.execute("""
            INSERT INTO alerts (
                location_id, location_name, source, density_level, severity,
                message, headcount, density_per_sqm, recommended_action
            ) VALUES (?, ?, 'IMAGE', ?, ?, ?, ?, ?, ?)
        """, (
            location_id,
            loc_name,
            severity_label,
            severity_label,
            f"{banner_prefix}: {detected_count} heads detected at {loc_name}. Action: {action_directive}",
            detected_count,
            density_per_sqm,
            action_directive
        ))
        alert_id = cursor.lastrowid

        email_result = send_email_alert({
            "alert_id": alert_id,
            "alert_ref_id": f"ALT-{alert_id}",
            "location_id": location_id,
            "location_name": loc_name,
            "headcount": detected_count,
            "density_level": severity_label.upper(),
            "density_per_sqm": density_per_sqm,
            "source": f"Real Monitoring Image ({safe_name})",
            "recommended_actions": [action_directive]
        })
        email_status = email_result.get("status", "FAILED")
        cursor.execute("UPDATE alerts SET email_status = ?, recipient_email = ?, email_error = ? WHERE id = ?",
                       (email_status, ", ".join(email_result.get("recipients", [])), email_result.get("error") or email_result.get("message"), alert_id))
        try:
            send_mobile_push_alert({
                "location_id": location_id,
                "location_name": loc_name,
                "headcount": detected_count,
                "density_level": severity_label.upper(),
                "source": f"Image ({safe_name})",
            })
        except Exception:
            pass
        hardware_mgr.trigger_physical_buzzer(severity=severity_label)

    conn.commit()
    conn.close()

    return jsonify({
        "success": True,
        "mode": "real",
        "is_sample": False,
        "monitoring_source": "Real Monitoring Mode (Uploaded Crowd Photo)",
        "record_id": record_id,
        "head_count": detected_count,
        "estimated_count": detected_count,
        "is_crowd_alert": is_crowd_alert,
        "is_critical_alert": is_critical_alert,
        "head_boxes": head_analysis["head_boxes"],
        "head_centers": head_analysis["head_centers"],
        "density_level": density_level,
        "density_per_sqm": density_per_sqm,
        "area_sqm": area_sqm,
        "color_hex": head_analysis["color_hex"],
        "original_image_url": f"/uploads/original/{orig_filename}",
        "processed_image_url": f"/uploads/processed/{proc_filename}",
        "side_by_side_url": f"/uploads/processed/{side_filename}",
        "recommendations": head_analysis["recommendations"],
        "management_actions": head_analysis["recommendations"],
        "limitations_note": head_analysis["limitations_note"],
        "confidence_score": head_analysis["confidence_score"],
        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "email_status": email_status
    })

@app.route("/api/image/history", methods=["GET"])
def image_history():
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("""
        SELECT r.*, l.name as location_name 
        FROM image_records r
        LEFT JOIN locations l ON r.location_id = l.id
        ORDER BY r.id DESC LIMIT 30
    """)
    rows = [dict(r) for r in cursor.fetchall()]
    conn.close()
    return jsonify(rows)

# ----------------- Video Surveillance & Upload Endpoints -----------------

@app.route("/api/video/upload", methods=["POST"])
def upload_video():
    """
    Handles surveillance video uploads (MP4, AVI, MOV, WEBM),
    runs frame-by-frame head-based people detection, saves peak crowd snapshot,
    computes average and peak headcounts, records in database, and triggers email alerts.
    """
    if "video" not in request.files:
        return jsonify({"error": "No video file provided"}), 400

    file = request.files["video"]
    if file.filename == "":
        return jsonify({"error": "Empty file name"}), 400

    if not allowed_video_file(file.filename):
        return jsonify({"error": "Invalid format. Supported formats: MP4, AVI, MOV, MKV, WEBM"}), 400

    location_id = request.form.get("location_id")
    if location_id:
        try:
            location_id = int(location_id)
        except ValueError:
            location_id = None

    loc_name = "Monitored Sector"
    area_sqm = 150.0
    if location_id:
        conn = get_db_connection()
        loc_row = conn.execute("SELECT name, area_sqm FROM locations WHERE id = ?", (location_id,)).fetchone()
        conn.close()
        if loc_row:
            loc_name = loc_row["name"]
            area_sqm = float(loc_row["area_sqm"] or 150.0)

    # Allow manual area_sqm and sample_interval_sec overrides
    area_override = request.form.get("area_sqm")
    if area_override:
        try:
            parsed_area = float(area_override)
            if parsed_area > 0:
                area_sqm = parsed_area
        except ValueError:
            pass
    raw_interval = request.form.get("sample_interval_sec")
    if raw_interval in (None, ""):
        sample_interval_sec = 0.0
    else:
        try:
            sample_interval_sec = max(0.0, float(raw_interval))
        except ValueError:
            sample_interval_sec = 0.0
    job_id = (request.form.get("job_id") or f"vid_{int(time.time() * 1000)}").strip()[:48]
    async_mode = str(request.form.get("async_mode") or "").strip().lower() in ("1", "true", "yes")
    vid_sensitivity = (request.form.get("sensitivity") or "normal").strip().lower()
    if vid_sensitivity not in ("normal", "sensitive", "strict"):
        vid_sensitivity = "normal"

    # Save original video & validate size
    timestamp_prefix = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:21]
    safe_name = secure_filename(file.filename)
    orig_filename = f"{timestamp_prefix}_{safe_name}"
    orig_path = UPLOAD_ORIGINAL / orig_filename
    file.save(str(orig_path))

    vsize = os.path.getsize(str(orig_path)) if orig_path.exists() else 0
    if vsize <= 0:
        orig_path.unlink(missing_ok=True)
        return jsonify({"error": "Uploaded video file is empty (0 bytes)."}), 400
    if vsize > 100 * 1024 * 1024:
        orig_path.unlink(missing_ok=True)
        return jsonify({"error": "Video file exceeds 100 MB limit."}), 413

    frames_folder_name = f"video_{timestamp_prefix}"
    frames_output_dir = UPLOAD_PROCESSED / frames_folder_name
    frames_url_prefix = f"/uploads/processed/{frames_folder_name}"
    thresholds = get_current_thresholds()

    with _VIDEO_PROGRESS_LOCK:
        _VIDEO_PROGRESS[job_id] = {
            "status": "processing",
            "processed_frames": 0,
            "total_frames": 0,
            "percent": 2,
            "fps": 0.0,
            "current_count": 0,
            "peak_count": 0,
            "accelerator": vision_engine.acceleration_label,
        }

    def _run_job():
        def _on_video_progress(done_n, total_n, cur_fps, cur_cnt, pk_cnt):
            pct = min(98, max(2, int(round((done_n / float(max(1, total_n))) * 100))))
            with _VIDEO_PROGRESS_LOCK:
                _VIDEO_PROGRESS[job_id] = {
                    "status": "processing",
                    "processed_frames": int(done_n),
                    "total_frames": int(total_n),
                    "percent": pct,
                    "fps": float(cur_fps),
                    "current_count": int(cur_cnt),
                    "peak_count": int(pk_cnt),
                    "accelerator": vision_engine.acceleration_label,
                }

        try:
            video_res = vision_engine.process_video(
                str(orig_path),
                location_id=location_id,
                thresholds=thresholds,
                area_sqm=area_sqm,
                sample_interval_sec=sample_interval_sec,
                output_frames_dir=frames_output_dir,
                frame_url_prefix=frames_url_prefix,
                sensitivity=vid_sensitivity,
                progress_callback=_on_video_progress,
            )
            if "error" in video_res:
                orig_path.unlink(missing_ok=True)
                with _VIDEO_PROGRESS_LOCK:
                    _VIDEO_PROGRESS[job_id] = {
                        "status": "error",
                        "error": video_res["error"],
                        "percent": 0,
                        "fps": 0.0,
                    }
                return {"error": video_res["error"]}, 400

            peak_snapshot_rel = None
            if video_res.get("peak_frame") is not None:
                peak_filename = f"{timestamp_prefix}_peak_{safe_name.rsplit('.', 1)[0]}.jpg"
                peak_path = UPLOAD_PROCESSED / peak_filename
                cv2.imwrite(str(peak_path), video_res["peak_frame"])
                peak_snapshot_rel = f"/uploads/processed/{peak_filename}"

            db_conn = get_db_connection()
            db_cur = db_conn.cursor()
            db_cur.execute("""
                INSERT INTO video_records (
                    location_id, file_name, original_path, peak_processed_path,
                    duration_seconds, total_frames, sampled_frames, average_count,
                    peak_count, peak_density_level, peak_density_per_sqm, annotated_video_path, timeline_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                location_id,
                safe_name,
                f"/uploads/original/{orig_filename}",
                peak_snapshot_rel,
                video_res["duration_sec"],
                video_res["total_frames"],
                video_res["sampled_frames_count"],
                video_res["average_count"],
                video_res["peak_count"],
                video_res["peak_density_level"],
                video_res["peak_density_per_sqm"] or 0.0,
                video_res.get("annotated_video_url"),
                json.dumps(video_res["timeline"])
            ))
            v_record_id = db_cur.lastrowid

            if location_id:
                db_cur.execute("""
                    UPDATE locations 
                    SET monitoring_source = 'Surveillance Video',
                        last_monitored_at = CURRENT_TIMESTAMP
                    WHERE id = ?
                """, (location_id,))

            db_cur.execute("""
                INSERT INTO telemetry_logs (source_type, source_id, location_id, headcount, density_level, density_per_sqm, details)
                VALUES ('VIDEO', ?, ?, ?, ?, ?, ?)
            """, (v_record_id, location_id, video_res["peak_count"], video_res["peak_density_level"], video_res["peak_density_per_sqm"] or 0.0, f"Video Duration: {video_res['duration_sec']}s, Avg: {video_res['average_count']} heads"))

            email_status = "NOT_SENT"
            if video_res["peak_density_level"] in ("High", "Critical"):
                db_cur.execute("""
                    INSERT INTO alerts (
                        location_id, location_name, source, density_level, severity,
                        message, headcount, density_per_sqm, recommended_action
                    ) VALUES (?, ?, 'VIDEO', ?, ?, ?, ?, ?, ?)
                """, (
                    location_id,
                    loc_name,
                    video_res["peak_density_level"],
                    "Critical" if video_res["peak_density_level"] == "Critical" else "High",
                    f"Peak crowd density of {video_res['peak_count']} heads detected in surveillance video at {loc_name}",
                    video_res["peak_count"],
                    video_res["peak_density_per_sqm"] or 0.0,
                    video_res["peak_actions"]["headline"] + ": " + video_res["peak_actions"]["actions"][0]
                ))
                alert_id = db_cur.lastrowid

                email_result = send_email_alert({
                    "alert_id": alert_id,
                    "alert_ref_id": f"ALT-{alert_id}",
                    "location_id": location_id,
                    "location_name": loc_name,
                    "headcount": video_res["peak_count"],
                    "density_level": video_res["peak_density_level"],
                    "density_per_sqm": video_res["peak_density_per_sqm"],
                    "source": f"Surveillance Video ({safe_name})",
                    "recommended_actions": video_res["peak_actions"]["actions"]
                })
                email_status = email_result.get("status", "FAILED")
                db_cur.execute("UPDATE alerts SET email_status = ?, recipient_email = ?, email_error = ? WHERE id = ?",
                               (email_status, ", ".join(email_result.get("recipients", [])), email_result.get("error") or email_result.get("message"), alert_id))
                try:
                    send_mobile_push_alert({
                        "location_id": location_id,
                        "location_name": loc_name,
                        "headcount": video_res["peak_count"],
                        "density_level": video_res["peak_density_level"],
                        "source": f"Video ({safe_name})",
                    })
                except Exception:
                    pass
                hardware_mgr.trigger_physical_buzzer(severity=video_res["peak_density_level"])

            db_conn.commit()
            db_conn.close()

            alert_thresh = thresholds.get("alert_threshold", 3)
            crit_thresh = thresholds.get("critical_threshold", max(alert_thresh * 2, 6))
            payload = {
                "success": True,
                "record_id": v_record_id,
                "file_name": safe_name,
                "original_video_url": f"/uploads/original/{orig_filename}",
                "annotated_video_url": video_res.get("annotated_video_url"),
                "duration_sec": video_res["duration_sec"],
                "total_frames": video_res["total_frames"],
                "sampled_frames_count": video_res["sampled_frames_count"],
                "analyzed_frames_count": video_res.get("analyzed_frames_count", video_res["sampled_frames_count"]),
                "coverage_pct": video_res.get("coverage_pct", 100.0),
                "sampling_disclosure": video_res.get("sampling_disclosure", video_res["confidence_note"]),
                "average_count": video_res["average_count"],
                "avg_count": video_res["average_count"],
                "peak_count": video_res["peak_count"],
                "unique_people_count": video_res.get("unique_people_count", video_res["peak_count"]),
                "peak_time_sec": video_res["peak_time_sec"],
                "peak_density_level": video_res["peak_density_level"],
                "peak_density_per_sqm": video_res["peak_density_per_sqm"],
                "processing_fps": video_res.get("processing_fps", 0.0),
                "processing_time_sec": video_res.get("processing_time_sec", 0.0),
                "accelerator": video_res.get("accelerator", vision_engine.acceleration_label),
                "model_used": video_res.get("model_used", ""),
                "area_sqm": area_sqm,
                "is_crowd_alert": bool(video_res["peak_count"] >= alert_thresh),
                "is_critical_alert": bool(video_res["peak_count"] >= crit_thresh),
                "peak_snapshot_url": peak_snapshot_rel,
                "timeline": video_res["timeline"],
                "peak_actions": video_res["peak_actions"],
                "management_actions": video_res["peak_actions"],
                "email_status": email_status,
                "confidence_note": video_res["confidence_note"]
            }

            with _VIDEO_PROGRESS_LOCK:
                _VIDEO_PROGRESS[job_id] = {
                    "status": "completed",
                    "processed_frames": int(video_res["sampled_frames_count"]),
                    "total_frames": int(video_res["sampled_frames_count"]),
                    "percent": 100,
                    "fps": float(video_res.get("processing_fps", 0.0)),
                    "current_count": int(video_res["timeline"][-1]["headcount"]) if video_res.get("timeline") else 0,
                    "peak_count": int(video_res["peak_count"]),
                    "accelerator": video_res.get("accelerator", vision_engine.acceleration_label),
                    "result": payload,
                }
            return payload, 200
        except Exception as job_err:
            with _VIDEO_PROGRESS_LOCK:
                _VIDEO_PROGRESS[job_id] = {
                    "status": "error",
                    "error": f"Video processing error: {job_err}",
                    "percent": 0,
                    "fps": 0.0,
                }
            return {"error": f"Video processing error: {job_err}"}, 500

    if async_mode:
        threading.Thread(target=_run_job, daemon=True).start()
        return jsonify({
            "success": True,
            "async": True,
            "job_id": job_id,
            "status": "processing",
            "accelerator": vision_engine.acceleration_label,
        }), 202

    res_payload, code = _run_job()
    return jsonify(res_payload), code

@app.route("/api/video/progress", methods=["GET"])
def get_video_progress():
    job_id = (request.args.get("job_id") or "latest").strip()[:48] or "latest"
    with _VIDEO_PROGRESS_LOCK:
        st = dict(_VIDEO_PROGRESS.get(job_id) or {
            "status": "idle",
            "processed_frames": 0,
            "total_frames": 0,
            "percent": 0,
            "fps": 0.0,
            "current_count": 0,
            "peak_count": 0,
            "accelerator": vision_engine.acceleration_label,
        })
    return jsonify(st)

@app.route("/api/video/history", methods=["GET"])
def video_history():
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("""
        SELECT v.*, l.name as location_name 
        FROM video_records v
        LEFT JOIN locations l ON v.location_id = l.id
        ORDER BY v.id DESC LIMIT 20
    """)
    rows = [dict(r) for r in cursor.fetchall()]
    conn.close()
    return jsonify(rows)

# ----------------- Locations & Multi-Camera Endpoints -----------------

@app.route("/api/locations", methods=["GET"])
def get_locations():
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("""
        SELECT l.*,
            (SELECT headcount FROM telemetry_logs WHERE location_id = l.id ORDER BY id DESC LIMIT 1) as latest_count,
            (SELECT density_level FROM telemetry_logs WHERE location_id = l.id ORDER BY id DESC LIMIT 1) as latest_density,
            (SELECT density_per_sqm FROM telemetry_logs WHERE location_id = l.id ORDER BY id DESC LIMIT 1) as latest_density_per_sqm,
            (SELECT COUNT(*) FROM cameras WHERE location_id = l.id) as camera_count
        FROM locations l
        ORDER BY l.id ASC
    """)
    rows = [dict(r) for r in cursor.fetchall()]
    conn.close()
    return jsonify(rows)

@app.route("/api/locations/<int:loc_id>", methods=["GET"])
def get_location_detail(loc_id):
    """
    Returns full location profile with attached cameras and recent telemetry.
    If no source connected, states: 'Location selected — no live crowd data source connected.'
    """
    conn = get_db_connection()
    cursor = conn.cursor()
    loc_row = cursor.execute("SELECT * FROM locations WHERE id = ?", (loc_id,)).fetchone()
    if not loc_row:
        conn.close()
        return jsonify({"error": "Location not found"}), 404

    loc = dict(loc_row)

    # Get attached cameras
    cursor.execute("SELECT * FROM cameras WHERE location_id = ? ORDER BY id ASC", (loc_id,))
    cameras = [dict(r) for r in cursor.fetchall()]
    loc["cameras"] = cameras

    # Get latest telemetry
    cursor.execute("""
        SELECT * FROM telemetry_logs 
        WHERE location_id = ? 
        ORDER BY id DESC LIMIT 1
    """, (loc_id,))
    latest_telemetry = cursor.fetchone()

    has_data_source = (len(cameras) > 0) or (latest_telemetry is not None)
    loc["has_data_source"] = has_data_source
    if not has_data_source:
        loc["status_message"] = "Location selected — no live crowd data source connected."
        loc["latest_count"] = "--"
        loc["latest_density"] = "Unassigned"
        loc["monitoring_source"] = "None Connected"
    else:
        loc["latest_count"] = latest_telemetry["headcount"] if latest_telemetry else 0
        loc["latest_density"] = latest_telemetry["density_level"] if latest_telemetry else "Low"
        loc["latest_density_per_sqm"] = latest_telemetry["density_per_sqm"] if latest_telemetry else 0.0
        loc["status_message"] = f"Monitoring active via {loc.get('monitoring_source') or 'Connected Feeds'}"

    # Get recommended actions for current density
    loc["recommendations"] = vision_engine.get_crowd_management_actions(loc["latest_density"])

    conn.close()
    return jsonify(loc)

@app.route("/api/locations", methods=["POST"])
def add_location():
    data = request.json or {}
    name = data.get("name", "").strip()
    area = data.get("area", "").strip()
    city = data.get("city", "").strip()
    lat = data.get("latitude")
    lng = data.get("longitude")
    area_sqm = data.get("area_sqm", 150.0)
    address = data.get("address", "").strip() or f"{area}, {city}".strip(", ")

    if not name or lat is None or lng is None:
        return jsonify({"error": "Location name, latitude, and longitude are required"}), 400

    try:
        lat = float(lat)
        lng = float(lng)
        area_sqm = float(area_sqm)
    except ValueError:
        return jsonify({"error": "Latitude, longitude, and area size must be valid numbers"}), 400

    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("""
        INSERT INTO locations (name, area, city, latitude, longitude, area_sqm, address, monitoring_source)
        VALUES (?, ?, ?, ?, ?, ?, ?, 'None Connected')
    """, (name, area, city, lat, lng, area_sqm, address))
    new_id = cursor.lastrowid
    conn.commit()
    conn.close()

    return jsonify({
        "success": True,
        "id": new_id,
        "name": name,
        "latitude": lat,
        "longitude": lng,
        "area_sqm": area_sqm,
        "address": address
    }), 201

@app.route("/api/locations/<int:loc_id>", methods=["DELETE"])
def delete_location(loc_id):
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("DELETE FROM locations WHERE id = ?", (loc_id,))
    cursor.execute("DELETE FROM cameras WHERE location_id = ?", (loc_id,))
    conn.commit()
    conn.close()
    return jsonify({"success": True})

# ----------------- Multi-Camera Management -----------------

@app.route("/api/locations/<int:loc_id>/cameras", methods=["GET"])
def get_location_cameras(loc_id):
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM cameras WHERE location_id = ? ORDER BY id ASC", (loc_id,))
    cams = [dict(r) for r in cursor.fetchall()]
    conn.close()
    return jsonify(cams)

@app.route("/api/locations/<int:loc_id>/cameras", methods=["POST"])
def add_location_camera(loc_id):
    data = request.json or {}
    cam_name = data.get("camera_name", "").strip() or "Surveillance CCTV"
    cam_type = data.get("camera_type", "webcam")
    stream_url = data.get("stream_url", "0").strip()
    resolution = data.get("resolution", "1280x720")
    position_desc = data.get("position_desc", "").strip()

    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("""
        INSERT INTO cameras (location_id, camera_name, camera_type, stream_url, status, resolution, position_desc, connection_state)
        VALUES (?, ?, ?, ?, 'ACTIVE', ?, ?, 'NOT_TESTED')
    """, (loc_id, cam_name, cam_type, stream_url, resolution, position_desc))
    cam_id = cursor.lastrowid

    # Update location camera count & monitoring source
    cursor.execute("""
        UPDATE locations
        SET camera_count = (SELECT COUNT(*) FROM cameras WHERE location_id = ?),
            monitoring_source = 'Connected Cameras (' || ? || ')'
        WHERE id = ?
    """, (loc_id, cam_name, loc_id))

    conn.commit()
    conn.close()
    return jsonify({"success": True, "camera_id": cam_id, "camera_name": cam_name}), 201

@app.route("/api/cameras", methods=["GET"])
def list_all_cameras():
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("""
        SELECT c.*, l.name as location_name, l.city as location_city
        FROM cameras c
        LEFT JOIN locations l ON c.location_id = l.id
        ORDER BY c.id ASC
    """)
    cams = [dict(r) for r in cursor.fetchall()]
    conn.close()
    return jsonify(cams)

@app.route("/api/cameras/<int:cam_id>", methods=["PUT"])
def update_camera(cam_id):
    data = request.json or {}
    conn = get_db_connection()
    cursor = conn.cursor()
    row = cursor.execute("SELECT * FROM cameras WHERE id = ?", (cam_id,)).fetchone()
    if not row:
        conn.close()
        return jsonify({"error": "Camera not found"}), 404
    cam_name = (data.get("camera_name") or row["camera_name"]).strip()
    cam_type = (data.get("camera_type") or row["camera_type"]).strip()
    stream_url = (data.get("stream_url") if data.get("stream_url") is not None else row["stream_url"]).strip()
    resolution = (data.get("resolution") or row["resolution"]).strip()
    position_desc = (data.get("position_desc") if data.get("position_desc") is not None else (row["position_desc"] or "")).strip()
    loc_id = data.get("location_id") or row["location_id"]

    cursor.execute("""
        UPDATE cameras
        SET location_id = ?, camera_name = ?, camera_type = ?, stream_url = ?, resolution = ?, position_desc = ?
        WHERE id = ?
    """, (loc_id, cam_name, cam_type, stream_url, resolution, position_desc, cam_id))
    conn.commit()
    conn.close()
    return jsonify({"success": True})

@app.route("/api/cameras/test-stream", methods=["POST"])
def test_camera_stream():
    data = request.json or {}
    source = (data.get("stream_url") or data.get("source") or "").strip()
    res = hardware_mgr.test_stream_connection(source, timeout_sec=4.5)
    return jsonify(res), (200 if res.get("connected") else 200)

@app.route("/api/cameras/<int:cam_id>/test", methods=["POST"])
def test_saved_camera(cam_id):
    conn = get_db_connection()
    cursor = conn.cursor()
    row = cursor.execute("SELECT * FROM cameras WHERE id = ?", (cam_id,)).fetchone()
    if not row:
        conn.close()
        return jsonify({"error": "Camera not found"}), 404
    res = hardware_mgr.test_stream_connection(row["stream_url"], timeout_sec=4.5)
    state = "CONNECTED" if res.get("connected") else "UNREACHABLE"
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    cursor.execute("""
        UPDATE cameras SET connection_state = ?, last_checked_at = ?, last_error = ?, resolution = COALESCE(?, resolution)
        WHERE id = ?
    """, (state, now_str, res.get("error"), res.get("resolution"), cam_id))
    conn.commit()
    conn.close()
    res["connection_state"] = state
    res["checked_at"] = now_str
    return jsonify(res)

# ----------------- Hardware Diagnostics & Buzzer Endpoints -----------------

@app.route("/api/hardware/status", methods=["GET"])
def get_hardware_status():
    scan_cams = request.args.get("scan", "1") in ("1", "true", "True")
    cam_stat = camera_mgr.get_status()
    summary = hardware_mgr.get_summary(
        active_device_index=cam_stat.get("device_index"),
        active_in_use=bool(cam_stat.get("active") and cam_stat.get("is_hardware_camera") and not cam_stat.get("stream_url")),
        scan_cameras=scan_cams,
    )
    summary["model"] = vision_engine.get_model_info()
    summary["camera_runtime"] = cam_stat
    return jsonify(summary)

@app.route("/api/hardware/config", methods=["POST"])
def update_hardware_config():
    data = request.json or {}
    mode = (data.get("buzzer_mode") or "none").strip().lower()
    port = (data.get("buzzer_serial_port") or "").strip().upper()
    baud = str(data.get("buzzer_baud_rate") or 9600)
    http_url = (data.get("buzzer_http_url") or "").strip()
    server_spk = "1" if data.get("server_speaker_enabled") in (True, 1, "1", "true", "True") else "0"

    conn = get_db_connection()
    cursor = conn.cursor()
    for k, v in [
        ("buzzer_mode", mode),
        ("buzzer_serial_port", port),
        ("buzzer_baud_rate", baud),
        ("buzzer_http_url", http_url),
        ("server_speaker_enabled", server_spk),
    ]:
        cursor.execute("INSERT OR REPLACE INTO system_settings (key, value) VALUES (?, ?)", (k, str(v)))
    conn.commit()
    conn.close()
    sync_runtime_config_from_db()
    return jsonify({"success": True, "buzzer": hardware_mgr.get_summary(scan_cameras=False)["buzzer"]})

@app.route("/api/hardware/test-buzzer", methods=["POST"])
def test_hardware_buzzer():
    data = request.get_json(silent=True) or {}
    sev = data.get("severity", "High")
    res = hardware_mgr.trigger_physical_buzzer(severity=sev, test_only=True)
    return jsonify(res)

@app.route("/api/cameras/<int:cam_id>", methods=["DELETE"])
def delete_camera(cam_id):
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT location_id FROM cameras WHERE id = ?", (cam_id,))
    row = cursor.fetchone()
    loc_id = row[0] if row else None

    cursor.execute("DELETE FROM cameras WHERE id = ?", (cam_id,))
    if loc_id:
        cursor.execute("""
            UPDATE locations 
            SET camera_count = (SELECT COUNT(*) FROM cameras WHERE location_id = ?)
            WHERE id = ?
        """, (loc_id, loc_id))

    conn.commit()
    conn.close()
    return jsonify({"success": True})

@app.route("/api/geocode", methods=["GET"])
def geocode_location():
    """
    Geocodes real-world places worldwide (cities, streets, bus stands, colleges, malls, stations)
    using OpenStreetMap Nominatim with rich place categorization.
    """
    query = request.args.get("q", "").strip()
    if not query:
        return jsonify([])

    normalized_q = query.lower()
    local_presets = []
    if "shivamogga" in normalized_q or "shimoga" in normalized_q:
        local_presets.append({
            "name": "Shivamogga City Center",
            "display_name": "Shivamogga, Karnataka, 577201, India",
            "lat": 13.9326,
            "lon": 75.5750,
            "type": "city",
            "category_icon": "🏙️",
            "area": "Gandhi Park Concourse",
            "city": "Shivamogga, Karnataka"
        })
        if "bus" in normalized_q:
            local_presets.append({
                "name": "Shivamogga KSRTC Central Bus Stand",
                "display_name": "KSRTC Bus Stand, B.H. Road, Shivamogga, Karnataka, India",
                "lat": 13.9298,
                "lon": 75.5714,
                "type": "bus_station",
                "category_icon": "🚌",
                "area": "B.H. Road",
                "city": "Shivamogga, Karnataka"
            })
        if "railway" in normalized_q or "station" in normalized_q:
            local_presets.append({
                "name": "Shivamogga Town Railway Station",
                "display_name": "Shivamogga Town Railway Station, Station Road, Shivamogga, Karnataka, India",
                "lat": 13.9351,
                "lon": 75.5684,
                "type": "railway_station",
                "category_icon": "🚉",
                "area": "Station Road",
                "city": "Shivamogga, Karnataka"
            })

    import urllib.request
    import urllib.parse
    encoded = urllib.parse.quote(query)
    url = f"https://nominatim.openstreetmap.org/search?format=json&q={encoded}&limit=8&addressdetails=1"
    req = urllib.request.Request(url, headers={
        "User-Agent": "CrowdManagementSystem/2.5 (Municipal Public Safety Telemetry; admin@crowdms.local)"
    })
    
    results = list(local_presets)
    try:
        with urllib.request.urlopen(req, timeout=5.0) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            for item in data:
                addr = item.get("address", {})
                city = addr.get("city") or addr.get("town") or addr.get("village") or addr.get("county") or ""
                state = addr.get("state") or ""
                area = addr.get("suburb") or addr.get("neighbourhood") or addr.get("road") or addr.get("commercial") or ""
                place_type = item.get("type", "").lower()
                place_class = item.get("class", "").lower()
                
                # Assign intuitive category icons
                icon = "📍"
                if "station" in place_type or "rail" in place_type or place_class == "railway":
                    icon = "🚉"
                elif "bus" in place_type or "transit" in place_type:
                    icon = "🚌"
                elif "college" in place_type or "university" in place_type or "school" in place_type:
                    icon = "🎓"
                elif "mall" in place_type or "supermarket" in place_type or "shop" in place_type:
                    icon = "🏬"
                elif "hospital" in place_type or "clinic" in place_type:
                    icon = "🏥"
                elif "hotel" in place_type:
                    icon = "🏨"
                elif "city" in place_type or "town" in place_type or place_class == "place":
                    icon = "🏙️"

                name = item.get("name") or query.title()
                results.append({
                    "name": name,
                    "display_name": item.get("display_name", ""),
                    "lat": float(item["lat"]),
                    "lon": float(item["lon"]),
                    "type": place_type or place_class,
                    "category_icon": icon,
                    "area": area,
                    "city": f"{city}, {state}".strip(", ")
                })
    except Exception:
        pass

    return jsonify(results)

@app.route("/api/reverse-geocode", methods=["GET"])
def reverse_geocode():
    """Reverse geocodes coordinates into place, area, and city names."""
    lat = request.args.get("lat")
    lon = request.args.get("lon")
    if not lat or not lon:
        return jsonify({"error": "Missing coordinates"}), 400

    import urllib.request
    url = f"https://nominatim.openstreetmap.org/reverse?format=json&lat={lat}&lon={lon}&zoom=18&addressdetails=1"
    req = urllib.request.Request(url, headers={
        "User-Agent": "CrowdManagementSystem/2.5 (Municipal Public Safety Telemetry; admin@crowdms.local)"
    })
    try:
        with urllib.request.urlopen(req, timeout=5.0) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            addr = data.get("address", {})
            name = (addr.get("amenity") or addr.get("building") or addr.get("shop") or 
                    addr.get("road") or addr.get("suburb") or data.get("name") or "Surveillance Point")
            area = addr.get("suburb") or addr.get("neighbourhood") or addr.get("quarter") or addr.get("road") or ""
            city = addr.get("city") or addr.get("town") or addr.get("village") or addr.get("state") or ""
            return jsonify({
                "display_name": data.get("display_name", ""),
                "name": name,
                "area": area,
                "city": city,
                "lat": float(lat),
                "lon": float(lon)
            })
    except Exception:
        return jsonify({
            "name": f"Surveillance Pin ({float(lat):.4f}, {float(lon):.4f})",
            "area": "",
            "city": "",
            "lat": float(lat),
            "lon": float(lon),
            "display_name": f"Coordinates: {lat}, {lon}"
        })

PLACE_IMAGE_CACHE = {}

@app.route("/api/place-image", methods=["GET"])
def get_place_image():
    """
    Fetches a representative photograph of the selected city or venue.
    Uses public Open Access knowledge bases (Wikipedia/Wikimedia API, free with no API keys).
    Provides a clear disclaimer that this is a representative reference image, not live CCTV.
    """
    place = request.args.get("q", "").strip()
    if not place:
        return jsonify({"success": False, "error": "Query parameter q required"}), 400

    if place in PLACE_IMAGE_CACHE:
        return jsonify(PLACE_IMAGE_CACHE[place])

    import urllib.parse
    import urllib.request

    search_terms = [place]
    if "," in place:
        search_terms.append(place.split(",")[0].strip())
    if " " in place:
        search_terms.append(place.split()[-1].strip())

    image_url = None
    place_title = place

    for term in search_terms:
        try:
            wiki_api = (
                f"https://en.wikipedia.org/w/api.php?action=query&generator=search"
                f"&gsrsearch={urllib.parse.quote(term)}&gsrlimit=1&prop=pageimages"
                f"&format=json&pithumbsize=600"
            )
            req = urllib.request.Request(wiki_api, headers={"User-Agent": "CrowdManagementSystem/2.5 (MunicipalPublicSafety; contact@crowdms.org)"})
            with urllib.request.urlopen(req, timeout=3.5) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                pages = data.get("query", {}).get("pages", {})
                for pid, pdata in pages.items():
                    if "thumbnail" in pdata and pdata["thumbnail"].get("source"):
                        image_url = pdata["thumbnail"]["source"]
                        place_title = pdata.get("title", place)
                        break
            if image_url:
                break
        except Exception:
            pass

    # Curated high-res municipal reference photos for city landmarks & plazas
    if not image_url:
        curated_library = {
            "mall": "https://images.unsplash.com/photo-1519501025264-65ba15a82390?auto=format&fit=crop&w=600&q=80",
            "concourse": "https://images.unsplash.com/photo-1578575437130-527eed3abbec?auto=format&fit=crop&w=600&q=80",
            "plaza": "https://images.unsplash.com/photo-1477959858617-67f30bc75b82?auto=format&fit=crop&w=600&q=80",
            "station": "https://images.unsplash.com/photo-1544620347-c4fd4a3d5957?auto=format&fit=crop&w=600&q=80",
            "terminal": "https://images.unsplash.com/photo-1544620347-c4fd4a3d5957?auto=format&fit=crop&w=600&q=80",
            "city": "https://images.unsplash.com/photo-1480714378408-67cf0d13bc1b?auto=format&fit=crop&w=600&q=80",
            "center": "https://images.unsplash.com/photo-1519501025264-65ba15a82390?auto=format&fit=crop&w=600&q=80",
            "shivamogga": "https://images.unsplash.com/photo-1582510003544-4d00b7f74220?auto=format&fit=crop&w=600&q=80",
            "bangalore": "https://images.unsplash.com/photo-1596176530529-78163a4f7af2?auto=format&fit=crop&w=600&q=80",
            "default": "https://images.unsplash.com/photo-1486406146926-c627a92ad1ab?auto=format&fit=crop&w=600&q=80"
        }
        lower_p = place.lower()
        matched = curated_library["default"]
        for k, v in curated_library.items():
            if k in lower_p:
                matched = v
                break
        image_url = matched

    payload = {
        "success": True,
        "place": place,
        "title": place_title,
        "location_name": place_title or place,
        "image_url": image_url,
        "is_cctv": False,
        "attribution": "Representative Municipal Reference Photo",
        "disclaimer": "Representative Place Photo (Reference only — NOT a live CCTV camera feed)."
    }
    PLACE_IMAGE_CACHE[place] = payload
    return jsonify(payload)

# ----------------- Automatic Location-Based Crowd Image Detection (Demonstration Library) -----------------

SAMPLE_LOCATIONS_DIR = BASE_DIR / "static" / "sample_locations"
SAMPLE_LOCATIONS_DIR.mkdir(parents=True, exist_ok=True)

LOCATION_IMAGE_LIBRARY = {
    "city_center_mall": {
        "category": "city_center_mall",
        "title": "City Center Mall",
        "image_file": "city_center_mall.jpg",
        "url": "/static/sample_locations/city_center_mall.jpg",
        "keywords": ["city center mall", "city center", "central atrium", "shivamogga city center"],
        "attribution": "Demonstration Sample Library - Shopping Mall Concourse (CC Wikimedia)"
    },
    "shopping_mall": {
        "category": "shopping_mall",
        "title": "Shopping Mall",
        "image_file": "shopping_mall.jpg",
        "url": "/static/sample_locations/shopping_mall.jpg",
        "keywords": ["mall", "shopping", "plaza", "supermarket", "retail", "store", "market", "atrium", "arcade"],
        "attribution": "Demonstration Sample Library - Shopping Mall Court (CC Wikimedia)"
    },
    "bus_station": {
        "category": "bus_station",
        "title": "Bus Station",
        "image_file": "bus_station.jpg",
        "url": "/static/sample_locations/bus_station.jpg",
        "keywords": ["bus", "ksrtc", "bmtc", "stand", "depot", "transit", "terminal"],
        "attribution": "Demonstration Sample Library - Bus Station Crowd (CC Wikimedia)"
    },
    "railway_station": {
        "category": "railway_station",
        "title": "Railway Station",
        "image_file": "railway_station.jpg",
        "url": "/static/sample_locations/railway_station.jpg",
        "keywords": ["railway", "rail", "train", "metro", "station", "junction", "platform"],
        "attribution": "Demonstration Sample Library - Railway/Metro Station Platform (CC Wikimedia)"
    },
    "college_campus": {
        "category": "college_campus",
        "title": "College Campus",
        "image_file": "college_campus.jpg",
        "url": "/static/sample_locations/college_campus.jpg",
        "keywords": ["college", "university", "campus", "institute", "school", "academy", "engineering", "polytechnic"],
        "attribution": "Demonstration Sample Library - College Campus Gathering (CC Wikimedia)"
    },
    "public_event": {
        "category": "public_event",
        "title": "Public Event Area",
        "image_file": "public_event.jpg",
        "url": "/static/sample_locations/public_event.jpg",
        "keywords": ["event", "festival", "amphitheater", "stadium", "park", "fair", "ground", "auditorium", "hall", "expo", "gandhi park", "north gate", "corridor"],
        "attribution": "Demonstration Sample Library - Public Event Crowd (CC Wikimedia)"
    }
}

def resolve_location_sample_image(location_name="", place_type="", address="", city="", category_override=None):
    """
    Maps a selected location name/type/address to an available demonstration crowd image
    from LOCATION_IMAGE_LIBRARY, or queries Wikimedia Commons Open Access if not directly matched.
    """
    if category_override and category_override in LOCATION_IMAGE_LIBRARY:
        entry = LOCATION_IMAGE_LIBRARY[category_override]
        fpath = SAMPLE_LOCATIONS_DIR / entry["image_file"]
        if fpath.exists():
            return entry, fpath, "Configured Location Demonstration Library"

    combined = f"{location_name} {place_type} {address} {city}".lower()

    # Check exact priority match for City Center Mall first
    for cat_key in ["city_center_mall", "bus_station", "railway_station", "college_campus", "shopping_mall", "public_event"]:
        entry = LOCATION_IMAGE_LIBRARY[cat_key]
        if any(kw in combined for kw in entry["keywords"]):
            fpath = SAMPLE_LOCATIONS_DIR / entry["image_file"]
            if fpath.exists():
                return entry, fpath, f"Location Library ({entry['title']})"

    # For other locations, check if Wikipedia/Wikimedia configured provider returns a valid JPEG crowd/place photo
    import urllib.parse
    import urllib.request
    clean_q = (location_name or city or "").strip()
    if clean_q:
        try:
            wiki_url = (
                "https://commons.wikimedia.org/w/api.php?action=query&generator=search"
                f"&gsrnamespace=6&gsrsearch={urllib.parse.quote(clean_q + ' people filetype:bitmap')}"
                "&gsrlimit=2&prop=imageinfo&iiprop=mime|thumburl&iiurlwidth=640&format=json"
            )
            req = urllib.request.Request(wiki_url, headers={"User-Agent": "CrowdManagementSystem/2.5 (MunicipalSafety)"})
            with urllib.request.urlopen(req, timeout=3.5) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                for pid, pdata in data.get("query", {}).get("pages", {}).items():
                    ii = pdata.get("imageinfo", [{}])[0]
                    turl = ii.get("thumburl")
                    if "jpeg" in ii.get("mime", "") and turl:
                        ireq = urllib.request.Request(turl, headers={"User-Agent": "CrowdManagementSystem/2.5"})
                        with urllib.request.urlopen(ireq, timeout=4.0) as ir:
                            raw = ir.read(2_000_000)
                            arr = np.asarray(bytearray(raw), dtype=np.uint8)
                            img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
                            if img is not None:
                                safe_slug = secure_filename(clean_q.lower())[:40] or "provider_loc"
                                cached_path = SAMPLE_LOCATIONS_DIR / f"provider_{safe_slug}.jpg"
                                cv2.imwrite(str(cached_path), img, [int(cv2.IMWRITE_JPEG_QUALITY), 88])
                                return {
                                    "category": "provider",
                                    "title": clean_q,
                                    "image_file": cached_path.name,
                                    "url": f"/static/sample_locations/{cached_path.name}",
                                    "attribution": f"Configured Image Provider (Wikimedia Open Access: {pdata.get('title', clean_q)})"
                                }, cached_path, "Configured Wikimedia Image Provider"
        except Exception:
            pass

    return None, None, None

@app.route("/api/location/sample-library", methods=["GET"])
def get_location_sample_library():
    """Returns configured demonstration categories & images."""
    items = []
    for k, v in LOCATION_IMAGE_LIBRARY.items():
        fpath = SAMPLE_LOCATIONS_DIR / v["image_file"]
        items.append({
            "category": v["category"],
            "title": v["title"],
            "url": v["url"],
            "available": fpath.exists(),
            "attribution": v["attribution"],
            "is_sample": True
        })
    return jsonify({"library": items})

@app.route("/api/location/auto-detect", methods=["POST"])
def auto_detect_location_crowd():
    """
    AUTOMATIC LOCATION-BASED CROWD IMAGE DETECTION:
    In Demonstration Mode: resolves a sample crowd photo for the selected map location,
    runs real OpenCV head-only detection, logs results, and triggers threshold alerts.
    In Real Monitoring Mode: strictly refuses sample data and prompts for live feed / upload.
    """
    data = request.json or {}
    mode = (data.get("mode") or "demo").strip().lower()
    location_id = data.get("location_id")
    location_name = (data.get("location_name") or "").strip()
    place_type = (data.get("place_type") or "").strip()
    address = (data.get("address") or "").strip()
    city = (data.get("city") or "").strip()
    category_override = data.get("category_override")

    if mode != "demo":
        return jsonify({
            "success": True,
            "mode": "real",
            "is_sample": False,
            "requires_live_source": True,
            "location_name": location_name or "Selected Location",
            "message": "Real Monitoring Mode active. Upload a real crowd photograph or connect an authorized CCTV/webcam stream."
        })

    conn = get_db_connection()
    cursor = conn.cursor()
    area_sqm = 150.0
    if location_id:
        try:
            location_id = int(location_id)
            loc_row = cursor.execute("SELECT * FROM locations WHERE id = ?", (location_id,)).fetchone()
            if loc_row:
                location_name = location_name or loc_row["name"]
                address = address or (loc_row["address"] or "")
                city = city or (loc_row["city"] or "")
                area_sqm = float(loc_row["area_sqm"] or 150.0)
        except Exception:
            location_id = None

    if not location_name:
        location_name = city or address or "Selected Location"

    entry, img_path, source_label = resolve_location_sample_image(
        location_name=location_name,
        place_type=place_type,
        address=address,
        city=city,
        category_override=category_override
    )

    if entry is None or img_path is None or not img_path.exists():
        conn.close()
        return jsonify({
            "success": True,
            "mode": "demo",
            "is_sample": True,
            "sample_found": False,
            "location_name": location_name,
            "message": f"No sample crowd image configured for '{location_name}'. Upload a real crowd photograph or select a demonstration location type."
        })

    img_bgr = cv2.imread(str(img_path))
    if img_bgr is None:
        conn.close()
        return jsonify({"error": "Failed to read sample image file"}), 500

    thresholds = get_current_thresholds()
    head_analysis = vision_engine.detect_heads(img_bgr, thresholds=thresholds, area_sqm=area_sqm)

    if head_analysis.get("error"):
        conn.close()
        return jsonify({"error": head_analysis["error"]}), 500

    detected_count = head_analysis["head_count"]
    density_level = head_analysis["density_level"]
    density_per_sqm = head_analysis.get("density_per_sqm") or 0.0
    alert_thresh = thresholds.get("alert_threshold", 3)
    crit_thresh = thresholds.get("critical_threshold", max(alert_thresh * 2, 6))
    is_crowd_alert = (detected_count >= alert_thresh)
    is_critical_alert = (detected_count >= crit_thresh)

    ts_prefix = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:21]
    safe_cat = secure_filename(entry["category"] or "sample")
    proc_filename = f"{ts_prefix}_demo_{safe_cat}_heads.jpg"
    side_filename = f"{ts_prefix}_demo_{safe_cat}_side.jpg"
    cv2.imwrite(str(UPLOAD_PROCESSED / proc_filename), head_analysis["processed_image"])
    cv2.imwrite(str(UPLOAD_PROCESSED / side_filename), head_analysis["side_by_side_image"])

    # Log to image_records & telemetry clearly marked as SAMPLE IMAGE
    sample_tag_note = f"[SAMPLE IMAGE - DEMONSTRATION MODE] {source_label} | {head_analysis['limitations_note']}"
    cursor.execute("""
        INSERT INTO image_records
        (location_id, file_name, original_path, processed_path, side_by_side_path, estimated_count, density_level, density_per_sqm, accuracy_note)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        location_id,
        f"[SAMPLE] {entry['title']}",
        entry["url"],
        f"/uploads/processed/{proc_filename}",
        f"/uploads/processed/{side_filename}",
        detected_count,
        density_level,
        density_per_sqm,
        sample_tag_note
    ))
    record_id = cursor.lastrowid

    cursor.execute("""
        INSERT INTO telemetry_logs (source_type, source_id, location_id, headcount, density_level, density_per_sqm, details)
        VALUES ('DEMO_SAMPLE', ?, ?, ?, ?, ?, ?)
    """, (record_id, location_id, detected_count, density_level, density_per_sqm, f"SAMPLE IMAGE Auto-Detection: {location_name}"))

    email_status = "NOT_SENT"
    alert_id = None
    if is_crowd_alert:
        action_directive = "Notify onsite security and assess the crowd conditions."
        severity_label = "Critical" if is_critical_alert else "High"
        banner_prefix = "CRITICAL CROWD ALERT" if is_critical_alert else "CROWD ALERT"
        cursor.execute("""
            INSERT INTO alerts (
                location_id, location_name, source, density_level, severity,
                message, headcount, density_per_sqm, recommended_action
            ) VALUES (?, ?, 'DEMO SAMPLE', ?, ?, ?, ?, ?, ?)
        """, (
            location_id,
            location_name,
            severity_label,
            severity_label,
            f"[SAMPLE IMAGE] {banner_prefix}: {detected_count} heads detected at {location_name}. Action: {action_directive}",
            detected_count,
            density_per_sqm,
            action_directive
        ))
        alert_id = cursor.lastrowid

        email_result = send_email_alert({
            "alert_ref_id": f"ALT-{alert_id}",
            "location_id": location_id or f"demo_{safe_cat}",
            "location_name": f"{location_name} [SAMPLE DEMO]",
            "headcount": detected_count,
            "density_level": severity_label.upper(),
            "density_per_sqm": density_per_sqm,
            "source": f"Demonstration Sample Image ({entry['title']})",
            "recommended_actions": [action_directive]
        })
        email_status = email_result.get("status", "FAILED")
        cursor.execute("UPDATE alerts SET email_status = ?, recipient_email = ? WHERE id = ?",
                       (email_status, ", ".join(email_result.get("recipients", [])), alert_id))

    conn.commit()
    conn.close()

    ts_display = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    return jsonify({
        "success": True,
        "mode": "demo",
        "is_sample": True,
        "sample_found": True,
        "sample_label": "SAMPLE IMAGE — Demonstration Library (Not Live CCTV)",
        "category": entry["category"],
        "category_title": entry["title"],
        "location_name": location_name,
        "monitoring_source": f"SAMPLE IMAGE ({source_label})",
        "attribution": entry["attribution"],
        "record_id": record_id,
        "alert_id": alert_id,
        "head_count": detected_count,
        "estimated_count": detected_count,
        "is_crowd_alert": is_crowd_alert,
        "is_critical_alert": is_critical_alert,
        "status_label": "CRITICAL CROWD ALERT" if is_critical_alert else ("CROWD ALERT" if is_crowd_alert else "NORMAL"),
        "density_level": density_level,
        "density_per_sqm": density_per_sqm,
        "confidence_score": head_analysis["confidence_score"],
        "head_boxes": head_analysis["head_boxes"],
        "head_centers": head_analysis["head_centers"],
        "original_image_url": entry["url"],
        "processed_image_url": f"/uploads/processed/{proc_filename}",
        "side_by_side_url": f"/uploads/processed/{side_filename}",
        "recommendations": head_analysis["recommendations"],
        "limitations_note": head_analysis["limitations_note"],
        "timestamp": ts_display,
        "email_status": email_status
    })

# ----------------- Settings, Email & Emergency Contacts Endpoints -----------------

@app.route("/api/settings", methods=["GET"])
def get_settings():
    thresholds = get_current_thresholds()
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT key, value FROM system_settings")
    settings = {r["key"]: r["value"] for r in cursor.fetchall()}
    conn.close()

    has_smtp_pass = bool(settings.get("smtp_password"))
    email_addr = (settings.get("smtp_username") or settings.get("email_recipients") or settings.get("email_admin") or "").strip()
    if email_addr == "admin@crowdms.local":
        email_addr = ""
    conn_state = (settings.get("email_connection_status") or ("NOT_CONFIGURED" if not (email_addr and has_smtp_pass) else "NOT_TESTED")).upper()
    conn_label = (
        "Email Connected" if conn_state == "CONNECTED"
        else ("Email Connection Failed" if conn_state == "FAILED" else "Not Configured")
    )

    return jsonify({
        "thresholds": thresholds,
        "colors": {
            "Low": "#10b981",
            "Moderate": "#f59e0b",
            "High": "#f97316",
            "Critical": "#ef4444"
        },
        "email": {
            "enabled": settings.get("email_enabled", "1") in ("1", "true", "True"),
            "address": email_addr,
            "has_password": has_smtp_pass,
            "connection_status": conn_state,
            "connection_label": conn_label,
            "connection_error": settings.get("email_connection_error", "")
        },
        "push": {
            "enabled": settings.get("ntfy_enabled", "0") in ("1", "true", "True"),
            "topic": settings.get("ntfy_topic", ""),
            "status": settings.get("push_connection_status", "NOT_CONFIGURED"),
            "status_label": (
                "Push Connected" if settings.get("push_connection_status") == "CONNECTED"
                else ("Push Failed" if settings.get("push_connection_status") == "FAILED" else "Not Configured")
            ),
            "error": settings.get("push_connection_error", "")
        },
        "performance": {
            "frame_skip": int(settings.get("perf_frame_skip", 2)),
            "max_width": int(settings.get("perf_max_width", 640)),
            "sensitivity": settings.get("perf_sensitivity", "normal")
        },
        "hardware": {
            "buzzer_mode": settings.get("buzzer_mode", "none"),
            "buzzer_serial_port": settings.get("buzzer_serial_port", ""),
            "buzzer_baud_rate": int(settings.get("buzzer_baud_rate", 9600)),
            "buzzer_http_url": settings.get("buzzer_http_url", ""),
            "server_speaker_enabled": settings.get("server_speaker_enabled", "0") in ("1", "true", "True")
        },
        "emergency": {
            "emergency_phone": settings.get("emergency_phone", "112"),
            "security_phone": settings.get("security_phone", "+91 98765 43210"),
            "supervisor_phone": settings.get("supervisor_phone", "+91 98765 43211"),
            "template": settings.get("emergency_template", "")
        }
    })

@app.route("/api/settings", methods=["POST"])
def update_settings():
    data = request.json or {}
    alert_thresh = data.get("alert_threshold")
    crit_thresh = data.get("critical_threshold")
    t_low = data.get("low")
    t_med = data.get("medium")
    t_high = data.get("high")

    conn = get_db_connection()
    cursor = conn.cursor()

    if alert_thresh is not None:
        try:
            a_val = int(alert_thresh)
            if a_val > 0:
                cursor.execute("INSERT OR REPLACE INTO system_settings (key, value) VALUES ('threshold_crowd_alert', ?)", (str(a_val),))
                cursor.execute("UPDATE system_settings SET value = ? WHERE key = 'threshold_low'", (str(max(1, a_val - 1)),))
                cursor.execute("UPDATE system_settings SET value = ? WHERE key = 'threshold_medium'", (str(a_val),))
                if crit_thresh is None:
                    cursor.execute("UPDATE system_settings SET value = ? WHERE key = 'threshold_high'", (str(max(a_val + 2, a_val * 2)),))
        except ValueError:
            pass

    if crit_thresh is not None:
        try:
            c_val = int(crit_thresh)
            if c_val > 1:
                cursor.execute("INSERT OR REPLACE INTO system_settings (key, value) VALUES ('threshold_critical_alert', ?)", (str(c_val),))
                cursor.execute("UPDATE system_settings SET value = ? WHERE key = 'threshold_high'", (str(c_val),))
        except ValueError:
            pass

    if t_low is not None and t_med is not None and t_high is not None:
        try:
            t_low = int(t_low)
            t_med = int(t_med)
            t_high = int(t_high)
            if 0 < t_low < t_med < t_high:
                cursor.execute("UPDATE system_settings SET value = ? WHERE key = 'threshold_low'", (str(t_low),))
                cursor.execute("UPDATE system_settings SET value = ? WHERE key = 'threshold_medium'", (str(t_med),))
                cursor.execute("UPDATE system_settings SET value = ? WHERE key = 'threshold_high'", (str(t_high),))
                cursor.execute("INSERT OR REPLACE INTO system_settings (key, value) VALUES ('threshold_crowd_alert', ?)", (str(t_med),))
                cursor.execute("INSERT OR REPLACE INTO system_settings (key, value) VALUES ('threshold_critical_alert', ?)", (str(t_high),))
        except ValueError:
            pass

    conn.commit()
    conn.close()

    updated = get_current_thresholds()
    return jsonify({"success": True, "thresholds": updated})

@app.route("/api/settings/email", methods=["POST"])
def update_email_settings():
    """Saves only Email Address + encrypted Email Password, resolves backend SMTP automatically, and verifies connection."""
    data = request.json or {}
    email_addr = (data.get("email") or data.get("address") or data.get("smtp_username") or data.get("recipients") or "").strip()
    raw_pass = (data.get("password") or data.get("smtp_password") or "").strip()

    if not email_addr or "@" not in email_addr:
        return jsonify({
            "success": False,
            "connected": False,
            "connection_status": "FAILED",
            "connection_label": "Email Connection Failed",
            "error": "Please enter a valid Email Address."
        }), 400

    conn = get_db_connection()
    cursor = conn.cursor()

    existing_enc = ""
    row = cursor.execute("SELECT value FROM system_settings WHERE key = 'smtp_password'").fetchone()
    if row and row["value"]:
        existing_enc = row["value"]

    if raw_pass and raw_pass != "••••••••":
        smtp_host, smtp_port = _resolve_backend_smtp_config(email_addr)
        clean_pass = raw_pass.replace(" ", "") if smtp_host == "smtp.gmail.com" else raw_pass
        enc_pass = _encrypt_secret(clean_pass)
        cursor.execute("INSERT OR REPLACE INTO system_settings (key, value) VALUES ('smtp_password', ?)", (enc_pass,))
        plain_for_verify = clean_pass
    else:
        plain_for_verify = _decrypt_secret(existing_enc)

    if not plain_for_verify:
        conn.close()
        return jsonify({
            "success": False,
            "connected": False,
            "connection_status": "FAILED",
            "connection_label": "Email Connection Failed",
            "error": "Please enter your Email Password (use a 16-character Gmail App Password for Gmail)."
        }), 400

    smtp_host, smtp_port = _resolve_backend_smtp_config(email_addr)
    verified, verify_err = _verify_smtp_credentials(smtp_host, smtp_port, email_addr, plain_for_verify)
    conn_status = "CONNECTED" if verified else "FAILED"
    conn_label = "Email Connected" if verified else "Email Connection Failed"

    for k, v in [
        ("email_enabled", "1"),
        ("email_admin", email_addr),
        ("email_recipients", email_addr),
        ("smtp_username", email_addr),
        ("smtp_host", smtp_host),
        ("smtp_port", str(smtp_port)),
        ("email_triggers", "HIGH,CRITICAL"),
        ("email_repeat_seconds", "30"),
        ("email_connection_status", conn_status),
        ("email_connection_error", verify_err or ""),
    ]:
        cursor.execute("INSERT OR REPLACE INTO system_settings (key, value) VALUES (?, ?)", (k, str(v)))
    conn.commit()
    conn.close()

    return jsonify({
        "success": True,
        "connected": verified,
        "connection_status": conn_status,
        "connection_label": conn_label,
        "error": verify_err,
        "message": "Email Connected and credentials encrypted on backend." if verified else (verify_err or "Email Connection Failed.")
    })

@app.route("/api/settings/performance", methods=["POST"])
def update_performance_settings():
    """Optimizes frame skipping, resize width, and detection sensitivity without restarting."""
    data = request.json or {}
    frame_skip = max(1, min(10, int(data.get("frame_skip", 2))))
    max_width = max(320, min(1280, int(data.get("max_width", 640))))
    sensitivity = (data.get("sensitivity") or "normal").strip().lower()
    if sensitivity not in ("normal", "sensitive", "strict"):
        sensitivity = "normal"

    conn = get_db_connection()
    cursor = conn.cursor()
    for k, v in [
        ("perf_frame_skip", str(frame_skip)),
        ("perf_max_width", str(max_width)),
        ("perf_sensitivity", sensitivity),
    ]:
        cursor.execute("INSERT OR REPLACE INTO system_settings (key, value) VALUES (?, ?)", (k, v))
    conn.commit()
    conn.close()
    sync_runtime_config_from_db()
    return jsonify({
        "success": True,
        "performance": {"frame_skip": frame_skip, "max_width": max_width, "sensitivity": sensitivity}
    })

@app.route("/api/email/history", methods=["GET"])
def get_email_history():
    """Returns real email notification delivery ledger including errors."""
    conn = get_db_connection()
    rows = [dict(r) for r in conn.execute("SELECT * FROM email_notifications ORDER BY id DESC LIMIT 60").fetchall()]
    conn.close()
    return jsonify(rows)

@app.route("/api/alerts/test-email", methods=["POST"])
def test_email_alert():
    """Dispatches a live SMTP test email and returns the real delivery status or error."""
    data = request.get_json(silent=True) or {}
    test_target = (data.get("recipient") or "").strip()

    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT key, value FROM system_settings")
    settings = {r["key"]: r["value"] for r in cursor.fetchall()}
    conn.close()

    recipient = test_target or settings.get("email_recipients") or settings.get("email_admin")
    if not recipient or recipient == "admin@crowdms.local":
        return jsonify({"status": "error", "success": False, "error": "No recipient email configured. Please enter a recipient email address and save settings."}), 200

    test_data = {
        "alert_ref_id": "TEST-VERIFY",
        "location_name": "System Email Verification Test",
        "headcount": 5,
        "density_level": "HIGH",
        "density_per_sqm": 0.5,
        "source": "Email Settings Test Probe",
        "override_recipient": recipient,
        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "recommended_actions": [
            "SMTP configuration verified successfully.",
            "Crowd alerts will repeat every 30 seconds while crowd stays above threshold."
        ]
    }

    res = send_email_alert(test_data, force=True, is_test=True)
    c_conn = get_db_connection()
    c_conn.execute("INSERT OR REPLACE INTO system_settings (key, value) VALUES ('email_connection_status', ?)", ("CONNECTED" if res.get("sent") else "FAILED",))
    c_conn.execute("INSERT OR REPLACE INTO system_settings (key, value) VALUES ('email_connection_error', ?)", ("" if res.get("sent") else (res.get("error") or res.get("message") or "Email Connection Failed"),))
    c_conn.commit()
    c_conn.close()

    if res.get("sent"):
        return jsonify({"status": "success", "success": True, "connection_label": "Email Connected", "message": f"Email Connected — test alert sent to {', '.join(res.get('recipients', [recipient]))}."}), 200
    else:
        return jsonify({"status": "error", "success": False, "connection_label": "Email Connection Failed", "error": res.get("error") or res.get("message") or "Email Connection Failed."}), 200

@app.route("/api/settings/push", methods=["POST"])
def update_push_settings():
    """Saves free ntfy.sh mobile push channel name and sends a test ping to confirm connectivity."""
    data = request.json or {}
    topic_raw = (data.get("topic") or "").strip()
    topic = re.sub(r"[^A-Za-z0-9_-]", "", topic_raw)
    if len(topic) < 4:
        return jsonify({"success": False, "status_label": "Push Failed", "error": "Enter a channel name (at least 4 letters/numbers, e.g. rushyanth-crowd-5842)."}), 400

    server_override = (data.get("server") or "https://ntfy.sh").strip().rstrip("/")
    conn = get_db_connection()
    conn.execute("INSERT OR REPLACE INTO system_settings (key, value) VALUES ('ntfy_enabled', '1')")
    conn.execute("INSERT OR REPLACE INTO system_settings (key, value) VALUES ('ntfy_topic', ?)", (topic,))
    conn.execute("INSERT OR REPLACE INTO system_settings (key, value) VALUES ('ntfy_server', ?)", (server_override,))
    conn.commit()
    conn.close()

    probe = send_mobile_push_alert({
        "location_name": "Crowd Management System",
        "headcount": 3,
        "density_level": "HIGH",
        "source": "Phone Push Setup",
    }, force=True, is_test=True)

    c2 = get_db_connection()
    c2.execute("INSERT OR REPLACE INTO system_settings (key, value) VALUES ('push_connection_status', ?)", ("CONNECTED" if probe.get("sent") else "FAILED",))
    c2.execute("INSERT OR REPLACE INTO system_settings (key, value) VALUES ('push_connection_error', ?)", ("" if probe.get("sent") else (probe.get("error") or "Push Failed"),))
    c2.commit()
    c2.close()

    return jsonify({
        "success": bool(probe.get("sent")),
        "topic": topic,
        "status_label": "Push Connected" if probe.get("sent") else "Push Failed",
        "error": probe.get("error"),
        "message": f"Push Connected! Subscribe to '{topic}' in the free ntfy app on your phone." if probe.get("sent") else (probe.get("error") or "Push Failed.")
    })

@app.route("/api/alerts/test-push", methods=["POST"])
def test_push_alert():
    data = request.get_json(silent=True) or {}
    topic_ovr = (data.get("topic") or "").strip()
    res = send_mobile_push_alert({
        "location_name": "Crowd Alert Mobile Test",
        "headcount": 3,
        "density_level": "CRITICAL",
        "source": "Test Push Trigger",
        "override_topic": topic_ovr or None,
    }, force=True, is_test=True)
    c2 = get_db_connection()
    c2.execute("INSERT OR REPLACE INTO system_settings (key, value) VALUES ('push_connection_status', ?)", ("CONNECTED" if res.get("sent") else "FAILED",))
    c2.execute("INSERT OR REPLACE INTO system_settings (key, value) VALUES ('push_connection_error', ?)", ("" if res.get("sent") else (res.get("error") or "Push Failed"),))
    c2.commit()
    c2.close()
    return jsonify({
        "success": bool(res.get("sent")),
        "status_label": "Push Connected" if res.get("sent") else "Push Failed",
        "message": f"Test alert pushed to channel '{res.get('topic')}' — check your ntfy phone app!" if res.get("sent") else None,
        "error": res.get("error"),
    })

@app.route("/api/alerts/notify", methods=["POST"])
def notify_active_crowd_alert():
    """
    Triggered on immediate threshold breach or 30s repeat cadence from Live Monitoring / Video playback.
    Logs alert to SQLite, dispatches physical buzzer if configured, and triggers non-blocking email delivery.
    """
    data = request.json or {}
    count = int(data.get("headcount") or 0)
    loc_id = data.get("location_id")
    loc_name = (data.get("location_name") or "Monitored Site").strip()
    source = (data.get("source") or "LIVE_MONITORING").strip()
    thresholds = get_current_thresholds()
    alert_thresh = thresholds.get("alert_threshold", 3)
    crit_thresh = thresholds.get("critical_threshold", 6)

    if count < alert_thresh:
        LOCATION_ALERT_COOLDOWNS.pop(loc_id or "global", None)
        return jsonify({"triggered": False, "status": "NORMAL"})

    sev = "Critical" if count >= crit_thresh else "High"
    banner_title = "CRITICAL CROWD ALERT" if sev == "Critical" else "CROWD ALERT"
    action_dir = "Notify onsite security and assess the crowd conditions."

    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("""
        INSERT INTO alerts (location_id, location_name, source, density_level, severity, message, headcount, recommended_action)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        loc_id if isinstance(loc_id, int) else None,
        loc_name,
        source,
        sev,
        sev,
        f"{banner_title} ({source}): {count} visible heads detected at {loc_name}",
        count,
        action_dir,
    ))
    alert_id = cursor.lastrowid
    conn.commit()
    conn.close()

    buzzer_res = hardware_mgr.trigger_physical_buzzer(severity=sev)

    payload = {
        "alert_id": alert_id,
        "alert_ref_id": f"ALT-{alert_id}",
        "location_id": loc_id or "global",
        "location_name": loc_name,
        "headcount": count,
        "density_level": sev.upper(),
        "source": source,
        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "recommended_actions": [action_dir],
    }

    def _bg_email(p):
        er = send_email_alert(p)
        try:
            send_mobile_push_alert(p)
        except Exception:
            pass
        try:
            c2 = get_db_connection()
            c2.execute(
                "UPDATE alerts SET email_status = ?, recipient_email = ?, email_error = ? WHERE id = ?",
                (er.get("status", "FAILED"), ", ".join(er.get("recipients", [])), er.get("error") or er.get("message"), p["alert_id"]),
            )
            c2.commit()
            c2.close()
        except Exception:
            pass

    threading.Thread(target=_bg_email, args=(payload,), daemon=True).start()
    return jsonify({"triggered": True, "alert_id": alert_id, "severity": sev, "buzzer": buzzer_res})

@app.route("/api/alerts/reset-cooldown", methods=["POST"])
def reset_alert_cooldown():
    data = request.get_json(silent=True) or {}
    loc_id = data.get("location_id")
    if loc_id is not None:
        LOCATION_ALERT_COOLDOWNS.pop(loc_id, None)
    LOCATION_ALERT_COOLDOWNS.pop("global", None)
    return jsonify({"success": True})

# ----------------- Emergency Contact & CallBoomer-style Endpoints -----------------

@app.route("/api/emergency/contacts", methods=["GET"])
def get_emergency_contacts():
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT key, value FROM system_settings WHERE key IN ('emergency_phone', 'security_phone', 'supervisor_phone', 'emergency_template')")
    rows = {r["key"]: r["value"] for r in cursor.fetchall()}
    conn.close()
    return jsonify({
        "emergency_phone": rows.get("emergency_phone", "112"),
        "security_phone": rows.get("security_phone", "+91 98765 43210"),
        "supervisor_phone": rows.get("supervisor_phone", "+91 98765 43211"),
        "template": rows.get("emergency_template", "")
    })

@app.route("/api/emergency/contacts", methods=["POST"])
def update_emergency_contacts():
    data = request.json or {}
    em_phone = data.get("emergency_phone", "").strip()
    sec_phone = data.get("security_phone", "").strip()
    sup_phone = data.get("supervisor_phone", "").strip()
    template = data.get("template", "").strip()

    conn = get_db_connection()
    cursor = conn.cursor()
    if em_phone:
        cursor.execute("INSERT OR REPLACE INTO system_settings (key, value) VALUES ('emergency_phone', ?)", (em_phone,))
    if sec_phone:
        cursor.execute("INSERT OR REPLACE INTO system_settings (key, value) VALUES ('security_phone', ?)", (sec_phone,))
    if sup_phone:
        cursor.execute("INSERT OR REPLACE INTO system_settings (key, value) VALUES ('supervisor_phone', ?)", (sup_phone,))
    if template:
        cursor.execute("INSERT OR REPLACE INTO system_settings (key, value) VALUES ('emergency_template', ?)", (template,))
    conn.commit()
    conn.close()
    return jsonify({"success": True, "message": "Emergency contact numbers updated."})

@app.route("/api/emergency/dispatch", methods=["POST"])
def emergency_dispatch():
    """Logs emergency call / alert dispatch and generates incident sharing link."""
    data = request.json or {}
    alert_id = data.get("alert_id")
    target = data.get("target", "Security Desk")

    conn = get_db_connection()
    cursor = conn.cursor()
    time_str = datetime.now().strftime("%H:%M:%S")

    loc_name = "Monitored Zone"
    headcount = 0
    density = "CRITICAL"
    if alert_id:
        alt_row = cursor.execute("SELECT * FROM alerts WHERE id = ?", (alert_id,)).fetchone()
        if alt_row:
            loc_name = alt_row["location_name"] or "Monitored Zone"
            headcount = alt_row["headcount"]
            density = alt_row["density_level"]
            cursor.execute("UPDATE alerts SET message = message || ' [EMERGENCY DISPATCH to ' || ? || ' at ' || ? || ']' WHERE id = ?", (target, time_str, alert_id))

    conn.commit()
    conn.close()

    share_url = f"http://localhost:5000/#alert-{alert_id}" if alert_id else "http://localhost:5000"
    share_msg = f"EMERGENCY CROWD ALERT: {density} density at {loc_name}. Headcount: {headcount} people. Dispatched to {target} at {time_str}. Live feed: {share_url}"

    return jsonify({
        "success": True,
        "dispatched_at": time_str,
        "target": target,
        "share_message": share_msg,
        "share_url": share_url
    })

# ----------------- Notification Center & Alerts Endpoints -----------------

@app.route("/api/alerts", methods=["GET"])
def get_alerts():
    """
    Returns alerts with filtering by severity, status, search query, and limit (Requirement 7 & 11).
    """
    severity = request.args.get("severity")
    status = request.args.get("status")  # unresolved, resolved, all
    search = request.args.get("search", "").strip().lower()
    limit = int(request.args.get("limit", 60))

    query = """
        SELECT a.*, COALESCE(a.location_name, l.name, 'General Area') as location_display
        FROM alerts a
        LEFT JOIN locations l ON a.location_id = l.id
        WHERE 1=1
    """
    params = []

    if severity and severity.lower() != "all":
        query += " AND UPPER(a.density_level) = UPPER(?)"
        params.append(severity)

    if status == "unresolved":
        query += " AND a.is_resolved = 0"
    elif status == "resolved":
        query += " AND a.is_resolved = 1"
    elif status == "unacknowledged":
        query += " AND a.is_acknowledged = 0"

    if search:
        query += " AND (LOWER(a.message) LIKE ? OR LOWER(COALESCE(a.location_name, l.name, '')) LIKE ?)"
        params.extend([f"%{search}%", f"%{search}%"])

    query += " ORDER BY a.id DESC LIMIT ?"
    params.append(limit)

    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute(query, params)
    alerts = [dict(r) for r in cursor.fetchall()]
    conn.close()
    return jsonify(alerts)

@app.route("/api/alerts/<int:alert_id>/acknowledge", methods=["POST"])
def acknowledge_alert(alert_id):
    """Marks an alert as acknowledged by safety operations staff."""
    conn = get_db_connection()
    cursor = conn.cursor()
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    cursor.execute("""
        UPDATE alerts 
        SET is_acknowledged = 1,
            acknowledged_at = ?,
            acknowledged_by = 'Officer Vance (Safety Ops)'
        WHERE id = ?
    """, (now_str, alert_id))
    conn.commit()
    conn.close()
    return jsonify({"success": True, "acknowledged_at": now_str})

@app.route("/api/alerts/<int:alert_id>/resolve", methods=["POST"])
def resolve_alert(alert_id):
    """Marks an alert as resolved."""
    conn = get_db_connection()
    cursor = conn.cursor()
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    cursor.execute("""
        UPDATE alerts 
        SET is_resolved = 1,
            resolved_at = ?
        WHERE id = ?
    """, (now_str, alert_id))
    conn.commit()
    conn.close()
    return jsonify({"success": True, "resolved_at": now_str})

@app.route("/api/alerts/resolve-all", methods=["POST"])
def resolve_all_alerts():
    conn = get_db_connection()
    cursor = conn.cursor()
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    cursor.execute("UPDATE alerts SET is_resolved = 1, resolved_at = ? WHERE is_resolved = 0", (now_str,))
    conn.commit()
    conn.close()
    return jsonify({"success": True})

@app.route("/api/alerts/summary", methods=["GET"])
def get_alerts_summary():
    """Summary metrics for the Notification Center bell icon badge and alert drawer."""
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT COUNT(*) FROM alerts WHERE is_acknowledged = 0 AND is_resolved = 0")
    unacknowledged = cursor.fetchone()[0]
    cursor.execute("SELECT COUNT(*) FROM alerts WHERE is_resolved = 0")
    unresolved = cursor.fetchone()[0]
    cursor.execute("SELECT COUNT(*) FROM alerts WHERE is_resolved = 0 AND density_level = 'Critical'")
    critical = cursor.fetchone()[0]
    cursor.execute("SELECT COUNT(*) FROM alerts")
    total = cursor.fetchone()[0]
    conn.close()

    return jsonify({
        "unacknowledged": unacknowledged,
        "unresolved": unresolved,
        "active": unresolved,
        "critical": critical,
        "total": total
    })

@app.route("/api/history/telemetry", methods=["GET"])
def get_telemetry_history():
    limit = min(200, int(request.args.get("limit", 80)))
    conn = get_db_connection()
    rows = [dict(r) for r in conn.execute("""
        SELECT t.*, l.name as location_name
        FROM telemetry_logs t
        LEFT JOIN locations l ON t.location_id = l.id
        ORDER BY t.id DESC LIMIT ?
    """, (limit,)).fetchall()]
    conn.close()
    return jsonify(rows)

@app.route("/api/history/sessions", methods=["GET"])
def get_camera_sessions_history():
    conn = get_db_connection()
    rows = [dict(r) for r in conn.execute("""
        SELECT s.*, l.name as location_name
        FROM camera_sessions s
        LEFT JOIN locations l ON s.location_id = l.id
        ORDER BY s.id DESC LIMIT 40
    """).fetchall()]
    conn.close()
    return jsonify(rows)

@app.route("/api/telemetry/export/csv", methods=["GET"])
def export_telemetry_csv():
    conn = get_db_connection()
    rows = conn.execute("""
        SELECT t.id, t.timestamp, t.source_type, COALESCE(l.name, 'Global / Unassigned') as location,
               t.headcount, t.density_level, t.density_per_sqm, t.details
        FROM telemetry_logs t
        LEFT JOIN locations l ON t.location_id = l.id
        ORDER BY t.id DESC LIMIT 500
    """).fetchall()
    conn.close()
    csv_data = "Log ID,Timestamp,Source Type,Location,Visible Headcount,Crowd Level,Density (p/m2),Details\n"
    for r in rows:
        det = str(r["details"] or "").replace('"', '""')
        csv_data += f'{r["id"]},{r["timestamp"]},{r["source_type"]},"{r["location"]}",{r["headcount"]},{r["density_level"]},{r["density_per_sqm"] or 0.0},"{det}"\n'
    return Response(
        csv_data,
        mimetype="text/csv",
        headers={"Content-Disposition": f"attachment;filename=crowd_telemetry_history_{datetime.now().strftime('%Y%m%d')}.csv"}
    )

# ----------------- Reports & Export Endpoints (CSV & PDF) -----------------

@app.route("/api/alerts/export/csv", methods=["GET"])
@app.route("/api/alerts/export", methods=["GET"])
def export_alerts_csv():
    """Exports full alert incident ledger as CSV (Requirement 11)."""
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("""
        SELECT a.id, a.created_at, a.density_level, a.severity, a.source, 
               COALESCE(a.location_name, l.name, 'General Area') as location,
               a.headcount, a.density_per_sqm, a.message, a.email_status,
               CASE WHEN a.is_acknowledged = 1 THEN 'YES' ELSE 'NO' END as acknowledged,
               CASE WHEN a.is_resolved = 1 THEN 'RESOLVED' ELSE 'ACTIVE' END as status,
               a.resolved_at
        FROM alerts a
        LEFT JOIN locations l ON a.location_id = l.id
        ORDER BY a.id DESC
    """)
    rows = cursor.fetchall()
    conn.close()

    csv_data = "Alert ID,Timestamp,Density Level,Severity,Source,Location,Headcount,Density (p/m2),Message,Email Status,Acknowledged,Resolution Status,Resolved At\n"
    for r in rows:
        msg = str(r["message"]).replace('"', '""')
        csv_data += f'{r["id"]},{r["created_at"]},{r["density_level"]},{r["severity"]},{r["source"]},"{r["location"]}",{r["headcount"]},{r["density_per_sqm"] or 0.0},"{msg}",{r["email_status"]},{r["acknowledged"]},{r["status"]},{r["resolved_at"] or ""}\n'

    return Response(
        csv_data,
        mimetype="text/csv",
        headers={"Content-Disposition": f"attachment;filename=crowd_management_incident_ledger_{datetime.now().strftime('%Y%m%d')}.csv"}
    )

@app.route("/api/alerts/export/pdf", methods=["GET"])
def export_alerts_pdf():
    """Generates and downloads official Municipal Crowd Safety Report in PDF format (Requirement 11)."""
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("""
        SELECT a.*, COALESCE(a.location_name, l.name, 'General Area') as location_name
        FROM alerts a
        LEFT JOIN locations l ON a.location_id = l.id
        ORDER BY a.id DESC LIMIT 40
    """)
    alerts_list = [dict(r) for r in cursor.fetchall()]

    cursor.execute("SELECT COUNT(*) FROM alerts")
    total_alerts = cursor.fetchone()[0]
    cursor.execute("SELECT COUNT(*) FROM alerts WHERE density_level = 'Critical'")
    crit_count = cursor.fetchone()[0]
    cursor.execute("SELECT COUNT(*) FROM alerts WHERE density_level = 'High'")
    high_count = cursor.fetchone()[0]
    cursor.execute("SELECT COUNT(*) FROM alerts WHERE is_resolved = 1")
    resolved_count = cursor.fetchone()[0]
    conn.close()

    pdf_bytes = generate_alerts_pdf(alerts_list, {
        "total": total_alerts,
        "critical": crit_count,
        "high": high_count,
        "resolved": resolved_count
    })

    return Response(
        pdf_bytes,
        mimetype="application/pdf",
        headers={"Content-Disposition": f"attachment;filename=Crowd_Management_Compliance_Report_{datetime.now().strftime('%Y%m%d_%H%M')}.pdf"}
    )

# ----------------- Dashboard Summary -----------------

@app.route("/api/dashboard-summary", methods=["GET"])
def get_dashboard_summary():
    conn = get_db_connection()
    cursor = conn.cursor()

    # Total estimated people detected across telemetry
    cursor.execute("SELECT COALESCE(SUM(headcount), 0) FROM telemetry_logs")
    total_detected = cursor.fetchone()[0]

    # Active monitoring cameras count
    cursor.execute("SELECT COUNT(*) FROM cameras WHERE status = 'ACTIVE'")
    active_cameras = cursor.fetchone()[0]

    # Active sessions
    cursor.execute("SELECT COUNT(*) FROM camera_sessions WHERE status = 'RUNNING'")
    active_sessions = cursor.fetchone()[0]
    if camera_mgr.is_running and active_sessions == 0:
        active_sessions = 1
        active_cameras = max(active_cameras, 1)

    # Total monitored locations
    cursor.execute("SELECT COUNT(*) FROM locations")
    total_locations = cursor.fetchone()[0]

    # High / Critical alerts count
    cursor.execute("SELECT COUNT(*) FROM alerts WHERE is_resolved = 0 AND density_level IN ('High', 'Critical')")
    critical_alerts_count = cursor.fetchone()[0]

    # Locations with recent High or Critical density
    cursor.execute("""
        SELECT DISTINCT l.id, l.name, l.area, l.city, l.latitude, l.longitude, l.area_sqm, l.address,
               l.monitoring_source, t.headcount, t.density_level, t.density_per_sqm, t.timestamp
        FROM locations l
        JOIN telemetry_logs t ON t.location_id = l.id
        WHERE t.density_level IN ('High', 'Critical')
          AND t.id IN (SELECT MAX(id) FROM telemetry_logs GROUP BY location_id)
        ORDER BY t.headcount DESC
    """)
    high_density_locations = [dict(r) for r in cursor.fetchall()]

    # All locations with latest telemetry
    cursor.execute("""
        SELECT l.*,
            (SELECT headcount FROM telemetry_logs WHERE location_id = l.id ORDER BY id DESC LIMIT 1) as latest_count,
            (SELECT density_level FROM telemetry_logs WHERE location_id = l.id ORDER BY id DESC LIMIT 1) as latest_density,
            (SELECT density_per_sqm FROM telemetry_logs WHERE location_id = l.id ORDER BY id DESC LIMIT 1) as latest_density_per_sqm,
            (SELECT COUNT(*) FROM cameras WHERE location_id = l.id) as camera_count
        FROM locations l
    """)
    all_locations = [dict(r) for r in cursor.fetchall()]

    # Recent activity log (latest 20 entries)
    cursor.execute("""
        SELECT t.*, l.name as location_name 
        FROM telemetry_logs t
        LEFT JOIN locations l ON t.location_id = l.id
        ORDER BY t.id DESC LIMIT 20
    """)
    recent_activity = [dict(r) for r in cursor.fetchall()]

    # Density breakdown (distribution across all recent logs)
    cursor.execute("""
        SELECT density_level, COUNT(*) as count 
        FROM (SELECT density_level FROM telemetry_logs ORDER BY id DESC LIMIT 100)
        GROUP BY density_level
    """)
    density_breakdown = {r["density_level"]: r["count"] for r in cursor.fetchall()}

    # Timeline trend data (latest 25 readings)
    cursor.execute("""
        SELECT id, headcount, density_level, density_per_sqm, timestamp 
        FROM telemetry_logs 
        ORDER BY id DESC LIMIT 25
    """)
    timeline_rows = [dict(r) for r in cursor.fetchall()]
    timeline_rows.reverse()

    # System settings for emergency quick call
    cursor.execute("SELECT key, value FROM system_settings WHERE key IN ('emergency_phone', 'security_phone', 'supervisor_phone')")
    em_settings = {r["key"]: r["value"] for r in cursor.fetchall()}

    conn.close()

    return jsonify({
        "total_detected": total_detected,
        "active_cameras": active_cameras,
        "active_sessions": active_sessions,
        "total_locations": total_locations,
        "critical_alerts_count": critical_alerts_count,
        "high_density_count": len(high_density_locations),
        "high_density_locations": high_density_locations,
        "all_locations": all_locations,
        "recent_activity": recent_activity,
        "density_breakdown": {
            "Low": density_breakdown.get("Low", 0),
            "Moderate": density_breakdown.get("Moderate", density_breakdown.get("Medium", 0)),
            "High": density_breakdown.get("High", 0),
            "Critical": density_breakdown.get("Critical", 0)
        },
        "timeline_data": timeline_rows,
        "camera_status": camera_mgr.get_status(),
        "model_info": vision_engine.get_model_info(),
        "emergency": {
            "emergency_phone": em_settings.get("emergency_phone", "112"),
            "security_phone": em_settings.get("security_phone", "+91 98765 43210"),
            "supervisor_phone": em_settings.get("supervisor_phone", "+91 98765 43211")
        }
    })

# Digital Twin Simulator removed per user requirements.

def get_local_ip():
    """Detects primary local network IP address."""
    try:
        import socket
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"

# Ensure SQLite schema initializes cleanly for both WSGI (gunicorn) and direct python execution
init_db()

if __name__ == "__main__":
    local_ip = get_local_ip()
    port = int(os.environ.get("PORT", 5000))
    print("=" * 68)
    print("  CROWD MANAGEMENT SYSTEM - ENTERPRISE PUBLIC SAFETY PLATFORM")
    print("  OpenCV Computer Vision Engine | SQLite Telemetry Database")
    print("=" * 68)
    print(f"  > Local Machine Access:     http://localhost:{port}")
    print(f"  > Wi-Fi / Local Network IP: http://{local_ip}:{port}")
    print(f"  > Any Phone/Tablet on LAN:  http://{local_ip}:{port}")
    print("=" * 68)
    app.run(host="0.0.0.0", port=port, debug=False, threaded=True)
