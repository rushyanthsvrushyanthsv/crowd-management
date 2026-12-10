"""
Crowd Management System - OSIRIS Global CCTV Discovery & Live Head-Counting Engine
Connects to open/authorized OSIRIS-compatible public CCTV registries:
- Custom OSIRIS API URL (e.g., http://localhost:3000/api/cctv if self-hosted)
- UK: Transport for London (TfL JamCams - live .mp4 & .jpg)
- Hong Kong: Transport Department Traffic Snapshots (.jpg)
- Singapore: LTA DataMall / data.gov.sg Traffic Images (.jpg)
- US West: Caltrans District 4 Bay Area (.m3u8 HLS & .jpg)

Strict Integrity Rules:
- Completely independent from Google Maps local nodes and Uploaded Video monitoring.
- Never invents camera counts, connections, or head counts.
- Reports unavailable, disconnected, or iframe-only feeds honestly.
- Uses the same genuine vision_engine.detect_heads() model (zero biometrics, no face ID).
"""

import csv
import io
import json
import math
import re
import sqlite3
import threading
import time
import urllib.request
from datetime import datetime

import cv2
import numpy as np

from cv_engine import vision_engine

UA_HEADER = {"User-Agent": "CrowdManagementSystem/3.1 (PublicSafetyResearch)"}


def _infer_stream_type(url):
    if not url:
        return "none"
    low = url.lower()
    if re.search(r"\.mp4(\?|$)", low):
        return "mp4"
    if re.search(r"\.m3u8(\?|$)", low):
        return "hls"
    if any(k in low for k in ("mjpg", "mjpeg", "multipart", "abs2mjpg")):
        return "mjpeg"
    if any(k in low for k in ("youtube.com/embed", "youtube-nocookie.com/embed", "rtsp.me/embed", "ipcamlive.com/player", "windy.com/webcams")):
        return "iframe"
    if low.startswith("rtsp://"):
        return "rtsp"
    return "jpg"


