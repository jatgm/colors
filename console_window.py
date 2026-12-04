"""
Standalone pop-out Console window for colors.
Runs the Tkinter UI in an isolated worker subprocess over non-blocking stdin/stdout JSON
pipes so Pygame strobe rendering, COM, and 165Hz frame pacing remain completely untouched.

STRICT REQUIREMENT: Zero emojis.
"""

import os
import sys
import json
import time
import threading
import subprocess
import importlib.util
from collections import deque

HAS_TK = importlib.util.find_spec("tkinter") is not None

NOTE_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]


def _rgb_hex(col, fallback="#00F0FF"):
    if isinstance(col, (tuple, list)) and len(col) >= 3:
        r = max(0, min(255, int(col[0])))
        g = max(0, min(255, int(col[1])))
        b = max(0, min(255, int(col[2])))
        return f"#{r:02X}{g:02X}{b:02X}"
    return fallback


class PopoutConsoleWindow:
    """Process-isolated detachable desktop telemetry console controller."""

    def __init__(self, on_dock=None, on_close=None):
        self.on_dock = on_dock
        self.on_close = on_close
        self._lock = threading.Lock()
        self._proc = None
        self._reader_thread = None
        self._writer_thread = None
        self._send_event = threading.Event()
        self._pending_snapshot = None
        self._last_snapshot = None
        self._closing_locally = False
        self._last_push_time = 0.0

    def is_open(self):
        with self._lock:
            return bool(self._proc is not None and self._proc.poll() is None)

    @staticmethod
    def build_snapshot(
        audio_state,
        visualizer,
        audio_mgr=None,
        razer_mgr=None,
        lenovo_mgr=None,
        happylighting_mgr=None,
        sync_mgr=None,
        media_mgr=None,
        chroma_logs=None,
        history_tail=None,
    ):
        """Assemble a JSON-serializable telemetry snapshot for the pop-out UI."""
        a = audio_state or {}
        brain = dict(a.get("engine_brain", {}) or {})
        eng_name = (
            visualizer.get_active_engine_name()
            if (visualizer and hasattr(visualizer, "get_active_engine_name"))
            else str(a.get("engine_name", "colors3.0"))
        )
        vis_mode = str(getattr(visualizer, "mode", "colors3.0")) if visualizer else "colors3.0"
        cur_col = getattr(visualizer, "current_color", (0, 240, 255)) if visualizer else (0, 240, 255)
        sec_col = getattr(visualizer, "secondary_color", (255, 60, 200)) if visualizer else (255, 60, 200)
        eff_alpha = float(getattr(visualizer, "last_eff_intensity_0", 0.0) or 0.0) if visualizer else 0.0
        if visualizer and eff_alpha <= 0.0:
            eff_alpha = float(max(
                getattr(visualizer, "kick_intensity", 0.0),
                getattr(visualizer, "snare_intensity", 0.0),
                getattr(visualizer, "drop_intensity", 0.0),
            ))

        media_info = media_mgr.get_info() if (media_mgr and hasattr(media_mgr, "get_info")) else {}
        m_telem = razer_mgr.get_mouse_telemetry() if (razer_mgr and hasattr(razer_mgr, "get_mouse_telemetry")) else {}
        l_telem = lenovo_mgr.get_telemetry() if (lenovo_mgr and hasattr(lenovo_mgr, "get_telemetry")) else {}

        raw_bars = a.get("spectrum_bars", [])
        try:
            bars = [float(x) for x in raw_bars[:24]] if len(raw_bars) > 0 else [0.0] * 24
        except Exception:
            bars = [0.0] * 24
        if len(bars) < 24:
            bars.extend([0.0] * (24 - len(bars)))

        raw_chroma = a.get("chroma", [])
        try:
            chroma = [float(x) for x in raw_chroma[:12]] if len(raw_chroma) > 0 else [0.0] * 12
        except Exception:
            chroma = [0.0] * 12
        if len(chroma) < 12:
            chroma.extend([0.0] * (12 - len(chroma)))

        logs = list(a.get("telemetry_logs", []) or [])
        if chroma_logs:
            logs.extend(list(chroma_logs))
            logs.sort()

        sync_role = str(getattr(sync_mgr, "role", "Standalone")) if sync_mgr else "Standalone"
        sync_clients = int(getattr(sync_mgr, "client_count", 0)) if sync_mgr else 0

        ble_state = "N/A"
        if happylighting_mgr:
            if getattr(happylighting_mgr, "connected", False):
                ble_state = "ON" if getattr(happylighting_mgr, "enabled", False) else "OFF"
            elif getattr(happylighting_mgr, "enabled", False):
                ble_state = "SCAN"
            else:
                ble_state = "OFF"

        return {
            "ts": time.time(),
            "engine_name": eng_name,
            "vis_mode": vis_mode,
            "overdrive": bool(getattr(visualizer, "overdrive_mode", False)) if visualizer else False,
            "safe_mode": bool(getattr(visualizer, "safe_mode", False)) if visualizer else False,
            "solid_active": bool(getattr(visualizer, "solid_color_active", False)) if visualizer else False,
            "track_title": str(media_info.get("title", "") or "No Media Playing"),
            "track_artist": str(media_info.get("artist", "") or "Audio Standby"),
            "track_album": str(media_info.get("album", "") or ""),
            "palette_colors": [
                [int(c[0]), int(c[1]), int(c[2])]
                for c in (getattr(visualizer, "palette_colors", []) or [])[:5]
                if isinstance(c, (tuple, list)) and len(c) >= 3
            ],
            "bpm": float(a.get("bpm", 0.0) or 0.0),
            "api_bpm": float(a.get("api_bpm", 0.0) or 0.0),
            "bpm_source": str(a.get("bpm_source", "AUDIO")),
            "bpm_confidence": float(a.get("bpm_confidence", 0.0) or 0.0),
            "section_name": str(a.get("section_name", "VERSE")),
            "section_probs": dict(a.get("section_probs", {"verse": 70, "buildup": 10, "chorus": 15, "breakdown": 5}) or {}),
            "chorus_mult": float(a.get("chorus_burst_multiplier", a.get("section_energy", 1.0)) or 1.0),
            "pitch_idx": int(a.get("pitch_idx", 0) or 0),
            "sec_pitch_idx": int(a.get("secondary_pitch_idx", 7) or 7),
            "pitch_name": str(a.get("pitch_name", "C")),
            "pitch_conf": float(a.get("pitch_confidence", 0.0) or 0.0),
            "harmonic_progression": str(a.get("harmonic_progression", "Tonic Lock [C]")),
            "sub_level": float(a.get("sub_bass_level", 0.0) or 0.0),
            "bass_level": float(a.get("bass_level", 0.0) or 0.0),
            "mid_level": float(a.get("mid_level", 0.0) or 0.0),
            "high_level": float(a.get("high_level", 0.0) or 0.0),
            "hihat_level": float(a.get("hihat_level", 0.0) or 0.0),
            "total_level": float(a.get("total_level", 0.0) or 0.0),
            "is_kick": bool(a.get("is_kick", False)),
            "is_808": bool(a.get("is_808", False)),
            "is_snare": bool(a.get("is_snare", False)),
            "is_hihat": bool(a.get("is_hihat", False)),
            "is_drop": bool(a.get("is_drop", False)),
            "is_melodic": bool(a.get("is_melodic", False)),
            "melodic_flux": float(a.get("melodic_flux", brain.get("melodic_flux", 0.0)) or 0.0),
            "mel_thresh": float(a.get("mel_thresh", brain.get("mel_thresh", 0.018)) or 0.018),
            "bass_flux": float(a.get("bass_flux", brain.get("bass_flux", 0.0)) or 0.0),
            "dynamic_thresh": float(a.get("dynamic_thresh", brain.get("dynamic_thresh", 0.0)) or 0.0),
            "high_flux": float(a.get("high_flux", brain.get("high_flux", 0.0)) or 0.0),
            "high_thresh": float(a.get("high_thresh", brain.get("high_thresh", 0.0)) or 0.0),
            "sub_flux": float(a.get("sub_flux", brain.get("sub_flux", 0.0)) or 0.0),
            "sub_thresh": float(a.get("sub_thresh", brain.get("sub_thresh", 0.0)) or 0.0),
            "beat_phase": float(a.get("beat_phase", 0.0) or 0.0),
            "phase_drift_ms": float(a.get("phase_drift_ms", 0.0) or 0.0),
            "grid_mult": float(a.get("grid_mult", 1.0) or 1.0),
            "is_downbeat": bool(a.get("is_downbeat", False)),
            "is_backbeat": bool(a.get("is_backbeat", False)),
            "is_attack": bool(a.get("is_attack_transient", True)),
            "kick_intensity": float(getattr(visualizer, "kick_intensity", 0.0) or 0.0) if visualizer else 0.0,
            "snare_intensity": float(getattr(visualizer, "snare_intensity", 0.0) or 0.0) if visualizer else 0.0,
            "drop_intensity": float(getattr(visualizer, "drop_intensity", 0.0) or 0.0) if visualizer else 0.0,
            "burst_remaining": int(getattr(visualizer, "burst_remaining", 0) or 0) if visualizer else 0,
            "decay_rate": float(getattr(visualizer, "decay_rate", 16.0) or 16.0) if visualizer else 16.0,
            "eff_alpha": min(1.0, max(0.0, eff_alpha)),
            "cur_color": [int(c) for c in cur_col[:3]],
            "sec_color": [int(c) for c in sec_col[:3]],
            "audio_device": str(getattr(audio_mgr, "current_device_name", "Default Output") if audio_mgr else "Audio"),
            "brain": brain,
            "spectrum_bars": bars,
            "chroma": chroma,
            "mouse_telem": {
                "name": str(m_telem.get("name", "None")),
                "state": str(m_telem.get("state", "--")),
                "color": [int(c) for c in m_telem.get("color", (0, 0, 0))[:3]],
                "packets": int(m_telem.get("packets", 0) or 0),
                "kbd_name": str(m_telem.get("kbd_name", "None")),
                "kbd_packets": int(m_telem.get("kbd_packets", 0) or 0),
            } if m_telem else {},
            "legion_telem": {
                "state": str(l_telem.get("state", "N/A")),
                "packets": int(l_telem.get("packets", 0) or 0),
            } if l_telem else {},
            "ble_state": ble_state,
            "sync_role": sync_role,
            "sync_clients": sync_clients,
            "logs": [str(x) for x in logs[-80:]],
        }

    def open(self):
        if not HAS_TK or self.is_open():
            return
        with self._lock:
            self._closing_locally = False
            script_path = os.path.abspath(__file__)
            kwargs = {
                "stdin": subprocess.PIPE,
                "stdout": subprocess.PIPE,
                "stderr": subprocess.DEVNULL,
                "text": True,
                "bufsize": 1,
            }
            if sys.platform == "win32":
                kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            self._proc = subprocess.Popen([sys.executable, script_path, "--popout-worker"], **kwargs)
            proc = self._proc
            snap = self._last_snapshot
            if snap is not None:
                self._pending_snapshot = snap
                self._send_event.set()

        self._reader_thread = threading.Thread(target=self._watch_worker_stdout, args=(proc,), daemon=True)
        self._reader_thread.start()
        self._writer_thread = threading.Thread(target=self._writer_loop, args=(proc,), daemon=True)
        self._writer_thread.start()

    def _watch_worker_stdout(self, proc):
        dock_requested = False
        try:
            if proc.stdout:
                for line in proc.stdout:
                    cmd = line.strip()
                    if cmd == "DOCK":
                        dock_requested = True
                        break
        except Exception:
            pass
        was_local = self._closing_locally
        with self._lock:
            if self._proc is proc:
                self._proc = None
        if not was_local:
            cb = self.on_dock if dock_requested else self.on_close
            if cb:
                try:
                    cb()
                except Exception:
                    pass

    def _writer_loop(self, proc):
        """Serialize JSON and write snapshots off the Pygame main render thread."""
        while proc.poll() is None:
            if self._closing_locally:
                break
            triggered = self._send_event.wait(timeout=0.20)
            if not triggered:
                continue
            self._send_event.clear()
            with self._lock:
                snap = self._pending_snapshot
                self._pending_snapshot = None
                cur_proc = self._proc
            if snap is None or cur_proc is not proc or proc.poll() is not None or proc.stdin is None:
                continue
            try:
                payload = json.dumps({"type": "snapshot", "data": snap}, separators=(",", ":")) + "\n"
                proc.stdin.write(payload)
                proc.stdin.flush()
            except Exception:
                break

    def push_snapshot(self, snapshot):
        if not snapshot:
            return
        now = time.perf_counter()
        with self._lock:
            self._last_snapshot = snapshot
            if self._proc is None or self._proc.poll() is not None:
                return
            if (now - self._last_push_time) < 0.004:
                return
            self._last_push_time = now
            self._pending_snapshot = snapshot
            self._send_event.set()

    def close(self, trigger_dock=False):
        with self._lock:
            self._closing_locally = True
            proc = self._proc
            self._proc = None
        if proc is not None:
            try:
                if proc.poll() is None and proc.stdin is not None:
                    proc.stdin.write('{"type":"quit"}\n')
                    proc.stdin.flush()
            except Exception:
                pass
            try:
                proc.wait(timeout=1.0)
            except Exception:
                try:
                    proc.terminate()
                except Exception:
                    pass
        if trigger_dock and self.on_dock:
            try:
                self.on_dock()
            except Exception:
                pass
        elif not trigger_dock and self.on_close:
            try:
                self.on_close()
            except Exception:
                pass


