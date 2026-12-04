"""
colors - Screen Color Strober Synced to Audio Beat
Supports multi-monitor borderless fullscreen, Extreme Crazy Overdrive,
and multi-computer Bluetooth & Network synchronization (Host / Client).
"""

import os
import sys
import time
import numpy as np

os.environ.setdefault("SDL_VIDEO_MINIMIZE_ON_FOCUS_LOSS", "0")
os.environ.setdefault("SDL_HINT_VIDEO_MINIMIZE_ON_FOCUS_LOSS", "0")
import pygame
from config import (
    FPS_CAP,
    MIN_SENSITIVITY,
    MAX_SENSITIVITY,
    MIN_DECAY_RATE,
    MAX_DECAY_RATE,
    MIN_PREAMP_GAIN,
    MAX_PREAMP_GAIN,
    MODE_COLORS_3_0,
    MODE_COLORS_2_0,
    MODE_COLORS_1_0,
    MODE_SMOOTH_PULSE,
    MODE_ALBUM_ART,
    MODE_STROBE_2_0,
    MODE_CLASSIC_RAPID,
    MODE_PSYCHO_OVERDRIVE,
)
from audio_capture import AudioCaptureManager
from visualizer import VisualizerEngine
from hud import HUD
from display_manager import DisplayManager
from sync_manager import SyncManager, ROLE_STANDALONE, ROLE_HOST, ROLE_CLIENT
from razer_chroma import RazerChromaManager
from happylighting import HappyLightingManager
from lenovo_legion import LenovoLegionManager
from media_sync import MediaArtManager
from console_window import PopoutConsoleWindow


