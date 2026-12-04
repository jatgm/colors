"""
Lenovo Legion Gaming Desktop RGB Synchronization.
Supports Lenovo Legion PCs (e.g. Legion T5 28IMB05 / T550, T730, T530, T750, etc.)
equipped with ITE 8297 / IT8233 USB RGB controllers (VID 0x17EF / 0x048D, PID 0xC955 / 0x8297)
via direct Win32 USB HID Feature Reports (zero external dependencies).

Unified Dual-Protocol Architecture:
1. Native Lenovo Vantage Desktop Protocol (VID 0x17EF):
   - Zone 0x01: Front Legion "Y" Logo (Monochromatic Blue)
   - Zone 0x02: Front Bezel / Accents (Monochromatic Blue)
   - Zone 0x10: Front Bezel Accent / Logo (Alternate address)
   - Zone 0x11: Rear Exhaust Fan (Secondary RGB / Monochromatic)
   - Zone 0x12: CPU Cooler Fan / ARGB Header (Primary RGB)
   - Zone 0x13: Front Upper Intake Fan (Primary RGB / Monochromatic)
   - Zone 0x14: Front Lower Intake Fan (Secondary RGB / Monochromatic)
   - T550 Apply Mask:   [0xCC, 0x28, 0x0F] (Zones 0x10..0x13)
   - Primary Apply:     [0xCC, 0x28, 0x0F]
   - Secondary Apply:   [0xCC, 0x2D, 0x07]

2. Native Lenovo Vantage ACPI / WMI Protocol (DT550 Front Logo & Main Case Bezel):
   - root\\wmi:LENOVO_GAMEZONE_DATA.SetLED(Data) where Data = (brightness << 16) | (mode << 8) | zone
   - WMI Zone 0x01: Front Legion "Y" Logo (Monochromatic Blue ON/OFF)
   - WMI Zone 0x02: Front Bezel / Main Case Accent (Monochromatic Blue ON/OFF)

3. ITE IT8297 Direct Hardware Register & ARGB Streaming Protocol (VID 0x048D / PID 0x8297, 0x5702):
   - Startup initialization sequence:
     [0xCC, 0x60] (CMD_INIT)
     [0xCC, 0x32, 0x00] (Disable internal MCU demo cycle)
     [0xCC, 0x34, 0x00] (SetLedCount 32)
     [0xCC, 0x33, ...]  (SetByteOrders)
     [0xCC, 0x31, 0x00] (EnableBeat false)
     [0xCC, 0x28, 0xFF] (Global MCU apply)
   - Hardware header PktEffect packets (0x20 through 0x27) for direct motherboard headers
   - Direct Addressable RGB streaming (PktRGB) on headers 0x58 and 0x59 (19 LEDs each)
   - Hardware Global Apply: [0xCC, 0x28, 0xFF]

On beat flashes:
- ARGB fans reflect dynamic RGB strobe colors at 100% full brilliance.
- Monochromatic blue zones (logo and accents) illuminate in OEM Lenovo Vantage Blue (21, 141, 255)
  at full brilliance so they flash synchronously with the beat impacts.
On blackout:
- All native zones, all hardware headers 0x20..0x27, and all ARGB channels immediately cut to
  effect 0, brightness 0, and RGB (0, 0, 0) for true pitch-black strobe cuts.
"""

import sys
import time
import queue
import threading
import ctypes
import config

try:
    from ctypes import wintypes, Structure, c_uint8, c_uint, c_ushort
except ImportError:
    wintypes = None

try:
    import comtypes
    import comtypes.client
except ImportError:
    comtypes = None


def pack_wmi_led_data(zone, mode, brightness):
    """Pack Lenovo ACPI WMI SetLED Data integer: (brightness << 16) | (mode << 8) | zone."""
    return ((int(brightness) & 0xFF) << 16) | ((int(mode) & 0xFF) << 8) | (int(zone) & 0xFF)


# USB identifiers for Lenovo Legion / ITE 8297 RGB controllers
LENOVO_VID = 0x17EF
ITE_VID = 0x048D
KNOWN_PIDS = (0xC955, 0x8297, 0x5702, 0xC968, 0xC977, 0xC978, 0xC987, 0xC988)
GIGABYTE_PROTOCOL_PIDS = (0x8297, 0x5702)

# HID Usages for ITE 8297 lighting feature report
RGB_USAGE_PAGE = 0xFF89
RGB_USAGE = 0x00CC
REPORT_ID = 0xCC
REPORT_LEN = 64

# Native Lenovo / ITE Commands
CMD_INIT = 0x60
CMD_APPLY_PRIMARY = 0x28
CMD_APPLY_SECONDARY = 0x2D
CMD_APPLY_GLOBAL = 0xFF
# T550 (0xC955) apply bitmask: 0x01=zone 0x10, 0x02=zone 0x11, 0x04=zone 0x12, 0x08=zone 0x13
CMD_APPLY_T550_MASK = 0x0F

# Native Lenovo WMI Case Zones (LENOVO_GAMEZONE_DATA.SetLED, Data = (bright<<16)|(mode<<8)|zone)
WMI_CASE_ZONES = (0x01, 0x02)
WMI_MODE_OFF = 1
WMI_MODE_STATIC = 2

# Effect Commands
EFFECT_OFF = 0
EFFECT_STATIC = 1
EFFECT_BREATHING = 2

# Native Lenovo Motherboard Zones
ZONE_LOGO = 0x01           # Front Legion "Y" Logo (Monochromatic Blue)
ZONE_FRONT_BEZEL = 0x02    # Front Bezel / Accents (Monochromatic Blue)
ZONE_LOGO_ALT = 0x04       # Chassis / Logo Accent (T550 block 0x40)
ZONE_FRONT_ACCENT = 0x10   # Front Bezel Accent / Logo (HID mask 0x01)
ZONE_REAR_FAN = 0x11       # Rear Exhaust Fan (HID mask 0x02)
ZONE_CPU_COOLER = 0x12     # CPU Cooler Fan / ARGB Header (HID mask 0x04)
ZONE_FRONT_UPPER = 0x13    # Front Upper Intake / Chassis RGB (HID mask 0x08)
ZONE_FRONT_LOWER = 0x14    # Front Lower Intake Fan (Secondary RGB / Monochromatic)

ALL_NATIVE_ZONES = (
    ZONE_LOGO,
    ZONE_FRONT_BEZEL,
    ZONE_LOGO_ALT,
    ZONE_FRONT_ACCENT,
    ZONE_REAR_FAN,
    ZONE_CPU_COOLER,
    ZONE_FRONT_UPPER,
    ZONE_FRONT_LOWER,
)

# Priority order: update all 4 T550 HID zones (0x10..0x13 -> mask 0x0F) first for minimal strobe latency
TX_NATIVE_ZONE_ORDER = (
    ZONE_FRONT_ACCENT,
    ZONE_REAR_FAN,
    ZONE_CPU_COOLER,
    ZONE_FRONT_UPPER,
    ZONE_LOGO,
    ZONE_FRONT_BEZEL,
    ZONE_LOGO_ALT,
    ZONE_FRONT_LOWER,
)

MONOCHROME_BLUE_ZONES = (ZONE_LOGO, ZONE_FRONT_BEZEL, ZONE_LOGO_ALT, ZONE_FRONT_ACCENT)
FAN_ARGB_ZONES = (ZONE_CPU_COOLER, ZONE_REAR_FAN, ZONE_FRONT_UPPER, ZONE_FRONT_LOWER)

