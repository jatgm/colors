"""
Razer Chroma Peripheral Lighting Synchronization.
Supports Razer Keyboards, Mice, Mousepads, and Headsets on Windows
via direct USB HID Feature Reports (zero-dependency, no Synapse required)
and Razer Chroma REST API.
"""

import sys
import time
import math
import random
import queue
import threading
import ctypes
import numpy as np
import config
try:
    from ctypes import wintypes
except ImportError:
    wintypes = None


RAZER_VID = 0x1532
CONTROL_FEATURE_LEN = 91

# Known Razer Mouse Product IDs for reliable hardware classification
RAZER_MOUSE_PIDS = {
    0x0078,  # Razer Viper (Wired)
    0x007A,  # Razer Viper Ultimate (Wired)
    0x007B,  # Razer Viper Ultimate (Wireless)
    0x008A,  # Razer Viper Mini
    0x0091,  # Razer Viper 8KHz
    0x00A5,  # Razer Viper V2 Pro (Wired)
    0x00A6,  # Razer Viper V2 Pro (Wireless)
    0x0043,  # DeathAdder Chroma
    0x0054,  # DeathAdder Elite
    0x0070,  # DeathAdder Essential
    0x0071,  # DeathAdder Essential (White)
    0x0084,  # DeathAdder V2
    0x0085,  # DeathAdder V2 Pro (Wired)
    0x0086,  # DeathAdder V2 Pro (Wireless)
    0x00B6,  # DeathAdder V3 Pro (Wired)
    0x00B7,  # DeathAdder V3 Pro (Wireless)
    0x0064,  # Basilisk
    0x0083,  # Basilisk V2
    0x0088,  # Basilisk V3
    0x0099,  # Basilisk V3 Pro
    0x0053,  # Naga Chroma
    0x0067,  # Naga Trinity
    0x0096,  # Cobra
    0x00A3,  # Cobra Pro
    0x0045,  # Mamba Chroma
    0x0072,  # Mamba Elite
}


RAZER_MOUSE_1F_PIDS = {
    0x0072,  # Mamba Elite
    0x0083,  # Basilisk V2
    0x0088,  # Basilisk V3
    0x0091,  # Viper 8KHz
    0x0096,  # Cobra
    0x0099,  # Basilisk V3 Pro
    0x00A3,  # Cobra Pro
    0x00A5,  # Viper V2 Pro (Wired)
    0x00A6,  # Viper V2 Pro (Wireless)
    0x00B6,  # DeathAdder V3 Pro (Wired)
    0x00B7,  # DeathAdder V3 Pro (Wireless)
}

RAZER_MOUSE_MATRIX_PIDS = {
    0x0054,  # DeathAdder Elite
    0x0064,  # Basilisk
    0x0072,  # Mamba Elite
    0x0078,  # Razer Viper (Wired) [1x1 custom matrix + 0x3F]
    0x007A,  # Razer Viper Ultimate (Wired)
    0x007B,  # Razer Viper Ultimate (Wireless)
    0x0083,  # Basilisk V2
    0x0084,  # DeathAdder V2
    0x0085,  # DeathAdder V2 Pro (Wired)
    0x0086,  # DeathAdder V2 Pro (Wireless)
    0x0088,  # Basilisk V3
    0x008A,  # Razer Viper Mini
    0x0091,  # Razer Viper 8KHz
}


def _spin_wait(sec):
    """High-precision sub-millisecond wait avoiding Windows 15.6ms thread sleep rounding while yielding the GIL."""
    if sec <= 0.0:
        return
    t_end = time.perf_counter() + sec
    while time.perf_counter() < t_end:
        time.sleep(0)


def _create_razer_report(command_class, command_id, data_size, arguments, txn=0x3F):
    """Generate 90-byte Razer control report with XOR checksum."""
    r = bytearray(90)
    r[1] = txn
    r[5] = data_size
    r[6] = command_class
    r[7] = command_id
    r[8:8 + len(arguments)] = arguments
    crc = 0
    for i in range(2, 88):
        crc ^= r[i]
    r[88] = crc
    return bytes(r)


class RazerDevice:
    def __init__(self, name, device_type, path, pid, handle):
        self.name = name
        self.device_type = device_type
        self.path = path
        self.pid = pid
        self.handle = handle
        self.has_scroll_wheel = False
        self.txn_id = 0x1F if pid in RAZER_MOUSE_1F_PIDS else 0x3F
        self.supports_custom_frame = (pid in RAZER_MOUSE_MATRIX_PIDS)
        self.lock = threading.Lock()

        # Assign correct primary hardware LED ID based on Razer specification:
        # Keyboards: 0x05 (BACKLIGHT_LED - illuminates full key matrix)
        # Mice: 0x04 (LOGO_LED - illuminates palm/chassis logo)
        # Mousepads: 0x05 (BACKLIGHT_LED / border lighting)
        # Headsets: 0x04 (LOGO_LED / earcups)
        if device_type == "keyboard":
            self.led_id = 0x05
        elif device_type == "mouse":
            self.led_id = 0x04
        elif device_type == "mousepad":
            self.led_id = 0x05
        elif device_type == "headset":
            self.led_id = 0x04
        else:
            self.led_id = 0x05

    def __repr__(self):
        return f"<RazerDevice {self.name} ({self.device_type}) PID=0x{self.pid:04X} LED=0x{self.led_id:02X}>"


