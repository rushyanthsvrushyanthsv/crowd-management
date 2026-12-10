"""
Crowd Management System - Real Hardware Diagnostics & Device Bridge
Handles honest device detection and status reporting without simulation:
- Built-in / USB Webcams (OpenCV device enumeration)
- Authorized IP CCTV & DVR/NVR RTSP/HTTP stream connection testing (non-blocking timeout)
- Wi-Fi & Ethernet network adapter inspection
- Speaker / OS acoustic tone fallback (winsound on Windows)
- Optional physical microcontroller buzzer (Arduino / ESP32 via COM Serial or Wi-Fi HTTP webhook)
"""

import os
import re
import socket
import subprocess
import threading
import urllib.request
import importlib.util
from pathlib import Path

try:
    import cv2
except Exception:
    cv2 = None

try:
    import winreg
except Exception:
    winreg = None

try:
    import winsound
except Exception:
    winsound = None

HAS_PYSERIAL = importlib.util.find_spec("serial") is not None


class HardwareManager:
    def __init__(self):
        self._buzzer_lock = threading.Lock()
        self.buzzer_mode = "none"         # "none" | "serial_com" | "http_webhook"
        self.buzzer_serial_port = ""      # e.g. "COM3"
        self.buzzer_baud_rate = 9600
        self.buzzer_http_url = ""         # e.g. "http://192.168.1.80/buzzer"
        self.server_speaker_enabled = False
        self.last_buzzer_status = "Disabled"
        self.last_buzzer_error = None

    def configure_buzzer(self, mode="none", serial_port="", baud_rate=9600, http_url="", server_speaker=False):
        with self._buzzer_lock:
            self.buzzer_mode = (mode or "none").strip().lower()
            self.buzzer_serial_port = (serial_port or "").strip().upper()
            try:
                self.buzzer_baud_rate = max(1200, int(baud_rate or 9600))
            except Exception:
                self.buzzer_baud_rate = 9600
            self.buzzer_http_url = (http_url or "").strip()
            self.server_speaker_enabled = bool(server_speaker)
            if self.buzzer_mode == "none":
                self.last_buzzer_status = "Disabled (Not Configured)"
                self.last_buzzer_error = None

    def list_serial_ports(self):
        """Enumerates real Windows COM ports via registry or pyserial without faking ports."""
        ports = []
        if HAS_PYSERIAL:
            try:
                import serial.tools.list_ports
                for p in serial.tools.list_ports.comports():
                    ports.append({
                        "port": p.device,
                        "description": p.description or p.device,
                        "driver": "pyserial"
                    })
                return ports
            except Exception:
                pass

        if winreg is not None:
            try:
                key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DEVICEMAP\SERIALCOMM")
                idx = 0
                while True:
                    try:
                        name, val, _ = winreg.EnumValue(key, idx)
                        ports.append({
                            "port": str(val),
                            "description": str(name),
                            "driver": "winreg"
                        })
                        idx += 1
                    except OSError:
                        break
                winreg.CloseKey(key)
            except Exception:
                pass
        return ports

    def get_network_interfaces(self):
        """Inspects real Windows Wi-Fi and Ethernet IPv4 network connections."""
        interfaces = []
        primary_ip = "127.0.0.1"
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(("8.8.8.8", 80))
            primary_ip = s.getsockname()[0]
            s.close()
        except Exception:
            pass

        if os.name == "nt":
            try:
                out = subprocess.check_output(["ipconfig"], text=True, errors="ignore", timeout=3)
                current_adapter = None
                current_type = "Other"
                current_ipv4 = None
                current_disconnected = False

                def _flush():
                    if not current_adapter:
                        return
                    if "Bluetooth" in current_adapter or "Local Area Connection*" in current_adapter:
                        if not current_ipv4:
                            return
                    interfaces.append({
                        "name": current_adapter,
                        "type": current_type,
                        "ipv4": current_ipv4,
                        "connected": bool(current_ipv4 and not current_disconnected),
                        "status": "Connected" if (current_ipv4 and not current_disconnected) else "Disconnected"
                    })

                for raw_line in out.splitlines():
                    line = raw_line.rstrip()
                    if line and not line.startswith(" "):
                        _flush()
                        current_adapter = line.rstrip(":")
                        low = current_adapter.lower()
                        if "wi-fi" in low or "wireless" in low:
                            current_type = "Wi-Fi"
                        elif "ethernet" in low:
                            current_type = "Ethernet"
                        else:
                            current_type = "Network Adapter"
                        current_ipv4 = None
                        current_disconnected = False
                    elif "Media disconnected" in line:
                        current_disconnected = True
                    elif "IPv4 Address" in line or "IPv4" in line:
                        m = re.search(r"(\d+\.\d+\.\d+\.\d+)", line)
                        if m:
                            current_ipv4 = m.group(1)
                _flush()
            except Exception:
                pass

        if not interfaces:
            interfaces.append({
                "name": "Primary Interface",
                "type": "LAN / Loopback",
                "ipv4": primary_ip,
                "connected": primary_ip != "127.0.0.1",
                "status": "Connected" if primary_ip != "127.0.0.1" else "Localhost Only"
            })

        return {
            "hostname": socket.gethostname(),
            "primary_ip": primary_ip,
            "local_url": "http://localhost:5000",
            "lan_url": f"http://{primary_ip}:5000" if primary_ip != "127.0.0.1" else None,
            "adapters": interfaces
        }

    def scan_local_cameras(self, active_device_index=None, active_in_use=False, max_index=3):
        """Probes OpenCV DSHOW camera indices cleanly; skips active live index so feed stays uninterrupted."""
        if cv2 is None:
            return []
        found = []
        for idx in range(max_index):
            if active_in_use and active_device_index is not None and int(active_device_index) == idx:
                found.append({
                    "index": idx,
                    "label": f"Camera Device #{idx} ({'Built-in Webcam' if idx == 0 else 'USB Camera'})",
                    "connected": True,
                    "in_use": True,
                    "status": "ACTIVE_IN_MONITORING",
                    "resolution": "Live Active"
                })
                continue
            cap = None
            try:
                backend = cv2.CAP_DSHOW if os.name == "nt" else cv2.CAP_ANY
                cap = cv2.VideoCapture(idx, backend)
                if cap.isOpened():
                    w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
                    h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
                    ok, frame = cap.read()
                    if ok and frame is not None:
                        fh, fw = frame.shape[:2]
                        found.append({
                            "index": idx,
                            "label": f"Camera Device #{idx} ({'Built-in Webcam' if idx == 0 else 'USB External Webcam'})",
                            "connected": True,
                            "in_use": False,
                            "status": "AVAILABLE",
                            "resolution": f"{fw or w}x{fh or h}"
                        })
            except Exception:
                pass
            finally:
                if cap is not None:
                    try:
                        cap.release()
                    except Exception:
                        pass
        return found

    def test_stream_connection(self, source, timeout_sec=4.5):
        """
        Tests an authorized RTSP/HTTP CCTV/DVR/NVR stream or local OpenCV camera index
        with a strict timeout so offline cameras never freeze the server.
        """
        if cv2 is None:
            return {"connected": False, "error": "OpenCV (cv2) is not installed."}

        src_str = str(source).strip()
        if not src_str:
            return {"connected": False, "error": "Stream URL or camera device index is empty."}

        is_idx = src_str.isdigit()
        if not is_idx:
            low = src_str.lower()
            if not (low.startswith("rtsp://") or low.startswith("http://") or low.startswith("https://")):
                return {
                    "connected": False,
                    "error": "Unsupported protocol. Use rtsp://, http://, https://, or a numeric webcam index (0, 1...)."
                }

        result = {"connected": False, "error": f"Connection timed out after {timeout_sec}s."}
        done_evt = threading.Event()

        def _probe():
            cap = None
            try:
                target = int(src_str) if is_idx else src_str
                if is_idx and os.name == "nt":
                    cap = cv2.VideoCapture(target, cv2.CAP_DSHOW)
                else:
                    cap = cv2.VideoCapture(target)
                if not cap.isOpened():
                    result["error"] = f"Unable to open {'webcam #' + src_str if is_idx else 'RTSP/HTTP stream'}. Check cable, URL, credentials, or if in use."
                    return
                ok, frame = cap.read()
                if not ok or frame is None:
                    result["error"] = "Connected to source, but no video frame was received."
                    return
                fh, fw = frame.shape[:2]
                fps = cap.get(cv2.CAP_PROP_FPS) or 0.0
                result.clear()
                result.update({
                    "connected": True,
                    "resolution": f"{fw}x{fh}",
                    "fps": round(float(fps), 1) if 0 < fps < 240 else None,
                    "source_type": "Local Webcam" if is_idx else "RTSP / IP Stream",
                    "error": None
                })
            except Exception as e:
                result["error"] = str(e)
            finally:
                if cap is not None:
                    try:
                        cap.release()
                    except Exception:
                        pass
                done_evt.set()

        th = threading.Thread(target=_probe, daemon=True)
        th.start()
        done_evt.wait(timeout=timeout_sec)
        return result

    def trigger_physical_buzzer(self, severity="High", test_only=False):
        """
        Triggers optional external speakers (Windows OS tone) and/or microcontroller buzzer
        (USB Serial COM port or Wi-Fi ESP32 HTTP endpoint) asynchronously or synchronously for test.
        Returns honest connection status.
        """
        speaker_result = "Not Enabled"
        if self.server_speaker_enabled and winsound is not None:
            def _beep():
                try:
                    freq = 1200 if str(severity).lower() == "critical" else 880
                    dur = 450 if str(severity).lower() == "critical" else 220
                    winsound.Beep(freq, dur)
                except Exception:
                    pass
            threading.Thread(target=_beep, daemon=True).start()
            speaker_result = "Played via OS Speaker"
        elif self.server_speaker_enabled and winsound is None:
            speaker_result = "Unavailable (non-Windows OS)"

        mode = self.buzzer_mode
        if mode == "none":
            return {
                "triggered": False,
                "mode": "none",
                "status": "Disabled (Browser WebAudio Speakers Active)",
                "server_speaker": speaker_result,
                "error": None
            }

        if mode == "serial_com":
            port = self.buzzer_serial_port
            if not port:
                self.last_buzzer_status = "Needs Configuration"
                self.last_buzzer_error = "No Serial COM port configured."
                return {"triggered": False, "mode": mode, "status": "NEEDS CONFIGURATION", "error": self.last_buzzer_error, "server_speaker": speaker_result}
            if not HAS_PYSERIAL:
                self.last_buzzer_status = "Missing pyserial"
                self.last_buzzer_error = "Python package 'pyserial' is not installed. Run: pip install pyserial"
                return {"triggered": False, "mode": mode, "status": "MISSING_DEPENDENCY", "error": self.last_buzzer_error, "server_speaker": speaker_result}
            try:
                import serial
                cmd = b"CRITICAL\n" if str(severity).lower() == "critical" else b"ALERT\n"
                with serial.Serial(port, self.buzzer_baud_rate, timeout=1.5) as ser:
                    ser.write(cmd)
                self.last_buzzer_status = f"Triggered on {port}"
                self.last_buzzer_error = None
                return {"triggered": True, "mode": mode, "status": f"Triggered on {port}", "error": None, "server_speaker": speaker_result}
            except Exception as e:
                self.last_buzzer_status = "Serial Error"
                self.last_buzzer_error = str(e)
                return {"triggered": False, "mode": mode, "status": "FAILED", "error": str(e), "server_speaker": speaker_result}

        if mode == "http_webhook":
            url = self.buzzer_http_url
            if not url or not (url.startswith("http://") or url.startswith("https://")):
                self.last_buzzer_status = "Needs Configuration"
                self.last_buzzer_error = "Invalid microcontroller HTTP buzzer URL (use http://192.168.x.x/buzzer)."
                return {"triggered": False, "mode": mode, "status": "NEEDS CONFIGURATION", "error": self.last_buzzer_error, "server_speaker": speaker_result}
            try:
                sep = "&" if "?" in url else "?"
                target_url = f"{url}{sep}state=on&severity={str(severity).lower()}&test={'1' if test_only else '0'}"
                req = urllib.request.Request(target_url, method="GET")
                with urllib.request.urlopen(req, timeout=2.5) as resp:
                    code = resp.status
                self.last_buzzer_status = f"Triggered HTTP {code}"
                self.last_buzzer_error = None
                return {"triggered": True, "mode": mode, "status": f"Triggered (HTTP {code})", "error": None, "server_speaker": speaker_result}
            except Exception as e:
                self.last_buzzer_status = "Unreachable"
                self.last_buzzer_error = str(e)
                return {"triggered": False, "mode": mode, "status": "FAILED", "error": str(e), "server_speaker": speaker_result}

        return {"triggered": False, "mode": mode, "status": "Unsupported Mode", "server_speaker": speaker_result}

    def get_summary(self, active_device_index=None, active_in_use=False, scan_cameras=False):
        cams = self.scan_local_cameras(active_device_index, active_in_use) if scan_cameras else []
        ports = self.list_serial_ports()
        net = self.get_network_interfaces()
        return {
            "os": os.name,
            "local_cameras": cams,
            "serial_ports": ports,
            "has_pyserial": HAS_PYSERIAL,
            "has_winsound": winsound is not None,
            "buzzer": {
                "mode": self.buzzer_mode,
                "serial_port": self.buzzer_serial_port,
                "baud_rate": self.buzzer_baud_rate,
                "http_url": self.buzzer_http_url,
                "server_speaker_enabled": self.server_speaker_enabled,
                "status": self.last_buzzer_status,
                "error": self.last_buzzer_error
            },
            "network": net
        }


hardware_mgr = HardwareManager()