# Standard IT8297 Hardware Headers (0x20..0x27)
IT8297_HDR_BACK_IO = 0x20   # Back IO / Rear Logo
IT8297_HDR_CPU = 0x21       # CPU Cooler Header
IT8297_HDR_PCIE = 0x23      # PCIe / GPU Area Header
IT8297_HDR_LED_C1C2 = 0x24  # Motherboard LED C1/C2
IT8297_HDR_D_LED1 = 0x25    # Addressable Header 1 (Front Intake Fans)
IT8297_HDR_D_LED2 = 0x26    # Addressable Header 2 (Top/Rear Fans)
ALL_IT8297_HEADERS = tuple(range(0x20, 0x28))

# IT8297 Addressable RGB Streaming Headers
IT8297_HDR_ARGB1 = 0x58     # Lower / Front intake fan stream
IT8297_HDR_ARGB2 = 0x59     # Upper / Cooler exhaust fan stream

# Lenovo Vantage OEM Blue
LENOVO_LOGO_BLUE = (21, 141, 255)


if wintypes:
    class GUID(Structure):
        _fields_ = [
            ("Data1", wintypes.DWORD),
            ("Data2", wintypes.WORD),
            ("Data3", wintypes.WORD),
            ("Data4", ctypes.c_byte * 8),
        ]

    class SP_DEVICE_INTERFACE_DATA(Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("InterfaceClassGuid", GUID),
            ("Flags", wintypes.DWORD),
            ("Reserved", ctypes.c_size_t),
        ]

    class HIDD_ATTRIBUTES(Structure):
        _fields_ = [
            ("Size", wintypes.DWORD),
            ("VendorID", wintypes.WORD),
            ("ProductID", wintypes.WORD),
            ("VersionNumber", wintypes.WORD),
        ]

    class HIDP_CAPS(Structure):
        _fields_ = [
            ("Usage", ctypes.c_ushort),
            ("UsagePage", ctypes.c_ushort),
            ("InputReportByteLength", ctypes.c_ushort),
            ("OutputReportByteLength", ctypes.c_ushort),
            ("FeatureReportByteLength", ctypes.c_ushort),
            ("Reserved", ctypes.c_ushort * 17),
            ("NumberLinkCollectionNodes", ctypes.c_ushort),
            ("NumberInputButtonCaps", ctypes.c_ushort),
            ("NumberInputValueCaps", ctypes.c_ushort),
            ("NumberInputDataIndices", ctypes.c_ushort),
            ("NumberOutputButtonCaps", ctypes.c_ushort),
            ("NumberOutputValueCaps", ctypes.c_ushort),
            ("NumberOutputDataIndices", ctypes.c_ushort),
            ("NumberFeatureButtonCaps", ctypes.c_ushort),
            ("NumberFeatureValueCaps", ctypes.c_ushort),
            ("NumberFeatureDataIndices", ctypes.c_ushort),
        ]

    class PktLenovoZone(Structure):
        """Native Lenovo Vantage Desktop 64-byte zone feature report."""
        _pack_ = 1
        _fields_ = [
            ("report_id", c_uint8),    # Byte 0: 0xCC
            ("zone_id", c_uint8),      # Byte 1: zone (0x01, 0x02, 0x10, 0x11, 0x12, 0x13, 0x14)
            ("effect_cmd", c_uint8),   # Byte 2: mode (0=Off, 1=Static, 2=Breathing)
            ("speed", c_uint8),        # Byte 3: 1..4 (default 1)
            ("brightness", c_uint8),   # Byte 4: 0..4 (0=Off, 4=Full 100%)
            ("red", c_uint8),          # Byte 5: 0..255
            ("green", c_uint8),        # Byte 6: 0..255
            ("blue", c_uint8),         # Byte 7: 0..255
            ("padding", c_uint8 * 56), # Bytes 8..63: 0
        ]

    class PktEffect(Structure):
        """ITE 8297 Standard Hardware Header 64-byte feature report."""
        _pack_ = 1
        _fields_ = [
            ("report_id", c_uint8),       # Byte 0: 0xCC
            ("header", c_uint8),          # Byte 1: 0x20..0x27
            ("zone0", c_uint),            # Bytes 2..5: 1 << (header - 0x20)
            ("zone1", c_uint),            # Bytes 6..9: 0
            ("reserved0", c_uint8),       # Byte 10: 0
            ("effect_type", c_uint8),     # Byte 11: 1=Static, 0=Off
            ("max_brightness", c_uint8),  # Byte 12: 100=100%, 0=Off
            ("min_brightness", c_uint8),  # Byte 13: 0
            ("color0", c_uint),           # Bytes 14..17: little-endian (b | g<<8 | r<<16)
            ("color1", c_uint),           # Bytes 18..21: 0
            ("period0", c_ushort),        # Bytes 22..23: 1200 (fade in)
            ("period1", c_ushort),        # Bytes 24..25: 1200 (fade out)
            ("period2", c_ushort),        # Bytes 26..27: 200 (hold)
            ("period3", c_ushort),        # Bytes 28..29: 0
            ("param0", c_uint8),          # Byte 30: 0
            ("param1", c_uint8),          # Byte 31: 0
            ("param2", c_uint8),          # Byte 32: 1
            ("param3", c_uint8),          # Byte 33: 0
            ("padding0", c_uint8 * 30),   # Bytes 34..63: 0
        ]

    class LEDRGB(Structure):
        _pack_ = 1
        _fields_ = [
            ("r", c_uint8),
            ("g", c_uint8),
            ("b", c_uint8),
        ]

    class PktRGB(Structure):
        """ITE 8297 Addressable RGB Streaming 64-byte feature report."""
        _pack_ = 1
        _fields_ = [
            ("report_id", c_uint8),       # Byte 0: 0xCC
            ("header", c_uint8),          # Byte 1: 0x58 or 0x59
            ("boffset", c_ushort),        # Bytes 2..3: 0
            ("bcount", c_uint8),          # Byte 4: 19 * 3 = 57
            ("leds", LEDRGB * 19),        # Bytes 5..61: 19 RGB LEDs
            ("padding0", c_ushort),       # Bytes 62..63: 0
        ]


