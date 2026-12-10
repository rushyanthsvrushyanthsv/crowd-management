"""
Crowd Management System - Real-Time Camera Management Module
Handles built-in laptop webcams, USB external webcams, authorized RTSP/DVR/NVR streams,
browser webcam frame processing, automatic reconnection on drop, configurable frame skipping,
smooth MJPEG streaming, inference latency tracking, and 30-second repeating alerts.
"""

import os
import time
import base64
import threading
import sqlite3
from pathlib import Path
import cv2
import numpy as np
from datetime import datetime
from cv_engine import vision_engine


class CameraManager:
    def __init__(self, db_path, alert_callback=None):
        self.db_path = db_path
        self.alert_callback = alert_callback
        self.is_running = False
        self.use_simulation = False
        self.cap = None
        self.thread = None
        self.lock = threading.Lock()

        self.latest_frame_jpeg = None
        self.latest_count = 0
        self.latest_boxes = []
        self.latest_items_count = 0
        self.latest_safety_awareness = {}
        self.latest_density_level = "Low"
        self.latest_color_hex = "#10b981"
        self.is_crowd_alert = False
        self.is_critical_alert = False
        self.peak_count = 0
        self.highest_crowd_count = 0
        self.highest_crowd_timestamp = None
        self.highest_crowd_snapshot_url = None
        self.fps = 0.0
        self.processing_fps = 0.0
        self.inference_ms = 0.0
        self.model_used = vision_engine.get_model_info().get("primary_model", "OpenCV")
        self.error_message = None
        self.warning_message = None
        self.is_hardware_camera = False
        self.is_dark = False
        self.source_mode = "standby"
        self.connection_status = "STANDBY"   # STANDBY | CONNECTED | RECONNECTING | DISCONNECTED | ERROR
        self.reconnect_attempts = 0
        self.device_index = 0
        self.stream_url = None

        # Performance settings (optimizable in System Settings)
        self.frame_skip = 2       # Detect heads on every Nth captured frame for smooth UI
        self.max_width = 640      # Resize frame width before inference for fast processing
        self.sensitivity = "normal"

        self.active_session_id = None
        self.active_location_id = None
        self.thresholds = {"alert_threshold": 3, "critical_threshold": 6, "low": 2, "medium": 3, "high": 6}

        # Telemetry & 30s Repeat Alert State
        self.last_log_time = 0
        self.in_alert_state = False
        self.last_db_alert_time = 0
        self.alert_cooldown_sec = 30.0
        self.frame_count = 0
        self.proc_frame_count = 0
        self.fps_start_time = time.time()
        self._frame_seq = 0

    def update_performance_config(self, frame_skip=2, max_width=640, sensitivity="normal"):
        with self.lock:
            try:
                self.frame_skip = max(1, min(10, int(frame_skip or 2)))
            except Exception:
                self.frame_skip = 2
            try:
                self.max_width = max(320, min(1280, int(max_width or 640)))
            except Exception:
                self.max_width = 640
            if sensitivity in ("normal", "sensitive", "strict"):
                self.sensitivity = sensitivity

    def get_status(self):
        with self.lock:
            return {
                "active": self.is_running,
                "connected": self.is_running and (self.cap is not None or self.latest_frame_jpeg is not None) and self.connection_status == "CONNECTED",
                "connection_status": self.connection_status,
                "reconnect_attempts": self.reconnect_attempts,
                "is_hardware_camera": self.is_hardware_camera,
                "source_mode": self.source_mode,
                "device_index": self.device_index,
                "stream_url": self.stream_url,
                "is_dark": self.is_dark,
                "fps": round(self.fps, 1),
                "processing_fps": round(self.processing_fps, 1),
                "inference_ms": round(self.inference_ms, 1),
                "model_used": self.model_used,
                "frame_skip": self.frame_skip,
                "max_width": self.max_width,
                "latest_count": self.latest_count,
                "latest_items_count": self.latest_items_count,
                "is_crowd_alert": self.is_crowd_alert,
                "is_critical_alert": self.is_critical_alert,
                "safety_awareness": self.latest_safety_awareness,
                "peak_count": self.peak_count,
                "highest_crowd_count": self.highest_crowd_count,
                "highest_crowd_timestamp": self.highest_crowd_timestamp,
                "highest_crowd_snapshot_url": self.highest_crowd_snapshot_url,
                "density_level": self.latest_density_level,
                "color_hex": self.latest_color_hex,
                "session_id": self.active_session_id,
                "location_id": self.active_location_id,
                "error": self.error_message,
                "warning": self.warning_message
            }

    def _open_capture(self):
        """Opens configured RTSP/HTTP stream or local Windows DSHOW/MSMF webcam cleanly."""
        if self.stream_url:
            src = int(self.stream_url) if self.stream_url.isdigit() else self.stream_url
            cap = cv2.VideoCapture(src)
            if cap.isOpened():
                ret, test_frame = cap.read()
                if ret and test_frame is not None:
                    return cap, "cctv"
                cap.release()
            return None, "cctv"

        backends = [cv2.CAP_DSHOW, cv2.CAP_MSMF, None] if os.name == "nt" else [None]
        for backend in backends:
            cap = None
            try:
                cap = cv2.VideoCapture(self.device_index, backend) if backend is not None else cv2.VideoCapture(self.device_index)
                if cap.isOpened():
                    cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
                    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
                    cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
                    for _ in range(3):
                        cap.read()
                    ret, test_frame = cap.read()
                    if ret and test_frame is not None:
                        return cap, f"device:{self.device_index}"
                    cap.release()
            except Exception:
                if cap is not None:
                    try:
                        cap.release()
                    except Exception:
                        pass
        return None, f"device:{self.device_index}"

    def start(self, location_id=None, session_name=None, thresholds=None, use_simulation=False, device_index=0, stream_url=None, frame_skip=None, max_width=None, sensitivity=None):
        with self.lock:
            if self.is_running:
                return {"status": "already_running", "session_id": self.active_session_id}

            self.error_message = None
            self.warning_message = None
            self.active_location_id = location_id
            self.use_simulation = bool(use_simulation)
            self.device_index = int(device_index or 0)
            self.stream_url = (stream_url or "").strip() or None
            if thresholds:
                self.thresholds = thresholds
            if frame_skip is not None:
                self.frame_skip = max(1, min(10, int(frame_skip)))
            if max_width is not None:
                self.max_width = max(320, min(1280, int(max_width)))
            if sensitivity in ("normal", "sensitive", "strict"):
                self.sensitivity = sensitivity

            self.cap = None
            self.is_hardware_camera = False
            self.in_alert_state = False
            self.last_db_alert_time = 0
            self.reconnect_attempts = 0
            self.latest_boxes = []

            if self.stream_url:
                low_url = self.stream_url.lower()
                if not (low_url.startswith("rtsp://") or low_url.startswith("http://") or low_url.startswith("https://") or self.stream_url.isdigit()):
                    self.connection_status = "ERROR"
                    self.error_message = "Invalid CCTV/IP/DVR stream URL. Use rtsp://, http://, https://, or a valid camera index."
                    return {"status": "error", "error": self.error_message}
                cap_test, mode = self._open_capture()
                if cap_test is not None:
                    self.cap = cap_test
                    self.is_hardware_camera = True
                    self.source_mode = mode
                    self.connection_status = "CONNECTED"
                else:
                    self.connection_status = "DISCONNECTED"
                    self.error_message = f"Unable to connect to CCTV/NVR stream at '{self.stream_url}'. Verify stream URL, credentials, and network reachability."
                    return {"status": "error", "error": self.error_message}
            elif not self.use_simulation:
                cap_test, mode = self._open_capture()
                if cap_test is not None:
                    self.cap = cap_test
                    self.is_hardware_camera = True
                    self.source_mode = mode
                    self.connection_status = "CONNECTED"
                else:
                    self.connection_status = "DISCONNECTED"
                    self.error_message = (
                        f"Camera device #{self.device_index} is unavailable or in use by another app/tab. "
                        "Use 'Browser WebCam' or disconnect other applications using the webcam."
                    )
                    return {"status": "error", "error": self.error_message}
            else:
                self.source_mode = "synthetic_test"
                self.connection_status = "CONNECTED"

            # Record session in SQLite database
            try:
                conn = sqlite3.connect(self.db_path)
                cursor = conn.cursor()
                s_name = session_name or f"Live Feed ({self.source_mode}) - {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}"
                cursor.execute("""
                    INSERT INTO camera_sessions (location_id, session_name, status, started_at)
                    VALUES (?, ?, 'RUNNING', CURRENT_TIMESTAMP)
                """, (location_id, s_name))
                self.active_session_id = cursor.lastrowid
                conn.commit()
                conn.close()
            except Exception:
                self.active_session_id = 1

            self.is_running = True
            self.peak_count = 0
            self.fps_start_time = time.time()
            self.frame_count = 0
            self.proc_frame_count = 0

            self.thread = threading.Thread(target=self._run_loop, daemon=True)
            self.thread.start()

            return {
                "status": "started",
                "connection_status": self.connection_status,
                "session_id": self.active_session_id,
                "is_hardware": self.is_hardware_camera,
                "source_mode": self.source_mode,
                "warning": self.warning_message,
                "message": "Camera monitoring active."
            }

    def stop(self):
        with self.lock:
            self.error_message = None
            self.warning_message = None
            self.connection_status = "STANDBY"
            self.reconnect_attempts = 0
            if not self.is_running:
                return {"status": "not_running"}
            self.is_running = False

        if self.thread and self.thread.is_alive():
            self.thread.join(timeout=2.5)

        with self.lock:
            if self.cap:
                try:
                    self.cap.release()
                except Exception:
                    pass
                self.cap = None
            self.fps = 0.0
            self.processing_fps = 0.0

            if self.active_session_id:
                try:
                    conn = sqlite3.connect(self.db_path)
                    cursor = conn.cursor()
                    cursor.execute("""
                        UPDATE camera_sessions
                        SET status = 'STOPPED', ended_at = CURRENT_TIMESTAMP,
                            peak_count = ?, latest_count = ?, latest_density_level = ?
                        WHERE id = ?
                    """, (self.peak_count, self.latest_count, self.latest_density_level, self.active_session_id))
                    conn.commit()
                    conn.close()
                except Exception:
                    pass

            return {"status": "stopped", "peak_count": self.peak_count}

    def process_browser_frame(self, frame_bgr, location_id=None, thresholds=None, sensitivity="normal", area_sqm=None, max_width=None):
        """Processes a frame submitted from the browser webcam using fast YuNet neural head detection."""
        t_used = thresholds or self.thresholds
        loc_used = location_id if location_id is not None else self.active_location_id
        if loc_used is not None:
            self.active_location_id = loc_used

        use_width = max_width or self.max_width or 640
        analysis = vision_engine.detect_heads(
            frame_bgr,
            thresholds=t_used,
            sensitivity=sensitivity or self.sensitivity,
            area_sqm=area_sqm,
            fast_mode=True,
            max_width=use_width,
            generate_sbs=False
        )
        if analysis.get("error"):
            return {"error": analysis["error"], "count": 0, "head_count": 0}

        count = analysis["head_count"]
        density_level = analysis["density_level"]
        color_hex = analysis["color_hex"]
        boxes = analysis["head_boxes"]
        inf_ms = analysis.get("inference_ms", 0.0)
        is_crowd_alert = bool(analysis.get("is_crowd_alert", count >= int(t_used.get("alert_threshold", 3))))
        is_critical_alert = bool(analysis.get("is_critical_alert", density_level == "Critical"))

        is_new_highest = False
        with self.lock:
            self.error_message = None
            self.connection_status = "CONNECTED"
            self.latest_count = count
            self.latest_boxes = boxes
            self.latest_density_level = density_level
            self.latest_color_hex = color_hex
            self.inference_ms = inf_ms
            self.model_used = analysis.get("model_used", self.model_used)
            self.is_crowd_alert = is_crowd_alert
            self.is_critical_alert = is_critical_alert
            if count > self.peak_count:
                self.peak_count = count
            if count > self.highest_crowd_count and count >= 1:
                self.highest_crowd_count = count
                self.highest_crowd_timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                is_new_highest = True
                try:
                    proc_dir = Path(self.db_path).parent / "uploads" / "processed"
                    proc_dir.mkdir(parents=True, exist_ok=True)
                    cv2.imwrite(str(proc_dir / "highest_crowd_peak.jpg"), analysis["processed_image"])
                    self.highest_crowd_snapshot_url = f"/uploads/processed/highest_crowd_peak.jpg?t={int(time.time())}"
                except Exception:
                    pass
            self.is_dark = analysis.get("is_dark", False)

        now = time.time()
        alert_created = False
        if not is_crowd_alert:
            with self.lock:
                self.in_alert_state = False
        if now - self.last_log_time >= 4.0 or (is_crowd_alert and not self.in_alert_state):
            self.last_log_time = now
            alert_created = self._log_telemetry(count, density_level, is_crowd_alert=is_crowd_alert, source_label="BROWSER_WEBCAM")

        recs = analysis.get("recommendations", {})
        return {
            "count": count,
            "head_count": count,
            "density_level": density_level,
            "is_crowd_alert": is_crowd_alert,
            "is_critical_alert": is_critical_alert,
            "alert_created": alert_created,
            "color_hex": color_hex,
            "boxes_count": len(boxes),
            "boxes": boxes,
            "head_boxes": boxes,
            "head_centers": analysis.get("head_centers", []),
            "density_per_sqm": analysis.get("density_per_sqm"),
            "inference_ms": inf_ms,
            "model_used": self.model_used,
            "safety_awareness": {
                "headline": recs.get("headline", "ALL CORRIDORS NOMINAL"),
                "directive": recs.get("actions", ["Monitor corridors nominally."])[0] if recs.get("actions") else "Monitor corridors nominally.",
                "actions": recs.get("actions", [])
            },
            "recommendations": recs,
            "management_actions": recs,
            "is_dark": self.is_dark,
            "mean_brightness": analysis.get("mean_brightness", 50),
            "highest_crowd_count": self.highest_crowd_count,
            "highest_crowd_timestamp": self.highest_crowd_timestamp,
            "highest_crowd_snapshot_url": self.highest_crowd_snapshot_url,
            "is_new_highest": is_new_highest,
            "auto_signal": is_crowd_alert or is_new_highest
        }

    def _draw_cached_overlay(self, frame_bgr, count, boxes, density_level, color_hex):
        """Draws cached head boxes onto skipped preview frames at zero inference cost for smooth FPS."""
        img = frame_bgr.copy()
        h, w = img.shape[:2]
        hex_c = color_hex.lstrip("#")
        color_bgr = (16, 185, 129)
        if len(hex_c) == 6:
            color_bgr = (int(hex_c[4:6], 16), int(hex_c[2:4], 16), int(hex_c[0:2], 16))
        box_bgr = (0, 215, 255) if count >= 3 else (0, 242, 254)
        for idx, (x1, y1, x2, y2) in enumerate(boxes):
            cv2.rectangle(img, (x1, y1), (x2, y2), box_bgr, 2)
            cv2.putText(img, f"HEAD #{idx + 1}", (max(0, x1), max(14, y1 - 4)),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.42, box_bgr, 1, cv2.LINE_AA)
        cv2.rectangle(img, (0, 0), (w, 46), (15, 23, 42), -1)
        cv2.rectangle(img, (0, 0), (8, 46), color_bgr, -1)
        status_tag = "CRITICAL CROWD ALERT" if density_level == "Critical" else ("CROWD ALERT" if count >= int(self.thresholds.get("alert_threshold", 3)) else "NORMAL")
        cv2.putText(img, f"LIVE HEADS: {count} | {status_tag} | {round(self.fps, 1)} FPS", (16, 30),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 242, 254), 2, cv2.LINE_AA)
        return img

    def _generate_synthetic_cv_frame(self, frame_idx):
        w, h = 640, 480
        frame = np.full((h, w, 3), (35, 30, 25), dtype=np.uint8)
        num_figures = int(4 + 3 * np.sin(frame_idx * 0.04))
        for i in range(num_figures):
            pos_x = int((90 + i * 85 + frame_idx * 1.5) % (w - 70))
            pos_y = 180 + (i % 3) * 60
            cv2.circle(frame, (pos_x, pos_y), 18, (220, 230, 245), -1)
        return frame

    def _run_loop(self):
        sim_frame_idx = 0
        capture_idx = 0
        consecutive_failures = 0

        while self.is_running:
            now = time.time()
            raw_frame = None

            if self.is_hardware_camera and self.cap is not None:
                ret, frame = self.cap.read()
                if ret and frame is not None:
                    raw_frame = frame
                    consecutive_failures = 0
                    if self.connection_status != "CONNECTED":
                        with self.lock:
                            self.connection_status = "CONNECTED"
                            self.reconnect_attempts = 0
                            self.error_message = None
                else:
                    consecutive_failures += 1
                    if consecutive_failures >= 12:
                        # Auto-reconnection sequence (up to 5 attempts)
                        try:
                            self.cap.release()
                        except Exception:
                            pass
                        self.cap = None
                        recovered = False
                        for attempt in range(1, 6):
                            if not self.is_running:
                                break
                            with self.lock:
                                self.connection_status = "RECONNECTING"
                                self.reconnect_attempts = attempt
                                self.error_message = f"Signal lost. Attempting automatic reconnection ({attempt}/5)..."
                            time.sleep(1.2)
                            new_cap, _ = self._open_capture()
                            if new_cap is not None:
                                self.cap = new_cap
                                consecutive_failures = 0
                                recovered = True
                                with self.lock:
                                    self.connection_status = "CONNECTED"
                                    self.reconnect_attempts = 0
                                    self.error_message = None
                                break
                        if not recovered:
                            with self.lock:
                                self.connection_status = "DISCONNECTED"
                                self.error_message = "Camera / CCTV stream disconnected after 5 automatic reconnection attempts."
                                self.is_running = False
                            break
                    time.sleep(0.05)
                    continue

            if raw_frame is None and self.use_simulation:
                sim_frame_idx += 1
                raw_frame = self._generate_synthetic_cv_frame(sim_frame_idx)

            if raw_frame is None:
                time.sleep(0.04)
                continue

            capture_idx += 1
            skip = max(1, int(self.frame_skip or 1))
            run_inference = (capture_idx == 1) or (capture_idx % skip == 0)

            if run_inference:
                try:
                    res = vision_engine.detect_heads(
                        raw_frame,
                        thresholds=self.thresholds,
                        sensitivity=self.sensitivity,
                        fast_mode=True,
                        max_width=self.max_width,
                        generate_sbs=False
                    )
                except Exception as inf_err:
                    with self.lock:
                        self.warning_message = f"Frame inference recovered: {inf_err}"
                    time.sleep(0.05)
                    continue
                count = res["head_count"]
                boxes = res["head_boxes"]
                density_level = res["density_level"]
                color_hex = res["color_hex"]
                is_crowd_alert = bool(res.get("is_crowd_alert", False))
                is_critical_alert = bool(res.get("is_critical_alert", False))
                recs = res.get("recommendations", {})
                awareness = {
                    "headline": recs.get("headline", "ALL CORRIDORS NOMINAL"),
                    "directive": recs.get("actions", ["Monitor corridors nominally."])[0] if recs.get("actions") else "Monitor corridors nominally.",
                    "actions": recs.get("actions", [])
                }

                with self.lock:
                    self.latest_count = count
                    self.latest_boxes = boxes
                    self.latest_density_level = density_level
                    self.latest_color_hex = color_hex
                    self.latest_safety_awareness = awareness
                    self.is_crowd_alert = is_crowd_alert
                    self.is_critical_alert = is_critical_alert
                    self.inference_ms = res.get("inference_ms", 0.0)
                    self.model_used = res.get("model_used", self.model_used)
                    self.is_dark = res.get("is_dark", False)
                    self.proc_frame_count += 1
                    if self.is_dark and self.is_hardware_camera:
                        self.warning_message = "Camera image is very dark (<25 brightness). Check privacy shutter or lighting."
                    elif not self.is_dark:
                        self.warning_message = None
                    if count > self.peak_count:
                        self.peak_count = count
                    if count > self.highest_crowd_count and count >= 1:
                        self.highest_crowd_count = count
                        self.highest_crowd_timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                        try:
                            proc_dir = Path(self.db_path).parent / "uploads" / "processed"
                            proc_dir.mkdir(parents=True, exist_ok=True)
                            cv2.imwrite(str(proc_dir / "highest_crowd_peak.jpg"), res["processed_image"])
                            self.highest_crowd_snapshot_url = f"/uploads/processed/highest_crowd_peak.jpg?t={int(time.time())}"
                        except Exception:
                            pass

                if not is_crowd_alert:
                    with self.lock:
                        self.in_alert_state = False
                if now - self.last_log_time >= 4.0 or (is_crowd_alert and not self.in_alert_state) or (is_crowd_alert and (now - self.last_db_alert_time >= self.alert_cooldown_sec)):
                    self.last_log_time = now
                    src_lbl = "CCTV" if self.source_mode == "cctv" else "CAMERA"
                    self._log_telemetry(count, density_level, is_crowd_alert=is_crowd_alert, source_label=src_lbl)

                processed_frame = res["processed_image"]
            else:
                with self.lock:
                    c_cnt = self.latest_count
                    c_boxes = list(self.latest_boxes)
                    c_lvl = self.latest_density_level
                    c_hex = self.latest_color_hex
                processed_frame = self._draw_cached_overlay(raw_frame, c_cnt, c_boxes, c_lvl, c_hex)

            # Calculate real capture & processing FPS
            self.frame_count += 1
            elapsed = now - self.fps_start_time
            if elapsed >= 1.0:
                self.fps = self.frame_count / elapsed
                self.processing_fps = self.proc_frame_count / elapsed
                self.frame_count = 0
                self.proc_frame_count = 0
                self.fps_start_time = now

            success, jpeg = cv2.imencode('.jpg', processed_frame, [int(cv2.IMWRITE_JPEG_QUALITY), 78])
            if success:
                with self.lock:
                    self.latest_frame_jpeg = jpeg.tobytes()
                    self._frame_seq += 1

            time.sleep(0.015)

    def _log_telemetry(self, count, density_level, is_crowd_alert=False, source_label="CAMERA"):
        alert_created = False
        callback_payload = None
        try:
            conn = sqlite3.connect(self.db_path, timeout=5.0)
            cursor = conn.cursor()
            cursor.execute("""
                INSERT INTO telemetry_logs (source_type, source_id, location_id, headcount, density_level, details)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (source_label, self.active_session_id, self.active_location_id, count, density_level, f"FPS: {round(self.fps, 1)} | {round(self.inference_ms, 0)}ms"))

            now = time.time()
            if is_crowd_alert:
                should_log_alert = (not self.in_alert_state) or ((now - self.last_db_alert_time) >= self.alert_cooldown_sec)
                if should_log_alert:
                    self.in_alert_state = True
                    self.last_db_alert_time = now
                    alert_created = True
                    loc_name = "Live Camera Sector"
                    if self.active_location_id:
                        row = cursor.execute("SELECT name FROM locations WHERE id = ?", (self.active_location_id,)).fetchone()
                        if row:
                            loc_name = row[0]
                    sev = "Critical" if density_level == "Critical" else "High"
                    banner_title = "CRITICAL CROWD ALERT" if sev == "Critical" else "CROWD ALERT"
                    cursor.execute("""
                        INSERT INTO alerts (location_id, location_name, source, density_level, severity, message, headcount, recommended_action)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """, (
                        self.active_location_id,
                        loc_name,
                        source_label,
                        sev,
                        sev,
                        f"{banner_title} in {source_label}: {count} visible heads detected at {loc_name}",
                        count,
                        "Notify onsite security and assess the crowd conditions."
                    ))
                    alert_id = cursor.lastrowid
                    callback_payload = {
                        "alert_id": alert_id,
                        "alert_ref_id": f"ALT-{alert_id}",
                        "location_id": self.active_location_id,
                        "location_name": loc_name,
                        "headcount": count,
                        "density_level": sev.upper(),
                        "source": source_label,
                        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                        "recommended_actions": ["Notify onsite security and assess the crowd conditions."]
                    }
            else:
                self.in_alert_state = False

            conn.commit()
            conn.close()
        except Exception:
            pass

        if callback_payload and self.alert_callback:
            try:
                threading.Thread(target=self.alert_callback, args=(callback_payload,), daemon=True).start()
            except Exception:
                pass

        return alert_created

    def get_stream_frame(self):
        with self.lock:
            if self.latest_frame_jpeg is not None:
                return self.latest_frame_jpeg
            init_frame = np.full((480, 640, 3), (15, 23, 42), dtype=np.uint8)
            cv2.putText(init_frame, "CROWD MANAGEMENT SYSTEM - CONNECTING...", (75, 240),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.65, (56, 189, 248), 2)
            _, jpeg = cv2.imencode('.jpg', init_frame)
            return jpeg.tobytes()