class KeyboardMatrixEngine:
    """
    High-performance per-key and per-row RGB matrix animation engine for Razer Chroma keyboards.
    Computes a 6-row by 22-column RGB grid with sub-millisecond overhead.
    Features:
      - Row 0: 22-Key Real-Time Live Frequency Spectrum VU Equalizer (Esc, F1-F12, PrtSc, Pause, Media)
      - Radial Kick / 808 Shockwaves radiating outward across keycaps from Spacebar (Row 5, Col 8)
      - Lateral Snare / Clap Accent Wave across typing rows (Rows 2, 3, 4)
      - Hi-Hat Micro-Sparkles across number and QWERTY rows (Rows 1, 2)
      - Spatial Stereo Spread: Columns 0-10 track Left Monitor, Columns 11-21 track Right Monitor
      - Instant Zero-Lag Hardware Blackout cut synchronized with display strobe cuts
      - Static Solid Color override illumination matching HUD solid color presets
    """

    ROWS = 6
    COLS = 22

    def __init__(self):
        self.matrix = np.zeros((self.ROWS, self.COLS, 3), dtype=np.uint8)
        self.last_matrix = np.zeros((self.ROWS, self.COLS, 3), dtype=np.uint8)

        # Precompute radial Euclidean distances from epicenter (Spacebar: row 5, col 8)
        # Vertical distance is scaled by 2.2 to account for keycap aspect ratio
        self.D_radial = np.zeros((self.ROWS, self.COLS), dtype=np.float32)
        for r in range(self.ROWS):
            for c in range(self.COLS):
                self.D_radial[r, c] = math.sqrt((c - 8.0) ** 2 + ((5 - r) * 2.2) ** 2)

        # Precompute lateral distances from keyboard center (col 10.5)
        self.D_lateral = np.zeros((self.ROWS, self.COLS), dtype=np.float32)
        for r in range(self.ROWS):
            for c in range(self.COLS):
                self.D_lateral[r, c] = abs(c - 10.5)

        self.shockwaves = []
        self.snare_radius = 0.0
        self.snare_intensity = 0.0
        self.snare_color = (255, 255, 255)
        self.sparkles = []
        self.last_kick_time = 0.0
        self.last_snare_time = 0.0
        self.last_hihat_time = 0.0

    def generate_matrix(self, dt, col_left, col_right, strobe_cut, audio_state=None, is_dual=False, vis_state=None):
        """
        Generate 6x22 RGB matrix based on audio state, monitor colors, and visualizer events.
        Returns (matrix: np.ndarray (6, 22, 3) uint8, is_blackout: bool).
        """
        # 1. Solid Color Mode Override
        if vis_state and vis_state.get("solid_color_active"):
            solid_rgb = vis_state.get("solid_color", (255, 0, 0))
            self.matrix[:, :] = solid_rgb
            return self.matrix, False

        # 1b. Immediate pitch-black lock: if main screen or audio is off/black, kill lingering ripples/glow
        if vis_state is not None:
            is_silent_or_paused = bool(vis_state.get("is_audio_silent") or vis_state.get("is_paused"))
            screen_dark = bool(
                max(col_left) == 0
                and max(col_right) == 0
                and vis_state.get("burst_remaining", 0) <= 0
                and float(vis_state.get("strobe_alpha", 0.0)) <= 0.02
            )
            if is_silent_or_paused or screen_dark:
                self.shockwaves.clear()
                self.snare_intensity = 0.0
                self.sparkles.clear()
                self.matrix.fill(0)
                return self.matrix, True

        now = time.time()

        # 2. Process beat events from audio_state
        if audio_state:
            is_kick = audio_state.get("is_kick", False) or audio_state.get("is_drop", False)
            kick_int = vis_state.get("kick_intensity", 0.0) if vis_state else 0.0
            if is_kick or kick_int > 0.65:
                if (now - self.last_kick_time) >= 0.075:
                    self.last_kick_time = now
                    # Derive contrasting vibrant shockwave crest color (multi-color ripple over base flash)
                    sec_hint = vis_state.get("secondary_color") if vis_state else None
                    pal_cols = vis_state.get("palette_colors", []) if vis_state else []
                    base_k = None
                    if isinstance(sec_hint, (tuple, list)) and len(sec_hint) >= 3 and max(sec_hint) > 40 and tuple(sec_hint[:3]) != tuple(col_left[:3]):
                        base_k = tuple(sec_hint[:3])
                    elif pal_cols:
                        for pc in pal_cols:
                            if len(pc) >= 3 and max(pc) > 40 and tuple(pc[:3]) != tuple(col_left[:3]):
                                base_k = tuple(pc[:3])
                                break
                    if base_k is None:
                        base_k = col_left if max(col_left) > 40 else (0, 240, 255)
                    max_k = max(base_k) or 1
                    scale_k = 255.0 / max_k
                    k_col = (
                        min(255, int(base_k[0] * scale_k)),
                        min(255, int(base_k[1] * scale_k)),
                        min(255, int(base_k[2] * scale_k)),
                    )
                    if len(self.shockwaves) < 3:
                        decay_val = float(vis_state.get("decay", 16.0)) if vis_state else 16.0
                        sw_decay = max(4.8, decay_val * 0.42) if strobe_cut else 3.4
                        self.shockwaves.append({
                            "radius": 0.0,
                            "speed": 70.0 if strobe_cut else 52.0,
                            "max_radius": 24.0,
                            "color": k_col,
                            "intensity": 1.0,
                            "decay": sw_decay,
                        })

            is_snare = audio_state.get("is_snare", False)
            snare_int = vis_state.get("snare_intensity", 0.0) if vis_state else 0.0
            if is_snare or snare_int > 0.60:
                if (now - self.last_snare_time) >= 0.09:
                    self.last_snare_time = now
                    sec_col = col_right if max(col_right) > 40 else (255, 80, 200)
                    self.snare_radius = 0.0
                    self.snare_intensity = 1.0
                    self.snare_color = (
                        min(255, sec_col[0] + 50),
                        min(255, sec_col[1] + 50),
                        min(255, sec_col[2] + 50),
                    )

            is_hihat = audio_state.get("is_hihat", False)
            if is_hihat and (now - self.last_hihat_time) >= 0.05:
                self.last_hihat_time = now
                for _ in range(3):
                    r = random.randint(1, 3)
                    c = random.randint(1, 20)
                    self.sparkles.append([r, c, (255, 255, 255), 0.06])

        # 3. Base Monitor Matching (All 6 Rows: 0..5 behave as one cohesive surface)
        self.matrix.fill(0)
        has_screen_color = (max(col_left) > 0 or max(col_right) > 0)

        if has_screen_color:
            if is_dual:
                self.matrix[:, :10] = col_left
                self.matrix[:, 12:] = col_right
                blend_c = [int((col_left[i] + col_right[i]) * 0.5) for i in range(3)]
                self.matrix[:, 10:12] = blend_c
            else:
                self.matrix[:, :] = col_left

        # 4. Row 0: Subtle Spectrum VU modulation ONLY in non-3.0 smooth/rave modes (never override colors3.0 or strobe flashes)
        vis_mode = vis_state.get("mode", "") if vis_state else ""
        vis_engine = vis_state.get("engine", "") if vis_state else ""
        is_c3 = (vis_engine == "colors3.0") or (vis_mode == "colors3.0")
        bars = audio_state.get("spectrum_bars", None) if audio_state else None
        show_spectrum = (not is_c3) and (not strobe_cut) and (bars is not None and len(bars) > 0)
        if show_spectrum:
            bands_22 = np.interp(np.linspace(0, len(bars) - 1, self.COLS), np.arange(len(bars)), bars)
            for c in range(self.COLS):
                v = float(bands_22[c])
                v_scale = min(1.0, v * 1.5)
                if has_screen_color:
                    # Keep true screen/dual key color while modulating brightness with VU bar energy
                    mod = 0.45 + 0.55 * v_scale
                    self.matrix[0, c] = [
                        min(255, int(self.matrix[0, c, 0] * mod)),
                        min(255, int(self.matrix[0, c, 1] * mod)),
                        min(255, int(self.matrix[0, c, 2] * mod)),
                    ]
                elif v > 0.02:
                    base_c = col_right if (is_dual and c >= 12 and max(col_right) > 0) else (col_left if max(col_left) > 0 else (0, 240, 255))
                    self.matrix[0, c] = [
                        min(255, int(base_c[0] * v_scale)),
                        min(255, int(base_c[1] * v_scale)),
                        min(255, int(base_c[2] * v_scale)),
                    ]

        # 5. Radial Kick & 808 Shockwave Waves (All 6 Rows: 0..5)
        active_sw = []
        for sw in self.shockwaves:
            sw["radius"] += sw["speed"] * dt
            sw["intensity"] -= sw["decay"] * dt
            if sw["radius"] < sw["max_radius"] and sw["intensity"] > 0.0:
                active_sw.append(sw)
                diff = np.abs(self.D_radial - sw["radius"])
                mask = (diff < 2.4)
                if np.any(mask):
                    crest_int = (1.0 - diff[mask] / 2.4) * sw["intensity"]
                    cur = self.matrix[mask].astype(np.float32)
                    for i in range(3):
                        cur[:, i] = np.clip(cur[:, i] + sw["color"][i] * crest_int, 0, 255)
                    self.matrix[mask] = cur.astype(np.uint8)

                # Epicenter spacebar white-hot detonation flare (blinding white core)
                if sw["radius"] < 3.5:
                    space_int = max(0.0, 1.0 - sw["radius"] / 3.5) * sw["intensity"]
                    sp_slice = self.matrix[5, 6:11].astype(np.float32)
                    for i in range(3):
                        sp_slice[:, i] = np.clip(sp_slice[:, i] + 255.0 * space_int * 0.90 + sw["color"][i] * space_int, 0, 255)
                    self.matrix[5, 6:11] = sp_slice.astype(np.uint8)

                # Trailing afterglow
                trail_mask = (self.D_radial < sw["radius"]) & (~mask)
                if np.any(trail_mask):
                    trail_int = (self.D_radial[trail_mask] / max(1.0, sw["radius"])) * sw["intensity"] * 0.35
                    cur = self.matrix[trail_mask].astype(np.float32)
                    for i in range(3):
                        cur[:, i] = np.clip(cur[:, i] + sw["color"][i] * trail_int, 0, 255)
                    self.matrix[trail_mask] = cur.astype(np.uint8)
        self.shockwaves = active_sw

        # 808 Sub-bass bottom row accent
        if audio_state and audio_state.get("is_808", False) and has_screen_color:
            sub_col = np.array(col_left if max(col_left) > 40 else (157, 0, 255), dtype=np.float32)
            cur_r5 = self.matrix[5].astype(np.float32)
            cur_r5 = np.clip(cur_r5 * 0.4 + sub_col * 0.8, 0, 255)
            self.matrix[5] = cur_r5.astype(np.uint8)

        # 6. Snare Lateral Horizontal Wave (Rows 2, 3, 4)
        if self.snare_intensity > 0.0:
            self.snare_radius += 68.0 * dt
            self.snare_intensity -= 7.5 * dt
            if self.snare_intensity > 0.0 and self.snare_radius < 14.0:
                diff_lat = np.abs(self.D_lateral[2:5] - self.snare_radius)
                s_mask = (diff_lat < 2.2)
                if np.any(s_mask):
                    s_int = (1.0 - diff_lat[s_mask] / 2.2) * self.snare_intensity
                    cur = self.matrix[2:5][s_mask].astype(np.float32)
                    for i in range(3):
                        cur[:, i] = np.clip(cur[:, i] + self.snare_color[i] * s_int, 0, 255)
                    self.matrix[2:5][s_mask] = cur.astype(np.uint8)

        # 7. Hi-Hat Micro-Sparkles
        active_sp = []
        for sp in self.sparkles:
            r, c, col, life = sp
            life -= dt
            if life > 0.0 and 0 <= r < self.ROWS and 0 <= c < self.COLS:
                active_sp.append([r, c, col, life])
                self.matrix[r, c] = [255, 255, 255]
        self.sparkles = active_sp

        # 8. Check if entirely pitch black
        is_blackout = bool(np.all(self.matrix == 0))
        return self.matrix, is_blackout