class LegionLightingEngine:
    """
    Audio-reactive strobe and lighting engine for Lenovo Legion gaming desktops.
    Synchronizes chassis, logo, and fan RGB zones with kicks, 808s, drops, snares,
    and burst trains with crisp on/off blackout cuts matching the room LED lights.
    """

    def __init__(self):
        self.last_kick_time = 0.0
        self.last_snare_time = 0.0
        self.flash_timer = 0.0
        self.flash_duration = 0.0
        self.flash_color1 = (0, 0, 0)
        self.flash_color2 = (0, 0, 0)
        self.prev_kick_int = 0.0
        self.prev_snare_int = 0.0
        self.last_state = "IDLE"
        self._last_flash_id = None
        self._palette_cycle_idx = 0

    @staticmethod
    def boost_color(rgb):
        """Color booster for smooth rave transitions."""
        r, g, b = rgb
        max_c = max(r, g, b)
        if max_c <= 4:
            return (0, 0, 0)
        if max_c < 18:
            target_max = int(max_c * (60.0 / 18.0))
        else:
            norm = max_c / 255.0
            target_max = 60 + int(norm * 195)
        scale = target_max / max(1, max_c)
        return (min(255, int(r * scale)), min(255, int(g * scale)), min(255, int(b * scale)))

    @staticmethod
    def _scale_peak(rgb):
        r, g, b = rgb
        max_c = max(r, g, b)
        if max_c <= 0:
            return (0, 0, 0)
        scale = 255.0 / max_c
        return (
            min(255, int(round(r * scale))),
            min(255, int(round(g * scale))),
            min(255, int(round(b * scale))),
        )

    def generate_colors(self, dt, col_left, col_right, strobe_cut=True, audio_state=None, is_dual=False, vis_state=None, flash_id=None):
        """
        Compute target (rgb1, rgb2, is_full_brilliance) for Lenovo Legion zones.
        Returns ((r1, g1, b1), (r2, g2, b2), full_brilliance: bool).
        """
        # 1. Solid Color Mode Override
        if vis_state and vis_state.get("solid_color_active"):
            solid_rgb = tuple(max(0, min(255, int(v))) for v in vis_state.get("solid_color", (255, 0, 0))[:3])
            self.flash_timer = 0.0
            self.last_state = "SOLID COLOR" if max(solid_rgb) > 0 else "BLACKOUT"
            return solid_rgb, solid_rgb, True

        # 2. Legacy direct API call without visualizer/audio/flash_id context
        if vis_state is None and audio_state is None and flash_id is None:
            self.flash_timer = 0.0
            if max(col_left) == 0 and max(col_right) == 0:
                self.last_state = "OFF-BEAT BLACKOUT"
                return (0, 0, 0), (0, 0, 0), strobe_cut
            if strobe_cut:
                self.last_state = "FLASH"
                return col_left, col_right, True
            self.last_state = "SMOOTH GLOW"
            return self.boost_color(col_left), self.boost_color(col_right), False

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
        is_strobe_mode = (not is_smooth_mode) or strobe_cut

        # 3. Smooth Rave / Safe Glow mode (non-strobe)
        if not is_strobe_mode:
            self.flash_timer = 0.0
            if max(col_left) == 0 and max(col_right) == 0:
                self.last_state = "OFF-BEAT BLACKOUT"
                return (0, 0, 0), (0, 0, 0), False
            self.last_state = "SMOOTH GLOW"
            return self.boost_color(col_left), self.boost_color(col_right), False

        # 4. Strobe Mode (including Album Cover Art, colors2.0, colors1.0, Overdrive, Bass Only, Red Only, Spectrum, etc.)
        eff_flash_id = flash_id if flash_id is not None else (vis_state.get("flash_id") if vis_state else None)
        is_new_flash_id = (eff_flash_id is not None and eff_flash_id != self._last_flash_id)
        if eff_flash_id is not None:
            self._last_flash_id = eff_flash_id

        is_kick = bool(audio_state and (audio_state.get("is_kick", False) or audio_state.get("is_drop", False)))
        is_drop = bool(audio_state and audio_state.get("is_drop", False))
        kick_int = float(vis_state.get("kick_intensity", 0.0) if vis_state else 0.0)
        is_snare = bool(audio_state and audio_state.get("is_snare", False))
        snare_int = float(vis_state.get("snare_intensity", 0.0) if vis_state else 0.0)
        is_808 = bool(audio_state and audio_state.get("is_808", False))
        is_hihat = bool(audio_state and audio_state.get("is_hihat", False))

        is_kick_attack = bool(kick_int > 0.65 and kick_int > self.prev_kick_int + 0.15)
        is_snare_attack = bool(snare_int > 0.65 and snare_int > self.prev_snare_int + 0.15)
        self.prev_kick_int = kick_int
        self.prev_snare_int = snare_int

        is_paused_or_silent = bool(
            (vis_state and (vis_state.get("is_audio_silent", False) or vis_state.get("is_paused", False)))
            or (audio_state and audio_state.get("is_paused", False) and max(col_left) == 0 and max(col_right) == 0)
        )
        burst_chopped_off = bool(
            vis_state is not None
            and vis_state.get("burst_remaining", 0) > 0
            and not vis_state.get("burst_is_on", True)
        )
        screen_finished = bool(
            vis_state is not None
            and max(col_left) == 0
            and max(col_right) == 0
            and vis_state.get("burst_remaining", 0) <= 0
            and float(vis_state.get("kick_intensity", 0.0)) <= 0.015
            and float(vis_state.get("snare_intensity", 0.0)) <= 0.015
        )
        is_chopped_off = (
            is_paused_or_silent
            or burst_chopped_off
            or screen_finished
            or (max(col_left) == 0 and max(col_right) == 0 and strobe_cut)
        )

        if is_paused_or_silent or burst_chopped_off:
            self.flash_timer = 0.0
            self.last_state = "OFF-BEAT BLACKOUT"
            return (0, 0, 0), (0, 0, 0), True

        is_bass_only = m_mode in (
            getattr(config, "MODE_BASS_ONLY", "[BASS] Bass Only"),
            "MODE_BASS_ONLY",
            "[BASS] Bass Only",
        )
        is_burst_pulse = bool(is_new_flash_id and not is_chopped_off and (max(col_left) > 30 or max(col_right) > 30 or audio_state is None))
        kick_hit = is_kick or is_808 or is_kick_attack or (is_burst_pulse and not is_snare and not is_hihat)
        snare_hit = (not is_bass_only) and (is_snare or is_snare_attack)

        palette = vis_state.get("palette_colors", []) if vis_state else []
        valid_palette_cols = [pc for pc in palette if max(pc) > 30] if palette else []

        def _pick_pair(fallback=(0, 240, 255)):
            if m_mode in (getattr(config, "MODE_RED_ONLY", "[RED] Red Only"), "MODE_RED_ONLY", "[RED] Red Only"):
                return (255, 0, 0), (255, 0, 0)
            if m_mode in (getattr(config, "MODE_MONOCHROME", "Monochrome Blitz"), "MODE_MONOCHROME", "Monochrome Blitz"):
                return (255, 255, 255), (255, 255, 255)

            has_l = max(col_left) > 30
            has_r = max(col_right) > 30
            if has_l and has_r:
                return self._scale_peak(col_left), self._scale_peak(col_right)
            if has_l:
                sc = self._scale_peak(col_left)
                return sc, sc
            if has_r:
                sc = self._scale_peak(col_right)
                return sc, sc
            if valid_palette_cols:
                idx = self._palette_cycle_idx % len(valid_palette_cols)
                self._palette_cycle_idx = (idx + 1) % len(valid_palette_cols)
                sc = self._scale_peak(valid_palette_cols[idx])
                return sc, sc
            return fallback, fallback

        new_flash = False
        if kick_hit and not is_chopped_off and (is_burst_pulse or (now - self.last_kick_time >= 0.060)):
            self.last_kick_time = now
            self.flash_color1, self.flash_color2 = _pick_pair(fallback=(0, 240, 255))
            self.flash_duration = min(0.125, hold_kick * 1.12) if is_drop else hold_kick
            self.flash_timer = self.flash_duration
            self.last_state = "DROP BLAST" if is_drop else "KICK IMPACT"
            new_flash = True
        elif snare_hit and not is_chopped_off and (now - self.last_snare_time >= 0.070):
            self.last_snare_time = now
            self.flash_color1, self.flash_color2 = _pick_pair(fallback=(255, 80, 220))
            self.flash_duration = max(0.028, hold_kick * 0.78)
            self.flash_timer = self.flash_duration
            self.last_state = "SNARE ACCENT"
            new_flash = True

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
        if not new_flash and not is_chopped_off and is_hihat and is_hihat_allowed and self.flash_timer <= 0.0:
            self.flash_color1, self.flash_color2 = _pick_pair(fallback=(220, 245, 255))
            self.flash_duration = max(0.022, hold_kick * 0.55)
            self.flash_timer = self.flash_duration
            self.last_state = "HIHAT PULSE"
            new_flash = True

        if new_flash:
            return self.flash_color1, self.flash_color2, True

        if is_chopped_off:
            self.flash_timer = 0.0
            self.last_state = "OFF-BEAT BLACKOUT"
            return (0, 0, 0), (0, 0, 0), True

        if self.flash_timer > 0.0:
            self.flash_timer -= dt
            if self.flash_timer > 0.0:
                return self.flash_color1, self.flash_color2, True
            self.flash_timer = 0.0

        self.last_state = "OFF-BEAT BLACKOUT"
        return (0, 0, 0), (0, 0, 0), True


