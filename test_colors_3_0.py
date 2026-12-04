"""
Unit tests for Engine 3 (colors3.0): Beat-Lock precision, async track BPM API lookup,
less random flashing, crisp drum hit contrast, and unmistakable structural drops.
STRICT REQUIREMENT: Zero emojis.
"""

import io
import json
import time
import unittest
from unittest.mock import patch
import numpy as np
import pygame

from config import (
    MODE_COLORS_3_0,
    MODE_COLORS_2_0,
    MODE_COLORS_1_0,
    STROBE_MODES,
    SAMPLE_RATE,
    CHUNK_SIZE,
)
from beat_detector import BeatDetector
from visualizer import VisualizerEngine
from hud import HUD
from media_sync import fetch_track_bpm_metadata


class _FakeHttpResponse:
    def __init__(self, payload: dict):
        self._data = json.dumps(payload).encode("utf-8")

    def read(self):
        return self._data

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class TestEngine3Colors30(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pygame.init()

    def test_config_contains_colors_3_0(self):
        self.assertEqual(MODE_COLORS_3_0, "colors3.0")
        self.assertIn(MODE_COLORS_3_0, STROBE_MODES)

    def test_visualizer_and_app_colors_3_0_lifecycle(self):
        from main import BeatStrobeApp

        # BeatStrobeApp defaults to Engine 3 (colors3.0) + Album Cover Art visual mode
        import threading
        app = BeatStrobeApp()
        try:
            self.assertEqual(app.visualizer.get_active_engine_name(), MODE_COLORS_3_0)
            self.assertTrue(app.visualizer.is_colors_3_0_active())
            self.assertEqual(app.audio_mgr.detector.engine_mode, MODE_COLORS_3_0)
            self.assertTrue(app.running)
            self.assertIsNotNone(app.clock)
            self.assertIsInstance(app.client_audio_state, dict)

            def _stop_soon():
                time.sleep(0.18)
                app.running = False

            threading.Thread(target=_stop_soon, daemon=True).start()
            app.run()
        finally:
            app.console_popout.close()
            app.media_mgr.stop()
            app.lenovo_mgr.stop()
            app.happylighting_mgr.stop()
            app.razer_mgr.stop()
            app.audio_mgr.stop()
            app.sync_mgr.stop()

        vis = VisualizerEngine(1280, 720)
        vis.set_solid_color("cyan", activate=True)
        vis.set_engine(MODE_COLORS_3_0)
        self.assertEqual(vis.get_active_engine_name(), MODE_COLORS_3_0)
        self.assertTrue(vis.is_colors_3_0_active())
        self.assertTrue(vis.is_smart_mode_active())
        self.assertTrue(vis.solid_color_active)

        vis.toggle_engine()
        self.assertTrue(vis.is_colors_2_0_active())
        self.assertTrue(vis.solid_color_active)

        vis.toggle_engine()
        self.assertTrue(vis.is_colors_1_0_active())
        self.assertTrue(vis.solid_color_active)

        vis.toggle_engine()
        self.assertTrue(vis.is_colors_3_0_active())
        self.assertTrue(vis.solid_color_active)

    def test_colors_3_0_clean_kicks_vs_massive_drop_and_dark_contrast(self):
        vis = VisualizerEngine(1280, 720)
        vis.set_engine(MODE_COLORS_3_0)

        # Normal kick in colors3.0: zero multi-burst flutter, crisp single hit
        vis.trigger_kick(1.0)
        self.assertEqual(vis.burst_remaining, 0)
        self.assertGreaterEqual(vis.kick_intensity, 0.75)
        kick_hold = vis.kick_hold_timer

        # Drop in colors3.0: unmistakable 3-pulse burst, extended hold, blinding blast
        vis.trigger_drop(1.0)
        self.assertEqual(vis.burst_remaining, 3)
        self.assertEqual(vis.drop_intensity, 1.0)
        self.assertGreater(vis.kick_hold_timer, kick_hold)

        # Between hits: dark contrast headroom so actual drum hits pop
        vis.kick_intensity = 0.0
        vis.snare_intensity = 0.0
        vis.drop_intensity = 0.0
        vis.burst_remaining = 0
        audio_bed = {"total_level": 0.4, "bass_level": 0.3, "mid_level": 0.3, "is_chorus": False}
        _, eff_idle = vis._calc_color_and_intensity(vis.current_color, 0.0, audio_bed)
        self.assertLess(eff_idle, 0.05)

        # Hi-hat audio does not trigger flashes in colors3.0
        vis.peripheral_flash_until = 0.0
        vis.update(0.016, {"total_level": 0.4, "bass_level": 0.2, "is_hihat": True})
        self.assertEqual(vis.peripheral_flash_until, 0.0)

    def test_beat_detector_colors_3_0_suppresses_noise_and_single_edge_drops(self):
        bd = BeatDetector(sample_rate=SAMPLE_RATE, chunk_size=CHUNK_SIZE)
        bd.set_engine_mode("colors3.0")
        t = np.linspace(0, CHUNK_SIZE / SAMPLE_RATE, CHUNK_SIZE, endpoint=False)

        # 1. Steady undulating continuous sub/bass sustain -> should NOT spam random kicks
        steady = (np.sin(2 * np.pi * 80.0 * t) * 0.25 + np.sin(2 * np.pi * 220.0 * t) * 0.20).astype(np.float32)
        kick_count = 0
        for _ in range(25):
            res = bd.process_audio(steady)
            if res["is_kick"]:
                kick_count += 1
        self.assertLessEqual(kick_count, 2)

        # 2. Structural sudden drop surge -> fires is_drop at most ONCE (3.5s refractory lock)
        drop_wave = (np.sin(2 * np.pi * 55.0 * t) * 0.95 + np.sin(2 * np.pi * 120.0 * t) * 0.50).astype(np.float32)
        drops_seen = 0
        for _ in range(10):
            res = bd.process_audio(drop_wave)
            if res["is_drop"]:
                drops_seen += 1
        self.assertLessEqual(drops_seen, 1)

        # 3. Heavy sustained sub-bass pulses cleanly at beat pace, then returns to true black in gaps
        sub_sustain = (np.sin(2 * np.pi * 55.0 * t) * 0.85).astype(np.float32)
        bd.process_audio(sub_sustain)
        bd.last_kick_time = time.time() - 0.5
        sustain_res = bd.process_audio(sub_sustain)
        self.assertTrue(sustain_res["is_kick"])
        self.assertTrue(sustain_res["is_808"])

        # Immediate next frame inside cooldown must stay gated & render black once flash decays
        sustain_gap = bd.process_audio(sub_sustain)
        self.assertFalse(sustain_gap["is_kick"])
        vis = VisualizerEngine(1280, 720)
        vis.set_engine(MODE_COLORS_3_0)
        rgb_gap, eff_gap = vis._calc_color_and_intensity(vis.current_color, 0.0, sustain_gap)
        self.assertEqual(eff_gap, 0.0)
        self.assertEqual(rgb_gap, (0, 0, 0))

        # Cover Art mode paired with colors3.0 engine also goes cleanly to black between hits
        vis.set_mode("[ALBUM] Cover Art Sync")
        vis.engine_name = MODE_COLORS_3_0
        rgb_art_gap, eff_art_gap = vis._calc_color_and_intensity(vis.current_color, 0.0, sustain_gap)
        self.assertEqual(eff_art_gap, 0.0)
        self.assertEqual(rgb_art_gap, (0, 0, 0))

    def test_api_bpm_lock_and_autocorr_fallback(self):
        bd = BeatDetector(sample_rate=SAMPLE_RATE, chunk_size=CHUNK_SIZE)
        bd.set_engine_mode("colors3.0")

        bd.set_track_metadata(128.5, "AcousticBrainz", "F")
        self.assertAlmostEqual(bd.api_bpm, 128.5, places=1)
        self.assertEqual(bd.bpm_source, "API:AcousticBrainz")
        t = np.linspace(0, CHUNK_SIZE / SAMPLE_RATE, CHUNK_SIZE, endpoint=False)
        res = bd.process_audio((np.sin(2 * np.pi * 60.0 * t) * 0.4).astype(np.float32))
        self.assertAlmostEqual(res["bpm"], 128.5, places=1)
        self.assertEqual(res["bpm_source"], "API:AcousticBrainz")

        # Clear API BPM -> autocorrelation estimates 120 BPM from 0.5s spaced peaks
        bd.set_track_metadata(0.0, "", "")
        bd.estimated_bpm = 0.0
        bd.bpm_confidence = 0.0
        bd.onset_history.clear()
        base_t = 100.0
        for step in range(90):
            ts = base_t + step * 0.04
            val = 1.0 if (step % 12 == 0) else 0.05  # peak every ~0.48s (~125 BPM)
            bd.onset_history.append((ts, val))
        bd._update_autocorr_bpm()
        self.assertTrue(115.0 <= bd.estimated_bpm <= 135.0)

    def test_fetch_track_bpm_metadata_musicbrainz_and_deezer(self):
        def fake_urlopen_ab(req, timeout=3.5):
            url = req.full_url if hasattr(req, "full_url") else str(req)
            if "musicbrainz.org" in url:
                return _FakeHttpResponse({"recordings": [{"id": "mbid-123"}]})
            if "acousticbrainz.org" in url:
                return _FakeHttpResponse({"rhythm": {"bpm": 126.7}, "tonal": {"key_key": "G"}})
            raise RuntimeError("unexpected url")

        with patch("media_sync.urllib.request.urlopen", side_effect=fake_urlopen_ab):
            bpm, src, key = fetch_track_bpm_metadata("One More Time", "Daft Punk")
        self.assertAlmostEqual(bpm, 126.7, places=1)
        self.assertEqual(src, "AcousticBrainz")
        self.assertEqual(key, "G")

        def fake_urlopen_dz(req, timeout=3.5):
            url = req.full_url if hasattr(req, "full_url") else str(req)
            if "musicbrainz.org" in url:
                return _FakeHttpResponse({"recordings": []})
            if "api.deezer.com/search" in url:
                return _FakeHttpResponse({"data": [{"id": 999}]})
            if "api.deezer.com/track/999" in url:
                return _FakeHttpResponse({"bpm": 140})
            raise RuntimeError("unexpected url")

        with patch("media_sync.urllib.request.urlopen", side_effect=fake_urlopen_dz):
            bpm2, src2, _ = fetch_track_bpm_metadata("Bangarang", "Skrillex")
        self.assertAlmostEqual(bpm2, 140.0, places=1)
        self.assertEqual(src2, "Deezer")

    def test_fetch_track_bpm_metadata_rejects_wrong_artist_cover_and_prefers_album(self):
        def fake_urlopen_strict(req, timeout=3.5):
            url = req.full_url if hasattr(req, "full_url") else str(req)
            if "musicbrainz.org" in url:
                return _FakeHttpResponse({"recordings": []})
            if "api.deezer.com/search" in url:
                return _FakeHttpResponse({
                    "data": [
                        {
                            "id": 111,
                            "title": "Kanye West (Runaway) [Epic Version]",
                            "artist": {"name": "TM."},
                            "album": {"title": "Kanye West (Runaway) [Epic Version]"},
                            "duration": 220,
                        },
                        {
                            "id": 222,
                            "title": "Runaway",
                            "artist": {"name": "Kanye West"},
                            "album": {"title": "Wrong Compilation"},
                            "duration": 548,
                        },
                        {
                            "id": 333,
                            "title": "Runaway (Album Version)",
                            "artist": {"name": "Kanye West"},
                            "album": {"title": "My Beautiful Dark Twisted Fantasy"},
                            "duration": 548,
                        },
                    ]
                })
            if "api.deezer.com/track/111" in url:
                raise AssertionError("Should never query track details for mismatched cover artist")
            if "api.deezer.com/track/333" in url:
                return _FakeHttpResponse({
                    "bpm": 173.7,
                    "title": "Runaway (Album Version)",
                    "artist": {"name": "Kanye West"},
                    "album": {"title": "My Beautiful Dark Twisted Fantasy"},
                    "duration": 548,
                })
            if "api.deezer.com/track/222" in url:
                return _FakeHttpResponse({"bpm": 99.0})
            raise RuntimeError("unexpected url")

        with patch("media_sync.urllib.request.urlopen", side_effect=fake_urlopen_strict):
            bpm, src, _ = fetch_track_bpm_metadata(
                "Runaway",
                "Kanye West, Pusha T",
                album="My Beautiful Dark Twisted Fantasy",
                duration=548.0,
            )
        self.assertAlmostEqual(bpm, 173.7, places=1)
        self.assertEqual(src, "Deezer")

        # When only a mismatched cover/artist is returned, return (0.0, '', '') instead of wrong BPM
        def fake_urlopen_all_wrong(req, timeout=3.5):
            url = req.full_url if hasattr(req, "full_url") else str(req)
            if "musicbrainz.org" in url:
                return _FakeHttpResponse({"recordings": []})
            if "api.deezer.com/search" in url:
                return _FakeHttpResponse({
                    "data": [{
                        "id": 444,
                        "title": "Leaving Toronto",
                        "artist": {"name": "Mustafa"},
                        "album": {"title": "Dunya"},
                        "duration": 248,
                    }]
                })
            if "api.deezer.com/track/444" in url:
                return _FakeHttpResponse({"bpm": 118.0})
            raise RuntimeError("unexpected url")

        with patch("media_sync.urllib.request.urlopen", side_effect=fake_urlopen_all_wrong):
            bpm_miss, src_miss, _ = fetch_track_bpm_metadata(
                "Toronto 2014", "Daniel Caesar, Mustafa", album="NEVER ENOUGH", duration=277.0
            )
        self.assertEqual((bpm_miss, src_miss), (0.0, ""))

    def test_hud_renders_colors_3_0_and_api_bpm(self):
        hud = HUD(1280, 720)
        vis = VisualizerEngine(1280, 720)
        vis.set_engine(MODE_COLORS_3_0)
        hud.show_console = True
        screen = pygame.Surface((1280, 720))
        audio_state = {
            "bpm": 128.0,
            "api_bpm": 128.0,
            "bpm_source": "API:Deezer",
            "section_name": "CHORUS",
            "bass_level": 0.6,
            "mid_level": 0.4,
            "high_level": 0.3,
            "total_level": 0.5,
            "spectrum_bars": np.zeros(24, dtype=np.float32),
        }
        with patch.object(hud, "_render_button", wraps=hud._render_button) as spy_btn:
            hud.render(screen, None, vis, None, None, audio_state, False)
            calls = [c[0][2] for c in spy_btn.call_args_list if c[0][1] == hud.btn_engine]
            self.assertEqual(calls, ["ENG: colors3.0"])

    def test_colors_3_0_piano_melodic_fallback_with_drum_priority(self):
        bd = BeatDetector(sample_rate=SAMPLE_RATE, chunk_size=CHUNK_SIZE)
        bd.set_engine_mode("colors3.0")
        t = np.linspace(0, CHUNK_SIZE / SAMPLE_RATE, CHUNK_SIZE, endpoint=False)

        # Warm quiet decay baseline (no drums for >> 1.35s)
        bd.last_drum_time = 0.0
        soft_tail = (np.sin(2 * np.pi * 659.25 * t) * 0.03).astype(np.float32)
        for _ in range(10):
            r = bd.process_audio(soft_tail)
            self.assertFalse(r["is_kick"])
            self.assertFalse(r["is_melodic"])

        # Exposed piano note strike (E5 = 659Hz + harmonics in mid/high, zero bass)
        piano_hit = (
            np.sin(2 * np.pi * 659.25 * t) * 0.45
            + np.sin(2 * np.pi * 1318.5 * t) * 0.22
            + np.sin(2 * np.pi * 1977.8 * t) * 0.10
        ).astype(np.float32)
        res_note1 = bd.process_audio(piano_hit)
        self.assertTrue(res_note1["is_melodic"], "Expected Engine 3 to detect solo piano intro note when no drums present")

        # Pure 10kHz hi-hat sizzle must still be ignored by melodic fallback
        bd.last_melodic_time = 0.0
        hihat_wave = (np.sin(2 * np.pi * 10000.0 * t) * 0.45).astype(np.float32)
        for _ in range(5):
            self.assertFalse(bd.process_audio(hihat_wave)["is_melodic"])

        # Visualizer flashes cleanly on melodic note without screen shake
        vis = VisualizerEngine(1280, 720)
        vis.set_engine(MODE_COLORS_3_0)
        vis.set_mode("[ALBUM] Cover Art Sync")
        vis.peripheral_flash_until = 0.0
        vis.update(0.016, res_note1)
        self.assertGreater(vis.kick_intensity, 0.5)
        self.assertGreater(vis.peripheral_flash_until, 0.0)
        self.assertEqual(vis.shake_decay, 0.0)

        # Once drums arrive, drum priority suppresses melodic triggers inside the BPM-derived drum window (2.5 beats)
        bd.last_drum_time = time.time()
        bd.last_melodic_time = 0.0
        for _ in range(6):
            bd.process_audio(soft_tail)
        res_during_drums = bd.process_audio(piano_hit)
        self.assertFalse(res_during_drums["is_melodic"], "Drums must suppress melodic fallback while active")

        # Verify drum priority window adapts dynamically with song BPM (2.5 * beat_period)
        bd.set_track_metadata(api_bpm=150.0, source="Test")
        res_bpm = bd.process_audio(soft_tail)
        self.assertAlmostEqual(res_bpm["engine_brain"]["drum_window_sec"], (60.0 / 150.0) * 2.5, places=3)

    def test_colors_3_0_album_art_peripheral_blackout_lock_and_no_boost(self):
        from razer_chroma import KeyboardMatrixEngine

        vis = VisualizerEngine(1280, 720)
        vis.set_engine(MODE_COLORS_3_0)
        vis.set_mode("[ALBUM] Cover Art Sync")
        vis.is_audio_silent = False
        vis.is_paused = False
        vis.music_energy = 0.4
        vis.peripheral_flash_until = 0.0
        vis.last_render_rgb_0 = (0, 0, 0)
        vis.last_render_rgb_1 = (0, 0, 0)
        vis.last_eff_intensity_0 = 0.0

        # Between hits in Engine 3 Album Art: returns exact (0,0,0), strobe_cut=True (never False boost)
        c_l, c_r, is_strobe = vis.get_peripheral_colors()
        self.assertEqual((c_l, c_r), ((0, 0, 0), (0, 0, 0)))
        self.assertTrue(is_strobe)

        # KeyboardMatrixEngine cuts ripples IMMEDIATELY when screen strobe_alpha <= 0.02 even if kick_intensity lags
        eng = KeyboardMatrixEngine()
        vis_hit = {"engine": MODE_COLORS_3_0, "mode": "[ALBUM] Cover Art Sync", "kick_intensity": 0.9, "strobe_alpha": 0.9, "burst_remaining": 0}
        eng.generate_matrix(0.016, (255, 0, 0), (255, 0, 0), strobe_cut=True, audio_state={"is_kick": True}, vis_state=vis_hit)
        self.assertGreater(len(eng.shockwaves), 0)

        vis_screen_off = {"engine": MODE_COLORS_3_0, "mode": "[ALBUM] Cover Art Sync", "kick_intensity": 0.25, "strobe_alpha": 0.0, "burst_remaining": 0}
        mat, is_black = eng.generate_matrix(0.016, (0, 0, 0), (0, 0, 0), strobe_cut=True, audio_state={}, vis_state=vis_screen_off)
        self.assertTrue(is_black)
        self.assertEqual(mat.max(), 0)
        self.assertEqual(len(eng.shockwaves), 0)


        # Lush warm R&B bass+synth chord swell (e.g. Toronto 2014 intro: sub+bass present with warm mid chords, no drums)
        t = np.linspace(0, CHUNK_SIZE / SAMPLE_RATE, CHUNK_SIZE, endpoint=False)
        bd2 = BeatDetector(sample_rate=SAMPLE_RATE, chunk_size=CHUNK_SIZE)
        bd2.set_engine_mode("colors3.0")
        bd2.last_drum_time = 0.0
        pad_low = (np.sin(2 * np.pi * 85.0 * t) * 0.06 + np.sin(2 * np.pi * 330.0 * t) * 0.05).astype(np.float32)
        for _ in range(10):
            bd2.process_audio(pad_low)
        swell_hit = False
        for step_mul in (0.12, 0.22, 0.34, 0.45):
            pad_swell = (
                np.sin(2 * np.pi * 85.0 * t) * (step_mul * 0.9)
                + np.sin(2 * np.pi * 330.0 * t) * step_mul
                + np.sin(2 * np.pi * 440.0 * t) * (step_mul * 0.6)
            ).astype(np.float32)
            r_sw = bd2.process_audio(pad_swell)
            if r_sw["is_melodic"]:
                swell_hit = True
        self.assertTrue(swell_hit, "Expected warm bass+chord intro swell without drums to trigger melodic detection")


if __name__ == "__main__":
    unittest.main()
