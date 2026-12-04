"""
Configuration, color palettes, strobe modes, and constants.
"""

def detect_max_display_refresh_rate(default_hz=165):
    """
    Detect highest monitor refresh rate across connected displays (e.g. 165Hz),
    falling back to default_hz if unqueryable or not on Windows.
    Matches display scan-out cleanly to prevent temporal screen tearing.
    """
    try:
        from display_manager import query_windows_displays
        displays = query_windows_displays()
        rates = [d["hz"] for d in displays if d.get("hz", 0) > 0]
        if rates:
            return max(rates)
    except Exception:
        pass
    return default_hz


# Window / Display Defaults
DEFAULT_WINDOW_WIDTH = 1360
DEFAULT_WINDOW_HEIGHT = 800
FPS_CAP = detect_max_display_refresh_rate(165)  # Dynamic match for 165Hz / high-refresh displays without tearing

# Audio settings
SAMPLE_RATE = 44100
CHUNK_SIZE = 1024  # ~23.2ms per audio chunk

# Frequency Band definitions (in Hz)
# Bass expanded up to 260Hz to catch kick punch, 808s, and bassline attacks
BASS_FREQ_RANGE = (25, 260)
MID_FREQ_RANGE = (260, 2800)
HIGH_FREQ_RANGE = (2800, 7500)
HIHAT_FREQ_RANGE = (7500, 16000)

# Strobe Modes / Detection Engines
MODE_COLORS_3_0 = "colors3.0"
MODE_COLORS_2_0 = "colors2.0"
MODE_COLORS_1_0 = "colors1.0"
MODE_SMART_RHYTHM = MODE_COLORS_2_0  # Engine alias
MODE_STROBE_2_0 = MODE_COLORS_2_0     # Legacy alias
MODE_CLASSIC_RAPID = MODE_COLORS_1_0  # Engine alias
MODE_PSYCHO_OVERDRIVE = "[OVR] Psycho Overdrive (Ultra)"
MODE_RED_ONLY = "[RED] Red Only"
MODE_BASS_ONLY = "[BASS] Bass Only"
MODE_ALBUM_ART = "[ALBUM] Cover Art Sync"
MODE_MACHINE_GUN = "[BURST] Machine-Gun Multi-Band"
MODE_STROBE_BLITZ = "[BLZ] Hyper Strobe Blitz"
MODE_HARD_STROBE = "Hard Strobe"
MODE_DUAL_STROBE = "Kick + Snare Dual"
MODE_SMOOTH_PULSE = "Smooth Rave Pulse"
MODE_SPECTRUM = "Audio Reactive Spectrum"
MODE_CHAOS_BLITZ = "Chaos Blitz"
MODE_MONOCHROME = "Monochrome Blitz"

STROBE_MODES = [
    MODE_COLORS_2_0,
    MODE_COLORS_3_0,
    MODE_COLORS_1_0,
    MODE_PSYCHO_OVERDRIVE,
    MODE_RED_ONLY,
    MODE_BASS_ONLY,
    MODE_ALBUM_ART,
    MODE_MACHINE_GUN,
    MODE_STROBE_BLITZ,
    MODE_HARD_STROBE,
    MODE_DUAL_STROBE,
    MODE_SMOOTH_PULSE,
    MODE_SPECTRUM,
    MODE_CHAOS_BLITZ,
    MODE_MONOCHROME,
]

# Color Palettes (RGB tuples)
PALETTE_ALBUM_ART = "[ALBUM] Cover Art"