class LenovoLegionManager:
    """Manages Lenovo Legion desktop motherboard, fans, cooler, and case RGB lighting."""

    def __init__(self):
        self.enabled = True
        self.connected = False
        self.device_name = "Lenovo Legion RGB"
        self.device_path = None
        self.handle = None
        self.vendor_id = 0
        self.product_id = 0
        self._use_gigabyte_protocol = False

        self.engine = LegionLightingEngine()
        self.packet_count = 0
        self.last_color = (0, 0, 0)
        self.last_state = "IDLE"

        self.color_queue = queue.Queue(maxsize=3)
        self.running = True
        self.lock = threading.Lock()
        self._hid_io_lock = threading.Lock()

        # ACPI/WMI Case Lighting Controller state (DT550 Zone 1 Logo & Zone 2 Front Bezel)
        self.wmi_case_connected = False
        self.wmi_case_status = "UNAVAILABLE"
        self.wmi_packet_count = 0
        self._wmi_lock = threading.Lock()
        self._wmi_wake_event = threading.Event()
        self._wmi_target = None
        self._wmi_epoch = 0
        self._wmi_obj = None
        self._wmi_in_params = None
        self.wmi_thread = None

        # Event-driven strobe state with latched beat accumulation
        self._state_lock = threading.Lock()
        self._wake_event = threading.Event()
        self._latest_target = None
        self._reset_epoch = 0
        self._pending_beats = {
            "is_kick": False,
            "is_808": False,
            "is_snare": False,
            "is_hihat": False,
            "is_drop": False,
        }
        self._pending_beat_colors = None

        # Win32 API
        self.setupapi = None
        self.hid = None
        self.kernel32 = None

        # Pre-allocated Native Lenovo buffers & structs (Zones 1, 2, 0x10, 0x11, 0x12, 0x13, 0x14)
        self.native_pkts = {}
        self.apply_t550_buf = None
        self.apply_primary_buf = None
        self.apply_secondary_buf = None

        # Pre-allocated ITE 8297 Hardware Header packets (0x20..0x27)
        self.ite_effect_pkts = {}

        # Pre-allocated ITE 8297 ARGB Fan Streaming packets (0x58, 0x59)
        self.ite_argb_pkts = {}

        # Pre-allocated Global MCU Apply packet [0xCC, 0x28, 0xFF]
        self.apply_global_buf = None

        # Pre-allocated Startup Command packets (for generic ITE 8297 controllers)
        self.startup_bufs = []

        if sys.platform == "win32" and wintypes:
            self._init_win32_api()
            self._preallocate_buffers()
            self._connect()

        self.worker_thread = threading.Thread(target=self._worker_loop, daemon=True, name="LenovoLegionWorker")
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

            self.setupapi.SetupDiGetClassDevsW.restype = wintypes.HANDLE
            self.setupapi.SetupDiGetClassDevsW.argtypes = [
                ctypes.POINTER(GUID), wintypes.LPCWSTR, wintypes.HWND, wintypes.DWORD
            ]
            self.setupapi.SetupDiEnumDeviceInterfaces.restype = wintypes.BOOL
            self.setupapi.SetupDiEnumDeviceInterfaces.argtypes = [
                wintypes.HANDLE, ctypes.c_void_p, ctypes.POINTER(GUID), wintypes.DWORD,
                ctypes.POINTER(SP_DEVICE_INTERFACE_DATA)
            ]
            self.setupapi.SetupDiGetDeviceInterfaceDetailW.restype = wintypes.BOOL
            self.setupapi.SetupDiGetDeviceInterfaceDetailW.argtypes = [
                wintypes.HANDLE, ctypes.POINTER(SP_DEVICE_INTERFACE_DATA), ctypes.c_void_p,
                wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p
            ]
            self.setupapi.SetupDiDestroyDeviceInfoList.argtypes = [wintypes.HANDLE]

            self.hid.HidD_GetPreparsedData.restype = wintypes.BOOL
            self.hid.HidD_GetPreparsedData.argtypes = [wintypes.HANDLE, ctypes.POINTER(ctypes.c_void_p)]
            self.hid.HidD_FreePreparsedData.argtypes = [ctypes.c_void_p]
            self.hid.HidP_GetCaps.restype = wintypes.LONG
            self.hid.HidP_GetCaps.argtypes = [ctypes.c_void_p, ctypes.POINTER(HIDP_CAPS)]
            self.hid.HidD_GetAttributes.restype = wintypes.BOOL
            self.hid.HidD_GetAttributes.argtypes = [wintypes.HANDLE, ctypes.POINTER(HIDD_ATTRIBUTES)]
            self.hid.HidD_SetFeature.restype = wintypes.BOOL
            self.hid.HidD_SetFeature.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.ULONG]
            self.hid.HidD_GetFeature.restype = wintypes.BOOL
            self.hid.HidD_GetFeature.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.ULONG]
            self.hid.HidD_GetProductString.restype = wintypes.BOOL
            self.hid.HidD_GetProductString.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.ULONG]
        except Exception:
            pass

    def _preallocate_buffers(self):
        """Pre-allocate contiguous ctypes structures for zero-allocation performance."""
        # 1. Native Lenovo Zone Packets (Zones 1, 2, 0x10, 0x11, 0x12, 0x13, 0x14)
        self.native_pkts = {}
        for z in ALL_NATIVE_ZONES:
            pz = PktLenovoZone()
            pz.report_id = REPORT_ID
            pz.zone_id = z
            pz.effect_cmd = EFFECT_OFF
            pz.speed = 1
            pz.brightness = 0
            pz.red = 0
            pz.green = 0
            pz.blue = 0
            self.native_pkts[z] = pz

        # Native Lenovo Applies
        self.apply_t550_buf = (c_uint8 * REPORT_LEN)()
        self.apply_t550_buf[0] = REPORT_ID
        self.apply_t550_buf[1] = CMD_APPLY_PRIMARY
        self.apply_t550_buf[2] = CMD_APPLY_T550_MASK

        self.apply_primary_buf = (c_uint8 * REPORT_LEN)()
        self.apply_primary_buf[0] = REPORT_ID
        self.apply_primary_buf[1] = CMD_APPLY_PRIMARY
        self.apply_primary_buf[2] = 0x0F

        self.apply_secondary_buf = (c_uint8 * REPORT_LEN)()
        self.apply_secondary_buf[0] = REPORT_ID
        self.apply_secondary_buf[1] = CMD_APPLY_SECONDARY
        self.apply_secondary_buf[2] = 0x07

        # 2. Standard IT8297 Hardware Header Packets (0x20..0x27)
        self.ite_effect_pkts = {}
        for hdr in ALL_IT8297_HEADERS:
            pe = PktEffect()
            pe.report_id = REPORT_ID
            pe.header = hdr
            pe.zone0 = 1 << (hdr - 0x20)
            pe.effect_type = EFFECT_OFF
            pe.max_brightness = 0
            pe.min_brightness = 0
            pe.color0 = 0
            pe.period0 = 1200
            pe.period1 = 1200
            pe.period2 = 200
            pe.param2 = 1
            self.ite_effect_pkts[hdr] = pe

        # 3. IT8297 Direct Addressable RGB Fan Packets (0x58, 0x59)
        self.ite_argb_pkts = {}
        for hdr in (IT8297_HDR_ARGB1, IT8297_HDR_ARGB2):
            pr = PktRGB()
            pr.report_id = REPORT_ID
            pr.header = hdr
            pr.boffset = 0
            pr.bcount = 19 * 3
            self.ite_argb_pkts[hdr] = pr

        # 4. Global Hardware MCU Apply Packet [0xCC, 0x28, 0xFF]
        self.apply_global_buf = (c_uint8 * REPORT_LEN)()
        self.apply_global_buf[0] = REPORT_ID
        self.apply_global_buf[1] = CMD_APPLY_PRIMARY
        self.apply_global_buf[2] = CMD_APPLY_GLOBAL

        # 5. Generic IT8297 Controller Startup & Unlock Sequence
        buf_init = (c_uint8 * REPORT_LEN)()
        buf_init[0] = REPORT_ID
        buf_init[1] = CMD_INIT

        buf_disable_demo = (c_uint8 * REPORT_LEN)()
        buf_disable_demo[0] = REPORT_ID
        buf_disable_demo[1] = 0x32  # Disable internal demo cycle
        buf_disable_demo[2] = 0x00

        buf_led_count = (c_uint8 * REPORT_LEN)()
        buf_led_count[0] = REPORT_ID
        buf_led_count[1] = 0x34  # Set LED count (32 LEDs)
        buf_led_count[2] = 0x00

        buf_byte_orders = (c_uint8 * REPORT_LEN)()
        buf_byte_orders[0] = REPORT_ID
        buf_byte_orders[1] = 0x33  # SetByteOrders (D_LED1 GRB, D_LED2 GRB, C1/C2 BGR)
        buf_byte_orders[2] = 0x02
        buf_byte_orders[4] = 0x01
        buf_byte_orders[6] = 0x02
        buf_byte_orders[8] = 0x01
        buf_byte_orders[11] = 0x01
        buf_byte_orders[12] = 0x02

        buf_beat_off = (c_uint8 * REPORT_LEN)()
        buf_beat_off[0] = REPORT_ID
        buf_beat_off[1] = 0x31  # EnableBeat false
        buf_beat_off[2] = 0x00

        self.startup_bufs = [
            buf_init,
            buf_disable_demo,
            buf_led_count,
            buf_byte_orders,
            buf_beat_off,
            self.apply_global_buf,
        ]

    def _connect(self):
        """Find and open the ITE 8297 RGB USB HID lighting controller."""
        if not self.setupapi or not self.hid:
            return

        guid = GUID()
        self.hid.HidD_GetHidGuid(ctypes.byref(guid))
        hdev = self.setupapi.SetupDiGetClassDevsW(ctypes.byref(guid), None, None, 0x12)

        cb = 8 if ctypes.sizeof(ctypes.c_void_p) == 8 else 6
        idx = 0
        iface = SP_DEVICE_INTERFACE_DATA()
        iface.cbSize = ctypes.sizeof(SP_DEVICE_INTERFACE_DATA)

        found_path = None
        found_vid = 0
        found_pid = 0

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

            # Query device attributes
            h = self.kernel32.CreateFileW(path, 0, 3, None, 3, 0, None)
            if h in (None, 0, -1, 0xFFFFFFFF, ctypes.c_void_p(-1).value):
                continue

            try:
                attrs = HIDD_ATTRIBUTES()
                attrs.Size = ctypes.sizeof(HIDD_ATTRIBUTES)
                if self.hid.HidD_GetAttributes(h, ctypes.byref(attrs)):
                    vid = attrs.VendorID
                    pid = attrs.ProductID

                    if (vid in (LENOVO_VID, ITE_VID)) and (pid in KNOWN_PIDS):
                        pp = ctypes.c_void_p()
                        caps = HIDP_CAPS()
                        if self.hid.HidD_GetPreparsedData(h, ctypes.byref(pp)):
                            if self.hid.HidP_GetCaps(pp, ctypes.byref(caps)) == 0x00110000:
                                # Look for the 64-byte lighting collection (UsagePage 0xFF89, Usage 0xCC)
                                if caps.UsagePage == RGB_USAGE_PAGE and caps.Usage == RGB_USAGE:
                                    found_path = path
                                    found_vid = vid
                                    found_pid = pid
                            self.hid.HidD_FreePreparsedData(pp)
            except Exception:
                pass
            finally:
                self.kernel32.CloseHandle(h)

            if found_path:
                break

        self.setupapi.SetupDiDestroyDeviceInfoList(hdev)

        if not found_path:
            return

        # Open for Read/Write shared access
        h_rw = self.kernel32.CreateFileW(found_path, 0xC0000000, 3, None, 3, 0, None)
        if h_rw in (None, 0, -1, 0xFFFFFFFF, ctypes.c_void_p(-1).value):
            h_rw = self.kernel32.CreateFileW(found_path, 0, 3, None, 3, 0, None)

        if h_rw in (None, 0, -1, 0xFFFFFFFF, ctypes.c_void_p(-1).value):
            return

        self.handle = h_rw
        self.device_path = found_path
        self.vendor_id = found_vid
        self.product_id = found_pid
        self._use_gigabyte_protocol = (found_vid == ITE_VID) or (found_pid in GIGABYTE_PROTOCOL_PIDS)
        self.connected = True

        # Only run generic IT8297 Gigabyte unlock commands on non-Lenovo-Vantage controllers;
        # native Lenovo VID 0x17EF controllers use the native 0xCC zone protocol directly.
        if self._use_gigabyte_protocol:
            for s_buf in self.startup_bufs:
                self.hid.HidD_SetFeature(self.handle, ctypes.byref(s_buf), REPORT_LEN)

        # Query hardware name (Feature report string, then USB Product String fallback)
        found_name = ""
        get_buf = (c_uint8 * REPORT_LEN)()
        get_buf[0] = REPORT_ID
        if self.hid.HidD_GetFeature(self.handle, ctypes.byref(get_buf), REPORT_LEN):
            try:
                raw_bytes = bytes(get_buf)
                null = raw_bytes.find(0, 12)
                null = null if null != -1 else len(raw_bytes)
                dev_str = raw_bytes[12:null].decode("ascii", errors="replace").strip()
                if len(dev_str) >= 3 and all(32 <= ord(ch) < 127 for ch in dev_str):
                    found_name = dev_str
            except Exception:
                pass
        if not found_name and hasattr(self.hid, "HidD_GetProductString"):
            try:
                prod_buf = ctypes.create_unicode_buffer(128)
                if self.hid.HidD_GetProductString(self.handle, prod_buf, 256):
                    p_str = prod_buf.value.strip()
                    if p_str:
                        found_name = p_str
            except Exception:
                pass
        if found_name:
            self.device_name = f"Lenovo PC ({found_name})"

        # Initialize controller to clean pitch-black off state ready for strobe strikes
        self._send_blackout()

        # Start dedicated WMI case controller thread for front Y logo & bezel (zones 0x01, 0x02)
        self._start_wmi_worker()

    def _start_wmi_worker(self):
        """Launch dedicated WMI worker thread for DT550 main case & logo zones."""
        if sys.platform != "win32":
            return
        if self.wmi_thread is None or not self.wmi_thread.is_alive():
            self.wmi_thread = threading.Thread(target=self._wmi_worker_loop, daemon=True, name="LenovoWmiCaseWorker")
            self.wmi_thread.start()

    def _connect_wmi_instance(self):
        """Connect to Windows root\\wmi LENOVO_GAMEZONE_DATA instance cleanly."""
        if comtypes is None:
            self.wmi_case_status = "NO_COMTYPES"
            return None, None
        try:
            locator = comtypes.client.CreateObject("WbemScripting.SWbemLocator")
            svc = locator.ConnectServer(".", r"root\wmi")
            instances = svc.InstancesOf("LENOVO_GAMEZONE_DATA")
            wmi_obj = None
            for inst in instances:
                wmi_obj = inst
                break
            if wmi_obj is None:
                self.wmi_case_status = "UNAVAILABLE"
                return None, None
            method = wmi_obj.Methods_("SetLED")
            in_params = method.InParameters.SpawnInstance_()
            return wmi_obj, in_params
        except Exception as exc:
            err_msg = str(exc).lower()
            if "access" in err_msg or "denied" in err_msg or "-2147217405" in err_msg:
                self.wmi_case_status = "NEEDS_ADMIN"
            else:
                self.wmi_case_status = "UNAVAILABLE"
            return None, None

    def _push_wmi_case_state(self, is_on, brightness=4):
        """Queue non-blocking ON/OFF target state for WMI case zones (1 & 2)."""
        bright = max(0, min(4, int(brightness))) if is_on else 0
        with self._wmi_lock:
            self._wmi_target = (bool(is_on), bright)
            self._wmi_wake_event.set()

    def _send_wmi_case_zones_locked(self, wmi_obj, in_params, is_on, brightness):
        """Invoke LENOVO_GAMEZONE_DATA.SetLED across WMI_CASE_ZONES (1 & 2)."""
        mode = WMI_MODE_STATIC if (is_on and brightness > 0) else WMI_MODE_OFF
        bright = brightness if mode == WMI_MODE_STATIC else 0
        sent_ok = False
        for z in WMI_CASE_ZONES:
            data_val = pack_wmi_led_data(z, mode, bright)
            if in_params is not None:
                in_params.Properties_.Item("Data").Value = int(data_val)
                wmi_obj.ExecMethod_("SetLED", in_params)
            else:
                wmi_obj.SetLED(int(data_val))
            self.wmi_packet_count += 1
            self.packet_count += 1
            sent_ok = True
        return sent_ok

    def _wmi_worker_loop(self):
        """Dedicated STA/MTA thread writing main case ON/OFF commands to WMI SetLED."""
        if comtypes is None:
            self.wmi_case_status = "NO_COMTYPES"
            return

        coinit_ok = False
        try:
            comtypes.CoInitialize()
            coinit_ok = True
        except Exception:
            pass

        try:
            wmi_obj, in_params = self._connect_wmi_instance()
            if wmi_obj is None:
                return

            # Probe permission on blackout write before marking ACTIVE
            try:
                self._send_wmi_case_zones_locked(wmi_obj, in_params, False, 0)
            except Exception as exc:
                err_msg = str(exc).lower()
                if "access" in err_msg or "denied" in err_msg or "-2147217405" in err_msg:
                    self.wmi_case_status = "NEEDS_ADMIN"
                else:
                    self.wmi_case_status = "UNAVAILABLE"
                self.wmi_case_connected = False
                return

            self._wmi_obj = wmi_obj
            self._wmi_in_params = in_params
            self.wmi_case_connected = True
            self.wmi_case_status = "ACTIVE"
            with self.lock:
                self.connected = True

            last_sent_wmi = (False, 0)
            seen_epoch = self._wmi_epoch

            while self.running:
                self._wmi_wake_event.wait(timeout=0.050)
                with self._wmi_lock:
                    self._wmi_wake_event.clear()
                    if seen_epoch != self._wmi_epoch:
                        seen_epoch = self._wmi_epoch
                        last_sent_wmi = None
                    w_target = self._wmi_target

                if not self.running:
                    break

                with self.lock:
                    is_en = self.enabled
                if w_target is None:
                    continue
                if not is_en and w_target[0]:
                    continue

                if w_target == last_sent_wmi:
                    continue

                try:
                    t_wmi0 = time.perf_counter()
                    self._send_wmi_case_zones_locked(wmi_obj, in_params, w_target[0], w_target[1])
                    last_sent_wmi = w_target
                    wmi_dur = time.perf_counter() - t_wmi0
                    # If ACPI BIOS EC call takes >10ms, coalesce rapid intermediate frames to avoid queue lag
                    if wmi_dur > 0.010:
                        time.sleep(min(0.012, wmi_dur * 0.5))
                except Exception as exc:
                    err_msg = str(exc).lower()
                    if "access" in err_msg or "denied" in err_msg or "-2147217405" in err_msg:
                        self.wmi_case_status = "NEEDS_ADMIN"
                        self.wmi_case_connected = False
                        break

            # Ensure main case LEDs cut cleanly to off on shutdown
            if self.wmi_case_connected:
                try:
                    self._send_wmi_case_zones_locked(wmi_obj, in_params, False, 0)
                except Exception:
                    pass
        finally:
            self._wmi_obj = None
            self._wmi_in_params = None
            if coinit_ok:
                try:
                    comtypes.CoUninitialize()
                except Exception:
                    pass

    def _boost_color(self, rgb):
        """Color booster for smooth rave transitions."""
        return LegionLightingEngine.boost_color(rgb)

    def set_colors(self, rgb, secondary_rgb=None, strobe_cut=True, audio_state=None, is_dual=False, visualizer=None, flash_id=None):
        """Push target colors and beat dynamics to Lenovo Legion PC lighting (non-blocking).

        Args:
            rgb: Primary (r, g, b) color tuple for fans and chassis.
            secondary_rgb: Optional secondary (r, g, b) color tuple for dual-zone fan effects.
                           If a boolean is passed here, it is treated as strobe_cut for backward compatibility.
            strobe_cut: True for hard beat flash & blackout cuts; False for boosted smooth transitions.
            audio_state: Optional audio detector dict for zero-lag beat latching.
            is_dual: Optional dual-monitor flag.
            visualizer: Optional VisualizerEngine instance for mode, burst train, and solid color sync.
            flash_id: Optional explicit flash edge ID.
        """
        if not self.enabled or not self.running:
            return

        if isinstance(secondary_rgb, bool):
            strobe_cut = secondary_rgb
            secondary_rgb = None

        c1 = tuple(max(0, min(255, int(v))) for v in rgb[:3])
        c2 = tuple(max(0, min(255, int(v))) for v in secondary_rgb[:3]) if secondary_rgb is not None else c1

        vis_state = None
        if visualizer is not None:
            vis_state = {
                "kick_intensity": getattr(visualizer, "kick_intensity", 0.0),
                "snare_intensity": getattr(visualizer, "snare_intensity", 0.0),
                "palette_colors": list(getattr(visualizer, "palette_colors", [])),
                "solid_color_active": getattr(visualizer, "solid_color_active", False),
                "solid_color": getattr(visualizer, "solid_color", (255, 0, 0)),
                "safe_mode": getattr(visualizer, "safe_mode", False),
                "mode": getattr(visualizer, "mode", ""),
                "flash_id": getattr(visualizer, "peripheral_flash_id", flash_id),
                "burst_remaining": getattr(visualizer, "burst_remaining", 0),
                "burst_is_on": getattr(visualizer, "burst_is_on", True),
                "is_audio_silent": getattr(visualizer, "is_audio_silent", False),
                "is_paused": getattr(visualizer, "is_paused", False),
                "decay": float(getattr(visualizer, "decay_rate", 16.0)),
                "strobe_alpha": float(getattr(visualizer, "last_eff_intensity_0", 0.0)),
            }

        is_silent_or_paused = bool(
            (vis_state and (vis_state["is_audio_silent"] or vis_state["is_paused"]))
            or (audio_state and audio_state.get("is_paused", False) and max(c1) == 0 and max(c2) == 0)
        )

        with self._state_lock:
            if is_silent_or_paused:
                for k in self._pending_beats:
                    self._pending_beats[k] = False
                self._pending_beat_colors = None
            else:
                has_beat_flag = False
                if audio_state:
                    if audio_state.get("is_kick", False):
                        self._pending_beats["is_kick"] = True
                        has_beat_flag = True
                    if audio_state.get("is_808", False):
                        self._pending_beats["is_808"] = True
                        has_beat_flag = True
                    if audio_state.get("is_snare", False):
                        self._pending_beats["is_snare"] = True
                        has_beat_flag = True
                    if audio_state.get("is_hihat", False):
                        self._pending_beats["is_hihat"] = True
                        has_beat_flag = True
                    if audio_state.get("is_drop", False):
                        self._pending_beats["is_drop"] = True
                        has_beat_flag = True
                if has_beat_flag and (max(c1) > 30 or max(c2) > 30):
                    self._pending_beat_colors = (c1, c2)
            self._latest_target = (c1, c2, strobe_cut, is_dual, vis_state, flash_id)
            self._wake_event.set()

        # Keep color_queue populated for backward compatibility
        try:
            while True:
                self.color_queue.get_nowait()
        except queue.Empty:
            pass

        try:
            self.color_queue.put_nowait((c1, c2, strobe_cut))
        except queue.Full:
            pass

    def _update_packet_structs(self, target_rgb1, target_rgb2, full_brilliance=True):
        """Update pre-allocated ctypes packet structs for both protocols."""
        r1, g1, b1 = target_rgb1
        r2, g2, b2 = target_rgb2
        is_blackout = (max(r1, g1, b1) == 0 and max(r2, g2, b2) == 0)

        if is_blackout:
            for pz in self.native_pkts.values():
                pz.effect_cmd = EFFECT_OFF
                pz.speed = 1
                pz.brightness = 0
                pz.red = 0
                pz.green = 0
                pz.blue = 0

            for pe in self.ite_effect_pkts.values():
                pe.effect_type = EFFECT_OFF
                pe.max_brightness = 0
                pe.color0 = 0

            for pr in self.ite_argb_pkts.values():
                for i in range(19):
                    pr.leds[i].r = 0
                    pr.leds[i].g = 0
                    pr.leds[i].b = 0
            return True

        if full_brilliance:
            bright = 4
            pct_bright = 100
            mono_rgb = LENOVO_LOGO_BLUE
            mono_bgr = 255 | (141 << 8) | (21 << 16)
        else:
            max_lum = max(r1, g1, b1, r2, g2, b2)
            scale = max_lum / 255.0
            bright = max(1, min(4, int(scale * 4) + (1 if scale > 0.05 else 0)))
            pct_bright = max(5, min(100, int(scale * 100)))
            mono_rgb = (
                int(LENOVO_LOGO_BLUE[0] * scale),
                int(LENOVO_LOGO_BLUE[1] * scale),
                int(LENOVO_LOGO_BLUE[2] * scale),
            )
            mono_bgr = 255 | (141 << 8) | (21 << 16)

        for z, pz in self.native_pkts.items():
            if z in MONOCHROME_BLUE_ZONES:
                zr, zg, zb = mono_rgb
            elif z in (ZONE_CPU_COOLER, ZONE_FRONT_UPPER):
                zr, zg, zb = (r1, g1, b1)
            else:
                zr, zg, zb = (r2, g2, b2)

            pz.effect_cmd = EFFECT_STATIC
            pz.brightness = bright
            pz.speed = 1
            pz.red = zr
            pz.green = zg
            pz.blue = zb

        for hdr, pe in self.ite_effect_pkts.items():
            pe.effect_type = EFFECT_STATIC
            pe.max_brightness = pct_bright
            if hdr == IT8297_HDR_BACK_IO:
                pe.color0 = mono_bgr
            elif hdr in (IT8297_HDR_CPU, IT8297_HDR_LED_C1C2, IT8297_HDR_D_LED1):
                pe.color0 = b1 | (g1 << 8) | (r1 << 16)
            else:
                pe.color0 = b2 | (g2 << 8) | (r2 << 16)

        pr1 = self.ite_argb_pkts.get(IT8297_HDR_ARGB1)
        if pr1 is not None:
            for i in range(19):
                pr1.leds[i].r = r1
                pr1.leds[i].g = g1
                pr1.leds[i].b = b1

        pr2 = self.ite_argb_pkts.get(IT8297_HDR_ARGB2)
        if pr2 is not None:
            for i in range(19):
                pr2.leds[i].r = r2
                pr2.leds[i].g = g2
                pr2.leds[i].b = b2

        return False

    def _transmit_current_packets_locked(self, force_send=False):
        """Write pre-allocated packet structs to USB HID controller (caller holds self._hid_io_lock)."""
        try:
            with self.lock:
                h = self.handle
                hid = self.hid
                is_connected = self.connected
                is_enabled = self.enabled
                use_gb = self._use_gigabyte_protocol
                pid = self.product_id

            if not h or not hid or not is_connected:
                return False
            if not force_send and not is_enabled:
                return False

            # 1. T550 priority HID zones (0x10..0x13) + T550 apply [0xCC, 0x28, 0x0F] for <3ms multi-zone sync
            for z in TX_NATIVE_ZONE_ORDER:
                pz = self.native_pkts.get(z)
                if pz is not None:
                    if hid.HidD_SetFeature(h, ctypes.byref(pz), REPORT_LEN):
                        self.packet_count += 1
                    if z == ZONE_FRONT_UPPER and self.apply_t550_buf is not None:
                        if hid.HidD_SetFeature(h, ctypes.byref(self.apply_t550_buf), REPORT_LEN):
                            self.packet_count += 1

            # T550 (0xC955) already commits 0x10..0x13 via 0x28 0x0F right after ZONE_FRONT_UPPER;
            # skip sending a second duplicate apply packet unless no priority zones were populated.
            if pid == 0xC955 and not use_gb:
                if ZONE_FRONT_UPPER not in self.native_pkts and self.apply_t550_buf is not None:
                    if hid.HidD_SetFeature(h, ctypes.byref(self.apply_t550_buf), REPORT_LEN):
                        self.packet_count += 1
            else:
                if self.apply_primary_buf is not None:
                    if hid.HidD_SetFeature(h, ctypes.byref(self.apply_primary_buf), REPORT_LEN):
                        self.packet_count += 1
                if self.apply_secondary_buf is not None:
                    if hid.HidD_SetFeature(h, ctypes.byref(self.apply_secondary_buf), REPORT_LEN):
                        self.packet_count += 1

            # 2. Gigabyte / Generic IT8297 direct headers (only on non-Lenovo-Vantage controllers)
            if use_gb:
                for pe in self.ite_effect_pkts.values():
                    if hid.HidD_SetFeature(h, ctypes.byref(pe), REPORT_LEN):
                        self.packet_count += 1

                for pr in self.ite_argb_pkts.values():
                    if hid.HidD_SetFeature(h, ctypes.byref(pr), REPORT_LEN):
                        self.packet_count += 1

                if self.apply_global_buf is not None:
                    if hid.HidD_SetFeature(h, ctypes.byref(self.apply_global_buf), REPORT_LEN):
                        self.packet_count += 1

            return True
        except Exception:
            return False

    def _transmit_current_packets(self, force_send=False):
        """Write pre-allocated packet structs to USB HID controller."""
        with self._hid_io_lock:
            return self._transmit_current_packets_locked(force_send=force_send)

    def _send_blackout(self, state_label="OFF-BEAT BLACKOUT"):
        """Immediately transmit blackout / power-off feature reports across all zones and protocols."""
        # Wake the WMI case thread before blocking on USB HID reports so case & fans drop simultaneously
        self._push_wmi_case_state(False, 0)
        with self._hid_io_lock:
            self._update_packet_structs((0, 0, 0), (0, 0, 0), full_brilliance=True)
            self.last_color = (0, 0, 0)
            self.last_state = state_label
            self._transmit_current_packets_locked(force_send=True)

    def _worker_loop(self):
        """Dedicated event-driven background worker writing strobe & blackout packets to USB HID."""
        last_sent = None
        last_refresh_time = time.time()
        last_loop_time = time.perf_counter()
        seen_epoch = self._reset_epoch

        while self.running:
            flash_rem = getattr(self.engine, "flash_timer", 0.0)
            if flash_rem > 0.0:
                wait_timeout = max(0.001, min(0.008, flash_rem))
            else:
                wait_timeout = 0.025

            self._wake_event.wait(timeout=wait_timeout)

            now_perf = time.perf_counter()
            dt = max(0.001, min(0.05, now_perf - last_loop_time))
            last_loop_time = now_perf

            with self._state_lock:
                self._wake_event.clear()
                if seen_epoch != self._reset_epoch:
                    seen_epoch = self._reset_epoch
                    last_sent = None
                target = self._latest_target
                pending_beats = dict(self._pending_beats)
                for k in self._pending_beats:
                    self._pending_beats[k] = False
                latched_beat_cols = self._pending_beat_colors
                self._pending_beat_colors = None

            if not self.running:
                break

            with self.lock:
                is_enabled = self.enabled
            if not is_enabled:
                continue

            if target is None:
                # Periodic keep-alive refresh during extended blackout
                now_t = time.time()
                if (now_t - last_refresh_time >= 1.5) and last_sent is not None:
                    if last_sent[0] == (0, 0, 0) and last_sent[1] == (0, 0, 0):
                        last_refresh_time = now_t
                        self._send_blackout()
                continue

            c1, c2, strobe_cut, is_dual, vis_state, flash_id = target
            has_pending_beat = any(pending_beats.values())

            if has_pending_beat and latched_beat_cols is not None and max(c1) <= 30 and max(c2) <= 30:
                c1, c2 = latched_beat_cols

            eff_audio = dict(pending_beats) if has_pending_beat else None

            target_rgb1, target_rgb2, full_brilliance = self.engine.generate_colors(
                dt, c1, c2, strobe_cut,
                audio_state=eff_audio, is_dual=is_dual, vis_state=vis_state, flash_id=flash_id
            )

            state_key = (target_rgb1, target_rgb2, full_brilliance)
            now_t = time.time()
            is_blackout = (max(target_rgb1) == 0 and max(target_rgb2) == 0)

            if state_key == last_sent:
                if is_blackout and (now_t - last_refresh_time >= 1.5):
                    last_refresh_time = now_t
                    self._send_blackout()
                continue

            # Atomically update packet structs & transmit under _hid_io_lock, aborting if toggled off mid-frame
            # Pre-check enable/epoch cleanly before waking WMI so WMI BIOS EC transfer overlaps USB HID I/O
            with self._state_lock:
                epoch_changed = (seen_epoch != self._reset_epoch)
            with self.lock:
                still_enabled = self.enabled
            if not self.running or not still_enabled or epoch_changed:
                last_sent = None
                continue

            if is_blackout:
                self._push_wmi_case_state(False, 0)
            else:
                if full_brilliance:
                    wmi_bright = 4
                else:
                    max_lum = max(target_rgb1[0], target_rgb1[1], target_rgb1[2], target_rgb2[0], target_rgb2[1], target_rgb2[2])
                    wmi_bright = max(1, min(4, int((max_lum / 255.0) * 4) + (1 if max_lum > 12 else 0)))
                self._push_wmi_case_state(True, wmi_bright)

            with self._hid_io_lock:
                with self._state_lock:
                    epoch_changed = (seen_epoch != self._reset_epoch)
                with self.lock:
                    still_enabled = self.enabled
                if not self.running or not still_enabled or epoch_changed:
                    last_sent = None
                    continue

                last_sent = state_key
                last_refresh_time = now_t
                self.last_color = target_rgb1
                self.last_state = self.engine.last_state

                self._update_packet_structs(target_rgb1, target_rgb2, full_brilliance=full_brilliance)
                self._transmit_current_packets_locked(force_send=False)

    def toggle_enabled(self):
        """Toggle Lenovo Legion PC RGB lighting on/off."""
        with self.lock:
            self.enabled = not self.enabled
            is_enabled = self.enabled

        with self._state_lock:
            self._reset_epoch += 1
            if not is_enabled:
                for k in self._pending_beats:
                    self._pending_beats[k] = False
                self._pending_beat_colors = None
                self.engine.flash_timer = 0.0

        with self._wmi_lock:
            self._wmi_epoch += 1

        if not is_enabled:
            self._send_blackout(state_label="DISABLED")
        else:
            self._wake_event.set()
            self._wmi_wake_event.set()
        return is_enabled

    def get_telemetry(self):
        """Return dict of live Lenovo Legion RGB hardware status and metrics."""
        with self.lock:
            is_conn = self.connected
            is_en = self.enabled
            name = self.device_name
            vid = self.vendor_id
            pid = self.product_id
        return {
            "connected": is_conn,
            "enabled": is_en,
            "name": name,
            "vid": vid,
            "pid": pid,
            "color": getattr(self, "last_color", (0, 0, 0)),
            "state": getattr(self, "last_state", "IDLE"),
            "packets": getattr(self, "packet_count", 0),
            "wmi_case_connected": getattr(self, "wmi_case_connected", False),
            "wmi_case_status": getattr(self, "wmi_case_status", "UNAVAILABLE"),
            "wmi_packets": getattr(self, "wmi_packet_count", 0),
        }

    def stop(self):
        """Shutdown worker threads, blackout LEDs, and release USB handle."""
        self.running = False
        self._wake_event.set()
        self._wmi_wake_event.set()
        try:
            while not self.color_queue.empty():
                try:
                    self.color_queue.get_nowait()
                except queue.Empty:
                    break
        except Exception:
            pass

        if hasattr(self, "worker_thread") and self.worker_thread.is_alive():
            try:
                self.worker_thread.join(timeout=0.25)
            except Exception:
                pass

        if hasattr(self, "wmi_thread") and self.wmi_thread is not None and self.wmi_thread.is_alive():
            try:
                self.wmi_thread.join(timeout=0.25)
            except Exception:
                pass

        self._send_blackout()

        with self._hid_io_lock:
            with self.lock:
                if self.handle and self.kernel32:
                    try:
                        self.kernel32.CloseHandle(self.handle)
                    except Exception:
                        pass
                    self.handle = None
                    self.connected = False