class MouseLightingEngine:
    """
    High-performance audio-reactive lighting engine for Razer Chroma mice.
    Synchronizes the mouse logo with music beats, kicks, 808 sub-bass transients,
    and snares with zero latency and high dynamic contrast.
    Features:
      - Explosive 100% full-blast 255 peak strobe flash on kick / 808 / drop hits
      - High-contrast secondary accent flash on snare / clap hits
      - Crisp micro-tick pulses on hi-hat transients
      - Instant zero-lag pitch black (0, 0, 0) blackout cut during strobe off-phases
      - Elegant subtle ambient glow in rave modes to maximize beat contrast
      - Static solid color override matching HUD solid color presets
    """

    def __init__(self):
        self.last_kick_time = 0.0
        self.last_snare_time = 0.0
        self.flash_timer = 0.0
        self.flash_duration = 0.0
        self.flash_color = (0, 0, 0)
        self.prev_kick_int = 0.0
        self.prev_snare_int = 0.0
        self.last_state = "IDLE"
        self.last_color = (0, 0, 0)
        self._last_flash_id = None
        self._contrast_toggle = 0
        self._palette_cycle_idx = 0

    def generate_color(self, dt, col_left, col_right, strobe_cut, audio_state=None, is_dual=False, vis_state=None):
        """
        Calculate target RGB for mouse logo based on audio events, strobe state, and visualizer mode.
        Returns (r, g, b) tuple of uint8 (0-255).
        """
        # 1. Solid Color Mode Override
        if vis_state and vis_state.get("solid_color_active"):
            solid_rgb = vis_state.get("solid_color", (255, 0, 0))
            col = (int(solid_rgb[0]), int(solid_rgb[1]), int(solid_rgb[2]))
            self.last_state = "SOLID COLOR"
            self.last_color = col
            return col

        now = time.perf_counter()
        m_mode = vis_state.get("mode", "") if vis_state else ""
        safe_mode = bool(vis_state and vis_state.get("safe_mode", False))
        decay_val = float(vis_state.get("decay", 16.0)) if vis_state else 16.0
        hold_kick = max(0.036, min(0.110, 0.038 + 0.67 / max(8.0, decay_val)))

        is_smooth_mode = (
            safe_mode
            or m_mode in (
                getattr(config, "MODE_SMOOTH_PULSE", "Smooth Rave Pulse"),
                "MODE_SMOOTH_PULSE",
                "Smooth Rave Pulse",
            )
        )
        is_strobe_mode = not is_smooth_mode or strobe_cut

        # 2. Check for beat detonations in audio_state & vis_state
        is_kick = bool(audio_state and (audio_state.get("is_kick", False) or audio_state.get("is_drop", False)))
        kick_int = float(vis_state.get("kick_intensity", 0.0) if vis_state else 0.0)
        is_snare = bool(audio_state and audio_state.get("is_snare", False))
        snare_int = float(vis_state.get("snare_intensity", 0.0) if vis_state else 0.0)
        is_808 = bool(audio_state and audio_state.get("is_808", False))
        is_melodic = bool(audio_state and audio_state.get("is_melodic", False))
        is_hihat = bool(audio_state and audio_state.get("is_hihat", False))
        vis_engine = str(vis_state.get("engine", "") if vis_state else "")
        is_c3_engine = (vis_engine == "colors3.0" or m_mode == "colors3.0")

        flash_id = vis_state.get("flash_id") if vis_state else None
        is_new_flash_id = (flash_id is not None and flash_id != self._last_flash_id)
        if flash_id is not None:
            self._last_flash_id = flash_id

        # Transient attack detection: trigger on hit event or rising-edge spike, ignore decaying tails
        is_kick_attack = bool(kick_int > 0.65 and kick_int > self.prev_kick_int + 0.15)
        is_snare_attack = bool(snare_int > 0.65 and snare_int > self.prev_snare_int + 0.15)
        is_chopped_off = (max(col_left) == 0 and max(col_right) == 0 and strobe_cut)
        is_burst_pulse = bool(is_new_flash_id and not is_chopped_off and (max(col_left) > 30 or max(col_right) > 30))
        kick_hit = is_kick or is_808 or (is_melodic and is_c3_engine) or is_kick_attack or (is_burst_pulse and not is_snare and not is_hihat)
        snare_hit = is_snare or is_snare_attack
        self.prev_kick_int = kick_int
        self.prev_snare_int = snare_int

        palette = vis_state.get("palette_colors", []) if vis_state else []
        valid_palette_cols = [pc for pc in palette if max(pc) > 30] if palette else []

        def _pick_beat_color(prefer_left=False, fallback=(0, 240, 255)):
            if m_mode in (getattr(config, "MODE_RED_ONLY", "[RED] Red Only"), "MODE_RED_ONLY", "[RED] Red Only"):
                return (255, 0, 0)
            if m_mode in (getattr(config, "MODE_MONOCHROME", "Monochrome Blitz"), "MODE_MONOCHROME", "Monochrome Blitz"):
                return (255, 255, 255)
            has_l = max(col_left) > 30
            has_r = max(col_right) > 30
            if has_l and has_r and col_left != col_right:
                self._contrast_toggle = 1 - self._contrast_toggle
                return col_right if self._contrast_toggle == 1 else col_left
            if prefer_left:
                if has_l:
                    return col_left
                if has_r:
                    return col_right
            else:
                if has_r:
                    return col_right
                if has_l:
                    return col_left
            if valid_palette_cols:
                idx = self._palette_cycle_idx % len(valid_palette_cols)
                self._palette_cycle_idx = (idx + 1) % len(valid_palette_cols)
                return valid_palette_cols[idx]
            return fallback

        new_flash = False

        # Kick / 808 / Drop / Melodic / Burst impact detonation: match visualizer beats with zero skipped hits
        if kick_hit:
            self.last_kick_time = now
            base_c = _pick_beat_color(prefer_left=False, fallback=(0, 240, 255))

            max_c = max(base_c) or 1
            scale = 255.0 / max_c
            self.flash_color = (
                min(255, int(round(base_c[0] * scale))),
                min(255, int(round(base_c[1] * scale))),
                min(255, int(round(base_c[2] * scale))),
            )
            self.flash_duration = hold_kick
            self.flash_timer = self.flash_duration
            self.last_state = "KICK IMPACT"
            self.last_color = self.flash_color
            new_flash = True

        # Snare / Clap accent: high-contrast secondary flash (never skipped on back-to-back transients)
        elif snare_hit:
            self.last_snare_time = now
            sec_c = _pick_beat_color(prefer_left=True, fallback=(255, 80, 220))

            max_s = max(sec_c) or 1
            scale_s = 255.0 / max_s
            self.flash_color = (
                min(255, int(round(sec_c[0] * scale_s))),
                min(255, int(round(sec_c[1] * scale_s))),
                min(255, int(round(sec_c[2] * scale_s))),
            )
            self.flash_duration = max(0.028, hold_kick * 0.78)
            self.flash_timer = self.flash_duration
            self.last_state = "SNARE ACCENT"
            self.last_color = self.flash_color
            new_flash = True

        # Hi-hat micro-tick (gated in Strobe 2.0 and Bass Only)
        is_hihat_allowed = m_mode not in (
            getattr(config, "MODE_COLORS_3_0", "colors3.0"),
            getattr(config, "MODE_STROBE_2_0", "colors2.0"),
            getattr(config, "MODE_COLORS_2_0", "colors2.0"),
            getattr(config, "MODE_BASS_ONLY", "[BASS] Bass Only"),
            "colors3.0",
            "colors2.0",
            "MODE_STROBE_2_0",
            "MODE_BASS_ONLY",
            "[BASS] Bass Only",
        )
        if not new_flash and is_hihat and is_hihat_allowed and self.flash_timer <= 0.0:
            hi_c = _pick_beat_color(prefer_left=True, fallback=(220, 245, 255))
            max_h = max(hi_c) or 1
            scale_h = 255.0 / max_h
            self.flash_color = (
                min(255, int(round(hi_c[0] * scale_h))),
                min(255, int(round(hi_c[1] * scale_h))),
                min(255, int(round(hi_c[2] * scale_h))),
            )
            self.flash_duration = max(0.022, hold_kick * 0.55)
            self.flash_timer = self.flash_duration
            self.last_state = "HIHAT PULSE"
            self.last_color = self.flash_color
            new_flash = True

        if new_flash:
            return self.flash_color

        # 3. In strobe modes: sharp zero-lag cuts to black during off-beats, paused, or decayed screen frames
        if is_strobe_mode:
            screen_finished = bool(
                vis_state is not None
                and max(col_left) == 0
                and max(col_right) == 0
                and vis_state.get("burst_remaining", 0) <= 0
                and float(vis_state.get("kick_intensity", 0.0)) <= 0.015
                and float(vis_state.get("snare_intensity", 0.0)) <= 0.015
            )
            # Chopped blackout during burst pulse off-phases or when screen already decayed black
            if (max(col_left) == 0 and max(col_right) == 0 and strobe_cut) or screen_finished:
                self.flash_timer = 0.0
                self.last_state = "OFF-BEAT BLACKOUT"
                self.last_color = (0, 0, 0)
                return (0, 0, 0)

            # In colors3.0, follow live visualizer screen RGB directly so mouse hold & fade stay 1:1 with screen & keyboard
            if is_c3_engine and (max(col_left) > 12 or max(col_right) > 12):
                active_col = col_right if max(col_right) > max(col_left) else col_left
                self.last_state = "KICK IMPACT" if self.flash_timer > 0.0 else "SCREEN SYNC"
                self.last_color = active_col
                if self.flash_timer > 0.0:
                    self.flash_timer = max(0.0, self.flash_timer - dt)
                return active_col

            if self.flash_timer > 0.0:
                self.flash_timer -= dt
                if self.flash_timer > 0.0:
                    self.last_color = self.flash_color
                    return self.flash_color
                self.flash_timer = 0.0

            # Off-beat blackout cut: mouse cuts sharply to pitch black between beats
            self.last_state = "OFF-BEAT BLACKOUT"
            self.last_color = (0, 0, 0)
            return (0, 0, 0)

        # 4. In smooth rave pulsing modes (strobe_cut=False), subtle low baseline glow (20-30%)
        self.flash_timer = 0.0
        base_col = col_right if max(col_right) > 0 else col_left
        max_c = max(base_col)
        if max_c <= 4:
            self.last_state = "OFF-BEAT BLACKOUT"
            self.last_color = (0, 0, 0)
            return (0, 0, 0)
        target_max = min(65, max(15, int(max_c * 0.28))) if max_c >= 15 else max_c
        scale = target_max / max_c
        col = (min(255, int(base_col[0] * scale)), min(255, int(base_col[1] * scale)), min(255, int(base_col[2] * scale)))
        self.last_state = "SMOOTH GLOW"
        self.last_color = col
        return col


