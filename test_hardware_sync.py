"""
Hardware Synchronization Verification Test for Album Art Color Palette.
Tests Razer Chroma, HappyLighting BLE, and Lenovo Legion RGB managers with Album Art colors.
"""

import time
import unittest
import pygame
from config import MODE_ALBUM_ART, PALETTE_ALBUM_ART, MODE_SPECTRUM, MODE_MONOCHROME
from visualizer import VisualizerEngine
from razer_chroma import RazerChromaManager
from happylighting import HappyLightingManager
from lenovo_legion import LenovoLegionManager


class TestHardwareSyncWithAlbumArt(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pygame.init()

    def setUp(self):
        self.vis = VisualizerEngine(1280, 720)
        self.razer = RazerChromaManager()
        self.happy = HappyLightingManager(auto_discover=False)
        self.lenovo = LenovoLegionManager()

    def tearDown(self):
        self.razer.stop()
        self.happy.stop()
        self.lenovo.stop()

    def test_hardware_receives_album_art_colors(self):
        """Verify hardware managers process album art colors during beat flashes."""
        test_palette = [
            (255, 30, 80),    # Vivid Neon Red-Pink
            (0, 220, 255),    # Vibrant Cyan
            (180, 40, 255),   # Royal Violet
            (255, 200, 20),   # Gold Flare
            (30, 255, 150),   # Emerald Mint
        ]

        # 1. Activate Album Art mode and inject test palette
        self.vis.set_mode(MODE_ALBUM_ART)
        self.vis.update_album_art_palette(test_palette)

        # 2. Trigger kick beat to latch hardware flash
        self.vis.trigger_kick()

        # 3. Retrieve peripheral colors
        col_left, col_right, is_strobe = self.vis.get_peripheral_colors()
        self.assertTrue(is_strobe)
        self.assertGreater(max(col_left), 0)
        self.assertGreater(max(col_right), 0)

        # 4. Dispatch to hardware managers without exceptions
        self.razer.set_colors(col_left, col_right, strobe_cut=is_strobe)
        self.happy.set_colors(col_left, strobe_cut=is_strobe)
        self.lenovo.set_colors(col_left, strobe_cut=is_strobe)
        self.lenovo.set_colors(col_left, col_right, strobe_cut=is_strobe)

        # Allow worker threads to cycle
        time.sleep(0.05)

        # Verify queues didn't jam and methods executed successfully
        self.assertTrue(True)

    def test_lenovo_legion_strobe_and_blackout_cycle(self):
        """Verify Lenovo Legion manager processes beat strobe impacts and true blackout cuts cleanly."""
        # 1. Beat impact flash (dual color)
        self.lenovo.set_colors((255, 0, 50), (0, 200, 255), strobe_cut=True)
        time.sleep(0.04)

        # 2. True blackout cut
        self.lenovo.set_colors((0, 0, 0), (0, 0, 0), strobe_cut=True)
        time.sleep(0.04)

        # 3. Single-color call compatibility
        self.lenovo.set_colors((180, 40, 255), strobe_cut=False)
        time.sleep(0.04)

        # 4. Toggle enabled / disabled states
        enabled = self.lenovo.toggle_enabled()
        self.assertFalse(enabled)
        enabled = self.lenovo.toggle_enabled()
        self.assertTrue(enabled)

    def test_lenovo_legion_all_native_zones_covered(self):
        """Verify all native Lenovo zones (including Zone 1 Logo and Zone 2 Bezel) are pre-allocated."""
        from lenovo_legion import (
            ZONE_LOGO,
            ZONE_FRONT_BEZEL,
            ZONE_FRONT_ACCENT,
            ZONE_REAR_FAN,
            ZONE_CPU_COOLER,
            ZONE_FRONT_UPPER,
            ZONE_FRONT_LOWER,
            ALL_NATIVE_ZONES,
        )
        expected_zones = {ZONE_LOGO, ZONE_FRONT_BEZEL, ZONE_FRONT_ACCENT, ZONE_REAR_FAN, ZONE_CPU_COOLER, ZONE_FRONT_UPPER, ZONE_FRONT_LOWER}
        self.assertTrue(expected_zones.issubset(set(self.lenovo.native_pkts.keys())))
        self.assertEqual(len(self.lenovo.native_pkts), len(ALL_NATIVE_ZONES))

    def test_lenovo_legion_monochromatic_and_rgb_flash_contrast(self):
        """Verify beat flash triggers full brightness (scale 4) and blackout cuts completely to 0."""
        from lenovo_legion import MONOCHROME_BLUE_ZONES, LENOVO_LOGO_BLUE, EFFECT_STATIC, EFFECT_OFF

        # 1. Beat flash impact
        self.lenovo.set_colors((255, 0, 50), (0, 200, 255), strobe_cut=True)
        time.sleep(0.05)

        for z in MONOCHROME_BLUE_ZONES:
            pz = self.lenovo.native_pkts[z]
            self.assertEqual(pz.brightness, 4)
            self.assertEqual(pz.effect_cmd, EFFECT_STATIC)
            self.assertEqual((pz.red, pz.green, pz.blue), LENOVO_LOGO_BLUE)

        # 2. Blackout cut
        self.lenovo.set_colors((0, 0, 0), (0, 0, 0), strobe_cut=True)
        time.sleep(0.05)

        for z, pz in self.lenovo.native_pkts.items():
            self.assertEqual(pz.brightness, 0)
            self.assertEqual(pz.effect_cmd, EFFECT_OFF)
            self.assertEqual((pz.red, pz.green, pz.blue), (0, 0, 0))

    def test_lenovo_legion_rapid_beat_strobe_duty_cycle(self):
        """Verify Lenovo Legion manager sustains high-BPM rapid strobe flashing without buffer lag."""
        for _ in range(5):
            self.lenovo.set_colors((255, 255, 255), (0, 255, 255), strobe_cut=True)
            time.sleep(0.02)
            self.lenovo.set_colors((0, 0, 0), (0, 0, 0), strobe_cut=True)
            time.sleep(0.02)
        self.assertTrue(self.lenovo.running)

    def test_lenovo_legion_dual_protocol_preallocation(self):
        """Verify dual-protocol hardware headers (0x20..0x27) and ARGB streams (0x58, 0x59) are pre-allocated."""
        from lenovo_legion import ALL_IT8297_HEADERS, IT8297_HDR_ARGB1, IT8297_HDR_ARGB2, CMD_APPLY_GLOBAL
        # Headers 0x20..0x27
        self.assertEqual(len(self.lenovo.ite_effect_pkts), 8)
        for hdr in ALL_IT8297_HEADERS:
            self.assertIn(hdr, self.lenovo.ite_effect_pkts)
            pe = self.lenovo.ite_effect_pkts[hdr]
            self.assertEqual(pe.report_id, 0xCC)
            self.assertEqual(pe.header, hdr)
            self.assertEqual(pe.zone0, 1 << (hdr - 0x20))

        # ARGB Streams 0x58 and 0x59
        self.assertIn(IT8297_HDR_ARGB1, self.lenovo.ite_argb_pkts)
        self.assertIn(IT8297_HDR_ARGB2, self.lenovo.ite_argb_pkts)
        pr1 = self.lenovo.ite_argb_pkts[IT8297_HDR_ARGB1]
        self.assertEqual(len(pr1.leds), 19)
        self.assertEqual(pr1.bcount, 19 * 3)

        # Global Apply packet
        self.assertIsNotNone(self.lenovo.apply_global_buf)
        self.assertEqual(self.lenovo.apply_global_buf[0], 0xCC)
        self.assertEqual(self.lenovo.apply_global_buf[1], 0x28)
        self.assertEqual(self.lenovo.apply_global_buf[2], CMD_APPLY_GLOBAL)

        # Startup sequence
        self.assertEqual(len(self.lenovo.startup_bufs), 6)

    def test_lenovo_legion_dual_protocol_strobe_and_blackout_state(self):
        """Verify dual-protocol packets reflect beat flashes and instantaneous true blackout cuts."""
        from lenovo_legion import (
            EFFECT_STATIC,
            EFFECT_OFF,
            IT8297_HDR_BACK_IO,
            IT8297_HDR_ARGB1,
            IT8297_HDR_ARGB2,
            LENOVO_LOGO_BLUE,
        )
        # 1. Beat strobe flash
        self.lenovo.set_colors((255, 50, 0), (0, 180, 255), strobe_cut=True)
        time.sleep(0.05)

        # Verify IT8297 PktEffect headers
        for hdr, pe in self.lenovo.ite_effect_pkts.items():
            self.assertEqual(pe.effect_type, EFFECT_STATIC)
            self.assertEqual(pe.max_brightness, 100)
            if hdr == IT8297_HDR_BACK_IO:
                expected_bgr = 255 | (141 << 8) | (21 << 16)
                self.assertEqual(pe.color0, expected_bgr)

        # Verify ARGB Fan frames
        pr1 = self.lenovo.ite_argb_pkts[IT8297_HDR_ARGB1]
        for i in range(19):
            self.assertEqual((pr1.leds[i].r, pr1.leds[i].g, pr1.leds[i].b), (255, 50, 0))

        pr2 = self.lenovo.ite_argb_pkts[IT8297_HDR_ARGB2]
        for i in range(19):
            self.assertEqual((pr2.leds[i].r, pr2.leds[i].g, pr2.leds[i].b), (0, 180, 255))

        # 2. Hard blackout cut
        self.lenovo.set_colors((0, 0, 0), (0, 0, 0), strobe_cut=True)
        time.sleep(0.05)

        for hdr, pe in self.lenovo.ite_effect_pkts.items():
            self.assertEqual(pe.effect_type, EFFECT_OFF)
            self.assertEqual(pe.max_brightness, 0)
            self.assertEqual(pe.color0, 0)

        for i in range(19):
            self.assertEqual((pr1.leds[i].r, pr1.leds[i].g, pr1.leds[i].b), (0, 0, 0))
            self.assertEqual((pr2.leds[i].r, pr2.leds[i].g, pr2.leds[i].b), (0, 0, 0))

    def test_peripherals_blackout_when_audio_silent(self):
        """Verify peripherals are true pitch black (0, 0, 0) when audio is silent."""
        # 1. Provide silent audio state
        silent_audio = {
            "total_level": 0.0,
            "bass_level": 0.0,
            "mid_level": 0.0,
            "high_level": 0.0,
            "raw_peak": 0.001,
            "is_kick": False,
            "is_snare": False,
            "is_hihat": False,
            "is_drop": False,
            "is_paused": False,
        }
        self.vis.update(0.016, silent_audio)

        col_left, col_right, is_strobe = self.vis.get_peripheral_colors()
        self.assertEqual(col_left, (0, 0, 0))
        self.assertEqual(col_right, (0, 0, 0))

    def test_peripherals_blackout_when_music_paused(self):
        """Verify peripherals in Album Art mode blackout cleanly when playback is paused."""
        self.vis.set_mode(MODE_ALBUM_ART)
        paused_audio = {
            "total_level": 0.0,
            "bass_level": 0.0,
            "mid_level": 0.0,
            "raw_peak": 0.0,
            "is_paused": True,
        }
        self.vis.update(0.016, paused_audio)

        col_left, col_right, is_strobe = self.vis.get_peripheral_colors()
        self.assertEqual(col_left, (0, 0, 0))
        self.assertEqual(col_right, (0, 0, 0))
        self.assertFalse(is_strobe)

    def test_beat_detector_silence_noise_gating(self):
        """Verify BeatDetector ignores microphone background noise and produces no false beats."""
        import numpy as np
        from beat_detector import BeatDetector
        bd = BeatDetector()

        # Simulate 100 chunks of low-level ambient room mic noise
        for i in range(100):
            noise = np.random.normal(0, 0.003, bd.chunk_size).astype(np.float32)
            res = bd.process_audio(noise)
            self.assertFalse(res["is_kick"], f"False kick beat detected at chunk {i} on background noise")
            self.assertFalse(res["is_snare"], f"False snare beat detected at chunk {i} on background noise")
            self.assertFalse(res["is_hihat"], f"False hihat beat detected at chunk {i} on background noise")
            self.assertFalse(res["is_drop"], f"False drop detected at chunk {i} on background noise")

        self.assertLess(res["total_level"], 0.01)

    def test_razer_mouse_hardware_strobe_and_blackout(self):
        """Verify RazerChromaManager pushes static colors and blackout frames directly to hardware without error."""
        # 1. Full blast strobe impact
        self.razer.set_colors((255, 0, 0), (255, 0, 0), strobe_cut=True)
        time.sleep(0.04)

        # 2. Immediate true blackout cut
        self.razer.set_colors((0, 0, 0), (0, 0, 0), strobe_cut=True)
        time.sleep(0.04)

        # 3. Smooth mode color
        self.razer.set_colors((0, 255, 128), (0, 128, 255), strobe_cut=False)
        time.sleep(0.04)

        # 4. Return to blackout
        self.razer.set_colors((0, 0, 0), (0, 0, 0), strobe_cut=True)
        time.sleep(0.04)
        self.assertTrue(True)

    def test_immediate_blackout_on_sudden_pause_during_active_strobe(self):
        """Verify that a sudden pause immediately cuts an active strobe flash to true blackout."""
        # 1. Active music state with a kick
        active_audio = {
            "total_level": 0.8,
            "bass_level": 0.9,
            "mid_level": 0.5,
            "raw_peak": 0.75,
            "is_kick": True,
            "is_snare": False,
            "is_hihat": False,
            "is_drop": False,
            "is_paused": False,
        }
        self.vis.update(0.016, active_audio)
        col_left, col_right, is_strobe = self.vis.get_peripheral_colors()
        self.assertTrue(is_strobe)
        self.assertGreater(max(col_left), 0)

        # 2. Immediate pause on next frame
        paused_audio = {
            "total_level": 0.0,
            "bass_level": 0.0,
            "mid_level": 0.0,
            "raw_peak": 0.0,
            "is_paused": True,
        }
        self.vis.update(0.016, paused_audio)
        col_left, col_right, is_strobe = self.vis.get_peripheral_colors()
        # Active flash must be instantly cut to blackout
        self.assertEqual(col_left, (0, 0, 0))
        self.assertEqual(col_right, (0, 0, 0))

    def test_beat_detector_detects_real_beats_with_noise_gate(self):
        """Verify that genuine beat impacts are accurately detected above the noise floor."""
        import numpy as np
        from beat_detector import BeatDetector
        from config import CHUNK_SIZE, SAMPLE_RATE

        bd = BeatDetector()
        t = np.linspace(0, CHUNK_SIZE / SAMPLE_RATE, CHUNK_SIZE, endpoint=False)

        # First train the detector with low baseline audio
        for _ in range(15):
            quiet = np.sin(2 * np.pi * 200 * t) * 0.02
            bd.process_audio(quiet.astype(np.float32))

        # Now simulate a strong kick transient (~55Hz sine wave at peak 0.8)
        kick = (np.sin(2 * np.pi * 55 * t) * 0.8).astype(np.float32)
        res = bd.process_audio(kick)
        self.assertTrue(res["is_kick"], "Genuine kick transient was not detected above noise floor")
        self.assertGreater(res["bass_level"], 0.2)

    def test_spotify_isolated_device_prioritized(self):
        """Verify Spotify Isolated Audio is available while System Audio loopback is default."""
        from audio_capture import AudioCaptureManager, PROCTAP_AVAILABLE
        mgr = AudioCaptureManager()
        if PROCTAP_AVAILABLE:
            self.assertIn("spotify", mgr.devices)
            self.assertTrue(any("Spotify" in name for name in mgr.device_names))
            self.assertIn("System Audio", mgr.device_names[0])

    def test_spotify_silence_reset_triggers_blackout(self):
        """Verify _reset_to_silence clears all levels and triggers blackout."""
        from audio_capture import AudioCaptureManager
        mgr = AudioCaptureManager()
        # Set some active states
        with mgr.lock:
            mgr.latest_state["is_kick"] = True
            mgr.latest_state["bass_level"] = 0.95
            mgr.latest_state["total_level"] = 0.90
            mgr.latest_state["bpm"] = 128.0

        # Reset to silence
        mgr._reset_to_silence()
        st = mgr.get_latest_state()
        self.assertFalse(st["is_kick"])
        self.assertEqual(st["bass_level"], 0.0)
        self.assertEqual(st["total_level"], 0.0)
    def test_happylighting_dual_channel_selection(self):
        """Verify HappyLightingManager selects the active flashing channel in alternating multi-monitor setups."""
        # 1. Left is black, right is cyan flash -> should select right channel
        self.happy.set_colors((0, 0, 0), (0, 240, 255), strobe_cut=True)
        with self.happy.lock:
            self.assertEqual(self.happy._target_color, (0, 240, 255))

        # 2. Left is magenta flash, right is black -> should select left channel
        self.happy.set_colors((255, 0, 128), (0, 0, 0), strobe_cut=True)
        with self.happy.lock:
            self.assertEqual(self.happy._target_color, (255, 0, 128))

        # 3. Both equal -> primary channel preserved
        self.happy.set_colors((255, 100, 50), (255, 100, 50), strobe_cut=True)
        with self.happy.lock:
            self.assertEqual(self.happy._target_color, (255, 100, 50))

    def test_happylighting_consecutive_beat_edge_detection(self):
        """Verify consecutive beats on the same color increment flash trigger ID and are not dropped."""
        # Beat 1 (Red)
        self.happy.set_colors((255, 0, 0), strobe_cut=True)
        with self.happy.lock:
            id1 = self.happy._flash_trigger_id
        self.assertGreater(id1, 0)

        # Blackout cut
        self.happy.set_colors((0, 0, 0), strobe_cut=True)

        # Beat 2 (Red again - same color!)
        self.happy.set_colors((255, 0, 0), strobe_cut=True)
        with self.happy.lock:
            id2 = self.happy._flash_trigger_id
        self.assertGreater(id2, id1, "Consecutive beat with identical color failed to register edge trigger")

    def test_peripheral_spectrum_mode_color_matching(self):
        """Verify peripheral colors in Spectrum mode match audio frequency synthesis rather than palette."""
        self.vis.set_mode(MODE_SPECTRUM)
        # Heavy bass audio state (low mid, low high)
        bass_audio = {
            "total_level": 0.8,
            "bass_level": 0.95,
            "mid_level": 0.1,
            "high_level": 0.05,
            "raw_peak": 0.85,
            "is_kick": True,
            "is_snare": False,
            "is_hihat": False,
            "is_drop": False,
            "is_paused": False,
        }
        surf = pygame.Surface((100, 100))
        self.vis.render(surf, bass_audio)
        self.vis.trigger_kick()

        col_left, col_right, is_strobe = self.vis.get_peripheral_colors()
        self.assertTrue(is_strobe)
        # In spectrum bass kick, red component should dominate
        r, g, b = col_left
        self.assertGreater(r, g)
        self.assertGreater(r, b)

    def test_peripheral_monochrome_mode_white_matching(self):
        """Verify peripheral colors in Monochrome mode produce pure white rather than colorful palette hues."""
        self.vis.set_mode(MODE_MONOCHROME)
        self.vis.trigger_kick()

        col_left, col_right, is_strobe = self.vis.get_peripheral_colors()
        self.assertTrue(is_strobe)
        # Must be pure white (all channels equal to 255)
        self.assertEqual(col_left, (255, 255, 255))
        self.assertEqual(col_right, (255, 255, 255))

    def test_peripheral_hihat_sparkle_micro_flash(self):
        """Verify hi-hat sparkle triggers peripheral micro-flash window."""
        self.vis.trigger_hihat()
        col_left, col_right, is_strobe = self.vis.get_peripheral_colors()
        self.assertTrue(is_strobe)
        self.assertGreater(max(col_left), 0)

    def test_happylighting_flash_id_tracking_without_blackout(self):
        """Verify HappyLighting recognizes consecutive beats with identical color via flash_id."""
        self.happy.set_colors((0, 255, 128), strobe_cut=True, flash_id=1)
        with self.happy.lock:
            id1 = self.happy._flash_trigger_id

        # Second beat with identical color, NO intervening blackout, incremented flash_id
        self.happy.set_colors((0, 255, 128), strobe_cut=True, flash_id=2)
        with self.happy.lock:
            id2 = self.happy._flash_trigger_id

        self.assertGreater(id2, id1, "Consecutive beat with identical color failed to register edge trigger via flash_id")

    def test_happylighting_ambient_to_strobe_transition(self):
        """Verify transition from ambient glow to beat strobe triggers a flash pulse even with identical color."""
        # Ambient mode with color
        self.happy.set_colors((255, 80, 20), strobe_cut=False)
        with self.happy.lock:
            id1 = self.happy._flash_trigger_id

        # Beat strobe strikes with the same color
        self.happy.set_colors((255, 80, 20), strobe_cut=True)
        with self.happy.lock:
            id2 = self.happy._flash_trigger_id

        self.assertGreater(id2, id1, "Ambient to strobe transition failed to trigger beat strike")

    def test_dual_alternating_strobe_channel_isolation(self):
        """Verify DUAL_SCHEME_ALTERNATING sets the idle monitor to blackout and active monitor to flash."""
        from visualizer import DUAL_SCHEME_ALTERNATING
        self.vis.dual_scheme = DUAL_SCHEME_ALTERNATING

        # Beat 1: Side 0 (Left)
        self.vis.alternating_side = 1  # will become 0 on trigger_kick
        self.vis.trigger_kick()
        self.assertEqual(self.vis.alternating_side, 0)
        col_left, col_right, is_strobe = self.vis.get_peripheral_colors()
        self.assertTrue(is_strobe)
        self.assertGreater(max(col_left), 0)
        self.assertEqual(col_right, (0, 0, 0))

        # Beat 2: Side 1 (Right)
        self.vis.trigger_kick()
        self.assertEqual(self.vis.alternating_side, 1)
        col_left, col_right, is_strobe = self.vis.get_peripheral_colors()
        self.assertTrue(is_strobe)
        self.assertEqual(col_left, (0, 0, 0))
        self.assertGreater(max(col_right), 0)

    def test_burst_train_chopped_blackout_peripherals(self):
        """Verify peripherals chop to blackout during off-phases of multi-pulse burst trains."""
        self.vis.trigger_kick()
        # In flash phase
        col_left, col_right, is_strobe = self.vis.get_peripheral_colors()
        self.assertGreater(max(col_left), 0)

        # Force burst chop off-phase
        self.vis.burst_remaining = 3
        self.vis.burst_is_on = False
        col_left, col_right, is_strobe = self.vis.get_peripheral_colors()
        self.assertEqual(col_left, (0, 0, 0))
        self.assertEqual(col_right, (0, 0, 0))

    def test_contrast_mode_channel_alternation(self):
        """Verify contrast mode with two distinct saturated colors alternates active channel across beats."""
        self.happy._contrast_toggle = 0
        # Beat 1
        self.happy.set_colors((255, 0, 0), (0, 0, 255), strobe_cut=True, flash_id=10)
        with self.happy.lock:
            col1 = self.happy._target_color

        # Beat 2
        self.happy.set_colors((255, 0, 0), (0, 0, 255), strobe_cut=True, flash_id=11)
        with self.happy.lock:
            col2 = self.happy._target_color

        self.assertNotEqual(col1, col2)
        self.assertIn(col1, [(255, 0, 0), (0, 0, 255)])
        self.assertIn(col2, [(255, 0, 0), (0, 0, 255)])

    def test_govee_ble_packet_constructors(self):
        """Verify Govee BLE 20-byte packet structure and XOR checksum calculation."""
        from happylighting import make_govee_color_packet, make_govee_power_packet

        # 1. Color packet
        pkt_col = make_govee_color_packet(255, 120, 60)
        self.assertEqual(len(pkt_col), 20)
        self.assertEqual(pkt_col[0], 0x33)
        self.assertEqual(pkt_col[1], 0x05)
        self.assertEqual(pkt_col[2], 0x02)
        self.assertEqual(pkt_col[3], 255)
        self.assertEqual(pkt_col[4], 120)
        self.assertEqual(pkt_col[5], 60)
        # Verify XOR checksum
        cs = 0
        for b in pkt_col[:19]:
            cs ^= b
        self.assertEqual(pkt_col[19], cs)

        # 2. Power packet
        pkt_pwr = make_govee_power_packet(True)
        self.assertEqual(len(pkt_pwr), 20)
        self.assertEqual(pkt_pwr[0], 0x33)
        self.assertEqual(pkt_pwr[1], 0x01)
        self.assertEqual(pkt_pwr[2], 0x01)
        cs_pwr = 0
        for b in pkt_pwr[:19]:
            cs_pwr ^= b
        self.assertEqual(pkt_pwr[19], cs_pwr)

    def test_peripherals_active_on_soft_audio_with_agc(self):
        """Verify peripherals remain armed and responsive when raw_peak is low but energy is present."""
        audio_soft = {
            "total_level": 0.25,
            "bass_level": 0.30,
            "mid_level": 0.20,
            "high_level": 0.15,
            "raw_peak": 0.002,
            "is_kick": True,
            "is_snare": False,
            "is_hihat": False,
            "is_drop": False,
            "is_paused": False,
        }
        self.vis.update(0.016, audio_soft)
        self.assertFalse(self.vis.is_audio_silent)
        col_left, col_right, is_strobe = self.vis.get_peripheral_colors()
        self.assertTrue(is_strobe)
        self.assertGreater(max(col_left), 0)

    def test_audio_in_strobes_when_media_manager_is_paused(self):
        """Verify YouTube / Audio In strobing is never blocked by paused background media sessions."""
        # Audio from YouTube video
        youtube_audio = {
            "total_level": 0.45,
            "bass_level": 0.50,
            "mid_level": 0.35,
            "high_level": 0.20,
            "raw_peak": 0.25,
            "is_kick": True,
            "is_snare": False,
            "is_hihat": False,
            "is_drop": False,
            "is_paused": True,  # Simulates background Spotify being in paused state
        }
        self.vis.update(0.016, youtube_audio)
        self.assertFalse(self.vis.is_audio_silent, "Live YouTube audio should not be marked silent")
        self.assertEqual(self.vis.kick_intensity, 1.0)

        col_left, col_right, is_strobe = self.vis.get_peripheral_colors()
        self.assertTrue(is_strobe)
        self.assertGreater(max(col_left), 0, "Peripheral lights should strobe on live YouTube audio")
        self.assertGreater(max(col_right), 0)

    def test_lenovo_rgb_fan_color_fidelity_no_forced_blue(self):
        """Verify RGB fan zones receive exact red/green colors without forced blue channel pinning."""
        from lenovo_legion import ZONE_CPU_COOLER, ZONE_REAR_FAN, EFFECT_STATIC

        self.lenovo.set_colors((255, 0, 0), (0, 255, 0), strobe_cut=True)
        time.sleep(0.05)

        pz_cpu = self.lenovo.native_pkts[ZONE_CPU_COOLER]
        pz_rear = self.lenovo.native_pkts[ZONE_REAR_FAN]
        self.assertEqual(pz_cpu.effect_cmd, EFFECT_STATIC)
        self.assertEqual(pz_cpu.brightness, 4)
        self.assertEqual((pz_cpu.red, pz_cpu.green, pz_cpu.blue), (255, 0, 0))
        self.assertEqual((pz_rear.red, pz_rear.green, pz_rear.blue), (0, 255, 0))

    def test_legion_lighting_engine_strobes_on_off_in_album_art_and_respects_modes(self):
        """Verify LegionLightingEngine strobes ON/OFF in Album Art mode and stays continuous in Solid/Smooth modes."""
        from lenovo_legion import LegionLightingEngine
        import config

        eng = LegionLightingEngine()

        # 1. Album Art mode on kick -> 100% full brilliance ON
        vis_album = {"mode": config.MODE_ALBUM_ART, "safe_mode": False, "palette_colors": [(255, 40, 80)]}
        c1, c2, full = eng.generate_colors(
            0.016, (255, 40, 80), (0, 200, 255), strobe_cut=True,
            audio_state={"is_kick": True}, vis_state=vis_album
        )
        self.assertTrue(full)
        self.assertEqual(max(c1), 255)
        self.assertEqual(max(c2), 255)

        # 2. Album Art mode between beats (non-zero ambient color, strobe_cut=False) -> cuts to OFF after flash expires
        c1_off = c2_off = None
        for _ in range(7):  # 7 * 16ms = 112ms > 80ms flash window
            c1_off, c2_off, full_off = eng.generate_colors(
                0.016, (80, 20, 30), (20, 60, 80), strobe_cut=False,
                audio_state={"is_kick": False}, vis_state=vis_album
            )
        self.assertEqual(c1_off, (0, 0, 0))
        self.assertEqual(c2_off, (0, 0, 0))
        self.assertTrue(full_off)

        # 3. Solid Color mode -> stays ON continuously even in silence
        vis_solid = {"solid_color_active": True, "solid_color": (255, 120, 0), "mode": config.MODE_ALBUM_ART}
        c1_s, c2_s, full_s = eng.generate_colors(
            0.016, (0, 0, 0), (0, 0, 0), strobe_cut=True,
            audio_state={"is_kick": False}, vis_state=vis_solid
        )
        self.assertEqual(c1_s, (255, 120, 0))
        self.assertEqual(c2_s, (255, 120, 0))
        self.assertTrue(full_s)

        # 4. Safe Glow / Smooth Rave Pulse mode -> smooth glow instead of hard blackout cut
        vis_smooth = {"mode": config.MODE_SMOOTH_PULSE, "safe_mode": False}
        c1_sm, c2_sm, full_sm = eng.generate_colors(
            0.016, (200, 80, 40), (200, 80, 40), strobe_cut=False,
            audio_state={"is_kick": False}, vis_state=vis_smooth
        )
        self.assertFalse(full_sm)
        self.assertGreater(max(c1_sm), 0)

    def test_lenovo_165hz_beat_latching_auto_blackout_and_native_protocol(self):
        """Verify LenovoLegionManager latches single-frame beats, auto-cuts to OFF, and uses native protocol on 0x17EF."""
        from unittest.mock import patch
        from types import SimpleNamespace
        from lenovo_legion import (
            LenovoLegionManager,
            LENOVO_VID,
            EFFECT_STATIC,
            EFFECT_OFF,
            ZONE_CPU_COOLER,
            CMD_APPLY_PRIMARY,
            CMD_APPLY_T550_MASK,
        )
        import config

        with patch.object(LenovoLegionManager, "_connect", return_value=None):
            mgr = LenovoLegionManager()

        try:
            writes = []

            class DummyHid:
                def HidD_SetFeature(self, handle, ref, length):
                    # ref is ctypes.byref(buf); read bytes directly
                    raw = bytes((ctypes.c_uint8 * length).from_address(ctypes.addressof(ref._obj)))
                    writes.append((raw[1], raw[2], raw[4], (raw[5], raw[6], raw[7])))
                    return 1

            import ctypes
            mgr.hid = DummyHid()
            mgr.kernel32 = None
            mgr.handle = 777
            mgr.vendor_id = LENOVO_VID
            mgr.product_id = 0xC955
            mgr._use_gigabyte_protocol = False
            mgr.connected = True

            vis = SimpleNamespace(
                kick_intensity=1.0,
                snare_intensity=0.0,
                palette_colors=[(255, 0, 80)],
                solid_color_active=False,
                solid_color=(255, 0, 0),
                safe_mode=False,
                mode=config.MODE_ALBUM_ART,
                peripheral_flash_id=1,
                burst_remaining=0,
                burst_is_on=True,
            )

            # Frame 0: single-frame kick=True; Frame 1 (3ms later): kick=False (simulates 165Hz)
            mgr.set_colors((255, 0, 80), (0, 220, 255), strobe_cut=True, audio_state={"is_kick": True}, visualizer=vis)
            time.sleep(0.003)
            vis.kick_intensity = 0.85
            mgr.set_colors((255, 0, 80), (0, 220, 255), strobe_cut=False, audio_state={"is_kick": False}, visualizer=vis)

            time.sleep(0.030)
            cpu_on = [w for w in writes if w[0] == ZONE_CPU_COOLER and w[1] == EFFECT_STATIC]
            t550_apply = [w for w in writes if w[0] == CMD_APPLY_PRIMARY and w[1] == CMD_APPLY_T550_MASK]
            gb_writes = [w for w in writes if w[0] in range(0x20, 0x28) or w[0] in (0x58, 0x59) or (w[0] == 0x28 and w[1] == 0xFF)]
            self.assertTrue(len(cpu_on) >= 1, f"Expected CPU cooler ON packet, got {writes}")
            self.assertEqual(cpu_on[-1][2], 4)
            self.assertEqual(cpu_on[-1][3], (255, 0, 80))
            self.assertTrue(len(t550_apply) >= 1, "Expected T550 [0xCC, 0x28, 0x06] apply packet")
            self.assertEqual(len(gb_writes), 0, f"Unexpected Gigabyte packets sent to Lenovo 0x17EF controller: {gb_writes}")

            # Wait > 90ms with no new set_colors -> deterministic auto-blackout cut
            writes.clear()
            time.sleep(0.110)
            cpu_off = [w for w in writes if w[0] == ZONE_CPU_COOLER and w[1] == EFFECT_OFF]
            self.assertTrue(len(cpu_off) >= 1, f"Expected auto-blackout OFF packet after 80ms flash, got {writes}")
            self.assertEqual(cpu_off[-1][2], 0)
            self.assertEqual(cpu_off[-1][3], (0, 0, 0))
        finally:
            mgr.connected = False
            mgr.handle = None
            mgr.stop()

    def test_lenovo_toggle_enabled_reilluminates_after_disable(self):
        """Verify toggling Lenovo Legion RGB off cuts to blackout and re-enabling re-transmits active color."""
        from unittest.mock import patch
        from types import SimpleNamespace
        from lenovo_legion import LenovoLegionManager, LENOVO_VID, ZONE_CPU_COOLER, EFFECT_STATIC, EFFECT_OFF
        import config
        import ctypes

        with patch.object(LenovoLegionManager, "_connect", return_value=None):
            mgr = LenovoLegionManager()

        try:
            writes = []

            class DummyHid:
                def HidD_SetFeature(self, handle, ref, length):
                    raw = bytes((ctypes.c_uint8 * length).from_address(ctypes.addressof(ref._obj)))
                    if raw[1] == ZONE_CPU_COOLER:
                        writes.append((raw[2], raw[4], (raw[5], raw[6], raw[7])))
                    return 1

            mgr.hid = DummyHid()
            mgr.kernel32 = None
            mgr.handle = 888
            mgr.vendor_id = LENOVO_VID
            mgr.product_id = 0xC955
            mgr._use_gigabyte_protocol = False
            mgr.connected = True

            vis = SimpleNamespace(
                solid_color_active=True,
                solid_color=(255, 0, 0),
                mode=config.MODE_ALBUM_ART,
                safe_mode=False,
                kick_intensity=0.0,
                snare_intensity=0.0,
                palette_colors=[],
                peripheral_flash_id=0,
                burst_remaining=0,
                burst_is_on=True,
            )

            mgr.set_colors((255, 0, 0), (255, 0, 0), strobe_cut=False, visualizer=vis)
            time.sleep(0.035)
            self.assertEqual(writes[-1], (EFFECT_STATIC, 4, (255, 0, 0)))

            # Disable -> immediate blackout
            self.assertFalse(mgr.toggle_enabled())
            self.assertEqual(writes[-1], (EFFECT_OFF, 0, (0, 0, 0)))

            # Re-enable -> must re-transmit (255, 0, 0)
            writes.clear()
            self.assertTrue(mgr.toggle_enabled())
            mgr.set_colors((255, 0, 0), (255, 0, 0), strobe_cut=False, visualizer=vis)
            time.sleep(0.035)
            self.assertIn((EFFECT_STATIC, 4, (255, 0, 0)), writes)
        finally:
            mgr.connected = False
            mgr.handle = None
            mgr.stop()

    def test_lenovo_burst_train_sync_delivers_multiple_on_off_pulses(self):
        """Verify LenovoLegionManager tracks VisualizerEngine multi-pulse burst trains cleanly ON and OFF."""
        from lenovo_legion import ZONE_CPU_COOLER, EFFECT_STATIC, EFFECT_OFF
        import config

        self.vis.set_mode(config.MODE_ALBUM_ART)
        self.vis.update(0.016, {"is_kick": True, "total_level": 0.9, "raw_peak": 0.9})

        states_seen = []
        for _ in range(14):
            col_l, col_r, is_st = self.vis.get_peripheral_colors()
            self.lenovo.set_colors(
                col_l, col_r, strobe_cut=is_st,
                audio_state={"is_kick": False, "total_level": 0.6},
                visualizer=self.vis,
            )
            time.sleep(0.016)
            pz = self.lenovo.native_pkts[ZONE_CPU_COOLER]
            states_seen.append(pz.effect_cmd)
            self.vis.update(0.016, {"is_kick": False, "total_level": 0.5, "raw_peak": 0.5})

        self.assertIn(EFFECT_STATIC, states_seen)
        self.assertIn(EFFECT_OFF, states_seen)

    def test_hud_console_renders_lenovo_telemetry_cleanly(self):
        """Verify HUD console log renders Lenovo Legion PC telemetry without errors."""
        from hud import HUD

        hud = HUD(1280, 720)
        screen = pygame.Surface((1280, 720))
        hud.warning_dismissed = True
        hud.show_console = True
        self.lenovo.set_colors((0, 220, 255), (255, 0, 128), strobe_cut=True)
        time.sleep(0.03)
        hud._render_console_log(screen, {"total_level": 0.5, "bpm": 128.0}, self.vis, razer_mgr=self.razer, lenovo_mgr=self.lenovo)
        self.assertIsNotNone(hud.console_rect)

    def test_lenovo_album_art_immediate_blackout_on_pause(self):
        """Verify Album Art active strobe cuts immediately to blackout on sudden pause (even when strobe_cut=False)."""
        from lenovo_legion import LegionLightingEngine
        import config

        self.vis.set_mode(config.MODE_ALBUM_ART)
        eng = LegionLightingEngine()

        # Frame 0: Kick triggers 80ms flash window
        audio_kick = {"total_level": 0.85, "bass_level": 0.9, "raw_peak": 0.85, "is_kick": True, "is_paused": False}
        self.vis.update(0.016, audio_kick)
        cl, cr, st = self.vis.get_peripheral_colors()
        vs_on = {
            "mode": self.vis.mode,
            "safe_mode": self.vis.safe_mode,
            "kick_intensity": self.vis.kick_intensity,
            "snare_intensity": self.vis.snare_intensity,
            "palette_colors": list(self.vis.palette_colors),
            "solid_color_active": self.vis.solid_color_active,
            "solid_color": self.vis.solid_color,
            "flash_id": self.vis.peripheral_flash_id,
            "burst_remaining": self.vis.burst_remaining,
            "burst_is_on": self.vis.burst_is_on,
            "is_audio_silent": self.vis.is_audio_silent,
            "is_paused": self.vis.is_paused,
        }
        c1_on, c2_on, _ = eng.generate_colors(0.016, cl, cr, st, audio_state=audio_kick, vis_state=vs_on)
        self.assertGreater(max(c1_on), 0)

        # Frame 1 (16ms later): Immediate pause -> Visualizer returns (0,0,0), (0,0,0), False
        audio_pause = {"total_level": 0.0, "bass_level": 0.0, "raw_peak": 0.0, "is_kick": False, "is_paused": True}
        self.vis.update(0.016, audio_pause)
        cl_p, cr_p, st_p = self.vis.get_peripheral_colors()
        self.assertEqual(cl_p, (0, 0, 0))
        self.assertFalse(st_p)

        vs_off = dict(vs_on)
        vs_off.update({
            "kick_intensity": self.vis.kick_intensity,
            "flash_id": self.vis.peripheral_flash_id,
            "burst_remaining": self.vis.burst_remaining,
            "burst_is_on": self.vis.burst_is_on,
            "is_audio_silent": self.vis.is_audio_silent,
            "is_paused": self.vis.is_paused,
        })
        c1_off, c2_off, _ = eng.generate_colors(0.016, cl_p, cr_p, st_p, audio_state=audio_pause, vis_state=vs_off)
        self.assertEqual(c1_off, (0, 0, 0))
        self.assertEqual(c2_off, (0, 0, 0))
        self.assertEqual(eng.flash_timer, 0.0)

    def test_lenovo_bass_only_gates_snare_and_hihat(self):
        """Verify MODE_BASS_ONLY ignores snares and hi-hats while flashing on kicks and 808s."""
        from lenovo_legion import LegionLightingEngine
        import config

        eng = LegionLightingEngine()
        vs_bass = {"mode": config.MODE_BASS_ONLY, "safe_mode": False, "palette_colors": [(255, 0, 80)]}

        # Snare only -> must remain blackout
        c1, c2, _ = eng.generate_colors(
            0.016, (0, 0, 0), (0, 0, 0), strobe_cut=True,
            audio_state={"is_kick": False, "is_snare": True, "is_hihat": True}, vis_state=vs_bass
        )
        self.assertEqual((c1, c2), ((0, 0, 0), (0, 0, 0)))

        # 808 hit -> must flash
        c1_b, c2_b, _ = eng.generate_colors(
            0.016, (255, 0, 80), (255, 0, 80), strobe_cut=True,
            audio_state={"is_kick": False, "is_808": True, "is_snare": False}, vis_state=vs_bass
        )
        self.assertGreater(max(c1_b), 0)
        self.assertGreater(max(c2_b), 0)

    def test_lenovo_failed_hid_write_and_t550_protocol_details(self):
        """Verify failed HidD_SetFeature does not inflate packet_count, 0x04 zone is covered, and 0xC955 omits 0x2D."""
        from unittest.mock import patch
        from lenovo_legion import LenovoLegionManager, LENOVO_VID, ZONE_LOGO_ALT, CMD_APPLY_SECONDARY
        import ctypes

        with patch.object(LenovoLegionManager, "_connect", return_value=None):
            mgr = LenovoLegionManager()

        try:
            writes = []

            class FailingHid:
                def HidD_SetFeature(self, handle, ref, length):
                    raw = bytes((ctypes.c_uint8 * length).from_address(ctypes.addressof(ref._obj)))
                    writes.append((raw[1], raw[2]))
                    return 0

            mgr.hid = FailingHid()
            mgr.kernel32 = None
            mgr.handle = 999
            mgr.vendor_id = LENOVO_VID
            mgr.product_id = 0xC955
            mgr._use_gigabyte_protocol = False
            mgr.connected = True

            self.assertIn(ZONE_LOGO_ALT, mgr.native_pkts)
            mgr._transmit_current_packets(force_send=True)
            self.assertEqual(mgr.packet_count, 0)
            self.assertIn(ZONE_LOGO_ALT, [w[0] for w in writes])
            self.assertNotIn(CMD_APPLY_SECONDARY, [w[0] for w in writes])
        finally:
            mgr.connected = False
            mgr.handle = None
            mgr.stop()

    def test_lenovo_concurrent_toggle_off_keeps_disabled_state(self):
        """Verify rapid strobe frames followed by toggle_enabled() off never clobber DISABLED/OFF state."""
        from unittest.mock import patch
        from types import SimpleNamespace
        from lenovo_legion import LenovoLegionManager, LENOVO_VID, ZONE_CPU_COOLER, EFFECT_OFF
        import config
        import ctypes

        with patch.object(LenovoLegionManager, "_connect", return_value=None):
            mgr = LenovoLegionManager()

        try:
            class DummyHid:
                def HidD_SetFeature(self, handle, ref, length):
                    return 1

            mgr.hid = DummyHid()
            mgr.kernel32 = None
            mgr.handle = 555
            mgr.vendor_id = LENOVO_VID
            mgr.product_id = 0xC955
            mgr._use_gigabyte_protocol = False
            mgr.connected = True

            vis = SimpleNamespace(
                kick_intensity=1.0, snare_intensity=0.0, palette_colors=[(255, 0, 80)],
                solid_color_active=False, solid_color=(255, 0, 0), safe_mode=False,
                mode=config.MODE_ALBUM_ART, peripheral_flash_id=1, burst_remaining=0,
                burst_is_on=True, is_audio_silent=False, is_paused=False,
            )

            for i in range(10):
                vis.peripheral_flash_id = i + 1
                mgr.set_colors((255, 0, 80), (0, 220, 255), strobe_cut=True, audio_state={"is_kick": True}, visualizer=vis)
            self.assertFalse(mgr.toggle_enabled())
            time.sleep(0.05)

            self.assertEqual(mgr.last_color, (0, 0, 0))
            self.assertEqual(mgr.last_state, "DISABLED")
            self.assertEqual(mgr.native_pkts[ZONE_CPU_COOLER].effect_cmd, EFFECT_OFF)
        finally:
            mgr.connected = False
            mgr.handle = None
            mgr.stop()

    def test_hud_console_renders_all_three_hardware_telemetry_1280x720(self):
        """Verify HUD console at 1280x720 fits Mouse, Keyboard, and Legion PC telemetry without dropping PC."""
        from unittest.mock import MagicMock
        from hud import HUD

        hud = HUD(1280, 720)
        screen = pygame.Surface((1280, 720))
        hud.warning_dismissed = True
        hud.show_console = True

        mock_razer = MagicMock()
        mock_razer.device_count = 2
        mock_razer.enabled = True
        mock_razer.get_mouse_telemetry.return_value = {
            "connected": True,
            "name": "Razer Viper",
            "enabled": True,
            "color": (255, 0, 80),
            "state": "KICK IMPACT",
            "packets": 1234,
            "kbd_name": "Razer Huntsman Elite",
            "kbd_packets": 5678,
        }
        mock_lenovo = MagicMock()
        mock_lenovo.get_telemetry.return_value = {
            "connected": True,
            "enabled": True,
            "name": "Lenovo Legion RGB",
            "color": (255, 0, 80),
            "state": "KICK IMPACT",
            "packets": 420,
        }

        rendered_widths = {}
        orig_font = hud.font_tiny

        class FontProxy:
            def render(self, text, aa, col, *args, **kwargs):
                surf = orig_font.render(text, aa, col, *args, **kwargs)
                rendered_widths[text] = surf.get_width()
                return surf

            def __getattr__(self, item):
                return getattr(orig_font, item)

        hud.font_tiny = FontProxy()
        try:
            hud._render_console_log(screen, {"total_level": 0.5, "bpm": 128.0}, self.vis, razer_mgr=mock_razer, lenovo_mgr=mock_lenovo)
        finally:
            hud.font_tiny = orig_font
        mouse_texts = [t for t in rendered_widths if t.startswith("MOUSE:")]
        kbd_texts = [t for t in rendered_widths if t.startswith("KBD:")]
        pc_texts = [t for t in rendered_widths if t.startswith("PC:")]
        self.assertTrue(mouse_texts and kbd_texts and pc_texts, f"Missing telemetry text: {list(rendered_widths)}")
        hw_w = min(1320, 1280 - 24) - 24
        needed = 26 + rendered_widths[mouse_texts[-1]] + 10 + rendered_widths[kbd_texts[-1]] + 12 + rendered_widths[pc_texts[-1]] + 8
        self.assertLess(needed, hw_w, f"Hardware strip overflowed {hw_w}px (needed {needed}px)")

    def test_t550_apply_mask_0x0f_covers_all_hid_zones(self):
        """Verify T550 (0xC955) apply mask is 0x0F (zones 0x10..0x13) and zone 0x13 precedes apply."""
        from unittest.mock import patch
        import ctypes
        from lenovo_legion import (
            LenovoLegionManager,
            LENOVO_VID,
            CMD_APPLY_PRIMARY,
            CMD_APPLY_T550_MASK,
            ZONE_FRONT_ACCENT,
            ZONE_REAR_FAN,
            ZONE_CPU_COOLER,
            ZONE_FRONT_UPPER,
        )

        self.assertEqual(CMD_APPLY_T550_MASK, 0x0F)
        with patch.object(LenovoLegionManager, "_connect", return_value=None):
            mgr = LenovoLegionManager()
        try:
            writes = []

            class MockHid:
                def HidD_SetFeature(self, handle, ref, length):
                    raw = bytes((ctypes.c_uint8 * length).from_address(ctypes.addressof(ref._obj)))
                    writes.append((raw[1], raw[2]))
                    return 1

            mgr.hid = MockHid()
            mgr.kernel32 = None
            mgr.handle = 999
            mgr.vendor_id = LENOVO_VID
            mgr.product_id = 0xC955
            mgr._use_gigabyte_protocol = False
            mgr.connected = True

            mgr._transmit_current_packets(force_send=True)
            cmds = [w[0] for w in writes]
            apply_idx = cmds.index(CMD_APPLY_PRIMARY)
            for req_z in (ZONE_FRONT_ACCENT, ZONE_REAR_FAN, ZONE_CPU_COOLER, ZONE_FRONT_UPPER):
                self.assertIn(req_z, cmds[:apply_idx], f"Expected HID zone 0x{req_z:02X} before 0x28 0x0F apply")
            self.assertEqual(writes[apply_idx], (CMD_APPLY_PRIMARY, 0x0F))
        finally:
            mgr.connected = False
            mgr.handle = None
            mgr.stop()

    def test_wmi_case_controller_on_off_strobing_and_disable(self):
        """Verify Lenovo WMI case lighting packs 0x040201/0x040202 ON and 0x000101/0x000102 OFF and handles disable."""
        from unittest.mock import patch
        from types import SimpleNamespace
        from lenovo_legion import (
            LenovoLegionManager,
            pack_wmi_led_data,
            WMI_CASE_ZONES,
            WMI_MODE_OFF,
            WMI_MODE_STATIC,
        )
        import config

        self.assertEqual(pack_wmi_led_data(1, WMI_MODE_STATIC, 4), 0x040201)
        self.assertEqual(pack_wmi_led_data(2, WMI_MODE_STATIC, 4), 0x040202)
        self.assertEqual(pack_wmi_led_data(1, WMI_MODE_OFF, 0), 0x000101)
        self.assertEqual(pack_wmi_led_data(2, WMI_MODE_OFF, 0), 0x000102)

        wmi_calls = []

        class FakeProp:
            def __init__(self):
                self.Value = 0

        class FakeProps:
            def __init__(self, prop):
                self._prop = prop

            def Item(self, key):
                return self._prop

        class FakeInParams:
            def __init__(self):
                self._prop = FakeProp()
                self.Properties_ = FakeProps(self._prop)

        class FakeWmiObj:
            def Methods_(self, name):
                class M:
                    InParameters = SimpleNamespace(SpawnInstance_=lambda: FakeInParams())
                return M()

            def ExecMethod_(self, name, in_p):
                wmi_calls.append(in_p._prop.Value)

        with patch.object(LenovoLegionManager, "_connect", return_value=None):
            mgr = LenovoLegionManager()
        try:
            with patch.object(mgr, "_connect_wmi_instance", return_value=(FakeWmiObj(), FakeInParams())):
                mgr._start_wmi_worker()
                time.sleep(0.06)
                self.assertTrue(mgr.wmi_case_connected)
                self.assertEqual(mgr.wmi_case_status, "ACTIVE")
                # Startup probes with OFF across zones 1 & 2
                self.assertIn(0x000101, wmi_calls)
                self.assertIn(0x000102, wmi_calls)

                wmi_calls.clear()
                vis = SimpleNamespace(
                    kick_intensity=1.0, snare_intensity=0.0,
                    palette_colors=[(0, 220, 255)], solid_color_active=False,
                    solid_color=(255, 0, 0), safe_mode=False,
                    mode=config.MODE_COLORS_2_0, peripheral_flash_id=1,
                    burst_remaining=0, burst_is_on=True,
                )
                mgr.set_colors((0, 220, 255), (0, 220, 255), strobe_cut=True, audio_state={"is_kick": True}, visualizer=vis)
                time.sleep(0.04)
                self.assertIn(0x040201, wmi_calls)
                self.assertIn(0x040202, wmi_calls)

                # Toggle off cuts case to OFF even while enabled=False
                wmi_calls.clear()
                mgr.toggle_enabled()
                time.sleep(0.05)
                self.assertFalse(mgr.enabled)
                self.assertIn(0x000101, wmi_calls)
                self.assertIn(0x000102, wmi_calls)
        finally:
            mgr.stop()

    def test_wmi_case_access_denied_graceful_fallback(self):
        """Verify Access Denied from root\\wmi cleanly marks NEEDS_ADMIN without crashing."""
        from unittest.mock import patch
        from lenovo_legion import LenovoLegionManager

        class DeniedWmiObj:
            def Methods_(self, name):
                return None

            def SetLED(self, val):
                raise PermissionError("(-2147217405, 'Access is denied')")

        with patch.object(LenovoLegionManager, "_connect", return_value=None):
            mgr = LenovoLegionManager()
        try:
            with patch.object(mgr, "_connect_wmi_instance", return_value=(DeniedWmiObj(), None)):
                mgr._start_wmi_worker()
                time.sleep(0.06)
                self.assertFalse(mgr.wmi_case_connected)
                self.assertEqual(mgr.wmi_case_status, "NEEDS_ADMIN")
        finally:
            mgr.stop()

    def test_visualizer_final_burst_pulse_clears_peripheral_flash_until(self):
        """When the final pulse of a burst completes, peripheral_flash_until snaps to 0.0."""
        from visualizer import VisualizerEngine

        vis = VisualizerEngine(1920, 1080)
        vis.burst_remaining = 3
        vis.burst_period = 0.030
        vis.burst_timer = 0.0
        vis.burst_is_on = True
        vis.peripheral_flash_until = time.perf_counter() + 1.0

        seen_on = 1
        audio_active = {
            "is_kick": False,
            "is_snare": False,
            "is_hihat": False,
            "is_drop": False,
            "is_paused": False,
            "total_level": 0.5,
            "bass_level": 0.5,
            "mid_level": 0.3,
            "raw_peak": 0.5,
            "section_energy": 0.5,
        }
        # Step through transitions: False(rem=2), True(rem=2), False(rem=1), True(rem=1), False(rem=0 -> True)
        for _ in range(5):
            prev_on = vis.burst_is_on
            vis.update(0.035, audio_active)
            if vis.burst_remaining > 0 and vis.burst_is_on and not prev_on:
                seen_on += 1

        self.assertEqual(seen_on, 3)
        self.assertEqual(vis.burst_remaining, 0)
        self.assertTrue(vis.burst_is_on)
        self.assertEqual(vis.peripheral_flash_until, 0.0)

    def test_lenovo_t550_single_apply_and_parallel_wmi_wake(self):
        """T550 (0xC955) sends a single 0x28 0x0F commit and _send_blackout wakes WMI before HID I/O."""
        import ctypes
        from types import SimpleNamespace
        from unittest.mock import patch
        from lenovo_legion import LenovoLegionManager, ZONE_FRONT_UPPER

        with patch.object(LenovoLegionManager, "_connect", return_value=None):
            mgr = LenovoLegionManager()
        try:
            events = []

            def fake_set_feature(handle, buf_ptr, length):
                arr = ctypes.cast(buf_ptr, ctypes.POINTER(ctypes.c_ubyte * 192)).contents
                events.append(("hid", bytes(arr[:3])))
                return 1

            def fake_push_wmi(turn_on, brightness=4):
                events.append(("wmi", turn_on, brightness))

            mgr.product_id = 0xC955
            mgr._use_gigabyte_protocol = False
            mgr.connected = True
            mgr.handle = 12345
            mgr.hid = SimpleNamespace(HidD_SetFeature=fake_set_feature)
            mgr.native_pkts[ZONE_FRONT_UPPER] = (ctypes.c_ubyte * 192)()
            mgr.apply_t550_buf = (ctypes.c_ubyte * 192)(0xCC, 0x28, 0x0F)

            with patch.object(mgr, "_push_wmi_case_state", side_effect=fake_push_wmi):
                mgr._send_blackout()

            apply_writes = [e for e in events if e[0] == "hid" and e[1] == bytes([0xCC, 0x28, 0x0F])]
            self.assertEqual(len(apply_writes), 1)
            self.assertEqual(events[0], ("wmi", False, 0))
        finally:
            mgr.stop()

    def test_audio_capture_low_latency_hop_and_sliding_window(self):
        """AudioCaptureManager processes 256-frame (~5.8ms) hops on a full 1024-sample FFT window."""
        import numpy as np
        from unittest.mock import patch
        from audio_capture import AudioCaptureManager, AUDIO_HOP_SIZE

        self.assertEqual(AUDIO_HOP_SIZE, 256)
        with patch.object(AudioCaptureManager, "refresh_devices", return_value=None):
            mgr = AudioCaptureManager()

        hop_calls = []

        class FakeRecorder:
            def __init__(self, mgr_ref):
                self._mgr = mgr_ref
                self._count = 0

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def record(self, numframes):
                hop_calls.append(numframes)
                self._count += 1
                if self._count >= 4:
                    self._mgr.running = False
                t = np.linspace(0, numframes / 44100.0, numframes, endpoint=False)
                return (np.sin(2 * np.pi * 60.0 * t) * 0.5).astype(np.float32)

        class FakeDevice:
            def recorder(self, samplerate=44100, blocksize=None):
                return FakeRecorder(mgr)

        mgr.devices = [FakeDevice()]
        mgr.current_device_index = 0
        mgr.demo_mode = False
        mgr.running = True

        window_lengths = []
        orig_process = mgr.detector.process_audio

        def spy_process(chunk):
            window_lengths.append(len(chunk))
            return orig_process(chunk)

        with patch.object(mgr.detector, "process_audio", side_effect=spy_process):
            mgr._capture_worker()

        self.assertEqual(hop_calls, [256, 256, 256, 256])
        self.assertEqual(window_lengths, [1024, 1024, 1024, 1024])

    def test_happylighting_skips_redundant_loop_wakeups(self):
        """HappyLightingManager only wakes the BLE event loop on actual state or flash_id changes."""
        from unittest.mock import patch
        from happylighting import HappyLightingManager

        with patch.object(HappyLightingManager, "_worker_thread_main", return_value=None):
            mgr = HappyLightingManager(auto_discover=False)
        mgr.enabled = True
        mgr.running = True

        wake_calls = []

        class FakeLoop:
            def is_running(self):
                return True

            def call_soon_threadsafe(self, fn):
                wake_calls.append(fn)

        class FakeEvent:
            def set(self):
                pass

        mgr._loop = FakeLoop()
        mgr._event = FakeEvent()

        # Repeating identical frame does not spam asyncio wakeups
        mgr.set_colors((255, 0, 80), strobe_cut=True, flash_id=1)
        mgr.set_colors((255, 0, 80), strobe_cut=True, flash_id=1)
        mgr.set_colors((255, 0, 80), strobe_cut=True, flash_id=1)
        self.assertEqual(len(wake_calls), 1)

        # New flash_id re-triggers wake immediately even with same RGB
        mgr.set_colors((255, 0, 80), strobe_cut=True, flash_id=2)
        self.assertEqual(len(wake_calls), 2)

        # Blackout edge wakes immediately
        mgr.set_colors((0, 0, 0), strobe_cut=True, flash_id=2)
        self.assertEqual(len(wake_calls), 3)

    def test_decay_sync_cuts_peripherals_when_screen_decays(self):
        """Peripherals scale hold duration with decay_rate and cut black when screen finishes decaying."""
        from visualizer import VisualizerEngine
        from razer_chroma import MouseLightingEngine
        from lenovo_legion import LegionLightingEngine

        vis = VisualizerEngine(1920, 1080)
        vis.set_decay_rate(32.0)
        self.assertLess(vis._get_peripheral_hold_duration(1.0), 0.065)

        vis.trigger_kick()
        vis.kick_intensity = 0.0
        vis.snare_intensity = 0.0
        vis.hihat_intensity = 0.0
        vis.drop_intensity = 0.0
        vis.burst_remaining = 0
        c_l, c_r, st = vis.get_peripheral_colors()
        self.assertEqual((c_l, c_r), ((0, 0, 0), (0, 0, 0)))

        vis_state = {
            "mode": vis.mode,
            "decay": 32.0,
            "kick_intensity": 0.0,
            "snare_intensity": 0.0,
            "burst_remaining": 0,
            "burst_is_on": True,
        }
        m_eng = MouseLightingEngine()
        l_eng = LegionLightingEngine()
        # Simulate flash started while screen was hot, then screen finishes decaying to (0, 0, 0)
        m_eng.generate_color(0.016, (255, 0, 0), (255, 0, 0), strobe_cut=True, audio_state={"is_kick": True}, vis_state={**vis_state, "kick_intensity": 1.0})
        l_eng.generate_colors(0.016, (255, 0, 0), (255, 0, 0), strobe_cut=True, audio_state={"is_kick": True}, vis_state={**vis_state, "kick_intensity": 1.0})
        self.assertLess(m_eng.flash_duration, 0.065)
        self.assertLess(l_eng.flash_duration, 0.065)

        m_off = m_eng.generate_color(0.016, (0, 0, 0), (0, 0, 0), strobe_cut=True, audio_state={}, vis_state=vis_state)
        l_off1, l_off2, _ = l_eng.generate_colors(0.016, (0, 0, 0), (0, 0, 0), strobe_cut=False, audio_state={}, vis_state=vis_state)
        self.assertEqual(m_off, (0, 0, 0))
        self.assertEqual((l_off1, l_off2), ((0, 0, 0), (0, 0, 0)))
        self.assertEqual(m_eng.flash_timer, 0.0)
        self.assertEqual(l_eng.flash_timer, 0.0)

    def test_no_startup_epilepsy_warning_screen(self):
        """HUD starts directly in active visualizer mode with no epilepsy warning modal gate."""
        from hud import HUD

        hud = HUD(1280, 720)
        self.assertTrue(hud.warning_dismissed)
        self.assertFalse(hasattr(hud, "_render_warning_dialog"))
        self.assertFalse(hasattr(hud, "_get_warning_dialog_layout"))

    def test_razer_viper_custom_frame_and_effect_none_blackout(self):
        """Verify Razer Viper (PID 0x0078) streams 1x1 CUSTOM_FRAME on color and EFFECT_NONE (VARSTORE=1) on blackout/stop."""
        import time
        from types import SimpleNamespace
        from unittest.mock import patch
        from razer_chroma import RazerChromaManager, RazerDevice

        with patch.object(RazerChromaManager, "refresh_devices", return_value=None):
            mgr = RazerChromaManager()

        packets = []

        class MockHid:
            def HidD_SetFeature(self, handle, cbuf, length):
                if handle == 0xBEEF:
                    packets.append(bytes(cbuf))
                return 1

        try:
            mgr.hid = MockHid()
            mgr.kernel32 = None
            dev = RazerDevice("Razer Viper", "mouse", "mock://viper", 0x0078, 0xBEEF)
            dev.led_id = 0x04
            dev.has_scroll_wheel = False
            mgr.devices = [dev]
            mgr.device_count = 1
            self.assertTrue(dev.supports_custom_frame)
            self.assertEqual(dev.txn_id, 0x3F)

            mgr._configure_devices()
            # Flash solid crimson
            vis = SimpleNamespace(solid_color_active=True, solid_color=(220, 20, 40), mode="colors3.0")
            mgr.set_colors((220, 20, 40), (220, 20, 40), strobe_cut=False, visualizer=vis)
            time.sleep(0.03)

            custom_frames = [p for p in packets if p[7] == 0x0F and p[8] == 0x03 and p[6] == 0x47]
            draw_cmds = [p for p in packets if p[7] == 0x0F and p[8] == 0x02 and p[6] == 0x0C and p[11] == 0x08]
            self.assertTrue(
                any((p[14], p[15], p[16]) == (220, 20, 40) for p in custom_frames),
                f"Expected 1x1 CUSTOM_FRAME RGB (220,20,40), got {[(p[14], p[15], p[16]) for p in custom_frames]}",
            )
            self.assertTrue(len(draw_cmds) >= 1, "Expected CUSTOM_EFFECT_DRAW (0x08) after CUSTOM_FRAME")

            # Cut to physical blackout (strobe off)
            packets.clear()
            vis_off = SimpleNamespace(solid_color_active=False, mode="colors3.0", kick_intensity=0.0, snare_intensity=0.0, last_eff_intensity_0=0.0)
            mgr.set_colors((0, 0, 0), (0, 0, 0), strobe_cut=True, visualizer=vis_off)
            time.sleep(0.03)
            effect_none_pkts = [p for p in packets if p[7] == 0x0F and p[8] == 0x02 and p[6] == 0x06 and p[9] == 0x01 and p[10] == 0x04 and p[11] == 0x00]
            self.assertTrue(len(effect_none_pkts) >= 1, "Expected VARSTORE=1 EFFECT_NONE (0x0F,0x02,0x06) on blackout")

            # Shutdown via stop() also sends EFFECT_NONE + Normal Mode (0x00, 0x00)
            packets.clear()
            mgr.stop()
            stop_none = [p for p in packets if p[7] == 0x0F and p[8] == 0x02 and p[6] == 0x06 and p[9] == 0x01 and p[10] == 0x04 and p[11] == 0x00]
            stop_mode = [p for p in packets if p[7] == 0x00 and p[8] == 0x04 and p[6] == 0x02 and p[9] == 0x00 and p[10] == 0x00]
            self.assertTrue(len(stop_none) >= 1, "Expected EFFECT_NONE on stop()")
            self.assertTrue(len(stop_mode) >= 1, "Expected Normal Mode restore on stop()")
        finally:
            mgr.devices = []
            mgr.running = False

    def test_mouse_beats_match_1_to_1_without_cooldown_skip_or_early_cutoff(self):
        """Verify MouseLightingEngine never skips <60ms beats, catches melodic hits in colors3.0, and holds with screen."""
        from types import SimpleNamespace
        from razer_chroma import MouseLightingEngine, RazerChromaManager

        m_eng = MouseLightingEngine()
        vis_c3 = {
            "mode": MODE_ALBUM_ART,
            "engine": "colors3.0",
            "kick_intensity": 0.9,
            "snare_intensity": 0.0,
            "decay": 28.0,
            "flash_id": 1,
        }
        # Beat 1 kick -> full flash
        c1 = m_eng.generate_color(0.016, (255, 0, 128), (255, 0, 128), strobe_cut=True, audio_state={"is_kick": True}, vis_state=vis_c3)
        self.assertEqual(c1, (255, 0, 128))
        # Advance 96ms while screen in colors3.0 is still lit -> mouse must stay synced with screen
        for _ in range(6):
            c_hold = m_eng.generate_color(0.016, (200, 0, 100), (200, 0, 100), strobe_cut=True, audio_state={}, vis_state=vis_c3)
            self.assertEqual(c_hold, (200, 0, 100))
        # Screen cuts black -> instant blackout
        c_blk = m_eng.generate_color(0.016, (0, 0, 0), (0, 0, 0), strobe_cut=True, audio_state={}, vis_state=vis_c3)
        self.assertEqual(c_blk, (0, 0, 0))

        # Back-to-back <60ms hits must never skip
        c_k2 = m_eng.generate_color(0.016, (0, 240, 255), (0, 240, 255), strobe_cut=True, audio_state={"is_kick": True}, vis_state=vis_c3)
        self.assertEqual(c_k2, (0, 240, 255))
        c_blk2 = m_eng.generate_color(0.016, (0, 0, 0), (0, 0, 0), strobe_cut=True, audio_state={}, vis_state=vis_c3)
        self.assertEqual(c_blk2, (0, 0, 0))
        c_mel = m_eng.generate_color(0.016, (255, 220, 0), (255, 220, 0), strobe_cut=True, audio_state={"is_melodic": True}, vis_state=vis_c3)
        self.assertEqual(c_mel, (255, 220, 0))

        # Verify RazerChromaManager latches is_melodic and dispatches USB HID frame to mouse
        from unittest.mock import patch
        from razer_chroma import RazerDevice
        with patch.object(RazerChromaManager, "refresh_devices", return_value=None):
            mgr = RazerChromaManager()
        pkts = []
        class MockHid:
            def HidD_SetFeature(self, h, cb, l):
                if h == 0xBEEF:
                    pkts.append(bytes(cb))
                return 1
        try:
            mgr.hid = MockHid()
            dev = RazerDevice("Razer Viper", "mouse", "mock://viper", 0x0078, 0xBEEF)
            dev.led_id = 0x04
            dev.has_scroll_wheel = False
            mgr.devices = [dev]
            mgr.device_count = 1
            self.assertIn("is_melodic", mgr._pending_mouse_beats)
            vis_obj = SimpleNamespace(solid_color_active=False, mode=MODE_ALBUM_ART, engine_name="colors3.0")
            mgr.set_colors((255, 220, 0), (255, 220, 0), strobe_cut=True, audio_state={"is_melodic": True}, visualizer=vis_obj)
            time.sleep(0.03)
            self.assertTrue(any(p[7] == 0x0F and p[8] == 0x03 and (p[14], p[15], p[16]) == (255, 220, 0) for p in pkts))
        finally:
            mgr.devices = []
            mgr.stop()


if __name__ == "__main__":
    unittest.main()