if __name__ == "__main__":
    print("Testing Lenovo Legion Desktop RGB Controller...")
    mgr = LenovoLegionManager()
    print(f"Connected: {mgr.connected} | Device: {mgr.device_name} | VID=0x{mgr.vendor_id:04X} PID=0x{mgr.product_id:04X}")

    if mgr.connected:
        print("\nSimulating beat flash cycles (Colored fans + Blue Logo / Blackout cuts)...")
        test_sequence = [
            ((255, 0, 50), (0, 220, 255)),   # Red fans, Cyan fans, Blue logo
            ((0, 255, 100), (255, 180, 0)),  # Green fans, Gold fans, Blue logo
            ((255, 0, 255), (0, 150, 255)),  # Magenta fans, Ice Blue fans, Blue logo
        ]
        for idx, (c1, c2) in enumerate(test_sequence, 1):
            print(f"Beat {idx}: FLASH -> Fans {c1} & {c2}, Logo {LENOVO_LOGO_BLUE}")
            mgr.set_colors(c1, c2, strobe_cut=True)
            time.sleep(0.12)
            print(f"Beat {idx}: BLACKOUT -> True Blackout (0, 0, 0)")
            mgr.set_colors((0, 0, 0), (0, 0, 0), strobe_cut=True)
            time.sleep(0.18)

        print("\nTesting blackout and teardown...")
        mgr.stop()
        print("Teardown complete. All LEDs dark.")
    else:
        print("No Lenovo Legion RGB hardware detected.")