class RazerChromaManager:
    """Synchronizes screen strobe colors with connected Razer peripherals in real time."""

    def __init__(self):
        self.enabled = True
        self.devices = []
        self.device_names = []
        self.device_count = 0
        self.active_mode = "NONE"
        self.matrix_engine = KeyboardMatrixEngine()
        self.mouse_engine = MouseLightingEngine()

        self.mouse_packet_count = 0
        self.kbd_packet_count = 0
        self.last_mouse_color = (0, 0, 0)
        self.last_mouse_state = "IDLE"

        self.color_queue = queue.Queue(maxsize=2)
        self.running = True
        self.lock = threading.Lock()
        self._hid_lock = threading.Lock()

        # Dedicated event-driven mouse strobe state (never blocked by keyboard HID matrix transfers)
        self._mouse_lock = threading.Lock()
        self._mouse_event = threading.Event()
        self._mouse_target = None
        self._mouse_reset_epoch = 0
        self._kbd_reset_epoch = 0
        self._pending_mouse_beats = {
            "is_kick": False,
            "is_808": False,
            "is_snare": False,
            "is_hihat": False,
            "is_drop": False,
            "is_melodic": False,
        }
        self._pending_mouse_beat_colors = None

        # Win32 API handles
        self.setupapi = None
        self.hid = None
        self.kernel32 = None

        if sys.platform == "win32":
            self._init_win32_api()
            self.refresh_devices()

        self.mouse_thread = threading.Thread(target=self._mouse_worker_loop, daemon=True, name="RazerMouseWorker")
        self.mouse_thread.start()

        self.worker_thread = threading.Thread(target=self._worker_loop, daemon=True, name="RazerKeyboardWorker")
        self.worker_thread.start()

    def _init_win32_api(self):
        try:
            self.setupapi = ctypes.WinDLL("setupapi", use_last_error=True)
            self.hid = ctypes.WinDLL("hid", use_last_error=True)
            self.kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

            self.kernel32.CreateFileW.restype = wintypes.HANDLE
            self.kernel32.CreateFileW.argtypes = [
                wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE
            ]
            self.kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

            self.hid.HidD_SetFeature.restype = wintypes.BOOL
            self.hid.HidD_SetFeature.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.ULONG]
            self.hid.HidD_GetFeature.restype = wintypes.BOOL
            self.hid.HidD_GetFeature.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.ULONG]
            self.hid.HidD_GetAttributes.restype = wintypes.BOOL
            self.hid.HidD_GetProductString.restype = wintypes.BOOL
            self.hid.HidD_GetProductString.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.ULONG]
        except Exception:
            pass

    def refresh_devices(self):
        """Discover all connected Razer peripherals with 91-byte control endpoints."""
        if not self.setupapi or not self.hid or not self.kernel32:
            return

        with self._hid_lock:
            with self.lock:
                old_devices = list(self.devices)
                self.devices = []
                self.device_names = []
                self.device_count = 0
                self._kbd_reset_epoch += 1
            with self._mouse_lock:
                self._mouse_reset_epoch += 1
            # Close existing handles under each device's lock so worker I/O never races CloseHandle
            for d in old_devices:
                try:
                    with getattr(d, "lock", self._hid_lock):
                        self.kernel32.CloseHandle(d.handle)
                except Exception:
                    pass

        class GUID(ctypes.Structure):
            _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD),
                        ("Data3", wintypes.WORD), ("Data4", ctypes.c_ubyte * 8)]

        class SP_DEVICE_INTERFACE_DATA(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.DWORD), ("InterfaceClassGuid", GUID),
                        ("Flags", wintypes.DWORD), ("Reserved", ctypes.c_void_p)]

        class HIDD_ATTRIBUTES(ctypes.Structure):
            _fields_ = [("Size", wintypes.ULONG), ("VendorID", wintypes.USHORT),
                        ("ProductID", wintypes.USHORT), ("VersionNumber", wintypes.USHORT)]

        class HIDP_CAPS(ctypes.Structure):
            _fields_ = ([("Usage", wintypes.USHORT), ("UsagePage", wintypes.USHORT),
                         ("InputReportByteLength", wintypes.USHORT),
                         ("OutputReportByteLength", wintypes.USHORT),
                         ("FeatureReportByteLength", wintypes.USHORT),
                         ("Reserved", wintypes.USHORT * 17)] +
                        [(f, wintypes.USHORT) for f in (
                            "NumberLinkCollectionNodes", "NumberInputButtonCaps",
                            "NumberInputValueCaps", "NumberInputDataIndices",
                            "NumberOutputButtonCaps", "NumberOutputValueCaps",
                            "NumberOutputDataIndices", "NumberFeatureButtonCaps",
                            "NumberFeatureValueCaps", "NumberFeatureDataIndices")])

        self.setupapi.SetupDiGetClassDevsW.restype = wintypes.HANDLE
        self.setupapi.SetupDiGetClassDevsW.argtypes = [ctypes.POINTER(GUID), wintypes.LPCWSTR, wintypes.HWND, wintypes.DWORD]
        self.setupapi.SetupDiEnumDeviceInterfaces.restype = wintypes.BOOL
        self.setupapi.SetupDiEnumDeviceInterfaces.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.POINTER(GUID), wintypes.DWORD, ctypes.POINTER(SP_DEVICE_INTERFACE_DATA)]
        self.setupapi.SetupDiGetDeviceInterfaceDetailW.restype = wintypes.BOOL
        self.setupapi.SetupDiGetDeviceInterfaceDetailW.argtypes = [wintypes.HANDLE, ctypes.POINTER(SP_DEVICE_INTERFACE_DATA), ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
        self.setupapi.SetupDiDestroyDeviceInfoList.argtypes = [wintypes.HANDLE]

        self.hid.HidD_GetPreparsedData.restype = wintypes.BOOL
        self.hid.HidD_GetPreparsedData.argtypes = [wintypes.HANDLE, ctypes.POINTER(ctypes.c_void_p)]
        self.hid.HidD_FreePreparsedData.argtypes = [ctypes.c_void_p]
        self.hid.HidP_GetCaps.restype = wintypes.LONG
        self.hid.HidP_GetCaps.argtypes = [ctypes.c_void_p, ctypes.POINTER(HIDP_CAPS)]

        guid = GUID()
        self.hid.HidD_GetHidGuid(ctypes.byref(guid))
        hdev = self.setupapi.SetupDiGetClassDevsW(ctypes.byref(guid), None, None, 0x12)

        cb = 8 if ctypes.sizeof(ctypes.c_void_p) == 8 else 6
        idx = 0
        iface = SP_DEVICE_INTERFACE_DATA()
        iface.cbSize = ctypes.sizeof(SP_DEVICE_INTERFACE_DATA)
        found = []

        while self.setupapi.SetupDiEnumDeviceInterfaces(hdev, None, ctypes.byref(guid), idx, ctypes.byref(iface)):
            idx += 1
            req = wintypes.DWORD(0)
            self.setupapi.SetupDiGetDeviceInterfaceDetailW(hdev, ctypes.byref(iface), None, 0, ctypes.byref(req), None)
            if not req.value:
                continue
            buf = ctypes.create_string_buffer(req.value)
            ctypes.cast(buf, ctypes.POINTER(wintypes.DWORD))[0] = cb
            if not self.setupapi.SetupDiGetDeviceInterfaceDetailW(hdev, ctypes.byref(iface), buf, req.value, None, None):
                continue
            path = ctypes.wstring_at(ctypes.addressof(buf) + 4)

            # Open with 0 access and share R/W to bypass exclusive keyboard/mouse lock
            h = self.kernel32.CreateFileW(path, 0, 3, None, 3, 0, None)
            if h in (None, 0, -1, 0xFFFFFFFF, ctypes.c_void_p(-1).value):
                continue

            try:
                attrs = HIDD_ATTRIBUTES()
                attrs.Size = ctypes.sizeof(HIDD_ATTRIBUTES)
                if not self.hid.HidD_GetAttributes(h, ctypes.byref(attrs)) or attrs.VendorID != RAZER_VID:
                    self.kernel32.CloseHandle(h)
                    continue

                feat_len = 0
                pp = ctypes.c_void_p()
                if self.hid.HidD_GetPreparsedData(h, ctypes.byref(pp)):
                    caps = HIDP_CAPS()
                    if self.hid.HidP_GetCaps(pp, ctypes.byref(caps)) == 0x00110000:
                        feat_len = caps.FeatureReportByteLength
                    self.hid.HidD_FreePreparsedData(pp)

                # Razer Chroma Control collection is exactly 91 bytes
                if feat_len == CONTROL_FEATURE_LEN:
                    # Query USB Product String
                    prod_buf = ctypes.create_unicode_buffer(128)
                    self.hid.HidD_GetProductString(h, prod_buf, 256)
                    p_name = prod_buf.value.strip() or f"Razer Device (0x{attrs.ProductID:04X})"

                    # Classify device type with explicit PID lookup for Razer Viper and Chroma mice
                    lower_name = p_name.lower()
                    if (attrs.ProductID in RAZER_MOUSE_PIDS) or any(k in lower_name for k in ("mouse", "viper", "deathadder", "basilisk", "naga", "cobra", "mamba")):
                        dev_type = "mouse"
                    elif any(k in lower_name for k in ("keyboard", "ornata", "blackwidow", "huntsman", "cynosa", "deathstalker")):
                        dev_type = "keyboard"
                    elif any(k in lower_name for k in ("firefly", "goliathus", "mat", "pad")):
                        dev_type = "mousepad"
                    elif any(k in lower_name for k in ("headset", "kraken", "blackshark", "nommo")):
                        dev_type = "headset"
                    else:
                        dev_type = "peripheral"

                    dev_obj = RazerDevice(p_name, dev_type, path, attrs.ProductID, h)
                    if dev_type == "mouse":
                        dev_obj.led_id = 0x04  # LOGO_LED (0x04) is primary mouse chassis illumination
                        if attrs.ProductID == 0x0078:
                            # Razer Viper (Wired): single chassis logo LED zone
                            dev_obj.has_scroll_wheel = False
                    found.append(dev_obj)
                else:
                    self.kernel32.CloseHandle(h)

            except Exception:
                try:
                    self.kernel32.CloseHandle(h)
                except Exception:
                    pass

        self.setupapi.SetupDiDestroyDeviceInfoList(hdev)

        with self.lock:
            self.devices = found
            self.device_names = [d.name for d in found]
            self.device_count = len(found)
            if self.devices:
                self.active_mode = "DIRECT_HID"
            else:
                self.active_mode = "NONE"

        if self.devices:
            self._configure_devices()

    def _configure_devices(self):
        """Set all Razer devices to Normal/Driver mode, maximum hardware brightness, and initial blackout."""
        with self._mouse_lock:
            self._mouse_reset_epoch += 1
        with self.lock:
            self._kbd_reset_epoch += 1
        if not self.hid:
            return
        # Switch all mice & keyboards to Normal Mode (0x00, 0x00) for clean hardware LED & media control
        rep_kbd_mode = _create_razer_report(0x00, 0x04, 0x02, [0x00, 0x00], txn=0x3F)
        buf_kbd_mode = bytearray(91); buf_kbd_mode[1:] = rep_kbd_mode
        cbuf_kbd_mode = (ctypes.c_char * 91).from_buffer(buf_kbd_mode)

        rep_mouse_mode = _create_razer_report(0x00, 0x04, 0x02, [0x00, 0x00], txn=0xFF)
        buf_mouse_mode = bytearray(91); buf_mouse_mode[1:] = rep_mouse_mode
        cbuf_mouse_mode = (ctypes.c_char * 91).from_buffer(buf_mouse_mode)

        # 2. Maximum Brightness:
        # Keyboard backlight brightness (0x0F, 0x04, 0x03) with txn 0x1F (BACKLIGHT_LED = 0x05)
        rep_kbd_bright = _create_razer_report(0x0F, 0x04, 0x03, [0x01, 0x05, 0xFF], txn=0x1F)
        buf_kbd_bright = bytearray(91); buf_kbd_bright[1:] = rep_kbd_bright
        cbuf_kbd_bright = (ctypes.c_char * 91).from_buffer(buf_kbd_bright)

        # Legacy brightness fallback
        rep_leg_bright = _create_razer_report(0x03, 0x03, 0x03, [0x00, 0x00, 0xFF], txn=0x3F)
        buf_leg_bright = bytearray(91); buf_leg_bright[1:] = rep_leg_bright
        cbuf_leg_bright = (ctypes.c_char * 91).from_buffer(buf_leg_bright)

        # 3. Initial Keyboard Blackout: true EFFECT_NONE (0x0F, 0x02, 0x06) with NO_SAVE
        rep_black_kbd = _create_razer_report(0x0F, 0x02, 0x06, [0x00, 0x05, 0x00, 0x00, 0x00, 0x00], txn=0x1F)
        buf_black_kbd = bytearray(91); buf_black_kbd[1:] = rep_black_kbd
        cbuf_black_kbd = (ctypes.c_char * 91).from_buffer(buf_black_kbd)

        with self.lock:
            devs = list(self.devices)

        for dev in devs:
            d_lock = getattr(dev, "lock", self._hid_lock)
            try:
                if dev.device_type == "keyboard":
                    with d_lock:
                        self.hid.HidD_SetFeature(dev.handle, cbuf_kbd_mode, 91)
                        self.hid.HidD_SetFeature(dev.handle, cbuf_kbd_bright, 91)
                        self.hid.HidD_SetFeature(dev.handle, cbuf_black_kbd, 91)
                elif dev.device_type == "mouse":
                    m_txn = getattr(dev, "txn_id", 0x3F)
                    led_id = getattr(dev, "led_id", 0x04)
                    buf_m = bytearray(91)
                    cbuf_m = (ctypes.c_char * 91).from_buffer(buf_m)
                    with d_lock:
                        self.hid.HidD_SetFeature(dev.handle, cbuf_mouse_mode, 91)
                        time.sleep(0.002)
                        for var_s in (0x00, 0x01):
                            buf_m[1:] = _create_razer_report(0x0F, 0x04, 0x03, [var_s, led_id, 0xFF], txn=m_txn)
                            self.hid.HidD_SetFeature(dev.handle, cbuf_m, 91)
                            time.sleep(0.002)
                        # Clear custom matrix framebuffer & cut LED via EFFECT_NONE (VARSTORE=0x01)
                        buf_m[1:] = _create_razer_report(0x0F, 0x03, 0x47, [0x00, 0x00, 0x00, 0x00, 0x00, 0, 0, 0], txn=m_txn)
                        self.hid.HidD_SetFeature(dev.handle, cbuf_m, 91)
                        time.sleep(0.002)
                        buf_m[1:] = _create_razer_report(0x0F, 0x02, 0x06, [0x01, led_id, 0x00, 0x00, 0x00, 0x00], txn=m_txn)
                        self.hid.HidD_SetFeature(dev.handle, cbuf_m, 91)

                    if dev.pid == 0x0078:
                        dev.has_scroll_wheel = False
                        dev.supports_custom_frame = True
                    elif getattr(dev, "has_scroll_wheel", False):
                        with d_lock:
                            time.sleep(0.002)
                            buf_m[1:] = _create_razer_report(0x0F, 0x04, 0x03, [0x01, 0x01, 0xFF], txn=m_txn)
                            self.hid.HidD_SetFeature(dev.handle, cbuf_m, 91)
                            time.sleep(0.002)
                            buf_m[1:] = _create_razer_report(0x0F, 0x02, 0x06, [0x01, 0x01, 0x00, 0x00, 0x00, 0x00], txn=m_txn)
                            self.hid.HidD_SetFeature(dev.handle, cbuf_m, 91)
                    else:
                        # Probe if mouse supports scroll wheel LED
                        buf_sw = bytearray(91)
                        buf_sw[1:] = _create_razer_report(0x0F, 0x02, 0x06, [0x01, 0x01, 0x00, 0x00, 0x00, 0x00], txn=m_txn)
                        with d_lock:
                            time.sleep(0.002)
                            if self.hid.HidD_SetFeature(dev.handle, (ctypes.c_char * 91).from_buffer(buf_sw), 91):
                                time.sleep(0.003)
                                rbuf = bytearray(91)
                                if self.hid.HidD_GetFeature(dev.handle, (ctypes.c_char * 91).from_buffer(rbuf), 91):
                                    dev.has_scroll_wheel = (rbuf[1] == 0x02)
                else:
                    with d_lock:
                        self.hid.HidD_SetFeature(dev.handle, cbuf_leg_bright, 91)
                        self.hid.HidD_SetFeature(dev.handle, cbuf_kbd_bright, 91)
                        self.hid.HidD_SetFeature(dev.handle, cbuf_black_kbd, 91)
            except Exception:
                pass

    def _boost_peripheral_color(self, rgb, strobe_cut=False):
        """Color booster for physical Razer RGB LEDs during smooth rave modes."""
        r, g, b = rgb
        max_c = max(r, g, b)
        if max_c <= 8:
            return (0, 0, 0)
        if max_c < 18:
            target_max = int(max_c * (60.0 / 18.0))
        else:
            norm = max_c / 255.0
            target_max = 60 + int(norm * 195)
        scale = target_max / max(1, max_c)
        return (min(255, int(r * scale)), min(255, int(g * scale)), min(255, int(b * scale)))

    def set_colors(self, rgb_left, rgb_right=None, strobe_cut=True, audio_state=None, is_dual=False, visualizer=None):
        """Push target colors, audio spectrum, and beat dynamics to Razer hardware (non-blocking)."""
        if not self.enabled or not self.devices:
            return

        c_left = tuple(max(0, min(255, int(v))) for v in rgb_left[:3])
        c_right = tuple(max(0, min(255, int(v))) for v in (rgb_right or rgb_left)[:3])

        vis_state = None
        if visualizer:
            vis_state = {
                "kick_intensity": getattr(visualizer, "kick_intensity", 0.0),
                "snare_intensity": getattr(visualizer, "snare_intensity", 0.0),
                "strobe_alpha": float(getattr(visualizer, "last_eff_intensity_0", 0.0)),
                "decay": float(getattr(visualizer, "decay_rate", 16.0)),
                "palette_colors": list(getattr(visualizer, "palette_colors", [])),
                "secondary_color": tuple(int(c) for c in getattr(visualizer, "secondary_color", (255, 60, 200))[:3]),
                "solid_color_active": getattr(visualizer, "solid_color_active", False),
                "solid_color": getattr(visualizer, "solid_color", (255, 0, 0)),
                "overdrive_mode": getattr(visualizer, "overdrive_mode", False),
                "safe_mode": getattr(visualizer, "safe_mode", False),
                "mode": getattr(visualizer, "mode", ""),
                "engine": visualizer.get_active_engine_name() if hasattr(visualizer, "get_active_engine_name") else getattr(visualizer, "engine_name", ""),
                "flash_id": getattr(visualizer, "peripheral_flash_id", None),
                "burst_remaining": getattr(visualizer, "burst_remaining", 0),
                "burst_is_on": getattr(visualizer, "burst_is_on", True),
                "is_audio_silent": getattr(visualizer, "is_audio_silent", False),
                "is_paused": getattr(visualizer, "is_paused", False),
            }

        # Dispatch directly to dedicated mouse strobe worker with latched beat accumulation
        # so rapid 165Hz frames or slow keyboard HID writes never drop mouse beat triggers.
        with self._mouse_lock:
            has_beat_flag = False
            if audio_state:
                if audio_state.get("is_kick", False):
                    self._pending_mouse_beats["is_kick"] = True
                    has_beat_flag = True
                if audio_state.get("is_808", False):
                    self._pending_mouse_beats["is_808"] = True
                    has_beat_flag = True
                if audio_state.get("is_snare", False):
                    self._pending_mouse_beats["is_snare"] = True
                    has_beat_flag = True
                if audio_state.get("is_hihat", False):
                    self._pending_mouse_beats["is_hihat"] = True
                    has_beat_flag = True
                if audio_state.get("is_drop", False):
                    self._pending_mouse_beats["is_drop"] = True
                    has_beat_flag = True
                if audio_state.get("is_melodic", False):
                    self._pending_mouse_beats["is_melodic"] = True
                    has_beat_flag = True
            if has_beat_flag and (max(c_left) > 30 or max(c_right) > 30):
                self._pending_mouse_beat_colors = (c_left, c_right)
            self._mouse_target = (c_left, c_right, strobe_cut, is_dual, vis_state)
            self._mouse_event.set()

        # Drain any backlog so the keyboard queue only ever holds the newest frame (zero latency)
        try:
            while not self.color_queue.empty():
                self.color_queue.get_nowait()
        except Exception:
            pass

        try:
            self.color_queue.put_nowait((c_left, c_right, strobe_cut, audio_state, is_dual, vis_state))
        except Exception:
            pass

    def _mouse_worker_loop(self):
        """Dedicated zero-lag mouse strobe worker decoupled from keyboard matrix USB transfers."""
        last_sent_mouse_color = None
        last_refresh_time = time.time()
        last_loop_time = time.perf_counter()
        last_hid_write_time = 0.0
        was_mouse_blackout = False
        seen_mouse_epoch = self._mouse_reset_epoch

        # Pre-allocate mouse static blackout command (0x0F, 0x02, 0x09) on LOGO (0x04) with NOSTORE (0x00)
        buf_mouse_static_black = bytearray(91)
        buf_mouse_static_black[1:] = _create_razer_report(0x0F, 0x02, 0x09, [0x00, 0x04, 0x01, 0x00, 0x00, 0x01, 0, 0, 0], txn=0x3F)
        cbuf_mouse_static_black = (ctypes.c_char * 91).from_buffer(buf_mouse_static_black)

        # Pre-allocate mouse scroll wheel static blackout command (0x0F, 0x02, 0x09) on SCROLL (0x01) with NOSTORE (0x00)
        buf_sw_static_black = bytearray(91)
        buf_sw_static_black[1:] = _create_razer_report(0x0F, 0x02, 0x09, [0x00, 0x01, 0x01, 0x00, 0x00, 0x01, 0, 0, 0], txn=0x3F)
        cbuf_sw_static_black = (ctypes.c_char * 91).from_buffer(buf_sw_static_black)

        buf_mouse_logo = bytearray(91)
        cbuf_mouse_logo = (ctypes.c_char * 91).from_buffer(buf_mouse_logo)

        buf_sw = bytearray(91)
        cbuf_sw = (ctypes.c_char * 91).from_buffer(buf_sw)

        def _pace_mouse_hid():
            elapsed_hid = time.perf_counter() - last_hid_write_time
            if elapsed_hid < 0.00055:
                _spin_wait(0.00055 - elapsed_hid)

        while self.running:
            # Wait for next frame or until active flash timer expires so blackout cuts are deterministic
            flash_rem = getattr(self.mouse_engine, "flash_timer", 0.0)
            if flash_rem > 0.0:
                wait_timeout = max(0.001, min(0.006, flash_rem))
            else:
                wait_timeout = 0.012

            woke = self._mouse_event.wait(timeout=wait_timeout)

            now_perf = time.perf_counter()
            dt = max(0.001, min(0.05, now_perf - last_loop_time))
            last_loop_time = now_perf

            with self._mouse_lock:
                self._mouse_event.clear()
                if seen_mouse_epoch != self._mouse_reset_epoch:
                    seen_mouse_epoch = self._mouse_reset_epoch
                    last_sent_mouse_color = None
                    was_mouse_blackout = False
                target = self._mouse_target
                pending_beats = dict(self._pending_mouse_beats)
                for k in self._pending_mouse_beats:
                    self._pending_mouse_beats[k] = False
                latched_beat_cols = self._pending_mouse_beat_colors
                self._pending_mouse_beat_colors = None

            if not self.running:
                break

            with self.lock:
                mouse_devs = [d for d in self.devices if d.device_type == "mouse"]

            if not mouse_devs or not self.enabled or not self.hid:
                continue

            if target is None:
                continue

            has_pending_beat = any(pending_beats.values())
            c_left, c_right, strobe_cut, is_dual, vis_state = target

            if has_pending_beat and latched_beat_cols is not None and max(c_left) <= 30 and max(c_right) <= 30:
                c_left, c_right = latched_beat_cols

            if strobe_cut:
                b_left, b_right = c_left, c_right
            else:
                b_left = self._boost_peripheral_color(c_left, strobe_cut=False)
                b_right = self._boost_peripheral_color(c_right, strobe_cut=False)

            eff_audio = dict(pending_beats) if has_pending_beat else None

            m_col = self.mouse_engine.generate_color(
                dt, b_left, b_right, strobe_cut, audio_state=eff_audio, is_dual=is_dual, vis_state=vis_state
            )

            now_t = time.time()
            is_mouse_blackout = (max(m_col) == 0)
            if is_mouse_blackout:
                if (not was_mouse_blackout) or (now_t - last_refresh_time >= 1.5):
                    _pace_mouse_hid()
                    sent_any = False
                    for dev in mouse_devs:
                        try:
                            led_id = getattr(dev, "led_id", 0x04)
                            m_txn = getattr(dev, "txn_id", 0x3F)
                            use_custom = getattr(dev, "supports_custom_frame", False)
                            with getattr(dev, "lock", self._hid_lock):
                                if not self.running or not self.enabled:
                                    break
                                if use_custom:
                                    buf_mouse_logo[1:] = _create_razer_report(0x0F, 0x03, 0x47, [0x00, 0x00, 0x00, 0x00, 0x00, 0, 0, 0], txn=m_txn)
                                    if self.hid.HidD_SetFeature(dev.handle, cbuf_mouse_logo, 91):
                                        self.mouse_packet_count += 1
                                        sent_any = True
                                    _spin_wait(0.00055)
                                    if not self.running or not self.enabled:
                                        break
                                    buf_sw[1:] = _create_razer_report(0x0F, 0x02, 0x0C, [0x00, 0x00, 0x08], txn=m_txn)
                                    self.hid.HidD_SetFeature(dev.handle, cbuf_sw, 91)
                                    _spin_wait(0.00055)
                                    if not self.running or not self.enabled:
                                        break
                                # Also send true hardware EFFECT_NONE (0x00) with VARSTORE (0x01) so logo cuts physically black
                                buf_mouse_static_black[1:] = _create_razer_report(0x0F, 0x02, 0x06, [0x01, led_id, 0x00, 0x00, 0x00, 0x00], txn=m_txn)
                                if self.hid.HidD_SetFeature(dev.handle, cbuf_mouse_static_black, 91):
                                    self.mouse_packet_count += 1
                                    sent_any = True
                                last_hid_write_time = time.perf_counter()
                                if getattr(dev, "has_scroll_wheel", False):
                                    _spin_wait(0.0008)
                                    if not self.running or not self.enabled:
                                        break
                                    buf_sw_static_black[1:] = _create_razer_report(0x0F, 0x02, 0x06, [0x01, 0x01, 0x00, 0x00, 0x00, 0x00], txn=m_txn)
                                    if self.hid.HidD_SetFeature(dev.handle, cbuf_sw_static_black, 91):
                                        self.mouse_packet_count += 1
                                        sent_any = True
                                    last_hid_write_time = time.perf_counter()
                        except Exception:
                            pass
                    if sent_any or (not self.enabled) or (not self.running):
                        was_mouse_blackout = True
                        last_sent_mouse_color = (0, 0, 0)
                        self.last_mouse_color = (0, 0, 0)
                        self.last_mouse_state = "OFF-BEAT BLACKOUT"
                        last_refresh_time = now_t
            else:
                was_mouse_blackout = False
                if m_col != last_sent_mouse_color:
                    _pace_mouse_hid()
                    sent_any = False
                    for dev in mouse_devs:
                        try:
                            led_id = getattr(dev, "led_id", 0x04)
                            m_txn = getattr(dev, "txn_id", 0x3F)
                            use_custom = getattr(dev, "supports_custom_frame", False)
                            with getattr(dev, "lock", self._hid_lock):
                                if not self.running or not self.enabled:
                                    break
                                if use_custom:
                                    # Zero-fade Chroma Custom Matrix Frame (same architecture as keyboard) + Draw Frame
                                    buf_mouse_logo[1:] = _create_razer_report(0x0F, 0x03, 0x47, [0x00, 0x00, 0x00, 0x00, 0x00, m_col[0], m_col[1], m_col[2]], txn=m_txn)
                                    if self.hid.HidD_SetFeature(dev.handle, cbuf_mouse_logo, 91):
                                        self.mouse_packet_count += 1
                                        sent_any = True
                                    _spin_wait(0.00055)
                                    if not self.running or not self.enabled:
                                        break
                                    buf_sw[1:] = _create_razer_report(0x0F, 0x02, 0x0C, [0x00, 0x00, 0x08], txn=m_txn)
                                    if self.hid.HidD_SetFeature(dev.handle, cbuf_sw, 91):
                                        self.mouse_packet_count += 1
                                        sent_any = True
                                else:
                                    buf_mouse_logo[1:] = _create_razer_report(0x0F, 0x02, 0x09, [0x01, led_id, 0x01, 0x00, 0x00, 0x01, m_col[0], m_col[1], m_col[2]], txn=m_txn)
                                    if self.hid.HidD_SetFeature(dev.handle, cbuf_mouse_logo, 91):
                                        self.mouse_packet_count += 1
                                        sent_any = True
                                last_hid_write_time = time.perf_counter()
                                if getattr(dev, "has_scroll_wheel", False):
                                    _spin_wait(0.0008)
                                    if not self.running or not self.enabled:
                                        break
                                    buf_sw[1:] = _create_razer_report(0x0F, 0x02, 0x09, [0x01, 0x01, 0x01, 0x00, 0x00, 0x01, m_col[0], m_col[1], m_col[2]], txn=m_txn)
                                    if self.hid.HidD_SetFeature(dev.handle, cbuf_sw, 91):
                                        self.mouse_packet_count += 1
                                        sent_any = True
                                    last_hid_write_time = time.perf_counter()
                        except Exception:
                            pass
                    if sent_any:
                        last_sent_mouse_color = m_col
                        self.last_mouse_color = m_col
                        self.last_mouse_state = getattr(self.mouse_engine, "last_state", "FLASH")
                        last_refresh_time = now_t

    def _worker_loop(self):
        """Asynchronous worker loop sending 91-byte USB HID feature reports for keyboards and auxiliary peripherals."""
        last_sent_row_bytes = [None] * 6
        last_refresh_time = time.time()
        last_loop_time = time.perf_counter()
        was_kbd_blackout = False
        seen_kbd_epoch = self._kbd_reset_epoch

        # Pre-allocate static draw frame command for keyboard matrix (0x0F, 0x02, 0x0C, effect=0x08)
        buf_draw = bytearray(91)
        draw_args = bytearray(12)
        draw_args[2] = 0x08  # Draw LED Matrix Frame
        buf_draw[1:] = _create_razer_report(0x0F, 0x02, 0x0C, draw_args, txn=0x1F)
        cbuf_draw = (ctypes.c_char * 91).from_buffer(buf_draw)

        # Pre-allocate blackout buffers using true EFFECT_NONE (0x0F, 0x02, 0x06) with NO_SAVE (0x00)
        buf_kbd_off = bytearray(91)
        buf_kbd_off[1:] = _create_razer_report(0x0F, 0x02, 0x06, [0x00, 0x05, 0x00, 0x00, 0x00, 0x00], txn=0x1F)
        cbuf_kbd_off = (ctypes.c_char * 91).from_buffer(buf_kbd_off)

        # Pre-allocate 6 matrix row buffers with zero runtime memory allocations
        row_bufs = []
        cbuf_rows = []
        for r in range(6):
            buf = bytearray(91)
            buf[1] = 0
            buf[2] = 0x1F
            buf[6] = 0x47
            buf[7] = 0x0F
            buf[8] = 0x03
            buf[11] = r
            buf[12] = 0
            buf[13] = 21
            row_bufs.append(buf)
            cbuf_rows.append((ctypes.c_char * 91).from_buffer(buf))

        while self.running:
            now_perf = time.perf_counter()
            dt = max(0.001, min(0.05, now_perf - last_loop_time))
            last_loop_time = now_perf

            try:
                item = self.color_queue.get(timeout=0.010)
                while not self.color_queue.empty():
                    item = self.color_queue.get_nowait()
            except queue.Empty:
                # Periodic keep-alive refresh during prolonged blackout (every 1.5s)
                now_t = time.time()
                if (now_t - last_refresh_time >= 1.5) and was_kbd_blackout:
                    last_refresh_time = now_t
                    with self.lock:
                        devs = list(self.devices)
                    for dev in devs:
                        try:
                            if dev.device_type == "keyboard":
                                with getattr(dev, "lock", self._hid_lock):
                                    if not self.running:
                                        break
                                    self.hid.HidD_SetFeature(dev.handle, cbuf_kbd_off, 91)
                        except Exception:
                            pass
                continue

            last_refresh_time = time.time()
            if len(item) == 6:
                c_left, c_right, strobe_cut, audio_state, is_dual, vis_state = item
            else:
                c_left, c_right, strobe_cut = item[:3]
                audio_state, is_dual, vis_state = None, False, None

            is_c3_vis = bool(vis_state and (vis_state.get("engine") == "colors3.0" or vis_state.get("mode") == "colors3.0"))
            if strobe_cut or is_c3_vis:
                b_left, b_right = c_left, c_right
            else:
                # Smooth rave pulsing mode (Safe Mode or Smooth Rave Pulse)
                b_left = self._boost_peripheral_color(c_left, strobe_cut=False)
                b_right = self._boost_peripheral_color(c_right, strobe_cut=False)

            with self.lock:
                if seen_kbd_epoch != self._kbd_reset_epoch:
                    seen_kbd_epoch = self._kbd_reset_epoch
                    last_sent_row_bytes = [None] * 6
                    was_kbd_blackout = False
                devs = list(self.devices)

            if not devs or not self.enabled or not self.hid:
                continue

            is_kbd_blackout = (max(b_left) == 0 and max(b_right) == 0)

            # 1. Update Keyboard Matrix (Per-key / per-row dynamic lighting)
            has_keyboard = any(d.device_type == "keyboard" for d in devs)
            if has_keyboard:
                matrix, is_kbd_blackout = self.matrix_engine.generate_matrix(
                    dt, b_left, b_right, strobe_cut, audio_state=audio_state, is_dual=is_dual, vis_state=vis_state
                )

                for dev in devs:
                    if dev.device_type != "keyboard":
                        continue
                    d_lock = getattr(dev, "lock", self._hid_lock)
                    try:
                        if is_kbd_blackout:
                            if not was_kbd_blackout:
                                with d_lock:
                                    if not self.running or not self.enabled:
                                        break
                                    # Wait >=1.2ms after prior frame so Ornata V2 USB controller never drops EFFECT_NONE as BUSY
                                    _spin_wait(0.0012)
                                    self.hid.HidD_SetFeature(dev.handle, cbuf_kbd_off, 91)
                                    _spin_wait(0.0008)
                                was_kbd_blackout = True
                                last_sent_row_bytes = [None] * 6
                        else:
                            was_kbd_blackout = False
                            changed_rows = []
                            for r in range(6):
                                r_bytes = matrix[r].tobytes()
                                if r_bytes != last_sent_row_bytes[r]:
                                    buf_r = row_bufs[r]
                                    buf_r[14:80] = r_bytes
                                    crc = 0
                                    for i in range(3, 89):
                                        crc ^= buf_r[i]
                                    buf_r[89] = crc
                                    changed_rows.append((r, r_bytes))
                            if changed_rows:
                                with d_lock:
                                    for r, r_bytes in changed_rows:
                                        if not self.running or not self.enabled:
                                            break
                                        self.hid.HidD_SetFeature(dev.handle, cbuf_rows[r], 91)
                                        last_sent_row_bytes[r] = r_bytes
                                        self.kbd_packet_count += 1
                                        _spin_wait(0.00075)
                                    if self.running and self.enabled:
                                        self.hid.HidD_SetFeature(dev.handle, cbuf_draw, 91)
                                        self.kbd_packet_count += 1
                                        _spin_wait(0.0014)
                    except Exception:
                        pass

            # 2. Update Other Peripherals (Mousepads / Headsets)
            for dev in devs:
                if dev.device_type in ("keyboard", "mouse"):
                    continue
                d_lock = getattr(dev, "lock", self._hid_lock)
                try:
                    if is_kbd_blackout:
                        with d_lock:
                            if not self.running or not self.enabled:
                                break
                            self.hid.HidD_SetFeature(dev.handle, cbuf_kbd_off, 91)
                    else:
                        args_gen = bytearray([0x01, getattr(dev, "led_id", 0x05), 0x01, 0x00, 0x00, 0x01, b_left[0], b_left[1], b_left[2]])
                        rep_gen = _create_razer_report(0x0F, 0x02, 0x09, args_gen, txn=0x3F)
                        buf_gen = bytearray(91); buf_gen[1:] = rep_gen
                        with d_lock:
                            if not self.running or not self.enabled:
                                break
                            self.hid.HidD_SetFeature(dev.handle, (ctypes.c_char * 91).from_buffer(buf_gen), 91)
                except Exception:
                    pass

    def toggle_enabled(self):
        """Toggle Razer hardware lighting on/off."""
        self.enabled = not self.enabled
        with self._mouse_lock:
            self._mouse_reset_epoch += 1
            if not self.enabled:
                for k in self._pending_mouse_beats:
                    self._pending_mouse_beats[k] = False
                self._pending_mouse_beat_colors = None
        with self.lock:
            self._kbd_reset_epoch += 1
            devs = list(self.devices)

        if self.enabled:
            self._configure_devices()
            self._mouse_event.set()
        else:
            # Turn LEDs off immediately across all devices (blackout)
            self.mouse_engine.flash_timer = 0.0
            self.last_mouse_color = (0, 0, 0)
            self.last_mouse_state = "DISABLED"
            if self.hid:
                for d in devs:
                    try:
                        m_txn = getattr(d, "txn_id", 0x1F if d.device_type == "keyboard" else 0x3F)
                        txn_off = 0x1F if d.device_type == "keyboard" else m_txn
                        rep_sblack = _create_razer_report(0x0F, 0x02, 0x06, [0x01 if d.device_type == "mouse" else 0x00, getattr(d, 'led_id', 0x04), 0x00, 0x00, 0x00, 0x00], txn=txn_off)
                        buf_sblack = bytearray(91); buf_sblack[1:] = rep_sblack
                        with getattr(d, "lock", self._hid_lock):
                            if d.device_type == "mouse":
                                time.sleep(0.002)
                            self.hid.HidD_SetFeature(d.handle, (ctypes.c_char * 91).from_buffer(buf_sblack), 91)
                            if d.device_type == "mouse" and getattr(d, "has_scroll_wheel", False):
                                time.sleep(0.002)
                                rep_sw_off = _create_razer_report(0x0F, 0x02, 0x06, [0x01, 0x01, 0x00, 0x00, 0x00, 0x00], txn=txn_off)
                                buf_sw_off = bytearray(91); buf_sw_off[1:] = rep_sw_off
                                self.hid.HidD_SetFeature(d.handle, (ctypes.c_char * 91).from_buffer(buf_sw_off), 91)
                    except Exception:
                        pass
        return self.enabled

    def get_mouse_telemetry(self):
        """Return dict of live mouse status and HID metrics for Console and HUD."""
        with self.lock:
            mouse_dev = next((d for d in self.devices if d.device_type == "mouse"), None)
            kbd_dev = next((d for d in self.devices if d.device_type == "keyboard"), None)
        return {
            "connected": mouse_dev is not None,
            "name": mouse_dev.name if mouse_dev else "None",
            "pid": mouse_dev.pid if mouse_dev else 0,
            "led_id": mouse_dev.led_id if mouse_dev else 0x04,
            "enabled": self.enabled,
            "color": getattr(self, "last_mouse_color", (0, 0, 0)),
            "state": getattr(self, "last_mouse_state", "IDLE"),
            "packets": getattr(self, "mouse_packet_count", 0),
            "kbd_name": kbd_dev.name if kbd_dev else "None",
            "kbd_packets": getattr(self, "kbd_packet_count", 0),
        }

    def stop(self):
        """Gracefully release hardware handles and stop worker threads."""
        self.running = False
        self._mouse_event.set()
        try:
            if hasattr(self, "mouse_thread") and self.mouse_thread.is_alive():
                self.mouse_thread.join(timeout=0.2)
            if hasattr(self, "worker_thread") and self.worker_thread.is_alive():
                self.worker_thread.join(timeout=0.2)
        except Exception:
            pass

        with self._hid_lock:
            with self.lock:
                old_devices = list(self.devices)
                self.devices = []
                self.device_count = 0
            for d in old_devices:
                try:
                    with getattr(d, "lock", self._hid_lock):
                        if self.hid:
                            # Turn off LEDs cleanly with EFFECT_NONE and restore Normal Mode
                            m_txn = getattr(d, "txn_id", 0x1F if d.device_type == "keyboard" else 0x3F)
                            txn_off = 0x1F if d.device_type == "keyboard" else m_txn
                            var_off = 0x01 if d.device_type == "mouse" else 0x00
                            rep_off = _create_razer_report(0x0F, 0x02, 0x06, [var_off, getattr(d, 'led_id', 0x04), 0x00, 0x00, 0x00, 0x00], txn=txn_off)
                            buf_off = bytearray(91); buf_off[1:] = rep_off
                            if d.device_type == "mouse":
                                time.sleep(0.004)
                            self.hid.HidD_SetFeature(d.handle, (ctypes.c_char * 91).from_buffer(buf_off), 91)

                            if d.device_type == "mouse" and getattr(d, "has_scroll_wheel", False):
                                time.sleep(0.002)
                                rep_sw_off = _create_razer_report(0x0F, 0x02, 0x06, [0x01, 0x01, 0x00, 0x00, 0x00, 0x00], txn=txn_off)
                                buf_sw_off = bytearray(91); buf_sw_off[1:] = rep_sw_off
                                self.hid.HidD_SetFeature(d.handle, (ctypes.c_char * 91).from_buffer(buf_sw_off), 91)

                            # Restore hardware Normal Mode (0x00) for media keys / onboard state
                            txn_mode = 0x3F if d.device_type == "keyboard" else m_txn
                            rep_mode = _create_razer_report(0x00, 0x04, 0x02, [0x00, 0x00], txn=txn_mode)
                            buf_mode = bytearray(91); buf_mode[1:] = rep_mode
                            if d.device_type == "mouse":
                                time.sleep(0.004)
                            self.hid.HidD_SetFeature(d.handle, (ctypes.c_char * 91).from_buffer(buf_mode), 91)
                        if self.kernel32:
                            self.kernel32.CloseHandle(d.handle)
                except Exception:
                    pass
