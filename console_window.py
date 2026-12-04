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


def _draw_worker_canvas(canvas, snap, hist):
    w = max(400, canvas.winfo_width())
    h = max(180, canvas.winfo_height())

    split_x = int(w * 0.62)
    s_x0, s_x1 = 14, split_x - 12
    s_w = max(20, s_x1 - s_x0)
    up_top, up_bot = 22, int(h * 0.50)
    hit_top, hit_bot = up_bot + 4, up_bot + 24
    low_top, low_bot = hit_bot + 4, h - 12

    r_x0, r_x1 = split_x + 12, w - 12
    r_w = max(20, r_x1 - r_x0)
    sp_top, sp_bot = 26, int(h * 0.56)
    ch_top, ch_bot = sp_bot + 18, h - 22

    cache = getattr(canvas, "_ui_cache", None)
    if cache is None or cache["size"] != (w, h):
        canvas.delete("all")
        canvas.create_rectangle(6, 6, split_x - 4, h - 6, fill="#070b14", outline="#1a2c44")
        canvas.create_rectangle(split_x + 4, 6, w - 6, h - 6, fill="#070b14", outline="#1a2c44")
        canvas.create_text(s_x0, 12, text="FLUX (CYAN) / MELODIC (LIME) VS THRESHOLD (ORANGE)", fill="#70b8e8", font=("Consolas", 8), anchor="w")
        canvas.create_rectangle(s_x0, hit_top, s_x1, hit_bot, outline="#1c2c40")
        canvas.create_text(s_x0 + 4, (hit_top + hit_bot) // 2, text="HITS:", fill="#78a8d8", font=("Consolas", 7), anchor="w")
        canvas.create_text(r_x0, 14, text="24-BAND SPECTRUM + 12-SEMITONE CHROMA", fill="#6ed0ff", font=("Consolas", 8), anchor="w")

        grid_lines = [
            [canvas.create_line(0, 0, 0, 0, fill="#123848", state="hidden"), "#123848", False, None]
            for _ in range(120)
        ]

        line_th = canvas.create_line(0, 0, 0, 0, fill="#ff9224", width=1)
        line_mf = canvas.create_line(0, 0, 0, 0, fill="#48ff98", width=1)
        line_bf = canvas.create_line(0, 0, 0, 0, fill="#00f0ff", width=2)
        line_out = canvas.create_line(0, 0, 0, 0, fill="#00f0ff", width=2)

        bw = max(3, (r_w - 23 * 2) // 24)
        spec_rects = []
        for b in range(24):
            bx = r_x0 + b * (bw + 2)
            col = "#b450ff" if b < 4 else ("#00dcff" if b < 9 else ("#28e68c" if b < 15 else ("#ffd728" if b < 20 else "#ff50d2")))
            spec_rects.append([canvas.create_rectangle(bx, sp_bot, bx + bw, sp_bot, fill=col, outline=""), bx, bx + bw, -1])

        ch_w = max(8, (r_w - 11 * 3) // 12)
        chroma_items = []
        for p in range(12):
            cx = r_x0 + p * (ch_w + 3)
            rect_id = canvas.create_rectangle(cx, ch_bot - 2, cx + ch_w, ch_bot, fill="#2a4c70", outline="")
            txt_id = canvas.create_text(cx + ch_w // 2, h - 13, text=NOTE_NAMES[p], fill="#7090b0", font=("Consolas", 7))
            chroma_items.append([rect_id, txt_id, cx, cx + ch_w, "#2a4c70", "#7090b0", -1])

        hit_slots = []
        for _ in range(28):
            h_bg = canvas.create_rectangle(0, 0, 0, 0, fill="#00d278", outline="", state="hidden")
            h_tx = canvas.create_text(0, 0, text="", fill="#08140c", font=("Consolas", 7, "bold"), state="hidden")
            hit_slots.append([h_bg, h_tx, "", "", False, None])

        cache = {
            "size": (w, h),
            "line_th": line_th,
            "line_mf": line_mf,
            "line_bf": line_bf,
            "line_out": line_out,
            "out_color": "#00f0ff",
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
                g_col = "#123848" if itm["is_downbeat"] else "#282414"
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
                badge = ("DROP", "#ff3838", "#ffffff")
            elif itm["is_kick"]:
                badge = ("KICK", "#00d278", "#08140c")
            elif itm["is_808"]:
                badge = ("808", "#b84eff", "#ffffff")
            elif itm["is_snare"]:
                badge = ("SNARE", "#f0c82c", "#141004")
            elif itm["is_melodic"]:
                badge = ("NOTE", "#28f0b8", "#041410")
            if badge and xi >= hit_min_x and (xi - last_hit_x) >= 18 and used_hits < len(hit_slots):
                b_txt, b_bg, b_fg = badge
                hs = hit_slots[used_hits]
                if hs[5] != xi:
                    canvas.coords(hs[0], xi - 16, hit_top + 2, xi + 16, hit_bot - 2)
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
            canvas.coords(cache["line_out"], *pts_out)
            out_col = hist[-1]["color"]
            if cache["out_color"] != out_col:
                canvas.itemconfig(cache["line_out"], fill=out_col)
                cache["out_color"] = out_col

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
        rid, bx0, bx1, prev_bh = s_item
        bh = int(min(1.0, max(0.0, bars[b])) * sp_span)
        if bh != prev_bh:
            canvas.coords(rid, bx0, sp_bot - bh, bx1, sp_bot)
            s_item[3] = bh

    chroma = snap["chroma"]
    top_p = snap["pitch_idx"]
    sec_p = snap["sec_pitch_idx"]
    ch_span = max(2, ch_bot - ch_top)
    for p, item in enumerate(cache["chroma_items"]):
        rid, tid, cx0, cx1, prev_pc, prev_tc, prev_ch = item
        cval = min(1.0, max(0.0, chroma[p] * 3.0))
        ch_h = max(2, int(cval * ch_span))
        p_col = "#00ffbe" if p == top_p else ("#ff6ee0" if p == sec_p else "#2a4c70")
        t_col = "#ffffff" if p in (top_p, sec_p) else "#7090b0"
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
    from tkinter import scrolledtext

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
    root.geometry("1220x780")
    root.minsize(900, 600)
    root.configure(bg="#080c14")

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

    mono_hdr = ("Consolas", 11, "bold")
    mono_sub = ("Consolas", 9, "bold")
    mono_txt = ("Consolas", 9)
    mono_sm = ("Consolas", 8)

    hdr = tk.Frame(root, bg="#0e1420", highlightbackground="#1c2a3e", highlightthickness=1)
    hdr.pack(fill="x", padx=8, pady=(8, 4))

    tk.Label(hdr, text="colors - Live Console", fg="#e6f2ff", bg="#0e1420", font=mono_hdr).pack(side="left", padx=10, pady=6)
    lbl_eng = tk.Label(hdr, text="[colors3.0]", fg="#00ffbe", bg="#0b2822", font=mono_sub, padx=8, pady=2)
    lbl_eng.pack(side="left", padx=6)

    tk.Button(hdr, text="DOCK TO HUD", command=on_dock, fg="#00ffbe", bg="#0f2c26", activebackground="#16423a", relief="flat", font=mono_sm, padx=8).pack(side="right", padx=6, pady=5)
    tk.Button(hdr, text="CLEAR", command=clear_logs, fg="#c8d8e8", bg="#162030", activebackground="#223048", relief="flat", font=mono_sm, padx=8).pack(side="right", padx=3, pady=5)
    btn_pause = tk.Button(hdr, text="LIVE", command=toggle_pause, fg="#00ff88", bg="#0c2c1e", activebackground="#14442e", relief="flat", font=mono_sm, padx=8)
    btn_pause.pack(side="right", padx=3, pady=5)
    lbl_meta = tk.Label(hdr, text="BPM -- | VERSE | No Media", fg="#9ab8d8", bg="#0e1420", font=mono_txt, anchor="w")
    lbl_meta.pack(side="left", fill="x", expand=True, padx=10)

    thought_fr = tk.Frame(root, bg="#0b101b", highlightbackground="#1f314a", highlightthickness=1)
    thought_fr.pack(fill="x", padx=8, pady=3)

    gate_fr = tk.Frame(thought_fr, bg="#0b101b")
    gate_fr.pack(side="right", padx=8, pady=4)
    lbl_thought = tk.Label(thought_fr, text="STATUS: Waiting for audio stream...", fg="#00ffbe", bg="#0b101b", font=mono_sub, anchor="w")
    lbl_thought.pack(side="left", fill="x", expand=True, padx=10, pady=5)
    gate_labels = {}
    for g_key, g_init in (
        ("noise", "NOISE:IDLE"),
        ("prio", "PRIO:WAIT"),
        ("sub", "808:OPEN"),
        ("pll", "PLL:1.00x"),
        ("drop", "DROP:ARMED"),
        ("hat", "HAT:GATE"),
    ):
        gl = tk.Label(gate_fr, text=g_init, fg="#a0bcd8", bg="#131c2c", font=mono_sm, padx=6, pady=2)
        gl.pack(side="left", padx=2)
        gate_labels[g_key] = gl

    scope_canvas = tk.Canvas(root, height=225, bg="#05080f", highlightbackground="#1d3048", highlightthickness=1)
    scope_canvas.pack(fill="x", padx=8, pady=4)

    cards_fr = tk.Frame(root, bg="#080c14")
    cards_fr.pack(fill="x", padx=8, pady=3)
    for c_idx in range(3):
        cards_fr.grid_columnconfigure(c_idx, weight=1, uniform="cards")

    card_defs = [
        ("BEAT & AGC FRONT-END", "#00f0ff"),
        ("808 SUB & DROP SURGE", "#d278ff"),
        ("SNARE & MELODIC FALLBACK", "#50ffa0"),
        ("PLL PHASE & TEMPO ORACLE", "#38d8ff"),
        ("CHROMA PITCH & SECTION", "#ff6ee0"),
        ("VISUALIZER & HARDWARE BUS", "#ffc838"),
    ]
    card_texts = []
    for idx, (c_title, c_col) in enumerate(card_defs):
        cf = tk.Frame(cards_fr, bg="#0c111d", highlightbackground="#20324b", highlightthickness=1)
        cf.grid(row=idx // 3, column=idx % 3, sticky="nsew", padx=3, pady=3)
        tk.Label(cf, text=c_title, fg=c_col, bg="#0c111d", font=mono_sm, anchor="w").pack(fill="x", padx=7, pady=(4, 1))
        body = tk.Label(cf, text="--", fg="#c6daf0", bg="#0c111d", font=mono_sm, justify="left", anchor="nw")
        body.pack(fill="both", expand=True, padx=7, pady=(0, 5))
        card_texts.append(body)

    log_hdr = tk.Frame(root, bg="#0b101b")
    log_hdr.pack(fill="x", padx=8, pady=(4, 0))
    tk.Label(log_hdr, text="EVENT LOG", fg="#64a8e0", bg="#0b101b", font=mono_sm).pack(side="left", padx=4)

    filter_btns = {}
    for fm in ("ALL", "TRIGS", "GATES", "PLL", "HW"):
        fb = tk.Button(log_hdr, text=fm, command=lambda m=fm: set_filter(m), fg="#c8d8e8", bg="#141e2e", relief="flat", font=mono_sm, padx=7)
        fb.pack(side="right", padx=2, pady=2)
        filter_btns[fm] = fb

    log_box = scrolledtext.ScrolledText(root, bg="#05070c", fg="#b4c8dc", insertbackground="#00ffbe", font=mono_sm, relief="flat", borderwidth=1, height=10)
    log_box.pack(fill="both", expand=True, padx=8, pady=(2, 8))
    log_box.configure(state="disabled")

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
            eng_col = "#00ffbe" if eng == "colors3.0" else ("#00f0ff" if eng == "colors2.0" else "#ff8c14")
            _set_cfg(lbl_eng, "lbl_eng", text=f"[{eng}]", fg=eng_col)
            _set_cfg(lbl_meta, "lbl_meta", text=f"{snap['track_title'][:28]}  |  {snap['bpm']:.1f} BPM [{snap['bpm_source']}]  |  SEC:{snap['section_name']}  |  KEY:{snap['pitch_name']}  |  MODE:{snap['vis_mode']}")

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
            _set_cfg(card_texts[5], "card_5", text=(
                f"Flash Alpha: {int(snap['eff_alpha']*100)}% | Burst:{snap['burst_remaining']} | Decay:{snap['decay_rate']:.1f} | {_rgb_hex(snap['cur_color'])}\n"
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