class ColorsApp:
    def __init__(self):
        pygame.init()
        pygame.display.set_caption("colors")

        # Display manager for multi-monitor setup
        self.display_mgr = DisplayManager()
        self.screen, self.screen_w, self.screen_h, self.is_dual = self.display_mgr.apply_current_mode()
        try:
            self._hwnd = pygame.display.get_wm_info().get("window")
        except Exception:
            self._hwnd = None
        self.fps_cap = self.display_mgr.get_active_refresh_rate(hwnd=self._hwnd)

        initial_mon = self.display_mgr.monitors[0].rect if self.display_mgr.monitors else None

        # Core subsystems
        self.audio_mgr = AudioCaptureManager()
        self.visualizer = VisualizerEngine(self.screen_w, self.screen_h)
        self.hud = HUD(self.screen_w, self.screen_h)
        self.sync_mgr = SyncManager()
        self.razer_mgr = RazerChromaManager()
        self.happylighting_mgr = HappyLightingManager()
        self.lenovo_mgr = LenovoLegionManager()
        self.media_mgr = MediaArtManager()
        self.last_media_update_count = -1
        self.last_spotify_check = 0.0
        self.last_popout_push = 0.0
        self.console_popout = PopoutConsoleWindow(
            on_dock=self._dock_popout_console,
            on_close=self._close_popout_console,
        )
        self.hud.on_console_popout = self.open_popout_console
        self.hud.on_console_dock = lambda: self.console_popout.close(trigger_dock=True)

        # Default to Album Cover Art Strobe Mode & Engine 3 (colors3.0 Beat-Lock & Drop Impact)
        self.visualizer.set_mode(MODE_ALBUM_ART)
        self.visualizer.engine_name = MODE_COLORS_3_0
        self.visualizer._preferred_smart_engine = MODE_COLORS_3_0
        if hasattr(self.audio_mgr, "set_engine_mode"):
            self.audio_mgr.set_engine_mode(MODE_COLORS_3_0)

        # Engage Crazy Overdrive Mode by default for maximum strobe intensity!
        # Launch in Smart Rhythmic Mode by default (Overdrive accessible via hotkey X or HUD toggle)
        self.audio_mgr.set_overdrive(False)
        self.visualizer.overdrive_mode = False

        if initial_mon:
            self.hud.set_active_monitor(initial_mon)

        self.clock = pygame.time.Clock()
        self.running = True
        self.last_click_time = 0.0

        # Synchronized audio state for Client HUD meters
        self.client_audio_state = {
            "is_kick": False,
            "is_snare": False,
            "is_hihat": False,
            "is_drop": False,
            "bass_level": 0.0,
            "mid_level": 0.0,
            "high_level": 0.0,
            "hihat_level": 0.0,
            "total_level": 0.0,
            "spectrum_bars": np.zeros(24, dtype=np.float32),
            "bpm": 0.0,
            "bpm_confidence": 1.0,
            "raw_waveform": np.zeros(1024, dtype=np.float32),
            "overdrive": False,
            "raw_peak": 0.0,
            "agc_gain": 1.0,
            "preamp_gain": 1.8,
        }
        self.client_last_sync_time = 0.0

    def open_popout_console(self):
        """Launch standalone pop-out telemetry window and clear docked HUD overlay."""
        self.hud.show_console = False
        self.hud.console_popped_out = True
        self.console_popout.open()

    def toggle_popout_console(self):
        """Toggle standalone pop-out telemetry console window."""
        if self.console_popout.is_open():
            self.console_popout.close(trigger_dock=True)
        else:
            self.open_popout_console()

    def _dock_popout_console(self):
        self.hud.console_popped_out = False
        self.hud.show_console = True

    def _close_popout_console(self):
        self.hud.console_popped_out = False

    def on_display_mode_change(self):
        self.screen, self.screen_w, self.screen_h, self.is_dual = self.display_mgr.apply_current_mode()
        try:
            self._hwnd = pygame.display.get_wm_info().get("window")
        except Exception:
            self._hwnd = None
        self.fps_cap = self.display_mgr.get_active_refresh_rate(hwnd=self._hwnd)
        self.visualizer.resize(self.screen_w, self.screen_h)
        initial_mon = self.display_mgr.monitors[0].rect if self.display_mgr.monitors else None
        self.hud.resize(self.screen_w, self.screen_h, initial_mon)

    def cycle_display_mode(self):
        self.display_mgr.cycle_display_mode()
        self.on_display_mode_change()

    def run(self):
        """Main game and render loop."""
        winmm = None
        kernel32 = None
        timer_1ms_active = False
        if sys.platform == "win32":
            try:
                import ctypes
                winmm = ctypes.WinDLL("winmm")
                if winmm.timeBeginPeriod(1) == 0:
                    timer_1ms_active = True
            except Exception:
                winmm = None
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

                p_state = _POWER_THROTTLING(1, 0x1, 0x0)  # Prevent EcoQoS throttling when unfocused
                kernel32.SetProcessInformation(h_proc, 4, ctypes.byref(p_state), ctypes.sizeof(p_state))
                kernel32.SetThreadExecutionState(0x80000000 | 0x00000001 | 0x00000002)
            except Exception:
                kernel32 = None

        self.audio_mgr.start()
        last_perf = time.perf_counter()
        next_frame_t = last_perf
        last_host_sync_time = 0.0
        last_hz_check_time = 0.0

        try:
            while self.running:
                now = time.time()
                now_perf = time.perf_counter()
                dt = min(0.1, max(0.001, now_perf - last_perf))
                last_perf = now_perf

                # 1. Process Event Queue
                for event in pygame.event.get():
                    if event.type == pygame.QUIT:
                        self.running = False
                        break

                    elif event.type == pygame.VIDEORESIZE and self.display_mgr.current_mode == DisplayManager.MODE_WINDOWED:
                        self.screen_w = event.w
                        self.screen_h = event.h
                        self.visualizer.resize(event.w, event.h)
                        self.hud.resize(event.w, event.h)

                    elif event.type == pygame.KEYDOWN:
                        self.hud.notify_interaction()

                        # Text input in Sync Modal
                        if self.hud.handle_text_input(event, self.sync_mgr):
                            continue

                        # Modal Close Handlers
                        if getattr(self.hud, "open_dropdown", None) is not None:
                            if event.key == pygame.K_ESCAPE:
                                self.hud.open_dropdown = None
                                continue

                        if self.hud.show_sync_modal:
                            if event.key in (pygame.K_ESCAPE, pygame.K_n):
                                self.hud.show_sync_modal = False
                                self.hud.entering_custom_host = False
                            continue

                        # Main Keybindings
                        if event.key == pygame.K_ESCAPE:
                            if self.hud.show_console:
                                self.hud.show_console = False
                            else:
                                self.running = False
                        elif event.key in (pygame.K_BACKQUOTE, pygame.K_F12, pygame.K_g) or (event.key == pygame.K_c and (event.mod & (pygame.KMOD_CTRL | pygame.KMOD_ALT | pygame.KMOD_SHIFT))):
                            # Toggle Real-Time Logic & Math Telemetry Console (~ / Shift+C / Ctrl+C / F12 / G)
                            if self.console_popout.is_open():
                                self.console_popout.close(trigger_dock=True)
                            else:
                                self.hud.toggle_console()
                        elif event.key == pygame.K_p and (event.mod & pygame.KMOD_SHIFT):
                            self.toggle_popout_console()
                        elif event.key == pygame.K_x:
                            # Toggle Crazy Overdrive Mode!
                            self.visualizer.toggle_overdrive()
                            self.audio_mgr.set_overdrive(self.visualizer.overdrive_mode)
                        elif event.key == pygame.K_c:
                            # Toggle Razer Chroma Peripheral Lighting
                            self.razer_mgr.toggle_enabled()
                            state_str = "ENABLED" if self.razer_mgr.enabled else "DISABLED"
                            if hasattr(self.hud, "chroma_logs"):
                                t_now = time.time()
                                ts = time.strftime("%H:%M:%S", time.localtime(t_now)) + f".{int((t_now % 1) * 1000):03d}"
                                self.hud.chroma_logs.append(f"[{ts}] [CHROMA] Hardware lighting toggled {state_str}")
                        elif event.key == pygame.K_l:
                            # Toggle HappyLighting Room Lighting
                            self.happylighting_mgr.toggle_enabled()
                        elif event.key == pygame.K_k:
                            # Toggle Lenovo Legion Gaming Desktop RGB Lighting
                            self.lenovo_mgr.toggle_enabled()
                            state_str = "ENABLED" if self.lenovo_mgr.enabled else "DISABLED"
                            if hasattr(self.hud, "chroma_logs"):
                                t_now = time.time()
                                ts = time.strftime("%H:%M:%S", time.localtime(t_now)) + f".{int((t_now % 1) * 1000):03d}"
                                self.hud.chroma_logs.append(f"[{ts}] [LEGION] Desktop RGB toggled {state_str}")
                        elif event.key == pygame.K_a:
                            # Toggle Album Cover Art Strobe Mode & Palette
                            self.visualizer.toggle_album_art_mode()
                        elif event.key in (pygame.K_1, pygame.K_q):
                            # Toggle Bass Only Mode (Sub-Bass & Kick Strobe)
                            self.visualizer.toggle_bass_only()
                        elif event.key in (pygame.K_6,):
                            # Switch directly to colors3.0 Beat-Lock Engine
                            self.visualizer.set_engine(MODE_COLORS_3_0)
                        elif event.key in (pygame.K_2, pygame.K_w):
                            # Set / Toggle colors2.0 Engine (Does not affect light mode)
                            if not self.visualizer.is_colors_2_0_active():
                                self.visualizer.set_engine(MODE_COLORS_2_0)
                            else:
                                self.visualizer.toggle_engine()
                        elif event.key in (pygame.K_3, pygame.K_e):
                            # Set / Toggle colors1.0 Engine (Does not affect light mode)
                            if not self.visualizer.is_colors_1_0_active():
                                self.visualizer.set_engine(MODE_COLORS_1_0)
                            else:
                                self.visualizer.toggle_engine()
                        elif event.key in (pygame.K_4, pygame.K_r):
                            # Toggle Red Only Strobe Mode
                            self.visualizer.toggle_red_only()
                        elif event.key in (pygame.K_5, pygame.K_o, pygame.K_z):
                            # Toggle Static Solid Color Lighting Mode (Override music strobing with solid color)
                            self.visualizer.toggle_solid_color()
                        elif event.key == pygame.K_n:
                            self.hud.toggle_sync_modal()
                        elif event.key in (pygame.K_f, pygame.K_F11) or (event.key == pygame.K_RETURN and (event.mod & pygame.KMOD_ALT)):
                            self.cycle_display_mode()
                        elif event.key == pygame.K_b:
                            self.visualizer.cycle_dual_scheme()
                        elif event.key in (pygame.K_h, pygame.K_TAB):
                            self.hud.toggle_hud()
                        elif event.key == pygame.K_m:
                            self.visualizer.cycle_mode()
                        elif event.key == pygame.K_p:
                            if self.visualizer.is_solid_color_active():
                                self.visualizer.cycle_solid_color()
                            else:
                                self.visualizer.cycle_palette()
                        elif event.key == pygame.K_v:
                            self.visualizer.cycle_style()
                        elif event.key == pygame.K_d:
                            self.audio_mgr.cycle_device()
                        elif event.key == pygame.K_s:
                            self.visualizer.toggle_safe_mode()
                            self.audio_mgr.set_overdrive(self.visualizer.overdrive_mode)
                        elif event.key == pygame.K_t:
                            self.audio_mgr.toggle_demo_mode()
                        elif event.key == pygame.K_UP:
                            new_sens = min(MAX_SENSITIVITY, self.audio_mgr.get_sensitivity() + 0.1)
                            self.audio_mgr.set_sensitivity(new_sens)
                        elif event.key == pygame.K_DOWN:
                            new_sens = max(MIN_SENSITIVITY, self.audio_mgr.get_sensitivity() - 0.1)
                            self.audio_mgr.set_sensitivity(new_sens)
                        elif event.key in (pygame.K_RIGHTBRACKET, pygame.K_PAGEUP, pygame.K_EQUALS):
                            new_gain = min(MAX_PREAMP_GAIN, self.audio_mgr.get_preamp_gain() + 0.2)
                            self.audio_mgr.set_preamp_gain(new_gain)
                        elif event.key in (pygame.K_LEFTBRACKET, pygame.K_PAGEDOWN, pygame.K_MINUS):
                            new_gain = max(MIN_PREAMP_GAIN, self.audio_mgr.get_preamp_gain() - 0.2)
                            self.audio_mgr.set_preamp_gain(new_gain)
                        elif event.key == pygame.K_RIGHT:
                            self.visualizer.set_decay_rate(self.visualizer.decay_rate + 3.0)
                        elif event.key == pygame.K_LEFT:
                            self.visualizer.set_decay_rate(self.visualizer.decay_rate - 3.0)
                        elif event.key == pygame.K_SPACE:
                            self.visualizer.trigger_kick()

                    elif event.type == pygame.MOUSEBUTTONDOWN:
                        if event.button == 1:
                            now_click = time.time()
                            is_double = (now_click - self.last_click_time < 0.35)
                            self.last_click_time = now_click

                            consumed = self.hud.handle_mouse_down(
                                event.pos,
                                self.audio_mgr,
                                self.visualizer,
                                self.display_mgr,
                                self.sync_mgr,
                                self.on_display_mode_change,
                                self.razer_mgr,
                                self.happylighting_mgr,
                                self.lenovo_mgr,
                                self.media_mgr,
                            )
                            if not consumed and is_double and not self.hud.show_sync_modal and not getattr(self.hud, "open_dropdown", None):
                                self.cycle_display_mode()
                        elif event.button == 3:
                            eng_btn = getattr(self.hud, "btn_engine", None)
                            eng_bdg = getattr(self.hud, "badge_engine", None)
                            if (eng_btn and eng_btn.collidepoint(event.pos)) or (eng_bdg and eng_bdg.collidepoint(event.pos)):
                                self.visualizer.set_engine(MODE_COLORS_3_0)

                    elif event.type == pygame.MOUSEBUTTONUP:
                        if event.button == 1:
                            self.hud.handle_mouse_up()

                    elif event.type == pygame.MOUSEMOTION:
                        self.hud.handle_mouse_motion(
                            event.pos, self.audio_mgr, self.visualizer, self.display_mgr, media_mgr=self.media_mgr
                        )

                # 2. Audio & Sync State Processing
                is_client = (self.sync_mgr.role == ROLE_CLIENT)
                is_host = (self.sync_mgr.role == ROLE_HOST)

                if is_client:
                    incoming_packets = self.sync_mgr.get_incoming_beats()

                    if incoming_packets:
                        self.client_last_sync_time = now

                        # Process beat trigger events
                        any_kick = False
                        any_snare = False
                        any_hihat = False
                        any_drop = False
                        for pkt in incoming_packets:
                            if pkt.get("is_drop"):
                                self.visualizer.trigger_drop()
                                any_drop = True
                            if pkt.get("is_kick"):
                                self.visualizer.trigger_kick()
                                any_kick = True
                            if pkt.get("is_snare"):
                                self.visualizer.trigger_snare()
                                any_snare = True
                            if pkt.get("is_hihat"):
                                self.visualizer.trigger_hihat()
                                any_hihat = True

                        # Apply newest full frame synchronization state from host
                        last_pkt = incoming_packets[-1]
                        self.visualizer.apply_sync_packet(last_pkt)

                        # Update client audio state for HUD meters & hardware beat latching
                        self.client_audio_state["is_kick"] = any_kick
                        self.client_audio_state["is_snare"] = any_snare
                        self.client_audio_state["is_hihat"] = any_hihat
                        self.client_audio_state["is_drop"] = any_drop
                        self.client_audio_state["is_paused"] = bool(last_pkt.get("is_paused", False))
                        self.client_audio_state["bpm"] = last_pkt.get("bpm", 0.0)
                        self.client_audio_state["bass_level"] = last_pkt.get("bass_level", 0.0)
                        self.client_audio_state["mid_level"] = last_pkt.get("mid_level", 0.0)
                        self.client_audio_state["high_level"] = last_pkt.get("high_level", 0.0)
                        self.client_audio_state["total_level"] = last_pkt.get("total_level", 0.0)
                        bars = last_pkt.get("spectrum_bars", [])
                        if bars:
                            self.client_audio_state["spectrum_bars"] = np.array(bars, dtype=np.float32)

                    else:
                        self.client_audio_state["is_kick"] = False
                        self.client_audio_state["is_snare"] = False
                        self.client_audio_state["is_hihat"] = False
                        self.client_audio_state["is_drop"] = False
                        # Smooth decay fallback if stream paused or packet delayed
                        if now - self.client_last_sync_time > 0.035:
                            self.visualizer.update_client_fallback(dt)

                    audio_state = self.client_audio_state

                else:
                    # Auto-detect Spotify isolated audio device if Spotify process is running
                    if not getattr(self.audio_mgr, "user_selected_device", False) and (now - self.last_spotify_check >= 2.0):
                        self.last_spotify_check = now
                        if hasattr(self.audio_mgr, "auto_select_spotify"):
                            self.audio_mgr.auto_select_spotify()

                    tl_info = self.media_mgr.get_timeline() if self.media_mgr else {}
                    tl_prog = tl_info.get("progress", 0.0)
                    tl_dur = tl_info.get("duration", 0.0)
                    tl_pos = tl_info.get("position", 0.0)
                    tl_playing = tl_info.get("is_playing", False)
                    if hasattr(self.audio_mgr, "set_timeline_context"):
                        self.audio_mgr.set_timeline_context(tl_prog, tl_dur, tl_playing)
                    if hasattr(self.audio_mgr, "set_track_metadata"):
                        self.audio_mgr.set_track_metadata(
                            tl_info.get("track_bpm", 0.0),
                            tl_info.get("track_bpm_source", ""),
                            tl_info.get("track_key", ""),
                        )

                    audio_state = self.audio_mgr.get_latest_state()

                    # Only consider media paused if capturing from Spotify specifically or if audio is genuinely silent
                    is_spotify_dev = False
                    if hasattr(self.audio_mgr, "devices") and self.audio_mgr.devices:
                        if self.audio_mgr.current_device_index < len(self.audio_mgr.devices):
                            is_spotify_dev = (self.audio_mgr.devices[self.audio_mgr.current_device_index] == "spotify")

                    has_live_audio = (
                        audio_state.get("total_level", 0.0) > 0.015
                        or audio_state.get("raw_peak", 0.0) > 0.002
                        or audio_state.get("is_kick", False)
                        or audio_state.get("is_snare", False)
                        or audio_state.get("is_drop", False)
                    )

                    if has_live_audio:
                        is_paused = False
                    elif is_spotify_dev:
                        is_paused = getattr(self.media_mgr, "is_paused", False)
                    else:
                        is_paused = False

                    audio_state["is_paused"] = is_paused
                    audio_state["is_media_playing"] = tl_playing
                    audio_state["progress"] = tl_prog
                    audio_state["duration"] = tl_dur
                    audio_state["position"] = tl_pos

                    # Keep audio detector synchronized with active engine (colors3.0 / colors2.0 / colors1.0)
                    is_smart = self.visualizer.is_smart_mode_active()
                    if hasattr(self.audio_mgr, "set_smart_mode"):
                        self.audio_mgr.set_smart_mode(is_smart)
                    if hasattr(self.audio_mgr, "set_engine_mode") and hasattr(self.visualizer, "get_active_engine_name"):
                        self.audio_mgr.set_engine_mode(self.visualizer.get_active_engine_name())
                    if hasattr(self.audio_mgr, "set_overdrive"):
                        self.audio_mgr.set_overdrive(self.visualizer.overdrive_mode or self.visualizer.mode in (MODE_CLASSIC_RAPID, MODE_PSYCHO_OVERDRIVE))

                    self.visualizer.update(dt, audio_state)
                    # Feed audio energy into song waveform contour tracker
                    if self.media_mgr and hasattr(self.media_mgr, "update_waveform_energy"):
                        self.media_mgr.update_waveform_energy(audio_state.get("total_level", 0.0))

                # Dynamically sync native album cover art palette (Host / Standalone)
                if not is_client and self.media_mgr.update_count != self.last_media_update_count:
                    self.last_media_update_count = self.media_mgr.update_count
                    self.visualizer.update_album_art_palette(self.media_mgr.get_palette())

                # 3. Update HUD timers
                self.hud.update(dt)

                # 4. Render strobe effects & HUD overlay into backbuffer before hardware dispatch
                self.visualizer.render(
                    self.screen, audio_state, self.display_mgr.monitors, self.is_dual, is_client_sync=is_client
                )
                self.hud.render(
                    self.screen,
                    self.audio_mgr,
                    self.visualizer,
                    self.display_mgr,
                    self.sync_mgr,
                    audio_state,
                    self.is_dual,
                    self.razer_mgr,
                    self.happylighting_mgr,
                    self.lenovo_mgr,
                    self.media_mgr,
                )

                # Dynamically match Windowed monitor refresh rate (165Hz vs 144Hz) if window moved
                if self.display_mgr.current_mode == DisplayManager.MODE_WINDOWED and (now_perf - last_hz_check_time >= 0.50):
                    last_hz_check_time = now_perf
                    self.fps_cap = self.display_mgr.get_active_refresh_rate(hwnd=getattr(self, "_hwnd", None))

                # 4b. Stream deep telemetry to popped-out console window at monitor refresh rate (~144/165 Hz)
                pop_open = self.console_popout.is_open()
                self.hud.console_popped_out = pop_open
                push_interval = 1.0 / max(60.0, float(getattr(self, "fps_cap", FPS_CAP) or FPS_CAP))
                if pop_open and (now_perf - self.last_popout_push >= push_interval):
                    self.last_popout_push = now_perf
                    snap = PopoutConsoleWindow.build_snapshot(
                        audio_state=audio_state,
                        visualizer=self.visualizer,
                        audio_mgr=self.audio_mgr,
                        razer_mgr=self.razer_mgr,
                        lenovo_mgr=self.lenovo_mgr,
                        happylighting_mgr=self.happylighting_mgr,
                        sync_mgr=self.sync_mgr,
                        media_mgr=self.media_mgr,
                        chroma_logs=getattr(self.hud, "chroma_logs", None),
                    )
                    self.console_popout.push_snapshot(snap)

                # 5. Razer Chroma, HappyLighting & Lenovo Legion Hardware Sync (fired right at display swap)
                col_left, col_right, is_strobe = self.visualizer.get_peripheral_colors()
                self.razer_mgr.set_colors(
                    col_left, col_right, strobe_cut=is_strobe,
                    audio_state=audio_state, is_dual=self.is_dual, visualizer=self.visualizer
                )
                self.happylighting_mgr.set_colors(
                    col_left,
                    col_right,
                    strobe_cut=is_strobe,
                    flash_id=self.visualizer.peripheral_flash_id,
                    flash_duration=self.visualizer._get_peripheral_hold_duration(1.0),
                )
                self.lenovo_mgr.set_colors(
                    col_left, col_right, strobe_cut=is_strobe,
                    audio_state=audio_state, is_dual=self.is_dual, visualizer=self.visualizer
                )

                # 6. Broadcast to connected clients (Host only)
                if is_host:
                    is_kick = audio_state.get("is_kick", False)
                    is_snare = audio_state.get("is_snare", False)
                    is_hihat = audio_state.get("is_hihat", False)
                    is_drop = audio_state.get("is_drop", False)
                    has_beat = bool(is_kick or is_snare or is_hihat or is_drop)

                    # Stream at ~83 Hz OR immediately upon any beat event
                    if has_beat or (now_perf - last_host_sync_time >= 0.012):
                        last_host_sync_time = now_perf
                        packet = self.visualizer.get_sync_packet(audio_state, is_beat_event=has_beat)
                        self.sync_mgr.broadcast_beat(packet)

                # 7. Display swap & precision frame pacing (stays full-rate even when unfocused)
                pygame.display.flip()
                target_fps = max(30.0, float(getattr(self, "fps_cap", FPS_CAP) or FPS_CAP))
                frame_period = 1.0 / target_fps
                next_frame_t += frame_period
                now_after = time.perf_counter()
                if next_frame_t < now_after - frame_period:
                    next_frame_t = now_after + frame_period
                else:
                    rem = next_frame_t - now_after
                    if rem > 0.0022:
                        time.sleep(rem - 0.0018)
                    while time.perf_counter() < next_frame_t:
                        time.sleep(0)
                self.clock.tick()

        finally:
            self.console_popout.close()
            self.media_mgr.stop()
            self.lenovo_mgr.stop()
            self.happylighting_mgr.stop()
            self.razer_mgr.stop()
            self.audio_mgr.stop()
            self.sync_mgr.stop()
            if kernel32 is not None:
                try:
                    kernel32.SetThreadExecutionState(0x80000000)
                except Exception:
                    pass
            if timer_1ms_active and winmm is not None:
                try:
                    winmm.timeEndPeriod(1)
                except Exception:
                    pass
            pygame.quit()


# Backward-compatible alias
BeatStrobeApp = ColorsApp


if __name__ == "__main__":
    app = ColorsApp()
    app.run()