class OsirisCctvService:
    """Fetches and caches real public camera registries compatible with the OSIRIS global CCTV schema."""

    def __init__(self):
        self._cache_lock = threading.Lock()
        self._region_cache = {}  # region -> {"ts": float, "cameras": list, "sources": list}
        self._cache_ttl = 120.0

    def _http_get_text(self, url, timeout=14.0):
        last_err = None
        for attempt in range(2):
            try:
                req = urllib.request.Request(url, headers=UA_HEADER)
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    raw = resp.read()
                if raw.startswith((b"\xff\xfe", b"\xfe\xff")) or (b"\x00" in raw[:64]):
                    return raw.decode("utf-16", errors="ignore")
                return raw.decode("utf-8-sig", errors="ignore")
            except Exception as e:
                last_err = e
                if attempt == 0:
                    time.sleep(0.35)
        raise last_err

    def _fetch_tfl_uk(self):
        url = "https://api.tfl.gov.uk/Place/Type/JamCam"
        t0 = time.perf_counter()
        raw = json.loads(self._http_get_text(url, timeout=15.0))
        cams = []
        avail_cnt = 0
        for item in raw or []:
            lat = item.get("lat")
            lon = item.get("lon")
            if lat is None or lon is None:
                continue
            props = {p.get("key"): p.get("value") for p in item.get("additionalProperties", []) if p.get("key")}
            is_avail = str(props.get("available", "false")).lower() == "true"
            vurl = (props.get("videoUrl") or "").strip()
            iurl = (props.get("imageUrl") or "").strip()
            best_url = vurl or iurl
            stype = _infer_stream_type(best_url)
            accessible = bool(is_avail and best_url and stype != "iframe")
            if accessible:
                avail_cnt += 1
            cams.append({
                "id": f"osiris-uk-{item.get('id', '')}",
                "name": item.get("commonName") or "London JamCam",
                "city": "London",
                "country": "UK",
                "region": "uk",
                "lat": float(lat),
                "lng": float(lon),
                "stream_url": vurl or None,
                "feed_url": iurl or None,
                "active_url": best_url or None,
                "stream_type": stype,
                "available": is_avail,
                "accessible": accessible,
                "source": "OSIRIS / TfL London",
                "view": props.get("view", ""),
            })
        return cams, {
            "source": "TfL London JamCams (UK)",
            "region": "uk",
            "total": len(cams),
            "accessible": avail_cnt,
            "latency_ms": round((time.perf_counter() - t0) * 1000, 1),
            "status": "OK",
            "error": None,
        }

    def _fetch_hong_kong(self):
        url = "https://static.data.gov.hk/td/traffic-snapshot-images/code/Traffic_Camera_Locations_En.csv"
        t0 = time.perf_counter()
        text = self._http_get_text(url, timeout=14.0)
        lines = [ln for ln in text.splitlines() if ln.strip()]
        delim = "\t" if (lines and "\t" in lines[0]) else ","
        reader = csv.DictReader(lines, delimiter=delim)
        cams = []
        avail_cnt = 0
        # Hong Kong Transport Dept CSV uses HK1980 or WGS84 columns depending on schema update
        for row in reader:
            key = (row.get("key") or row.get("Key") or "").strip()
            desc = (row.get("description") or row.get("Description") or row.get("district") or f"HK Camera {key}").strip()
            district = (row.get("district") or row.get("region") or "Hong Kong").strip()
            raw_url = (row.get("url") or (f"https://tdcctv.data.one.gov.hk/{key}.JPG" if key else "")).strip()
            lat = row.get("latitude") or row.get("Latitude")
            lon = row.get("longitude") or row.get("Longitude")
            if (lat is None or lon is None) and row.get("easting") and row.get("northing"):
                # Approximate HK1980 -> WGS84 conversion for map pin placement when lat/lon columns absent
                try:
                    e = float(row["easting"])
                    n = float(row["northing"])
                    lat = 22.312 + (n - 819000.0) / 110750.0
                    lon = 114.170 + (e - 835500.0) / 102800.0
                except Exception:
                    continue
            try:
                lat_f = float(lat)
                lon_f = float(lon)
            except Exception:
                continue
            if not raw_url:
                continue
            avail_cnt += 1
            cams.append({
                "id": f"osiris-hk-{key or len(cams)}",
                "name": desc,
                "city": district or "Hong Kong",
                "country": "Hong Kong",
                "region": "hongkong",
                "lat": round(lat_f, 6),
                "lng": round(lon_f, 6),
                "stream_url": None,
                "feed_url": raw_url,
                "active_url": raw_url,
                "stream_type": "jpg",
                "available": True,
                "accessible": True,
                "source": "OSIRIS / HK Transport Dept",
            })
        return cams, {
            "source": "Hong Kong Transport Dept",
            "region": "hongkong",
            "total": len(cams),
            "accessible": avail_cnt,
            "latency_ms": round((time.perf_counter() - t0) * 1000, 1),
            "status": "OK",
            "error": None,
        }

    def _fetch_singapore(self):
        url = "https://api.data.gov.sg/v1/transport/traffic-images"
        t0 = time.perf_counter()
        raw = json.loads(self._http_get_text(url, timeout=8.0))
        items = raw.get("items") or []
        sg_cams = items[0].get("cameras", []) if items else []
        cams = []
        avail_cnt = 0
        for c in sg_cams:
            loc = c.get("location") or {}
            lat, lon = loc.get("latitude"), loc.get("longitude")
            img_u = (c.get("image") or "").strip()
            if lat is None or lon is None or not img_u:
                continue
            cid = str(c.get("camera_id", len(cams)))
            avail_cnt += 1
            cams.append({
                "id": f"osiris-sg-{cid}",
                "name": f"Singapore LTA Cam #{cid}",
                "city": "Singapore",
                "country": "Singapore",
                "region": "singapore",
                "lat": float(lat),
                "lng": float(lon),
                "stream_url": None,
                "feed_url": img_u,
                "active_url": img_u,
                "stream_type": "jpg",
                "available": True,
                "accessible": True,
                "source": "OSIRIS / Singapore LTA",
            })
        return cams, {
            "source": "Singapore LTA Traffic Cameras",
            "region": "singapore",
            "total": len(cams),
            "accessible": avail_cnt,
            "latency_ms": round((time.perf_counter() - t0) * 1000, 1),
            "status": "OK",
            "error": None,
        }

    def _fetch_caltrans_d4(self):
        url = "https://cwwp2.dot.ca.gov/data/d4/cctv/cctvStatusD04.json"
        t0 = time.perf_counter()
        raw = json.loads(self._http_get_text(url, timeout=14.0))
        cams = []
        avail_cnt = 0
        for row in raw.get("data", []):
            cam = row.get("cctv") or {}
            loc = cam.get("location") or {}
            imgd = cam.get("imageData") or {}
            lat, lon = loc.get("latitude"), loc.get("longitude")
            if not lat or not lon:
                continue
            in_svc = str(cam.get("inService", "true")).lower() == "true"
            surl = (imgd.get("streamingVideoURL") or "").strip()
            furl = ((imgd.get("static") or {}).get("currentImageURL") or "").strip()
            best = surl or furl
            stype = _infer_stream_type(best)
            accessible = bool(in_svc and best and stype != "iframe")
            if accessible:
                avail_cnt += 1
            cams.append({
                "id": f"osiris-ca4-{cam.get('index', len(cams))}",
                "name": loc.get("locationName") or "Caltrans D4 Camera",
                "city": loc.get("nearbyPlace") or "Bay Area",
                "country": "US",
                "region": "california",
                "lat": float(lat),
                "lng": float(lon),
                "stream_url": surl or None,
                "feed_url": furl or None,
                "active_url": best or None,
                "stream_type": stype,
                "available": in_svc,
                "accessible": accessible,
                "source": "OSIRIS / Caltrans D4",
            })
        return cams, {
            "source": "Caltrans District 4 (San Francisco)",
            "region": "california",
            "total": len(cams),
            "accessible": avail_cnt,
            "latency_ms": round((time.perf_counter() - t0) * 1000, 1),
            "status": "OK",
            "error": None,
        }

    def _fetch_custom_osiris_api(self, api_url):
        t0 = time.perf_counter()
        raw = json.loads(self._http_get_text(api_url, timeout=10.0))
        items = raw.get("cameras") if isinstance(raw, dict) else raw
        if not isinstance(items, list):
            items = []
        cams = []
        avail_cnt = 0
        for c in items:
            lat, lon = c.get("lat"), c.get("lng")
            if lat is None or lon is None:
                continue
            surl = (c.get("stream_url") or "").strip()
            furl = (c.get("feed_url") or "").strip()
            best = surl or furl
            stype = c.get("stream_type") or _infer_stream_type(best)
            accessible = bool(best and stype != "iframe")
            if accessible:
                avail_cnt += 1
            cams.append({
                "id": str(c.get("id") or f"custom-{len(cams)}"),
                "name": c.get("name") or "OSIRIS Camera",
                "city": c.get("city") or "",
                "country": c.get("country") or "",
                "region": "custom",
                "lat": float(lat),
                "lng": float(lon),
                "stream_url": surl or None,
                "feed_url": furl or None,
                "active_url": best or None,
                "stream_type": stype,
                "available": accessible,
                "accessible": accessible,
                "source": c.get("source") or "Custom OSIRIS Endpoint",
            })
        return cams, [{
            "source": f"Custom OSIRIS API ({api_url})",
            "region": "custom",
            "total": len(cams),
            "accessible": avail_cnt,
            "latency_ms": round((time.perf_counter() - t0) * 1000, 1),
            "status": "OK",
            "error": None,
        }]

    def fetch_cameras(self, region="default", force_refresh=False, custom_osiris_url=None):
        """
        Fetches actual OSIRIS public CCTV cameras for the requested region:
        - 'default': UK (TfL) + Hong Kong + Singapore (fast <4s global coverage)
        - 'uk' | 'hongkong' | 'singapore' | 'california' | 'all'
        """
        region = (region or "default").strip().lower()
        custom_url = (custom_osiris_url or "").strip()

        if custom_url:
            try:
                cams, sources = self._fetch_custom_osiris_api(custom_url)
                return {
                    "success": True,
                    "region": "custom",
                    "total_cameras": len(cams),
                    "accessible_cameras": sum(1 for c in cams if c["accessible"]),
                    "sources": sources,
                    "cameras": cams,
                }
            except Exception as e:
                return {
                    "success": False,
                    "region": "custom",
                    "total_cameras": 0,
                    "accessible_cameras": 0,
                    "sources": [{"source": custom_url, "status": "FAILED", "error": str(e), "total": 0, "accessible": 0}],
                    "cameras": [],
                    "error": f"Failed to reach custom OSIRIS URL '{custom_url}': {e}",
                }

        now = time.time()
        with self._cache_lock:
            cached = self._region_cache.get(region)
            if not force_refresh and cached and (now - cached["ts"] < self._cache_ttl):
                return cached["payload"]

        fetchers = {
            "uk": self._fetch_tfl_uk,
            "hongkong": self._fetch_hong_kong,
            "singapore": self._fetch_singapore,
            "california": self._fetch_caltrans_d4,
        }
        if region == "default":
            selected_keys = ["uk", "hongkong", "singapore"]
        elif region == "all":
            selected_keys = ["uk", "hongkong", "singapore", "california"]
        elif region in fetchers:
            selected_keys = [region]
        else:
            selected_keys = ["uk"]

        results = {}
        threads = []

        def _worker(k, fn):
            try:
                cams, meta = fn()
                results[k] = (cams, meta)
            except Exception as e:
                results[k] = ([], {
                    "source": k.upper(),
                    "region": k,
                    "total": 0,
                    "accessible": 0,
                    "status": "FAILED",
                    "error": str(e),
                })

        for k in selected_keys:
            th = threading.Thread(target=_worker, args=(k, fetchers[k]), daemon=True)
            threads.append(th)
            th.start()
        for th in threads:
            th.join(timeout=16.0)

        all_cams = []
        sources_meta = []
        for k in selected_keys:
            cams, meta = results.get(k, ([], {"source": k.upper(), "region": k, "total": 0, "accessible": 0, "status": "TIMEOUT", "error": "Timed out"}))
            all_cams.extend(cams)
            sources_meta.append(meta)

        payload = {
            "success": any(m.get("status") == "OK" for m in sources_meta),
            "region": region,
            "total_cameras": len(all_cams),
            "accessible_cameras": sum(1 for c in all_cams if c.get("accessible")),
            "sources": sources_meta,
            "fetched_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "cameras": all_cams,
        }
        with self._cache_lock:
            self._region_cache[region] = {"ts": now, "payload": payload}
        return payload