def _mix_hex(hex_col, bg_rgb=(8, 12, 21), t=0.28):
    try:
        h = hex_col.lstrip("#")
        r = int(int(h[0:2], 16) * t + bg_rgb[0] * (1.0 - t))
        g = int(int(h[2:4], 16) * t + bg_rgb[1] * (1.0 - t))
        b = int(int(h[4:6], 16) * t + bg_rgb[2] * (1.0 - t))
        return f"#{max(0, min(255, r)):02x}{max(0, min(255, g)):02x}{max(0, min(255, b)):02x}"
    except Exception:
        return "#102838"


_SPEC_PALETTE = [
    "#a855f7", "#9d5cff", "#8b66ff", "#6e7bff",
    "#3898ff", "#00b8ff", "#00d4ff", "#00e5ff",
    "#00edc8", "#10eeaa", "#28ec8c", "#4ee874",
    "#7be25e", "#a8dc4b", "#d4d43a", "#f2c630",
    "#ffae32", "#ff903a", "#ff7248", "#ff565e",
    "#ff447a", "#ff469b", "#f44ec2", "#db5ce8",
]


def _draw_worker_canvas(canvas, snap, hist):
    w = max(400, canvas.winfo_width())
    h = max(190, canvas.winfo_height())

    split_x = int(w * 0.62)
    s_x0, s_x1 = 16, split_x - 14
    s_w = max(20, s_x1 - s_x0)
    up_top, up_bot = 28, int(h * 0.48)
    hit_top, hit_bot = up_bot + 6, up_bot + 26
    low_top, low_bot = hit_bot + 6, h - 14

    r_x0, r_x1 = split_x + 14, w - 16
    r_w = max(20, r_x1 - r_x0)
    sp_top, sp_bot = 30, int(h * 0.57)
    ch_top, ch_bot = sp_bot + 20, h - 24

    cache = getattr(canvas, "_ui_cache", None)
    if cache is None or cache["size"] != (w, h):
        canvas.delete("all")
        # Card panels
        canvas.create_rectangle(4, 4, split_x - 4, h - 4, fill="#080c15", outline="#162236")
        canvas.create_rectangle(split_x + 4, 4, w - 4, h - 4, fill="#080c15", outline="#162236")

        # Subtle horizontal gridlines on left scope
        for frac in (0.25, 0.50, 0.75):
            gy = up_top + int((up_bot - up_top) * frac)
            canvas.create_line(s_x0, gy, s_x1, gy, fill="#0f1829", dash=(2, 4))
            gy2 = low_top + int((low_bot - low_top) * frac)
            canvas.create_line(s_x0, gy2, s_x1, gy2, fill="#0f1829", dash=(2, 4))

        # Section headers & sleek legends
        canvas.create_text(s_x0, 14, text="TRANSIENT FLUX & FLASH ENVELOPE", fill="#9cb5d4", font=("Segoe UI", 8, "bold"), anchor="w")
        lx = s_x1
        for leg_txt, leg_col in (("THRESH", "#ff9a38"), ("MELODIC", "#3effa8"), ("KICK/BASS", "#00e5ff")):
            canvas.create_text(lx, 14, text=leg_txt, fill="#7c96b8", font=("Segoe UI", 7, "bold"), anchor="e")
            lx -= len(leg_txt) * 6 + 6
            canvas.create_oval(lx - 6, 11, lx, 17, fill=leg_col, outline="")
            lx -= 12

        # Hits lane
        canvas.create_rectangle(s_x0, hit_top, s_x1, hit_bot, fill="#0b111e", outline="#17243a")
        canvas.create_text(s_x0 + 6, (hit_top + hit_bot) // 2, text="HITS", fill="#5f7c9e", font=("Segoe UI", 7, "bold"), anchor="w")

        # Right panel header & divider
        canvas.create_text(r_x0, 14, text="SPECTRUM & KEY HARMONY", fill="#9cb5d4", font=("Segoe UI", 8, "bold"), anchor="w")
        key_pill_bg = canvas.create_rectangle(r_x1 - 58, 7, r_x1, 22, fill="#102924", outline="#1d4d42")
        key_pill_txt = canvas.create_text(r_x1 - 29, 14, text="KEY: C", fill="#3effc0", font=("Segoe UI", 7, "bold"))
        canvas.create_line(r_x0, sp_bot + 8, r_x1, sp_bot + 8, fill="#131e30")

        grid_lines = [
            [canvas.create_line(0, 0, 0, 0, fill="#12263c", state="hidden"), "#12263c", False, None]
            for _ in range(120)
        ]

        poly_out = canvas.create_polygon(0, 0, 0, 0, fill="#0d2a38", stipple="gray25", outline="")
        line_th = canvas.create_line(0, 0, 0, 0, fill="#ff9a38", width=1)
        line_mf = canvas.create_line(0, 0, 0, 0, fill="#3effa8", width=1)
        line_bf = canvas.create_line(0, 0, 0, 0, fill="#00e5ff", width=2)
        line_out = canvas.create_line(0, 0, 0, 0, fill="#00e5ff", width=2)

        # Output envelope live badge
        out_badge_bg = canvas.create_rectangle(s_x0 + 2, low_top + 2, s_x0 + 114, low_top + 19, fill="#0d1422", outline="#1b2b44")
        out_badge_dot = canvas.create_oval(s_x0 + 8, low_top + 7, s_x0 + 15, low_top + 14, fill="#00e5ff", outline="")
        out_badge_txt = canvas.create_text(s_x0 + 20, low_top + 10, text="OUT 0% #00E5FF", fill="#b6cce6", font=("Consolas", 7, "bold"), anchor="w")

        bw = max(3, (r_w - 23 * 2) // 24)
        spec_rects = []
        for b in range(24):
            bx = r_x0 + b * (bw + 2)
            col = _SPEC_PALETTE[b % len(_SPEC_PALETTE)]
            canvas.create_rectangle(bx, sp_top, bx + bw, sp_bot, fill="#0c121e", outline="")
            rid = canvas.create_rectangle(bx, sp_bot, bx + bw, sp_bot, fill=col, outline="")
            cap_id = canvas.create_rectangle(bx, sp_bot - 2, bx + bw, sp_bot, fill="#d8ecff", outline="", state="hidden")
            spec_rects.append([rid, cap_id, bx, bx + bw, -1, 0.0, -1, False])

        ch_w = max(8, (r_w - 11 * 3) // 12)
        chroma_items = []
        for p in range(12):
            cx = r_x0 + p * (ch_w + 3)
            canvas.create_rectangle(cx, ch_top, cx + ch_w, ch_bot, fill="#0c121f", outline="#141f32")
            rect_id = canvas.create_rectangle(cx + 1, ch_bot - 2, cx + ch_w - 1, ch_bot, fill="#24405f", outline="")
            txt_id = canvas.create_text(cx + ch_w // 2, h - 13, text=NOTE_NAMES[p], fill="#6b84a3", font=("Segoe UI", 7, "bold"))
            chroma_items.append([rect_id, txt_id, cx + 1, cx + ch_w - 1, "#24405f", "#6b84a3", -1])

        hit_slots = []
        for _ in range(28):
            h_bg = canvas.create_rectangle(0, 0, 0, 0, fill="#00d278", outline="", state="hidden")
            h_tx = canvas.create_text(0, 0, text="", fill="#07120c", font=("Segoe UI", 7, "bold"), state="hidden")
            hit_slots.append([h_bg, h_tx, "", "", False, None])

        cache = {
            "size": (w, h),
            "poly_out": poly_out,
            "line_th": line_th,
            "line_mf": line_mf,
            "line_bf": line_bf,
            "line_out": line_out,
            "out_color": "#00e5ff",
            "out_fill": "#0d2a38",
            "out_badge_dot": out_badge_dot,
            "out_badge_txt": out_badge_txt,
            "out_badge_str": "",
            "key_pill_txt": key_pill_txt,
            "key_pill_str": "KEY: C",
            "spec_rects": spec_rects,
            "chroma_items": chroma_items,
            "hit_slots": hit_slots,
            "grid_lines": grid_lines,
        }
        canvas._ui_cache = cache

    n_hist = len(hist)
    max_n = 120
    off = max_n - n_hist

    def hx(idx):
        return s_x0 + int((idx + off) * s_w / max(1, max_n - 1))

    grid_lines = cache["grid_lines"]
    hit_slots = cache["hit_slots"]
    used_grids = 0
    used_hits = 0

    if n_hist >= 2:
        pts_th, pts_bf, pts_mf, pts_out = [], [], [], []
        hit_min_x = s_x0 + 38
        last_hit_x = -999
        up_span = max(1, up_bot - up_top)
        low_span = max(1, low_bot - low_top)
        for i, itm in enumerate(hist):
            xi = hx(i)
            if (itm["is_downbeat"] or itm["is_backbeat"]) and used_grids < len(grid_lines):
                g_col = "#132c44" if itm["is_downbeat"] else "#262214"
                slot = grid_lines[used_grids]
                if slot[3] != xi:
                    canvas.coords(slot[0], xi, up_top, xi, low_bot)
                    slot[3] = xi
                if slot[1] != g_col:
                    canvas.itemconfig(slot[0], fill=g_col)
                    slot[1] = g_col
                if not slot[2]:
                    canvas.itemconfig(slot[0], state="normal")
                    slot[2] = True
                used_grids += 1

            pts_th.extend([xi, up_bot - int(min(1.0, itm["b_thresh"]) * up_span)])
            pts_bf.extend([xi, up_bot - int(min(1.1, itm["b_flux"]) * up_span)])
            pts_mf.extend([xi, up_bot - int(min(1.1, itm["mel_flux"] * 2.2) * up_span)])
            pts_out.extend([xi, low_bot - int(min(1.0, itm["eff_alpha"]) * low_span)])

            badge = None
            if itm["is_drop"]:
                badge = ("DROP", "#ff4252", "#ffffff")
            elif itm["is_kick"]:
                badge = ("KICK", "#14e08a", "#05140d")
            elif itm["is_808"]:
                badge = ("808", "#b96eff", "#ffffff")
            elif itm["is_snare"]:
                badge = ("SNARE", "#ffd038", "#181204")
            elif itm["is_melodic"]:
                badge = ("NOTE", "#2ef5c4", "#041612")
            if badge and xi >= hit_min_x and (xi - last_hit_x) >= 20 and used_hits < len(hit_slots):
                b_txt, b_bg, b_fg = badge
                hs = hit_slots[used_hits]
                if hs[5] != xi:
                    canvas.coords(hs[0], xi - 17, hit_top + 2, xi + 17, hit_bot - 2)
                    canvas.coords(hs[1], xi, (hit_top + hit_bot) // 2)
                    hs[5] = xi
                if hs[2] != b_bg or not hs[4]:
                    canvas.itemconfig(hs[0], fill=b_bg, state="normal")
                    hs[2] = b_bg
                if hs[3] != (b_txt, b_fg) or not hs[4]:
                    canvas.itemconfig(hs[1], text=b_txt, fill=b_fg, state="normal")
                    hs[3] = (b_txt, b_fg)
                hs[4] = True
                last_hit_x = xi
                used_hits += 1

        if len(pts_th) >= 4:
            canvas.coords(cache["line_th"], *pts_th)
        if len(pts_mf) >= 4:
            canvas.coords(cache["line_mf"], *pts_mf)
        if len(pts_bf) >= 4:
            canvas.coords(cache["line_bf"], *pts_bf)
        if len(pts_out) >= 4:
            poly_pts = [pts_out[0], low_bot] + pts_out + [pts_out[-2], low_bot]
            canvas.coords(cache["poly_out"], *poly_pts)
            canvas.coords(cache["line_out"], *pts_out)
            out_col = hist[-1]["color"]
            if cache["out_color"] != out_col:
                fill_col = _mix_hex(out_col, (8, 12, 21), 0.34)
                canvas.itemconfig(cache["line_out"], fill=out_col)
                canvas.itemconfig(cache["poly_out"], fill=fill_col)
                canvas.itemconfig(cache["out_badge_dot"], fill=out_col)
                cache["out_color"] = out_col
                cache["out_fill"] = fill_col

    out_str = f"OUT {int(snap.get('eff_alpha', 0.0) * 100):3d}% {_rgb_hex(snap.get('cur_color', [0, 229, 255]))}"
    if cache["out_badge_str"] != out_str:
        canvas.itemconfig(cache["out_badge_txt"], text=out_str)
        cache["out_badge_str"] = out_str

    key_str = f"KEY: {snap.get('pitch_name', 'C')}"
    if cache["key_pill_str"] != key_str:
        canvas.itemconfig(cache["key_pill_txt"], text=key_str)
        cache["key_pill_str"] = key_str

    for g_idx in range(used_grids, len(grid_lines)):
        slot = grid_lines[g_idx]
        if slot[2]:
            canvas.itemconfig(slot[0], state="hidden")
            slot[2] = False

    for h_idx in range(used_hits, len(hit_slots)):
        hs = hit_slots[h_idx]
        if hs[4]:
            canvas.itemconfig(hs[0], state="hidden")
            canvas.itemconfig(hs[1], state="hidden")
            hs[4] = False

    bars = snap["spectrum_bars"]
    sp_span = max(1, sp_bot - sp_top)
    for b, s_item in enumerate(cache["spec_rects"]):
        rid, cap_id, bx0, bx1, prev_bh, peak_val, prev_ph, cap_vis = s_item
        lvl = min(1.0, max(0.0, bars[b]))
        bh = int(lvl * sp_span)
        if lvl >= peak_val:
            peak_val = lvl
        else:
            peak_val = max(0.0, peak_val - 0.008)
        s_item[5] = peak_val
        ph = int(peak_val * sp_span)

        if bh != prev_bh:
            canvas.coords(rid, bx0, sp_bot - bh, bx1, sp_bot)
            s_item[4] = bh

        if ph > 3:
            if not cap_vis:
                canvas.itemconfig(cap_id, state="normal")
                s_item[7] = True
            if ph != prev_ph:
                canvas.coords(cap_id, bx0, sp_bot - ph - 2, bx1, sp_bot - ph)
                s_item[6] = ph
        elif cap_vis:
            canvas.itemconfig(cap_id, state="hidden")
            s_item[7] = False

    chroma = snap["chroma"]
    top_p = snap["pitch_idx"]
    sec_p = snap["sec_pitch_idx"]
    ch_span = max(2, ch_bot - ch_top)
    for p, item in enumerate(cache["chroma_items"]):
        rid, tid, cx0, cx1, prev_pc, prev_tc, prev_ch = item
        cval = min(1.0, max(0.0, chroma[p] * 3.0))
        ch_h = max(2, int(cval * ch_span))
        p_col = "#00f5b8" if p == top_p else ("#ff66c4" if p == sec_p else "#24405f")
        t_col = "#ffffff" if p == top_p else ("#ffb8e6" if p == sec_p else "#6b84a3")
        if ch_h != prev_ch:
            canvas.coords(rid, cx0, ch_bot - ch_h, cx1, ch_bot)
            item[6] = ch_h
        if prev_pc != p_col:
            canvas.itemconfig(rid, fill=p_col)
            item[4] = p_col
        if prev_tc != t_col:
            canvas.itemconfig(tid, fill=t_col)
            item[5] = t_col


def _boost_windows_worker_scheduling():
    """Keep detached Tk console running smoothly at 60 FPS even when Pygame or another app has focus."""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        kernel32 = ctypes.windll.kernel32
        h_proc = kernel32.GetCurrentProcess()
        kernel32.SetPriorityClass(h_proc, 0x00008000)  # ABOVE_NORMAL_PRIORITY_CLASS

        class _POWER_THROTTLING(ctypes.Structure):
            _fields_ = [
                ("Version", ctypes.c_uint32),
                ("ControlMask", ctypes.c_uint32),
                ("StateMask", ctypes.c_uint32),
            ]

        state = _POWER_THROTTLING(1, 0x1, 0x0)  # Disable EXECUTION_SPEED throttling (EcoQoS)
        kernel32.SetProcessInformation(h_proc, 4, ctypes.byref(state), ctypes.sizeof(state))
    except Exception:
        pass


def _run_popout_worker():
    _boost_windows_worker_scheduling()
    winmm_proc = None
    timer_1ms = False
    if sys.platform == "win32":
        try:
            import ctypes
            winmm_proc = ctypes.WinDLL("winmm")
            if winmm_proc.timeBeginPeriod(1) == 0:
                timer_1ms = True
        except Exception:
            winmm_proc = None
    from display_manager import get_hwnd_refresh_rate, query_windows_displays
    import tkinter as tk
    from tkinter import ttk

    state = {
        "snapshot": None,
        "history": deque(maxlen=120),
        "paused": False,
        "filter_mode": "ALL",
        "seen_logs": set(),
        "clear_requested": False,
        "quit_requested": False,
    }
    lock = threading.Lock()

    def stdin_reader():
        try:
            for line in sys.stdin:
                line = line.strip()
                if not line:
                    continue
                msg = json.loads(line)
                m_type = msg.get("type")
                if m_type == "quit":
                    with lock:
                        state["quit_requested"] = True
                    break
                elif m_type == "snapshot":
                    snap = msg.get("data")
                    with lock:
                        state["snapshot"] = snap
                        if snap and not state["paused"]:
                            state["history"].append({
                                "rms": snap["total_level"],
                                "b_flux": snap["bass_flux"],
                                "b_thresh": snap["dynamic_thresh"],
                                "mel_flux": snap["melodic_flux"],
                                "mel_thresh": snap["mel_thresh"],
                                "s_flux": snap["sub_flux"],
                                "eff_alpha": snap["eff_alpha"],
                                "color": _rgb_hex(snap["cur_color"]),
                                "is_downbeat": snap["is_downbeat"],
                                "is_backbeat": snap["is_backbeat"],
                                "is_kick": snap["is_kick"],
                                "is_808": snap["is_808"],
                                "is_snare": snap["is_snare"],
                                "is_drop": snap["is_drop"],
                                "is_melodic": snap["is_melodic"],
                                "is_hihat": snap["is_hihat"],
                                "is_attack": snap["is_attack"],
                            })
        except Exception:
            with lock:
                state["quit_requested"] = True

    threading.Thread(target=stdin_reader, daemon=True).start()

    root = tk.Tk()
    root.title("colors - Console")
    root.geometry("1260x820")
    root.minsize(960, 640)
    root.configure(bg="#060910")

    # Apply sleek dark Windows 11 native title bar & custom neon ring window icon
    if sys.platform == "win32":
        try:
            import ctypes
            dwmapi = ctypes.windll.dwmapi
            user32 = ctypes.windll.user32
            root.update_idletasks()
            raw_hwnd = root.winfo_id()
            top_hwnd = user32.GetParent(raw_hwnd) or raw_hwnd
            dark_val = ctypes.c_int(1)
            dwmapi.DwmSetWindowAttribute(ctypes.c_void_p(top_hwnd), 20, ctypes.byref(dark_val), 4)
            cap_col = ctypes.c_int(0x00130C09)  # #090C13 in BGR
            brd_col = ctypes.c_int(0x00302016)
            dwmapi.DwmSetWindowAttribute(ctypes.c_void_p(top_hwnd), 35, ctypes.byref(cap_col), 4)
            dwmapi.DwmSetWindowAttribute(ctypes.c_void_p(top_hwnd), 34, ctypes.byref(brd_col), 4)
        except Exception:
            pass

    try:
        ico = tk.PhotoImage(width=16, height=16)
        for py in range(16):
            row_cols = []
            dx_y = (py - 7.5) ** 2
            for px in range(16):
                d2 = (px - 7.5) ** 2 + dx_y
                if 20.0 <= d2 <= 46.0:
                    row_cols.append("#00e5ff" if px < 8 else ("#b96eff" if py < 8 else "#ff46b0"))
                elif d2 < 10.0:
                    row_cols.append("#00f5b8")
                else:
                    row_cols.append("#080c15")
            ico.put("{" + " ".join(row_cols) + "}", to=(0, py))
        root.iconphoto(True, ico)
        root._icon_ref = ico
    except Exception:
        pass

    def on_x():
        root.destroy()

    def on_dock():
        try:
            sys.stdout.write("DOCK\n")
            sys.stdout.flush()
        except Exception:
            pass
        root.destroy()

    def toggle_pause():
        with lock:
            state["paused"] = not state["paused"]

    def clear_logs():
        with lock:
            state["seen_logs"].clear()
            state["clear_requested"] = True

    def set_filter(m):
        with lock:
            state["filter_mode"] = m
            state["seen_logs"].clear()
            state["clear_requested"] = True

    root.protocol("WM_DELETE_WINDOW", on_x)

    ui_hdr = ("Segoe UI", 11, "bold")
    ui_sub = ("Segoe UI", 9, "bold")
    ui_btn = ("Segoe UI", 8, "bold")
    ui_lbl = ("Segoe UI", 8)
    mono_sub = ("Consolas", 9, "bold")
    mono_txt = ("Consolas", 9)
    mono_sm = ("Consolas", 8)

    # 1. Studio Header Bar
    hdr = tk.Frame(root, bg="#0b101b", highlightbackground="#162236", highlightthickness=1)
    hdr.pack(fill="x", padx=10, pady=(10, 5))

    orb_cv = tk.Canvas(hdr, width=18, height=18, bg="#0b101b", highlightthickness=0)
    orb_cv.pack(side="left", padx=(10, 4), pady=8)
    orb_dot = orb_cv.create_oval(3, 3, 15, 15, fill="#00e5ff", outline="#38f5ff", width=1)

    track_col = tk.Frame(hdr, bg="#0b101b")
    track_col.pack(side="left", padx=(2, 10), pady=5)
    lbl_track = tk.Label(track_col, text="colors  •  Live Console", fg="#eff6ff", bg="#0b101b", font=ui_hdr, anchor="w")
    lbl_track.pack(anchor="w")
    lbl_artist = tk.Label(track_col, text="Audio Standby", fg="#7892b2", bg="#0b101b", font=ui_lbl, anchor="w")
    lbl_artist.pack(anchor="w")

    pal_fr = tk.Frame(hdr, bg="#0b101b")
    pal_fr.pack(side="left", padx=6, pady=8)
    pal_dots = []
    for p_def in ("#00e5ff", "#ff46b0", "#b96eff", "#ffd038", "#00f5b8"):
        pd = tk.Label(pal_fr, text=" ", bg=p_def, width=2, font=("Segoe UI", 5))
        pd.pack(side="left", padx=1)
        pal_dots.append(pd)

    lbl_eng = tk.Label(hdr, text="colors3.0", fg="#00f5b8", bg="#0d2822", font=ui_btn, padx=9, pady=3)
    lbl_eng.pack(side="left", padx=6)

    lbl_bpm_badge = tk.Label(hdr, text="--.- BPM", fg="#d9ebff", bg="#121b2d", font=mono_sub, padx=9, pady=3)
    lbl_bpm_badge.pack(side="left", padx=3)

    lbl_sec_badge = tk.Label(hdr, text="VERSE  •  KEY C", fg="#9ab4d4", bg="#111828", font=ui_btn, padx=9, pady=3)
    lbl_sec_badge.pack(side="left", padx=3)

    lbl_meta = tk.Label(hdr, text="MODE: Album Cover Art Sync", fg="#7089a8", bg="#0b101b", font=ui_lbl, anchor="w")
    lbl_meta.pack(side="left", fill="x", expand=True, padx=8)

    btn_dock = tk.Button(hdr, text="Dock to HUD", command=on_dock, fg="#00f5b8", bg="#0e2a24", activebackground="#164238", activeforeground="#ffffff", relief="flat", cursor="hand2", font=ui_btn, padx=10, pady=4)
    btn_dock.pack(side="right", padx=(3, 10), pady=7)
    btn_clear = tk.Button(hdr, text="Clear", command=clear_logs, fg="#c0d2e8", bg="#141e30", activebackground="#20304d", activeforeground="#ffffff", relief="flat", cursor="hand2", font=ui_btn, padx=10, pady=4)
    btn_clear.pack(side="right", padx=3, pady=7)
    btn_pause = tk.Button(hdr, text="LIVE", command=toggle_pause, fg="#00ff96", bg="#0c2a1f", activebackground="#144432", activeforeground="#ffffff", relief="flat", cursor="hand2", font=ui_btn, padx=10, pady=4)
    btn_pause.pack(side="right", padx=3, pady=7)

    # 2. Pipeline Status & Gate Strip
    thought_fr = tk.Frame(root, bg="#0a0f1a", highlightbackground="#162236", highlightthickness=1)
    thought_fr.pack(fill="x", padx=10, pady=(0, 5))

    gate_fr = tk.Frame(thought_fr, bg="#0a0f1a")
    gate_fr.pack(side="right", padx=8, pady=5)
    lbl_thought = tk.Label(thought_fr, text="STATUS: Waiting for audio stream...", fg="#00f5b8", bg="#0a0f1a", font=mono_sub, anchor="w")
    lbl_thought.pack(side="left", fill="x", expand=True, padx=10, pady=6)
    gate_labels = {}
    for g_key, g_init in (
        ("noise", "NOISE:IDLE"),
        ("prio", "PRIO:WAIT"),
        ("sub", "808:OPEN"),
        ("pll", "PLL:1.00x"),
        ("drop", "DROP:ARMED"),
        ("hat", "HAT:GATE"),
    ):
        gl = tk.Label(gate_fr, text=g_init, fg="#9cb8d8", bg="#111a2b", font=ui_btn, padx=7, pady=2)
        gl.pack(side="left", padx=2)
        gate_labels[g_key] = gl

    # 3. Studio Oscilloscope & Spectrum Deck
    scope_canvas = tk.Canvas(root, height=244, bg="#060910", highlightthickness=0)
    scope_canvas.pack(fill="x", padx=10, pady=(0, 5))

    # 4. 6 Telemetry Cards with Top Accent Bars
    cards_fr = tk.Frame(root, bg="#060910")
    cards_fr.pack(fill="x", padx=10, pady=(0, 5))
    for c_idx in range(3):
        cards_fr.grid_columnconfigure(c_idx, weight=1, uniform="cards")

    card_defs = [
        ("BEAT & AGC FRONT-END", "#00e5ff"),
        ("808 SUB & DROP SURGE", "#b96eff"),
        ("SNARE & MELODIC FALLBACK", "#3effa8"),
        ("PLL PHASE & TEMPO ORACLE", "#4ea8ff"),
        ("CHROMA PITCH & SECTION", "#ff6ed8"),
        ("OUTPUT & HARDWARE SYNC", "#ffc43d"),
    ]
    card_texts = []
    hw_dots = []
    for idx, (c_title, c_col) in enumerate(card_defs):
        cf = tk.Frame(cards_fr, bg="#0b101c", highlightbackground="#162236", highlightthickness=1)
        cf.grid(row=idx // 3, column=idx % 3, sticky="nsew", padx=3, pady=3)
        tk.Frame(cf, bg=c_col, height=2).pack(fill="x")
        c_hdr = tk.Frame(cf, bg="#0b101c")
        c_hdr.pack(fill="x", padx=9, pady=(6, 2))
        tk.Label(c_hdr, text=c_title, fg=c_col, bg="#0b101c", font=ui_btn, anchor="w").pack(side="left")
        if idx == 5:
            dots_fr = tk.Frame(c_hdr, bg="#0b101c")
            dots_fr.pack(side="right")
            for dlbl in ("SCR", "MSE", "KBD"):
                dl = tk.Label(dots_fr, text=dlbl, fg="#6d86a4", bg="#121a2b", font=("Segoe UI", 6, "bold"), padx=4, pady=1)
                dl.pack(side="left", padx=1)
                hw_dots.append(dl)
        body = tk.Label(cf, text="--", fg="#c6d9ee", bg="#0b101c", font=mono_sm, justify="left", anchor="nw")
        body.pack(fill="both", expand=True, padx=9, pady=(0, 7))
        card_texts.append(body)

    # 5. Event Log with Styled Dark Scrollbar
    log_hdr = tk.Frame(root, bg="#0b101c", highlightbackground="#162236", highlightthickness=1)
    log_hdr.pack(fill="x", padx=10, pady=(2, 0))
    tk.Label(log_hdr, text="EVENT LOG", fg="#7aa8d8", bg="#0b101c", font=ui_btn).pack(side="left", padx=10, pady=4)

    filter_btns = {}
    for fm in ("ALL", "TRIGS", "GATES", "PLL", "HW"):
        fb = tk.Button(log_hdr, text=fm, command=lambda m=fm: set_filter(m), fg="#a0b8d4", bg="#111a2a", activebackground="#1d2c44", activeforeground="#ffffff", relief="flat", cursor="hand2", font=ui_btn, padx=8, pady=1)
        fb.pack(side="right", padx=2, pady=3)
        filter_btns[fm] = fb

    log_wrap = tk.Frame(root, bg="#05080e", highlightbackground="#162236", highlightthickness=1)
    log_wrap.pack(fill="both", expand=True, padx=10, pady=(0, 10))

    ttk_style = ttk.Style(root)
    try:
        ttk_style.theme_use("clam")
    except Exception:
        pass
    ttk_style.configure(
        "Dark.Vertical.TScrollbar",
        gripcount=0,
        background="#1a283f",
        darkcolor="#111a2b",
        lightcolor="#223552",
        troughcolor="#060910",
        bordercolor="#060910",
        arrowcolor="#5f7da0",
        width=9,
    )
    ttk_style.map("Dark.Vertical.TScrollbar", background=[("active", "#283f62")])

    log_scroll = ttk.Scrollbar(log_wrap, orient="vertical", style="Dark.Vertical.TScrollbar")
    log_scroll.pack(side="right", fill="y")
    log_box = tk.Text(
        log_wrap,
        bg="#05080e",
        fg="#b6cae0",
        insertbackground="#00f5b8",
        selectbackground="#18324e",
        font=mono_sm,
        relief="flat",
        borderwidth=0,
        padx=8,
        pady=5,
        height=9,
        yscrollcommand=log_scroll.set,
        state="disabled",
    )
    log_box.pack(side="left", fill="both", expand=True)
    log_scroll.config(command=log_box.yview)

    tag_colors = {
        "DROP": "#ff4848",
        "KICK": "#50ff96",
        "808": "#d278ff",
        "GATED": "#ff8c3c",
        "SNARE": "#ffe63c",
        "MELODIC": "#38ffbe",
        "PLL": "#00f0ff",
        "HARMONY": "#ff6ee0",
        "SECTION": "#3cdcff",
        "CHROMA": "#00ff8c",
        "LEGION": "#00beff",
        "ENGINE": "#ffcd32",
    }
    for tag_k, tag_hex in tag_colors.items():
        log_box.tag_config(tag_k, foreground=tag_hex)

    ui_prev = {}

    def _set_cfg(widget, key, **kw):
        val = tuple(kw.items())
        if ui_prev.get(key) != val:
            ui_prev[key] = val
            widget.config(**kw)

    def refresh():
        t_start = time.perf_counter()
        with lock:
            if state["quit_requested"]:
                root.destroy()
                return
            snap = state["snapshot"]
            hist = list(state["history"])
            is_paused = state["paused"]
            fmode = state["filter_mode"]
            clear_req = state["clear_requested"]
            state["clear_requested"] = False

        _set_cfg(
            btn_pause, "btn_pause",
            text=("PAUSED" if is_paused else "LIVE"),
            fg=("#ffb838" if is_paused else "#00ff88"),
            bg=("#322210" if is_paused else "#0c2c1e"),
        )
        for fm, fb in filter_btns.items():
            act = (fmode == fm)
            _set_cfg(fb, f"fb_{fm}", bg=("#144038" if act else "#141e2e"), fg=("#00ffbe" if act else "#a0b8d0"))

        if clear_req:
            log_box.configure(state="normal")
            log_box.delete("1.0", "end")
            log_box.configure(state="disabled")

        if snap:
            eng = snap["engine_name"]
            eng_col = "#00f5b8" if eng == "colors3.0" else ("#00e5ff" if eng == "colors2.0" else "#ff9a38")
            eng_bg = "#0d2822" if eng == "colors3.0" else ("#0b2232" if eng == "colors2.0" else "#2a1a0c")
            cur_hex = _rgb_hex(snap["cur_color"])
            if ui_prev.get("orb_col") != cur_hex:
                ui_prev["orb_col"] = cur_hex
                orb_cv.itemconfig(orb_dot, fill=cur_hex, outline=cur_hex)

            t_title = snap.get("track_title", "No Media Playing")
            t_art = snap.get("track_artist", "Audio Standby")
            t_alb = snap.get("track_album", "")
            sub_str = f"{t_art}  •  {t_alb}" if t_alb else t_art
            _set_cfg(lbl_track, "lbl_track", text=t_title[:34])
            _set_cfg(lbl_artist, "lbl_artist", text=sub_str[:46])

            pal = snap.get("palette_colors") or []
            for p_i, pd in enumerate(pal_dots):
                p_hex = _rgb_hex(pal[p_i]) if p_i < len(pal) else "#182438"
                _set_cfg(pd, f"pal_{p_i}", bg=p_hex)

            _set_cfg(lbl_eng, "lbl_eng", text=eng, fg=eng_col, bg=eng_bg)
            _set_cfg(lbl_bpm_badge, "lbl_bpm", text=f"{snap['bpm']:.1f} BPM [{snap['bpm_source']}]")
            _set_cfg(lbl_sec_badge, "lbl_sec", text=f"{snap['section_name']}  •  KEY {snap['pitch_name']}")
            _set_cfg(lbl_meta, "lbl_meta", text=f"MODE: {snap['vis_mode']}")

            brain = snap["brain"]
            _set_cfg(lbl_thought, "lbl_thought", text=f"STATUS: {brain.get('decision_summary', 'Standby')}", fg=eng_col)

            is_sil = bool(brain.get("is_silent", False))
            d_act = bool(brain.get("drums_active", False))
            dq_sec = float(brain.get("drum_quiet_sec", 99.9))
            is_att = bool(brain.get("is_attack_transient", True))
            g_mult = float(snap["grid_mult"])
            d_cd = float(brain.get("drop_cd_rem", 0.0))
            hat_c3 = bool(brain.get("hihat_gated_c3", eng == "colors3.0"))

            _set_cfg(gate_labels["noise"], "g_noise", text=("NOISE:SILENT" if is_sil else f"NOISE:OPEN({brain.get('raw_rms', 0):.3f})"), fg=("#ff8050" if is_sil else "#00ff96"))
            _set_cfg(gate_labels["prio"], "g_prio", text=(f"PRIO:DRUMS({dq_sec:.1f}s)" if d_act else f"PRIO:MELODIC({dq_sec:.1f}s)"), fg=("#50d8ff" if d_act else "#38ffbe"))
            _set_cfg(gate_labels["sub"], "g_sub", text=("808:ATTACK" if is_att else "808:TAIL-GATED"), fg=("#00ff96" if is_att else "#ff9040"))
            _set_cfg(gate_labels["pll"], "g_pll", text=f"PLL:{g_mult:.2f}x", fg=("#00ff96" if g_mult < 0.95 else ("#ff9040" if g_mult > 1.05 else "#b8d0e8")))
            _set_cfg(gate_labels["drop"], "g_drop", text=(f"DROP:CD {d_cd:.1f}s" if d_cd > 0.05 else "DROP:ARMED"), fg=("#ffb840" if d_cd > 0.05 else "#ff5c70"))
            _set_cfg(gate_labels["hat"], "g_hat", text=("HAT:GATED(c3)" if hat_c3 else "HAT:ACTIVE"), fg=("#88a0b8" if hat_c3 else "#00e0ff"))

            b_flux = snap["bass_flux"]
            b_th = max(1e-4, snap["dynamic_thresh"])
            k_flux = float(brain.get("kick_flux", b_flux))
            k_ratio = k_flux / b_th if snap["dynamic_thresh"] > 0 else 0.0
            _set_cfg(card_texts[0], "card_0", text=(
                f"Raw RMS: {brain.get('raw_rms', 0):.4f} | Peak: {brain.get('raw_peak', 0):.3f}\n"
                f"RollPeak: {brain.get('rolling_peak', 0):.3f} | AGC: {brain.get('agc_gain', 1):.1f}x\n"
                f"KickFlux: {k_flux:.3f} / Th: {snap['dynamic_thresh']:.3f} ({k_ratio:.2f}x)\n"
                f"Kick CD: {brain.get('kick_cd_rem', 0):.2f}s | Sens: {brain.get('user_sensitivity', 1.4):.2f}"
            ))

            s_flux = snap["sub_flux"]
            s_th = max(1e-4, snap["sub_thresh"])
            s_rat = s_flux / s_th if snap["sub_thresh"] > 0 else 0.0
            _set_cfg(card_texts[1], "card_1", text=(
                f"Sub: {brain.get('curr_sub_bass', 0):.3f} | SubFlux: {s_flux:.3f} / {snap['sub_thresh']:.3f} ({s_rat:.2f}x)\n"
                f"Total: {brain.get('curr_total', 0):.3f} | Bass: {brain.get('curr_bass', 0):.3f}\n"
                f"Drop CD: {d_cd:.2f}s | Envelope: {'ATTACK PASS' if is_att else 'TAIL BLOCKED'}\n"
                f"Surge Mult: {snap['chorus_mult']:.2f}x | Overdrive: {snap['overdrive']}"
            ))

            h_flux = snap["high_flux"]
            h_th = snap["high_thresh"]
            m_flux = snap["melodic_flux"]
            m_th = max(1e-4, snap["mel_thresh"])
            _set_cfg(card_texts[2], "card_2", text=(
                f"HighFlux: {h_flux:.3f} / {h_th:.3f} | Snare CD: {brain.get('snare_cd_rem', 0):.2f}s\n"
                f"Mid: {brain.get('curr_mid', 0):.3f} | MidFlux: {brain.get('mid_flux', 0):.3f} | BinFlux: {brain.get('bin_mel_flux', 0):.3f}\n"
                f"MelFlux: {m_flux:.3f} / {snap['mel_thresh']:.3f} ({(m_flux/m_th):.2f}x) Surge:{brain.get('raw_surge', False)}\n"
                f"Priority: {'DRUMS' if d_act else 'MELODIC FALLBACK'} (quiet {dq_sec:.1f}s / {float(brain.get('drum_window_sec', 1.25)):.2f}s)"
            ))

            _set_cfg(card_texts[3], "card_3", text=(
                f"Eff BPM: {snap['bpm']:.1f} ({snap['bpm_source']}) | Conf: {int(snap['bpm_confidence']*100)}%\n"
                f"API BPM: {snap['api_bpm']:.1f} | AutoCorr: {brain.get('estimated_bpm', 0):.1f}\n"
                f"Phase phi: {snap['beat_phase']:.2f} | Drift: {snap['phase_drift_ms']:+.1f}ms\n"
                f"Grid Mult: {g_mult:.2f}x | Downbeat:{snap['is_downbeat']} Backbeat:{snap['is_backbeat']}"
            ))

            sp = snap["section_probs"]
            _set_cfg(card_texts[4], "card_4", text=(
                f"Pitch: {snap['pitch_name']} (cls {snap['pitch_idx']}) conf {int(snap['pitch_conf']*100)}%\n"
                f"Interval: {snap['harmonic_progression']}\n"
                f"Section: {snap['section_name']} (V:{sp.get('verse',0)}% B:{sp.get('buildup',0)}% C:{sp.get('chorus',0)}% BR:{sp.get('breakdown',0)}%)\n"
                f"Palette Mode: {snap['vis_mode']}"
            ))

            mt = snap["mouse_telem"]
            lt = snap["legion_telem"]
            scr_bg = cur_hex if snap["eff_alpha"] > 0.04 else "#121a2b"
            mse_hex = _rgb_hex(mt.get("color", (0, 0, 0)), "#121a2b")
            mse_bg = mse_hex if max(mt.get("color", (0, 0, 0))) > 15 else "#121a2b"
            kbd_on = mt.get("kbd_packets", 0) > 0 and snap["eff_alpha"] > 0.04
            _set_cfg(hw_dots[0], "hd_0", bg=scr_bg, fg=("#050a10" if snap["eff_alpha"] > 0.04 else "#6d86a4"))
            _set_cfg(hw_dots[1], "hd_1", bg=mse_bg, fg=("#050a10" if max(mt.get("color", (0, 0, 0))) > 15 else "#6d86a4"))
            _set_cfg(hw_dots[2], "hd_2", bg=(cur_hex if kbd_on else "#121a2b"), fg=("#050a10" if kbd_on else "#6d86a4"))
            _set_cfg(card_texts[5], "card_5", text=(
                f"Flash Alpha: {int(snap['eff_alpha']*100)}% | Burst:{snap['burst_remaining']} | Decay:{snap['decay_rate']:.1f} | {cur_hex}\n"
                f"Mouse: {mt.get('name','None')} [{mt.get('state','--')}] {_rgb_hex(mt.get('color',(0,0,0)))} ({mt.get('packets',0)} pkts)\n"
                f"Kbd: {mt.get('kbd_name','None')} ({mt.get('kbd_packets',0)} pkts) | BLE:{snap['ble_state']}\n"
                f"PC: {lt.get('state','N/A')} ({lt.get('packets',0)} pkts) | Net:{snap['sync_role']}"
            ))

            _draw_worker_canvas(scope_canvas, snap, hist)

            to_insert = []
            with lock:
                for entry in snap["logs"]:
                    if entry in state["seen_logs"]:
                        continue
                    state["seen_logs"].add(entry)
                    if fmode == "TRIGS" and not any(t in entry for t in ("[KICK]", "[808 SUB]", "[SNARE]", "[DROP", "[MELODIC]")):
                        continue
                    if fmode == "GATES" and not any(t in entry for t in ("GATED", "[SILENCE")):
                        continue
                    if fmode == "PLL" and not any(t in entry for t in ("[PLL", "[API BPM]", "[SECTION]", "[HARMONY]")):
                        continue
                    if fmode == "HW" and not any(t in entry for t in ("[CHROMA]", "[LEGION]", "[MOUSE]")):
                        continue
                    to_insert.append(entry)

            if to_insert and not is_paused:
                log_box.configure(state="normal")
                for entry in to_insert:
                    tag = next((tk_name for tk_name in tag_colors if tk_name in entry), None)
                    log_box.insert("end", entry + "\n", tag)
                line_cnt = int(float(log_box.index("end-1c")))
                if line_cnt > 220:
                    log_box.delete("1.0", f"{line_cnt - 180}.0")
                log_box.see("end")
                log_box.configure(state="disabled")

        if sys.platform == "win32":
            pass
        now_t = time.perf_counter()
        if (now_t - pacing["last_hz_check"]) >= 0.45:
            pacing["last_hz_check"] = now_t
            try:
                pacing["target_hz"] = float(get_hwnd_refresh_rate(root.winfo_id(), fallback=pacing["fallback_hz"]))
            except Exception:
                pass

        period_s = 1.0 / max(30.0, pacing["target_hz"])
        pacing["next_t"] += period_s
        now_after = time.perf_counter()
        if pacing["next_t"] < now_after - period_s:
            pacing["next_t"] = now_after + period_s
        wait_ms = max(1, int((pacing["next_t"] - now_after) * 1000))
        root.after(wait_ms, refresh)

    disps = query_windows_displays()
    default_hz = max((d["hz"] for d in disps if d.get("hz", 0) > 0), default=165)
    root.update_idletasks()
    init_hz = get_hwnd_refresh_rate(root.winfo_id(), fallback=default_hz)
    pacing = {
        "target_hz": float(init_hz),
        "fallback_hz": int(default_hz),
        "next_t": time.perf_counter(),
        "last_hz_check": time.perf_counter(),
    }
    root.after(1, refresh)
    try:
        root.mainloop()
    finally:
        if timer_1ms and winmm_proc is not None:
            try:
                winmm_proc.timeEndPeriod(1)
            except Exception:
                pass


if __name__ == "__main__":
    if "--popout-worker" in sys.argv:
        _run_popout_worker()