PALETTES = {
    "Cyberpunk": [
        (255, 0, 128),   # Neon Pink / Magenta
        (0, 240, 255),   # Electric Cyan
        (157, 0, 255),   # Neon Purple
        (255, 230, 0),   # Electric Yellow
        (0, 255, 170),   # Mint Neon
    ],
    PALETTE_ALBUM_ART: [
        (0, 240, 255),   # Electric Cyan
        (255, 0, 128),   # Neon Magenta
        (157, 0, 255),   # Violet Flare
        (255, 230, 0),   # Sunburst Gold
        (0, 255, 170),   # Mint Neon
    ],
    "Rave Neon": [
        (0, 255, 90),    # Toxic Neon Green
        (255, 0, 110),   # Hot Pink
        (120, 0, 255),   # Deep Neon Violet
        (255, 115, 0),   # Sunset Orange
        (0, 215, 255),   # Electric Blue
    ],
    "Rainbow Cycle": [
        (255, 0, 0),     # Red
        (255, 127, 0),   # Orange
        (255, 255, 0),   # Yellow
        (0, 255, 0),     # Green
        (0, 255, 255),   # Cyan
        (0, 100, 255),   # Blue
        (180, 0, 255),   # Purple
        (255, 0, 180),   # Hot Pink
    ],
    "Fire & Magma": [
        (255, 25, 25),   # Crimson
        (255, 110, 0),   # Molten Orange
        (255, 210, 0),   # Blazing Gold
        (255, 245, 220), # White Hot Flare
        (180, 0, 40),    # Deep Ember
    ],
    "Electric Ice": [
        (0, 80, 255),    # Deep Electric Blue
        (0, 225, 255),   # Glacial Cyan
        (90, 255, 220),  # Ice Mint
        (240, 250, 255), # Crystal White
        (70, 130, 255),  # Sky Blue
    ],
    "Acid Techno": [
        (57, 255, 20),   # Laser Lime
        (204, 255, 0),   # Acid Yellow
        (255, 255, 255), # Flash White
        (10, 255, 120),  # Bright Emerald
    ],
    "Synthwave 80s": [
        (255, 0, 128),   # Neon Fuchsia
        (114, 9, 183),   # Purple Haze
        (76, 201, 240),  # Miami Cyan
        (247, 37, 133),  # Retro Pink
        (255, 183, 3),   # Golden Sunset
    ],
    "Pastel Dream": [
        (216, 180, 248), # Soft Lavender
        (167, 243, 208), # Soft Mint
        (253, 230, 138), # Soft Peach
        (186, 230, 253), # Baby Blue
        (254, 205, 211), # Pastel Rose
    ],
    "Monochrome Blitz": [
        (255, 255, 255), # Pure White
        (190, 190, 190), # Silver
        (80, 80, 80),    # Dark Charcoal
    ],
    "Pure Red": [
        (255, 0, 0),     # Pure Red
        (220, 0, 0),     # Crimson Red
        (255, 30, 20),   # Scarlet Flare
        (180, 0, 0),     # Deep Dark Red
    ]
}

PALETTE_NAMES = list(PALETTES.keys())

# Solid Color Lighting Presets (Static room and screen illumination)
SOLID_COLORS = [
    ("Red", (255, 0, 0)),
    ("Orange", (255, 95, 0)),
    ("Amber", (255, 175, 0)),
    ("Yellow", (255, 235, 0)),
    ("Lime", (0, 255, 60)),
    ("Mint", (0, 255, 180)),
    ("Cyan", (0, 220, 255)),
    ("Sky Blue", (0, 150, 255)),
    ("Deep Blue", (0, 60, 255)),
    ("Violet", (130, 0, 255)),
    ("Magenta", (255, 0, 140)),
    ("Hot Pink", (255, 60, 180)),
    ("Warm White", (255, 215, 160)),
    ("Pure White", (255, 255, 255)),
]

SOLID_COLOR_NAMES = [name for name, _ in SOLID_COLORS]
SOLID_COLOR_MAP = {name: col for name, col in SOLID_COLORS}

# Default Sensitivity & Decay values
DEFAULT_SENSITIVITY = 1.6
MIN_SENSITIVITY = 0.5
MAX_SENSITIVITY = 3.5

DEFAULT_DECAY_RATE = 16.0    # Balanced, luminous club strobe duration
MIN_DECAY_RATE = 4.0
MAX_DECAY_RATE = 80.0        # Ultra-sharp 1-frame blackout cutoffs

# Pre-Amp Gain Multiplier (AGC Boost)
DEFAULT_PREAMP_GAIN = 2.2
MIN_PREAMP_GAIN = 0.5
MAX_PREAMP_GAIN = 8.0

# Refractory period / cooldown between beats (in seconds)
KICK_COOLDOWN = 0.08
SNARE_COOLDOWN = 0.07
HIHAT_COOLDOWN = 0.05

# Overdrive / Crazy Mode Cooldowns
OVERDRIVE_KICK_COOLDOWN = 0.08
OVERDRIVE_SNARE_COOLDOWN = 0.08
OVERDRIVE_HIHAT_COOLDOWN = 0.035

# HUD Settings
HUD_AUTO_HIDE_DELAY = 3.5
HUD_FADE_SPEED = 4.0