class OsirisLiveMonitor:
    """
    Independent Live Stream Head-Counting Worker for a selected OSIRIS public CCTV feed.
    Supports .mp4 clips (re-polled continuously), .m3u8 HLS / MJPEG streams, and live .jpg snapshots.
    Strictly uses single-frame current visible head count + session peak visible head count.
    """

    def __init__(self, db_path, alert_callback=None):
        self.db_path = db_path
        self.alert_callback = alert_callback
        self.lock = threading.Lock()
        self.is_running = False
        self.thread = None
        self.cap = None

        self.camera = None
        self.connection_status = "STANDBY"   # STANDBY | CONNECTING | CONNECTED | FAILED | UNSUPPORTED | DISCONNECTED
        self.error_message = None
        self.current_head_count = 0
        self.peak_head_count = 0
        self.detection_fps = 0.0
        self.inference_ms = 0.0
        self.last_frame_at = None
        self.frames_processed = 0
        self.density_level = "Low"
        self.is_crowd_alert = False
        self.is_critical_alert = False
        self.latest_frame_jpeg = None
        self.thresholds = {"alert_threshold": 3, "critical_threshold": 6}
        self.sensitivity = "normal"

        self.in_alert_state = False
        self.last_alert_time = 0.0
        self.last_log_time = 0.0

    def get_status(self):
        with self.lock:
            return {
                "active": self.is_running,
                "connected": self.is_running and self.connection_status == "CONNECTED",
                "connection_status": self.connection_status,
                "camera": self.camera,
                "current_head_count": self.current_head_count,
                "peak_head_count": self.peak_head_count,
                "detection_fps": round(self.detection_fps, 1),
                "inference_ms": round(self.inference_ms, 1),
                "last_frame_at": self.last_frame_at,
                "frames_processed": self.frames_processed,
                "density_level": self.density_level,
                "is_crowd_alert": self.is_crowd_alert,
                "is_critical_alert": self.is_critical_alert,
                "error": self.error_message,
            }

    def _fetch_jpg_frame(self, url, timeout=5.0):
        req = urllib.request.Request(url, headers=UA_HEADER)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read(3_000_000)
        arr = np.frombuffer(raw, dtype=np.uint8)
        return cv2.imdecode(arr, cv2.IMREAD_COLOR)

    def _probe_initial_frame(self, url, stype, timeout_sec=7.0):
        """Tests connection within bounded time before committing live session."""
        if not url:
            return False, None, None, "Selected camera has no accessible stream or snapshot URL."
        if stype == "iframe":
            return False, None, None, "Unsupported feed type (web iframe embed). Raw video frames are unavailable for OpenCV head detection."

        res = {"ok": False, "frame": None, "cap": None, "err": f"Stream timed out after {timeout_sec}s."}
        evt = threading.Event()

        def _try():
            try:
                if stype == "jpg":
                    frame = self._fetch_jpg_frame(url, timeout=max(3.0, timeout_sec - 1.0))
                    if frame is not None and frame.size > 0:
                        res.update({"ok": True, "frame": frame, "cap": None, "err": None})
                    else:
                        res["err"] = "JPEG snapshot returned empty or unreadable image data."
                else:
                    cap = cv2.VideoCapture(url)
                    if cap.isOpened():
                        ok, frame = cap.read()
                        if ok and frame is not None:
                            res.update({"ok": True, "frame": frame, "cap": cap, "err": None})
                        else:
                            cap.release()
                            res["err"] = "Connected to stream URL, but could not decode video frame."
                    else:
                        res["err"] = "Failed to open video stream URL (offline, geo-blocked, or unauthorized)."
            except Exception as e:
                res["err"] = str(e)
            finally:
                evt.set()

        th = threading.Thread(target=_try, daemon=True)
        th.start()
        evt.wait(timeout=timeout_sec)
        return res["ok"], res["frame"], res["cap"], res["err"]

    def start(self, camera_dict, thresholds=None, sensitivity="normal"):
        self.stop()

        url = (camera_dict.get("active_url") or camera_dict.get("stream_url") or camera_dict.get("feed_url") or "").strip()
        stype = camera_dict.get("stream_type") or _infer_stream_type(url)
        with self.lock:
            self.camera = {
                "id": camera_dict.get("id"),
                "name": camera_dict.get("name") or "OSIRIS Public Camera",
                "city": camera_dict.get("city") or "",
                "country": camera_dict.get("country") or "",
                "lat": camera_dict.get("lat"),
                "lng": camera_dict.get("lng"),
                "source": camera_dict.get("source") or "OSIRIS",
                "stream_type": stype,
                "active_url": url,
            }
            self.thresholds = thresholds or {"alert_threshold": 3, "critical_threshold": 6}
            self.sensitivity = sensitivity if sensitivity in ("normal", "sensitive", "strict") else "normal"
            self.connection_status = "CONNECTING"
            self.error_message = None
            self.current_head_count = 0
            self.peak_head_count = 0
            self.frames_processed = 0
            self.detection_fps = 0.0
            self.inference_ms = 0.0
            self.last_frame_at = None
            self.latest_frame_jpeg = None
            self.in_alert_state = False
            self.last_alert_time = 0.0

        ok, first_frame, cap, err = self._probe_initial_frame(url, stype, timeout_sec=7.5)
        if not ok or first_frame is None:
            with self.lock:
                self.connection_status = "UNSUPPORTED" if stype == "iframe" else "FAILED"
                self.error_message = err or "Unable to connect to OSIRIS camera stream."
                self.is_running = False
            return {"status": "error", "connection_status": self.connection_status, "error": self.error_message}

        with self.lock:
            self.cap = cap
            self.is_running = True
            self.connection_status = "CONNECTED"

        # Immediately process frame 0 so UI displays first count at t=0
        self._process_frame(first_frame)

        self.thread = threading.Thread(target=self._run_loop, args=(url, stype), daemon=True)
        self.thread.start()
        return {"status": "started", "connection_status": "CONNECTED", "camera": self.camera}

    def stop(self):
        with self.lock:
            self.is_running = False
        if self.thread and self.thread.is_alive():
            self.thread.join(timeout=2.5)
        with self.lock:
            if self.cap is not None:
                try:
                    self.cap.release()
                except Exception:
                    pass
                self.cap = None
            self.connection_status = "STANDBY"
            self.detection_fps = 0.0
        return {"status": "stopped"}

    def _process_frame(self, frame_bgr):
        # For low-resolution public street feeds (< 480px wide), upscale gently to help YuNet spot small heads
        fh, fw = frame_bgr.shape[:2]
        work_frame = frame_bgr
        if fw < 480:
            scale_up = 640.0 / float(max(1, fw))
            work_frame = cv2.resize(frame_bgr, (640, max(1, int(fh * scale_up))), interpolation=cv2.INTER_LINEAR)

        res = vision_engine.detect_heads(
            work_frame,
            thresholds=self.thresholds,
            sensitivity=self.sensitivity,
            fast_mode=True,
            max_width=640,
            generate_sbs=False,
        )
        count = res["head_count"]
        density_level = res["density_level"]
        is_alert = bool(res.get("is_crowd_alert", count >= int(self.thresholds.get("alert_threshold", 3))))
        is_crit = bool(res.get("is_critical_alert", density_level == "Critical"))
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        # Overlay OSIRIS Camera Name tag neatly inside processed frame
        img = res["processed_image"]
        cam_title = (self.camera.get("name") or "OSIRIS Feed")[:42] if self.camera else "OSIRIS Feed"
        cv2.putText(img, f"OSIRIS: {cam_title}", (12, max(74, img.shape[0] - 42)),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.44, (255, 255, 255), 2, cv2.LINE_AA)

        ok_jpg, jpeg = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), 80])
        now_ts = time.time()

        with self.lock:
            self.current_head_count = count
            if count > self.peak_head_count:
                self.peak_head_count = count
            self.density_level = density_level
            self.is_crowd_alert = is_alert
            self.is_critical_alert = is_crit
            self.inference_ms = res.get("inference_ms", 0.0)
            self.last_frame_at = now_str
            self.frames_processed += 1
            if ok_jpg:
                self.latest_frame_jpeg = jpeg.tobytes()

        # Log telemetry & 30s repeating alerts cleanly to SQLite
        if not is_alert:
            self.in_alert_state = False
        if (now_ts - self.last_log_time >= 5.0) or (is_alert and not self.in_alert_state) or (is_alert and now_ts - self.last_alert_time >= 30.0):
            self.last_log_time = now_ts
            self._log_to_db(count, density_level, is_alert)

    def _log_to_db(self, count, density_level, is_alert):
        payload = None
        try:
            conn = sqlite3.connect(self.db_path, timeout=5.0)
            cur = conn.cursor()
            cname = self.camera.get("name", "OSIRIS Camera") if self.camera else "OSIRIS Camera"
            cur.execute("""
                INSERT INTO telemetry_logs (source_type, source_id, location_id, headcount, density_level, details)
                VALUES ('OSIRIS_CCTV', NULL, NULL, ?, ?, ?)
            """, (count, density_level, f"{cname} | {round(self.detection_fps, 1)} FPS"))

            now_ts = time.time()
            if is_alert and ((not self.in_alert_state) or (now_ts - self.last_alert_time >= 30.0)):
                self.in_alert_state = True
                self.last_alert_time = now_ts
                sev = "Critical" if density_level == "Critical" else "High"
                cur.execute("""
                    INSERT INTO alerts (location_id, location_name, source, density_level, severity, message, headcount, recommended_action)
                    VALUES (NULL, ?, 'OSIRIS_CCTV', ?, ?, ?, ?, ?)
                """, (
                    cname,
                    sev,
                    sev,
                    f"{'CRITICAL ' if sev == 'Critical' else ''}CROWD ALERT in OSIRIS CCTV: {count} visible heads at {cname}",
                    count,
                    "Notify onsite security and assess crowd conditions.",
                ))
                alert_id = cur.lastrowid
                payload = {
                    "alert_id": alert_id,
                    "alert_ref_id": f"ALT-{alert_id}",
                    "location_id": f"osiris_{self.camera.get('id', 'cam')}",
                    "location_name": cname,
                    "headcount": count,
                    "density_level": sev.upper(),
                    "source": "OSIRIS CCTV Live",
                    "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    "recommended_actions": ["Notify onsite security and assess crowd conditions."],
                }
            conn.commit()
            conn.close()
        except Exception:
            pass

        if payload and self.alert_callback:
            try:
                threading.Thread(target=self.alert_callback, args=(payload,), daemon=True).start()
            except Exception:
                pass

    def _run_loop(self, url, stype):
        fps_start = time.time()
        fps_frames = 0
        fail_streak = 0

        while self.is_running:
            frame = None
            if stype == "jpg":
                try:
                    frame = self._fetch_jpg_frame(url, timeout=5.0)
                    if frame is not None:
                        fail_streak = 0
                    else:
                        fail_streak += 1
                except Exception as e:
                    fail_streak += 1
                    if fail_streak >= 4:
                        with self.lock:
                            self.connection_status = "DISCONNECTED"
                            self.error_message = f"JPEG snapshot feed unavailable: {e}"
                            self.is_running = False
                        break
                if frame is not None:
                    self._process_frame(frame)
                    fps_frames += 1
                    elapsed = time.time() - fps_start
                    if elapsed >= 2.0:
                        with self.lock:
                            self.detection_fps = fps_frames / elapsed
                        fps_frames = 0
                        fps_start = time.time()
                time.sleep(1.5)
            else:
                if self.cap is None or not self.cap.isOpened():
                    self.cap = cv2.VideoCapture(url)
                ret, frame = self.cap.read() if self.cap and self.cap.isOpened() else (False, None)
                if not ret or frame is None:
                    # For finite .mp4 loops (like TfL JamCams ~10s clips), re-open upstream URL cleanly
                    try:
                        if self.cap:
                            self.cap.release()
                    except Exception:
                        pass
                    self.cap = cv2.VideoCapture(url)
                    ret2, frame2 = self.cap.read() if self.cap.isOpened() else (False, None)
                    if ret2 and frame2 is not None:
                        frame = frame2
                        fail_streak = 0
                    else:
                        fail_streak += 1
                        if fail_streak >= 5:
                            with self.lock:
                                self.connection_status = "DISCONNECTED"
                                self.error_message = "OSIRIS stream disconnected or unreadable after retry."
                                self.is_running = False
                            break
                        time.sleep(0.8)
                        continue
                else:
                    fail_streak = 0

                self._process_frame(frame)
                fps_frames += 1
                elapsed = time.time() - fps_start
                if elapsed >= 1.0:
                    with self.lock:
                        self.detection_fps = fps_frames / elapsed
                    fps_frames = 0
                    fps_start = time.time()
                time.sleep(0.08)

    def get_stream_frame(self):
        with self.lock:
            if self.latest_frame_jpeg is not None:
                return self.latest_frame_jpeg
            placeholder = np.full((360, 640, 3), (9, 26, 58), dtype=np.uint8)
            cv2.putText(placeholder, "OSIRIS CCTV FEED STANDBY", (145, 185),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.72, (147, 197, 253), 2)
            _, jpg = cv2.imencode(".jpg", placeholder)
            return jpg.tobytes()

    def probe_sample_feeds(self, cameras, limit=4):
        """Synchronously probes up to `limit` real OSIRIS feeds to report real connection & head count metrics."""
        results = []
        connected_count = 0
        failed_count = 0
        for cam in (cameras or [])[:limit]:
            url = (cam.get("active_url") or cam.get("stream_url") or cam.get("feed_url") or "").strip()
            stype = cam.get("stream_type") or _infer_stream_type(url)
            t0 = time.perf_counter()
            ok, frame, cap, err = self._probe_initial_frame(url, stype, timeout_sec=6.0)
            if cap is not None:
                try:
                    cap.release()
                except Exception:
                    pass
            if ok and frame is not None:
                connected_count += 1
                fh, fw = frame.shape[:2]
                work = cv2.resize(frame, (640, max(1, int(fh * (640.0 / fw)))), interpolation=cv2.INTER_LINEAR) if fw < 480 else frame
                det = vision_engine.detect_heads(work, thresholds=self.thresholds, fast_mode=True, max_width=640, generate_sbs=False)
                inf_ms = det.get("inference_ms", 0.0)
                est_fps = round(1000.0 / max(1.0, inf_ms), 1)
                results.append({
                    "id": cam.get("id"),
                    "name": cam.get("name"),
                    "city": cam.get("city"),
                    "source": cam.get("source"),
                    "stream_type": stype,
                    "connected": True,
                    "resolution": f"{fw}x{fh}",
                    "detected_heads": det["head_count"],
                    "inference_ms": inf_ms,
                    "processing_fps": est_fps,
                    "error": None,
                })
            else:
                failed_count += 1
                results.append({
                    "id": cam.get("id"),
                    "name": cam.get("name"),
                    "city": cam.get("city"),
                    "source": cam.get("source"),
                    "stream_type": stype,
                    "connected": False,
                    "resolution": None,
                    "detected_heads": None,
                    "inference_ms": round((time.perf_counter() - t0) * 1000, 1),
                    "processing_fps": 0.0,
                    "error": err,
                })
        return {
            "tested": len(results),
            "connected": connected_count,
            "failed": failed_count,
            "results": results,
        }


osiris_service = OsirisCctvService()
