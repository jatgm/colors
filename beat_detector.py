"""
Audio analysis and beat detection engine.
Features Dynamic Automatic Gain Control (AGC) and Pre-Amp boosting to ensure
visualizer meters and beat detection are punchy and active across all volume levels.
"""

import time
from collections import deque
import numpy as np
from config import (
    SAMPLE_RATE,
    CHUNK_SIZE,
    BASS_FREQ_RANGE,
    MID_FREQ_RANGE,
    HIGH_FREQ_RANGE,
    HIHAT_FREQ_RANGE,
    KICK_COOLDOWN,
    SNARE_COOLDOWN,
    HIHAT_COOLDOWN,
    OVERDRIVE_KICK_COOLDOWN,
    OVERDRIVE_SNARE_COOLDOWN,
    OVERDRIVE_HIHAT_COOLDOWN,
    DEFAULT_PREAMP_GAIN,
    MIN_PREAMP_GAIN,
    MAX_PREAMP_GAIN,
)


class BeatDetector:
    def __init__(self, sample_rate=SAMPLE_RATE, chunk_size=CHUNK_SIZE):
        self.sample_rate = sample_rate
        self.chunk_size = chunk_size
        self.freq_bin_width = sample_rate / chunk_size

        # Precompute frequency bin indices
        # Bass bins 1 to 7 (~43Hz to 300Hz): kick fundamentals and punch
        self.sub_bass_bins = (
            max(1, int(25.0 / self.freq_bin_width)),
            max(2, int(115.0 / self.freq_bin_width)),
        )
        self.kick_punch_bins = (
            max(1, int(35.0 / self.freq_bin_width)),
            max(3, int(135.0 / self.freq_bin_width)),
        )
        self.bass_bins = (
            max(1, int(BASS_FREQ_RANGE[0] / self.freq_bin_width)),
            max(4, int(BASS_FREQ_RANGE[1] / self.freq_bin_width)),
        )
        self.mid_bins = (
            int(MID_FREQ_RANGE[0] / self.freq_bin_width),
            int(MID_FREQ_RANGE[1] / self.freq_bin_width),
        )
        self.high_bins = (
            int(HIGH_FREQ_RANGE[0] / self.freq_bin_width),
            min(chunk_size // 2, int(HIGH_FREQ_RANGE[1] / self.freq_bin_width)),
        )
        self.hihat_bins = (
            int(HIHAT_FREQ_RANGE[0] / self.freq_bin_width),
            min(chunk_size // 2, int(HIHAT_FREQ_RANGE[1] / self.freq_bin_width)),
        )

        self.window = np.hanning(chunk_size)

        # Dynamic Automatic Gain Control (AGC) state
        self.rolling_peak = 0.05
        self.user_gain = DEFAULT_PREAMP_GAIN  # Pre-amp boost multiplier
        self.current_agc_gain = 1.0
        self.raw_input_peak = 0.0

        # Rolling history buffers for adaptive dynamic thresholding
        history_len = 35
        self.sub_flux_history = deque(maxlen=history_len)
        self.sub_energy_history = deque(maxlen=history_len)
        self.kick_flux_history = deque(maxlen=history_len)
        self.kick_energy_history = deque(maxlen=history_len)
        self.bass_flux_history = deque(maxlen=history_len)
        self.mid_flux_history = deque(maxlen=history_len)
        self.mid_energy_history = deque(maxlen=history_len)
        self.melodic_flux_history = deque(maxlen=history_len)
        self.high_flux_history = deque(maxlen=history_len)
        self.hihat_flux_history = deque(maxlen=history_len)
        self.total_energy_history = deque(maxlen=history_len)
        self.bass_energy_history = deque(maxlen=history_len)

        # Previous frame energies for spectral flux
        self.prev_sub_bass_energy = 0.0
        self.prev_kick_punch_energy = 0.0
        self.prev_bass_energy = 0.0
        self.prev_mid_energy = 0.0
        self.prev_high_energy = 0.0
        self.prev_hihat_energy = 0.0
        self.prev_total_energy = 0.0
        self.prev_melodic_spec = None
        self.prev_raw_rms = 0.0
        self.slow_inst_energy = 0.0

        # Beat detection cooldowns
        self.last_kick_time = 0.0
        self.last_snare_time = 0.0
        self.last_hihat_time = 0.0
        self.last_drop_time = 0.0
        self.last_drum_time = 0.0
        self.last_melodic_time = 0.0

        # Overdrive / Crazy Mode toggle & Active Engine Mode ("colors3.0", "colors2.0", "colors1.0")
        self.overdrive_mode = False
        self.smart_mode = True
        self.engine_mode = "colors2.0"

        # Online API Track BPM Oracle & Onset Autocorrelation Fallback
        self.api_bpm = 0.0
        self.api_bpm_source = ""
        self.bpm_source = "AUDIO"
        self.onset_history = deque(maxlen=220)
        self._autocorr_frame_counter = 0

        # Phase-Locked Loop (PLL) & Intelligent Rhythm Grid
        self.last_grid_anchor = 0.0
        self.beat_phase = 0.0
        self.is_on_grid_downbeat = False
        self.is_on_grid_backbeat = False

        # Transient attack vs sustain separation for 808s and heavy bass
        self.last_808_time = 0.0
        self.prev_hfc = 0.0
        self.hfc_history = deque(maxlen=history_len)

        # Sensitivity: higher = more sensitive
        self.user_sensitivity = 1.4

        # Peak normalized levels for visualizer meters
        self.sub_bass_level = 0.0
        self.bass_level = 0.0
        self.mid_level = 0.0
        self.high_level = 0.0
        self.hihat_level = 0.0
        self.total_level = 0.0

        # 24-band spectrum visualizer output
        self.num_spectrum_bars = 24
        self.spectrum_bars = np.zeros(self.num_spectrum_bars, dtype=np.float32)
        self._setup_spectrum_bands()

        # BPM tracking
        self.beat_timestamps = deque(maxlen=16)
        self.estimated_bpm = 0.0
        self.bpm_confidence = 0.0

        # Melody & 12-Semitone Pitch Chroma Tracking
        self.note_names = ['C', 'C#', 'D', 'D#', 'E', 'F', 'F#', 'G', 'G#', 'A', 'A#', 'B']
        self._setup_chroma_bins()
        self.chroma_vector = np.zeros(12, dtype=np.float32)
        self.dominant_pitch_idx = 0
        self.secondary_pitch_idx = 7
        self.pitch_confidence = 0.0

        # Macro Song Structure & Dynamic Section Tracking (Verse, Buildup, Chorus)
        self.macro_energy_history = deque(maxlen=220)   # ~5 seconds of recent energy
        self.long_energy_history = deque(maxlen=650)    # ~15 seconds long-term baseline
        self.high_energy_history = deque(maxlen=120)    # High-frequency trend for risers
        self.phrase_energy = 0.0                        # Normalized phrase moving average (~1.2s)
        self.long_energy = 0.0                          # Normalized macro moving average (~8.0s)
        self.smoothed_section_rms = 0.0                 # Exponentially smoothed RMS
        self.chorus_hold_frames = 0                     # Minimum sustain frames for chorus
        self.buildup_hold_frames = 0                    # Minimum sustain frames for buildup
        self.is_chorus = False
        self.is_buildup = False
        self.is_verse = True
        self.section_name = "VERSE"                     # "VERSE", "BUILDUP", or "CHORUS"
        self.section_energy = 0.0
        self.section_probs = {"verse": 100, "buildup": 0, "chorus": 0, "breakdown": 0}
        self.chorus_burst_multiplier = 1.0

        # PLL Phase tracking and harmonic states
        self.phase_error = 0.0
        self.phase_drift_ms = 0.0
        self.tempo_stability = 0.0
        self.harmonic_progression = "Tonic Lock [C]"
        self.transient_ratio = 1.0
        self.last_gated_log_time = 0.0
        self.last_pitch_log_time = 0.0
        self.prev_dominant_pitch = -1

        # Real-time logic rationale & telemetry console log ring buffer
        self.telemetry_logs = deque(maxlen=60)
        self._prev_logged_section = None
        self._prev_logged_bpm = 0.0
        self._log_event("Audio engine initialized: colors2.0 (Smart PLL)")

        # Spotify / Media Timeline priors
        self.timeline_progress = None
        self.timeline_duration = 0.0
        self.timeline_is_playing = False

    def _log_event(self, msg):
        """Append timestamped telemetry event to the live console log buffer."""
        now = time.time()
        time_str = time.strftime("%H:%M:%S", time.localtime(now)) + f".{int((now % 1) * 1000):03d}"
        self.telemetry_logs.append(f"[{time_str}] {msg}")

    def set_timeline_context(self, progress, duration=0.0, is_playing=True):
        """Calibrate song section recognition using Spotify/Windows Media timeline priors."""
        self.timeline_progress = float(progress) if progress is not None else None
        self.timeline_duration = float(duration) if duration is not None else 0.0
        self.timeline_is_playing = bool(is_playing)

    def _setup_chroma_bins(self):
        """Map FFT bins in 65Hz - 2100Hz range to 12 musical pitch classes (C to B)."""
        freqs = np.fft.rfftfreq(self.chunk_size, 1.0 / self.sample_rate)
        valid = np.where((freqs >= 65.0) & (freqs <= 2100.0))[0]
        self.chroma_valid_indices = valid
        if len(valid) > 0:
            midi_notes = 69.0 + 12.0 * np.log2(np.maximum(1.0, freqs[valid]) / 440.0)
            self.chroma_bin_pitch_classes = (np.round(midi_notes).astype(int) % 12).tolist()
        else:
            self.chroma_bin_pitch_classes = []

    def _setup_spectrum_bands(self):
        log_freqs = np.logspace(np.log10(30), np.log10(14000), self.num_spectrum_bars + 1)
        self.band_ranges = []
        for i in range(self.num_spectrum_bars):
            low_b = max(1, int(log_freqs[i] / self.freq_bin_width))
            high_b = max(low_b + 1, int(log_freqs[i + 1] / self.freq_bin_width))
            self.band_ranges.append((low_b, high_b))

    def set_sensitivity(self, val):
        self.user_sensitivity = max(0.5, min(3.5, float(val)))

    def set_preamp_gain(self, val):
        self.user_gain = max(MIN_PREAMP_GAIN, min(MAX_PREAMP_GAIN, float(val)))

    def set_overdrive(self, enabled):
        was_ovr = self.overdrive_mode
        self.overdrive_mode = bool(enabled)
        if self.overdrive_mode != was_ovr:
            state_str = "ENABLED" if self.overdrive_mode else "DISABLED"
            self._log_event(f"[OVERDRIVE] Overdrive mode {state_str}")

    def set_smart_mode(self, enabled):
        was_smart = self.smart_mode
        self.smart_mode = bool(enabled)
        if not self.smart_mode:
            self.engine_mode = "colors1.0"
        elif self.engine_mode == "colors1.0":
            self.engine_mode = "colors2.0"
        if self.smart_mode != was_smart:
            eng_str = f"{self.engine_mode} (Smart PLL)" if self.smart_mode else "colors1.0 (Classic Raw)"
            self._log_event(f"[ENGINE] Active detection engine switched to {eng_str}")

    def set_engine_mode(self, engine_name):
        """Explicitly select detection engine: 'colors3.0', 'colors2.0', or 'colors1.0'."""
        norm = str(engine_name or "colors3.0").strip().lower()
        if norm in ("colors1.0", "1.0", "classic"):
            new_eng = "colors1.0"
            self.smart_mode = False
        elif norm in ("colors2.0", "2.0", "smart"):
            new_eng = "colors2.0"
            self.smart_mode = True
        else:
            new_eng = "colors3.0"
            self.smart_mode = True

        if new_eng != self.engine_mode:
            self.engine_mode = new_eng
            desc = {
                "colors3.0": "colors3.0 (Beat-Lock & Drop Impact)",
                "colors2.0": "colors2.0 (Smart PLL)",
                "colors1.0": "colors1.0 (Classic Raw)",
            }[new_eng]
            self._log_event(f"[ENGINE] Active detection engine switched to {desc}")

    def set_track_metadata(self, api_bpm=0.0, source="", track_key=""):
        """Lock beat PLL onto authoritative track BPM fetched from MusicBrainz/AcousticBrainz/Deezer."""
        try:
            bpm_val = float(api_bpm or 0.0)
        except Exception:
            bpm_val = 0.0

        if 45.0 <= bpm_val <= 220.0:
            changed = (abs(bpm_val - self.api_bpm) > 0.25) or (source != self.api_bpm_source)
            self.api_bpm = bpm_val
            self.api_bpm_source = str(source or "API")
            self.bpm_source = f"API:{self.api_bpm_source}"
            self.estimated_bpm = bpm_val
            self.bpm_confidence = 0.96
            if changed:
                self._prev_logged_bpm = bpm_val
                self._log_event(f"[API BPM] Track tempo locked {bpm_val:.1f} BPM via {self.api_bpm_source}")
        elif self.api_bpm != 0.0:
            self.api_bpm = 0.0
            self.api_bpm_source = ""
            self.bpm_source = "AUDIO"

    def process_audio(self, audio_data):
        now = time.time()

        # Ensure mono float
        if audio_data.ndim > 1:
            mono = np.mean(audio_data, axis=1).astype(np.float32)
        else:
            mono = audio_data.astype(np.float32)

        if len(mono) != self.chunk_size:
            if len(mono) < self.chunk_size:
                mono = np.pad(mono, (0, self.chunk_size - len(mono)))
            else:
                mono = mono[:self.chunk_size]

        # 1. Measure raw input peak and RMS energy
        raw_peak = float(np.max(np.abs(mono)))
        raw_rms = float(np.sqrt(np.mean(mono**2)))
        self.raw_input_peak = raw_peak

        # Silence / Noise Floor Threshold:
        # Background microphone hiss, fan noise, or idle desktop audio loopback typically < 0.0045 RMS and < 0.020 Peak.
        is_silence = (raw_rms < 0.0045) and (raw_peak < 0.020)
        if is_silence:
            # Below noise floor: freeze AGC from inflating noise and decay visual meters to zero
            self.rolling_peak = max(0.010, self.rolling_peak * 0.995)
            self.current_agc_gain = min(15.0, 0.80 / self.rolling_peak) * self.user_gain

            self.bass_level = max(0.0, self.bass_level * 0.65)
            self.mid_level = max(0.0, self.mid_level * 0.65)
            self.high_level = max(0.0, self.high_level * 0.65)
            self.hihat_level = max(0.0, self.hihat_level * 0.65)
            self.total_level = max(0.0, self.total_level * 0.65)
            self.spectrum_bars *= 0.70

            self.prev_sub_bass_energy = 0.0
            self.prev_kick_punch_energy = 0.0
            self.prev_bass_energy = 0.0
            self.prev_mid_energy = 0.0
            self.prev_high_energy = 0.0
            self.prev_hihat_energy = 0.0
            self.prev_total_energy = 0.0
            self.prev_melodic_spec = None
            self.prev_raw_rms = 0.0
            self.slow_inst_energy = 0.0
            self.sub_flux_history.append(0.0)
            self.kick_flux_history.append(0.0)
            self.kick_energy_history.append(0.0)
            self.bass_flux_history.append(0.0)
            self.mid_flux_history.append(0.0)
            self.mid_energy_history.append(0.0)
            self.melodic_flux_history.append(0.0)
            self.high_flux_history.append(0.0)
            self.hihat_flux_history.append(0.0)
            self.total_energy_history.append(0.0)
            self.bass_energy_history.append(0.0)

            eng_out = "colors1.0" if self.overdrive_mode else self.engine_mode
            return {
                "is_kick": False,
                "is_808": False,
                "is_snare": False,
                "is_hihat": False,
                "is_drop": False,
                "is_melodic": False,
                "kick_strength": 0.0,
                "snare_strength": 0.0,
                "drop_strength": 0.0,
                "melodic_strength": 0.0,
                "beat_phase": 0.0,
                "is_downbeat": False,
                "is_backbeat": False,
                "bass_level": min(1.0, float(self.bass_level)),
                "mid_level": min(1.0, float(self.mid_level)),
                "high_level": min(1.0, float(self.high_level)),
                "hihat_level": min(1.0, float(self.hihat_level)),
                "total_level": min(1.0, float(self.total_level)),
                "spectrum_bars": self.spectrum_bars,
                "bpm": float(self.api_bpm if self.api_bpm >= 45.0 else self.estimated_bpm),
                "bpm_confidence": float(0.96 if self.api_bpm >= 45.0 else self.bpm_confidence),
                "bpm_source": str(self.bpm_source),
                "api_bpm": float(self.api_bpm),
                "overdrive": self.overdrive_mode,
                "raw_peak": float(self.raw_input_peak),
                "agc_gain": float(self.current_agc_gain),
                "preamp_gain": float(self.user_gain),
                "chroma": self.chroma_vector,
                "pitch_idx": int(self.dominant_pitch_idx),
                "pitch_name": self.note_names[self.dominant_pitch_idx],
                "pitch_confidence": 0.0,
                "is_chorus": False,
                "section_energy": 0.0,
                "section_probs": dict(self.section_probs),
                "chorus_burst_multiplier": float(self.chorus_burst_multiplier),
                "harmonic_progression": str(self.harmonic_progression),
                "transient_ratio": float(self.transient_ratio),
                "phase_error": float(self.phase_error),
                "phase_drift_ms": float(self.phase_drift_ms),
                "tempo_stability": float(self.tempo_stability),
                "telemetry_logs": list(self.telemetry_logs),
                "dynamic_thresh": 0.0,
                "high_thresh": 0.0,
                "sub_thresh": 0.0,
                "bass_flux": 0.0,
                "high_flux": 0.0,
                "sub_flux": 0.0,
                "grid_mult": 1.0,
                "is_attack_transient": True,
                "melodic_flux": 0.0,
                "mel_thresh": 0.018,
                "engine_name": eng_out,
                "engine_brain": {
                    "is_silent": True,
                    "raw_rms": float(raw_rms),
                    "raw_peak": float(raw_peak),
                    "rolling_peak": float(self.rolling_peak),
                    "agc_gain": float(self.current_agc_gain),
                    "user_gain": float(self.user_gain),
                    "user_sensitivity": float(self.user_sensitivity),
                    "drums_active": False,
                    "drum_quiet_sec": 99.9,
                    "eff_bpm": float(self.api_bpm if self.api_bpm >= 45.0 else self.estimated_bpm),
                    "api_bpm": float(self.api_bpm),
                    "bpm_source": str(self.bpm_source),
                    "beat_phase": 0.0,
                    "grid_mult": 1.0,
                    "hihat_gated_c3": (eng_out == "colors3.0"),
                    "decision_summary": "[SILENCE GATE] Input below RMS floor -> black standby",
                },
            }

        # 2. Dynamic Automatic Gain Control (AGC)
        # Fast attack, slow release tracking
        if raw_peak > self.rolling_peak:
            self.rolling_peak = raw_peak * 0.85 + self.rolling_peak * 0.15
        else:
            self.rolling_peak = max(0.008, self.rolling_peak * 0.992)

        # Calculate automatic scaling factor (capped at 60x max gain)
        # Target peak is ~0.80 full scale
        auto_gain = min(60.0, 0.80 / max(0.008, self.rolling_peak))
        total_gain = auto_gain * self.user_gain
        self.current_agc_gain = total_gain

        # Normalize audio chunk using AGC gain
        norm_audio = np.clip(mono * total_gain, -1.2, 1.2)

        # 3. FFT Analysis on Normalized Audio
        windowed = norm_audio * self.window
        fft_complex = np.fft.rfft(windowed)
        fft_mag = np.abs(fft_complex) / (self.chunk_size / 2)

        # 4. Band Energies
        sub_slice = fft_mag[self.sub_bass_bins[0]:self.sub_bass_bins[1]]
        kick_slice = fft_mag[self.kick_punch_bins[0]:self.kick_punch_bins[1]]
        bass_slice = fft_mag[self.bass_bins[0]:self.bass_bins[1]]
        mid_slice = fft_mag[self.mid_bins[0]:self.mid_bins[1]]
        high_slice = fft_mag[self.high_bins[0]:self.high_bins[1]]
        hihat_slice = fft_mag[self.hihat_bins[0]:self.hihat_bins[1]]

        curr_sub_bass = float(np.sqrt(np.mean(sub_slice**2))) if len(sub_slice) > 0 else 0.0
        curr_kick = float(np.sqrt(np.mean(kick_slice**2))) if len(kick_slice) > 0 else 0.0
        curr_bass = float(np.sqrt(np.mean(bass_slice**2))) if len(bass_slice) > 0 else 0.0
        curr_mid = float(np.sqrt(np.mean(mid_slice**2))) if len(mid_slice) > 0 else 0.0
        curr_high = float(np.sqrt(np.mean(high_slice**2))) if len(high_slice) > 0 else 0.0
        curr_hihat = float(np.sqrt(np.mean(hihat_slice**2))) if len(hihat_slice) > 0 else 0.0
        curr_total = float(np.sqrt(np.mean(fft_mag[1:]**2)))

        # 5. Spectral Flux (Attack / Rising Edge)
        sub_flux = max(0.0, curr_sub_bass - self.prev_sub_bass_energy)
        kick_flux = max(0.0, curr_kick - self.prev_kick_punch_energy)
        bass_flux = max(0.0, curr_bass - self.prev_bass_energy)
        mid_flux = max(0.0, curr_mid - self.prev_mid_energy)
        high_flux = max(0.0, curr_high - self.prev_high_energy)
        hihat_flux = max(0.0, curr_hihat - self.prev_hihat_energy)
        total_flux = max(0.0, curr_total - self.prev_total_energy)

        self.prev_sub_bass_energy = curr_sub_bass
        self.prev_kick_punch_energy = curr_kick
        self.prev_bass_energy = curr_bass
        self.prev_mid_energy = curr_mid
        self.prev_high_energy = curr_high
        self.prev_hihat_energy = curr_hihat
        self.prev_total_energy = curr_total

        m_start = max(1, self.mid_bins[0])
        m_end = min(len(fft_mag), max(m_start + 1, self.high_bins[1]))
        mel_spec = fft_mag[m_start:m_end]
        if self.prev_melodic_spec is not None and len(self.prev_melodic_spec) == len(mel_spec):
            mel_diff = np.maximum(0.0, mel_spec - self.prev_melodic_spec)
            bin_mel_flux = float(np.sqrt(np.mean(mel_diff ** 2)))
        else:
            bin_mel_flux = 0.0
        self.prev_melodic_spec = mel_spec.copy()
        raw_surge = (raw_rms > max(0.015, self.prev_raw_rms * 1.40))
        self.prev_raw_rms = raw_rms

        inst_energy = curr_mid * 0.85 + curr_high * 0.50 + curr_bass * 0.45
        if self.slow_inst_energy <= 0.0:
            self.slow_inst_energy = inst_energy
        inst_swell = max(0.0, inst_energy - self.slow_inst_energy)
        self.slow_inst_energy = self.slow_inst_energy * 0.86 + inst_energy * 0.14

        melodic_energy = curr_mid * 0.85 + curr_high * 0.55 + curr_bass * 0.35
        melodic_flux = (
            mid_flux * 0.85
            + high_flux * 0.55
            + bin_mel_flux * 1.60
            + inst_swell * 0.85
            + (0.045 if (raw_surge and (curr_mid > 0.020 or inst_energy > 0.050)) else 0.0)
        )

        self.sub_flux_history.append(sub_flux)
        self.sub_energy_history.append(curr_sub_bass)
        self.kick_flux_history.append(kick_flux)
        self.kick_energy_history.append(curr_kick)
        self.bass_flux_history.append(bass_flux)
        self.mid_flux_history.append(mid_flux)
        self.mid_energy_history.append(curr_mid)
        self.melodic_flux_history.append(melodic_flux)
        self.high_flux_history.append(high_flux)
        self.hihat_flux_history.append(hihat_flux)
        self.total_energy_history.append(curr_total)
        self.bass_energy_history.append(curr_bass)

        # Record composite percussive onset signal for autocorrelation BPM tracker
        self.onset_history.append((now, kick_flux + 0.65 * high_flux))

        # Percussive High-Frequency Content (HFC) for transient crack extraction
        num_fft = len(fft_mag)
        weights = np.linspace(1.0, 8.0, num_fft, dtype=np.float32)
        hfc_val = float(np.sum(weights * (fft_mag ** 1.3))) / max(1.0, float(num_fft))
        hfc_flux = max(0.0, hfc_val - self.prev_hfc)
        self.prev_hfc = hfc_val
        self.hfc_history.append(hfc_flux)

        is_smart_active = bool(self.smart_mode and not self.overdrive_mode)
        is_c3_active = bool(is_smart_active and self.engine_mode == "colors3.0")
        eff_bpm = self.api_bpm if (self.api_bpm >= 45.0) else self.estimated_bpm
        eff_conf = 0.96 if (self.api_bpm >= 45.0) else self.bpm_confidence

        # Phase-Locked Loop (PLL) & Intelligent Rhythm Grid Expectation
        if is_smart_active and eff_bpm > 45.0 and eff_conf > 0.20:
            beat_period = 60.0 / eff_bpm
            if self.last_grid_anchor == 0.0:
                self.last_grid_anchor = now
            dt_anchor = max(0.0, now - self.last_grid_anchor)
            phi = (dt_anchor / beat_period) % 1.0
            self.beat_phase = phi

            signed_err = phi if phi <= 0.5 else (phi - 1.0)
            self.phase_error = float(signed_err)
            self.phase_drift_ms = float(signed_err * beat_period * 1000.0)
            self.tempo_stability = float(min(100.0, max(0.0, eff_conf * 100.0)))

            dist_downbeat = min(phi, 1.0 - phi)
            dist_backbeat = abs(phi - 0.5)
            dist_16th = min(abs(phi - 0.25), abs(phi - 0.75))
            dist_grid = min(dist_downbeat, dist_backbeat, dist_16th)

            self.is_on_grid_downbeat = (dist_downbeat < 0.12)
            self.is_on_grid_backbeat = (dist_backbeat < 0.10)

            if self.is_on_grid_downbeat:
                grid_mult = 0.80 if is_c3_active else 0.85
            elif self.is_on_grid_backbeat:
                grid_mult = 0.90 if is_c3_active else 0.92
            elif dist_16th < 0.08:
                grid_mult = 1.25 if is_c3_active else 1.05
            else:
                dead_zone_ratio = min(1.0, (dist_grid - 0.08) / 0.12)
                dead_boost = 0.95 if is_c3_active else 0.60
                grid_mult = 1.0 + dead_boost * dead_zone_ratio * eff_conf
        else:
            self.beat_phase = 0.0
            self.phase_error = 0.0
            self.phase_drift_ms = 0.0
            self.tempo_stability = float(min(100.0, max(0.0, eff_conf * 100.0)))
            self.is_on_grid_downbeat = True
            self.is_on_grid_backbeat = True
            grid_mult = 1.0
            beat_period = 0.50

        # Cooldowns and Threshold multipliers based on colors3.0 vs colors2.0 vs Classic / Overdrive
        if is_c3_active:
            if eff_bpm > 45.0:
                k_cd = max(0.18, min(0.32, beat_period * 0.62))
                s_cd = max(0.18, min(0.30, beat_period * 0.60))
            else:
                k_cd = 0.22
                s_cd = 0.22
            h_cd = 0.12
            base_mult = 1.85 / max(0.1, self.user_sensitivity)
            gate = 0.050
            sub_gate = 0.045
        elif is_smart_active:
            if eff_bpm > 45.0:
                k_cd = max(0.12, min(0.24, beat_period * 0.40))
                s_cd = max(0.10, min(0.20, beat_period * 0.36))
                h_cd = max(0.06, min(0.14, beat_period * 0.22))
            else:
                k_cd = 0.14
                s_cd = 0.11
                h_cd = 0.07
            base_mult = 1.50 / max(0.1, self.user_sensitivity)
            gate = 0.024
            sub_gate = 0.022
        elif self.overdrive_mode:
            k_cd = OVERDRIVE_KICK_COOLDOWN
            s_cd = OVERDRIVE_SNARE_COOLDOWN
            h_cd = OVERDRIVE_HIHAT_COOLDOWN
            base_mult = 1.05 / max(0.1, self.user_sensitivity)
            gate = 0.015
            sub_gate = 0.014
        else:
            # Classic Rapid Strobe (How it was before)
            k_cd = KICK_COOLDOWN
            s_cd = SNARE_COOLDOWN
            h_cd = HIHAT_COOLDOWN
            base_mult = 1.55 / max(0.1, self.user_sensitivity)
            gate = 0.025
            sub_gate = 0.022

        # 6. Dynamic Threshold for Kick (Punch) & 808 Sub-Bass
        is_kick_beat = False
        is_808 = False
        kick_strength = 0.0

        # 808 Attack Transient vs Sustain Resonance Separation (Smart / colors3.0)
        mean_hfc = float(np.mean(self.hfc_history)) if len(self.hfc_history) >= 4 else 0.0
        dynamic_thresh_estimate = float(np.mean(self.bass_flux_history)) if len(self.bass_flux_history) >= 4 else 0.02
        if is_smart_active and (now - self.last_808_time < 0.22):
            is_attack_transient = (bass_flux > dynamic_thresh_estimate * 1.35 or hfc_flux > mean_hfc * 1.4)
        else:
            is_attack_transient = True

        if is_smart_active and not is_attack_transient and curr_sub_bass > sub_gate and (now - self.last_808_time < 0.22):
            if (now - getattr(self, "_last_tail_gate_log", 0.0)) >= 0.15:
                self._last_tail_gate_log = now
                self._log_event(f"[808 TAIL GATED] sustain decay {curr_sub_bass:.2f} suppressed (flux {bass_flux:.3f} <= thresh)")

        dynamic_thresh = 0.05
        if len(self.bass_flux_history) >= 8:
            if is_c3_active and len(self.kick_flux_history) >= 8:
                k_med = float(np.median(self.kick_flux_history))
                k_mean = float(np.mean(self.kick_flux_history))
                k_std = float(np.std(self.kick_flux_history))
                k_e_med = float(np.median(self.kick_energy_history))
                dynamic_thresh = max(k_med * 1.60, k_mean + (base_mult * 0.85 * grid_mult) * k_std)
                # Exceptional loud double-kick can override cooldown down to 140ms
                double_kick_ok = (kick_flux > dynamic_thresh * 1.90) and (now - self.last_kick_time >= 0.14)
                if (
                    kick_flux > dynamic_thresh
                    and curr_kick > gate
                    and ((now - self.last_kick_time >= k_cd) or double_kick_ok)
                    and is_attack_transient
                ):
                    is_kick_beat = True
                    kick_strength = min(1.0, max(0.55, float(kick_flux / max(1e-4, dynamic_thresh * 1.8))))
            else:
                flux_mean = float(np.mean(self.bass_flux_history))
                flux_std = float(np.std(self.bass_flux_history))
                bass_mean = float(np.mean(self.bass_energy_history))
                dynamic_thresh = flux_mean + (base_mult * 0.55 * grid_mult) * flux_std

                if (
                    bass_flux > dynamic_thresh
                    and curr_bass > gate
                    and curr_bass > (bass_mean * (1.02 if (self.overdrive_mode or not is_smart_active) else 1.05))
                    and (now - self.last_kick_time >= k_cd)
                    and is_attack_transient
                ):
                    is_kick_beat = True
                    kick_strength = min(1.0, max(0.60, float(curr_bass * 1.6)))

        # Specialized 808 Sub-Bass Impact (30Hz - 110Hz fundamental rumble)
        sub_thresh = 0.04
        if len(self.sub_flux_history) >= 8:
            sub_mean = float(np.mean(self.sub_flux_history))
            sub_std = float(np.std(self.sub_flux_history))
            sub_scale = 0.90 if is_c3_active else 0.52
            sub_thresh = sub_mean + (base_mult * sub_scale * grid_mult) * sub_std

            if (
                sub_flux > sub_thresh
                and curr_sub_bass > sub_gate
                and (not is_c3_active or sub_flux > float(np.median(self.sub_flux_history)) * 1.55)
                and (now - self.last_kick_time >= k_cd)
                and is_attack_transient
            ):
                is_808 = True
                is_kick_beat = True
                kick_strength = max(kick_strength, min(1.0, max(0.65, float(curr_sub_bass * 1.8))))
                self.last_808_time = now

        # Sustained Heavy Bass Strobe (colors3.0): trigger only on dominant heavy sub-bass with clean black gaps
        if is_c3_active and not is_kick_beat:
            sustain_cd = max(0.32, min(0.60, beat_period)) if eff_bpm > 45.0 else 0.36
            heavy_bass_sustain = (
                curr_sub_bass > 0.24
                and curr_sub_bass > curr_mid * 1.45
                and self.sub_bass_level > 0.65
                and raw_rms > 0.10
            )
            if heavy_bass_sustain and (now - self.last_kick_time >= sustain_cd):
                is_808 = True
                is_kick_beat = True
                kick_strength = max(0.75, min(1.0, float(curr_sub_bass * 2.2)))

        if is_kick_beat:
            self.last_kick_time = now
            self._update_bpm(now)
            if is_808:
                sub_ratio = sub_flux / max(1e-4, sub_thresh)
                self._log_event(f"[808 SUB] sub_flux {sub_flux:.3f} > thresh {sub_thresh:.3f} (ratio {sub_ratio:.2f}x) deep sub {curr_sub_bass:.2f}")
            else:
                ratio = (kick_flux if is_c3_active else bass_flux) / max(1e-4, dynamic_thresh)
                grid_str = f"PLL on-grid phi {self.beat_phase:.2f}" if self.is_on_grid_downbeat else f"off-grid phi {self.beat_phase:.2f}"
                self._log_event(f"[KICK] flux {(kick_flux if is_c3_active else bass_flux):.3f} > thresh {dynamic_thresh:.3f} (ratio {ratio:.2f}x) {grid_str}")
                if self.is_on_grid_downbeat:
                    self._log_event(f"[PLL] On-grid downbeat confirmed (phase {self.beat_phase:.2f}) -> Flash")

            if is_smart_active and eff_bpm > 45.0 and eff_conf > 0.20:
                T_beat = 60.0 / eff_bpm
                offset = (now - self.last_grid_anchor) % T_beat
                if offset < T_beat * 0.35 or offset > T_beat * 0.6:
                    self.last_grid_anchor = now - (offset * 0.25)
            else:
                self.last_grid_anchor = now
        elif (not is_attack_transient and sub_flux > 0.08 and
              (now - self.last_gated_log_time >= 0.20)):
            self.last_gated_log_time = now
            self._log_event(f"[808 TAIL GATED] sustain decay {sub_flux:.2f} suppressed (flux < tail_th {sub_thresh:.2f}) -> black cut")

        # Periodic autocorrelation tempo tracker in colors3.0 when API BPM is not active
        if is_c3_active and self.api_bpm < 45.0:
            self._autocorr_frame_counter += 1
            if self._autocorr_frame_counter >= 18:
                self._autocorr_frame_counter = 0
                self._update_autocorr_bpm()

        # 7. Dynamic Threshold for Snare
        is_snare_beat = False
        snare_strength = 0.0
        high_thresh = 0.04
        if len(self.high_flux_history) >= 8:
            high_mean = float(np.mean(self.high_flux_history))
            high_std = float(np.std(self.high_flux_history))
            snare_grid_factor = (0.82 if is_c3_active else 0.88) if (is_smart_active and self.is_on_grid_backbeat) else (1.0 if not is_smart_active else (1.35 if is_c3_active else 1.15))
            snare_scale = 1.05 if is_c3_active else 0.65
            high_thresh = high_mean + (base_mult * snare_scale * snare_grid_factor) * high_std
            snare_gate = 0.028 if is_c3_active else 0.012
            is_pure_snare = (curr_sub_bass < 0.16 or curr_high > curr_sub_bass * (0.85 if is_c3_active else 0.75)) if is_smart_active else True
            has_crack = True if not is_c3_active else (hfc_flux > mean_hfc * 1.25 or high_flux > high_thresh * 1.25)
            if (
                high_flux > high_thresh
                and curr_high > snare_gate
                and (now - self.last_snare_time >= s_cd)
                and is_pure_snare
                and has_crack
            ):
                is_snare_beat = True
                snare_strength = min(1.0, max(0.55, float(high_flux / max(1e-4, high_thresh * 1.7))))
                self.last_snare_time = now
                s_ratio = high_flux / max(1e-4, high_thresh)
                self._log_event(f"[SNARE] high_flux {high_flux:.3f} > thresh {high_thresh:.3f} (ratio {s_ratio:.2f}x) backbeat on-grid")

        # 8. Dynamic Threshold for Hi-Hats
        is_hihat_beat = False
        hihat_thresh = 0.03
        if len(self.hihat_flux_history) >= 8:
            hihat_mean = float(np.mean(self.hihat_flux_history))
            hihat_std = float(np.std(self.hihat_flux_history))
            hihat_thresh = hihat_mean + (base_mult * 0.70) * hihat_std

            if (
                hihat_flux > hihat_thresh
                and curr_hihat > 0.008
                and (now - self.last_hihat_time >= h_cd)
            ):
                is_hihat_beat = True
                self.last_hihat_time = now
                if (now - getattr(self, "_last_hihat_log", 0.0)) >= 0.20:
                    self._last_hihat_log = now
                    self._log_event(f"[HIHAT] hihat_flux {hihat_flux:.3f} > thresh {hihat_thresh:.3f}")

        # 9. Heavy Drop Detection (Single-edge structural surge with 3.5s lock in colors3.0)
        is_drop = False
        drop_strength = 0.0
        if is_c3_active:
            if len(self.total_energy_history) >= 12 and (now - self.last_drop_time >= 3.5):
                avg_tot = float(np.mean(self.total_energy_history))
                long_ref = max(avg_tot, self.long_energy) if self.long_energy > 0.0 else avg_tot
                bass_ref = float(np.mean(self.bass_energy_history)) if len(self.bass_energy_history) >= 8 else curr_bass
                has_punch_edge = (kick_flux > dynamic_thresh * 1.25) or (sub_flux > sub_thresh * 1.35)
                if (
                    curr_total > max(0.18, long_ref * 1.75)
                    and curr_bass > max(0.24, bass_ref * 1.65)
                    and has_punch_edge
                ):
                    is_drop = True
                    drop_strength = min(1.0, max(0.85, float(curr_bass / max(0.15, bass_ref * 1.8))))
                    self.last_drop_time = now
                    self._log_event(f"[DROP IMPACT] structural surge tot {curr_total:.2f} > {long_ref:.2f}, bass {curr_bass:.2f}")
        elif len(self.total_energy_history) >= 10:
            avg_tot = float(np.mean(self.total_energy_history))
            if curr_total > avg_tot * 1.6 and curr_bass > 0.12:
                is_drop = True
                drop_strength = 1.0
                if (now - getattr(self, "_last_drop_log", 0.0)) >= 0.50:
                    self._last_drop_log = now
                    self._log_event(f"[DROP] explosive bass surge {curr_bass:.2f} > avg {avg_tot:.2f}")

        # 9b. Drum Priority & Melodic Instrument Fallback (colors3.0 only)
        # Prioritize drums whenever kicks/808s/snares/drops are active; fall back to mid+high melodic
        # onsets only after >= 2.5 beats have elapsed without a drum hit (derived dynamically from song tempo).
        if is_kick_beat or is_snare_beat or is_drop:
            self.last_drum_time = now

        is_melodic_beat = False
        melodic_strength = 0.0
        ref_beat_period = (60.0 / eff_bpm) if eff_bpm > 45.0 else beat_period
        drum_window_sec = ref_beat_period * 2.5
        drums_active = (
            is_kick_beat
            or is_snare_beat
            or is_drop
            or ((now - self.last_drum_time) < drum_window_sec)
        )
        mel_thresh = 0.018
        if is_c3_active and not drums_active and len(self.melodic_flux_history) >= 4:
            mel_med = float(np.median(self.melodic_flux_history))
            mel_mean = float(np.mean(self.melodic_flux_history))
            mel_std = float(np.std(self.melodic_flux_history))
            sens = max(0.25, float(self.user_sensitivity))
            mel_thresh = max(0.014, mel_med * 2.1, mel_mean + (0.80 / sens) * mel_std)
            mel_cd = max(0.22, min(0.42, beat_period * 0.55)) if eff_bpm > 45.0 else 0.24
            has_mid_instrument_body = (curr_mid > 0.020 or curr_bass > 0.055) and (
                (mid_flux > 0.010) or (bin_mel_flux > 0.010) or (inst_swell > 0.014) or raw_surge
            )
            if (
                has_mid_instrument_body
                and melodic_flux > mel_thresh
                and melodic_energy > 0.038
                and (now - self.last_melodic_time >= mel_cd)
            ):
                is_melodic_beat = True
                self.last_melodic_time = now
                melodic_strength = min(0.92, max(0.55, float(melodic_flux / max(1e-4, mel_thresh * 1.9))))
                if (now - getattr(self, "_last_melodic_log", 0.0)) >= 0.25:
                    self._last_melodic_log = now
                    note_lbl = self.note_names[self.dominant_pitch_idx] if self.dominant_pitch_idx < len(self.note_names) else "?"
                    self._log_event(f"[MELODIC] no drums -> {note_lbl} onset {melodic_flux:.3f} > thresh {mel_thresh:.3f}")

        # Build structured engine thought / decision telemetry snapshot
        drum_quiet_sec = (now - self.last_drum_time) if self.last_drum_time > 0.0 else 99.9
        kick_cd_rem = max(0.0, (k_cd if 'k_cd' in locals() else 0.22) - (now - self.last_kick_time))
        snare_cd_rem = max(0.0, (s_cd if 's_cd' in locals() else 0.22) - (now - self.last_snare_time))
        drop_cd_rem = max(0.0, 3.5 - (now - self.last_drop_time)) if self.last_drop_time > 0.0 else 0.0
        note_lbl = self.note_names[self.dominant_pitch_idx] if self.dominant_pitch_idx < len(self.note_names) else "?"

        if is_drop:
            decision_summary = f"[DROP IMPACT] Surge {curr_total:.2f} > baseline -> 3-pulse burst + extended hold"
        elif is_808 and not (sub_flux > sub_thresh):
            decision_summary = f"[808 SUSTAIN] Deep sub {curr_sub_bass:.2f} > 0.22 (sub > 1.35x mid) -> heavy pulse"
        elif is_808:
            decision_summary = f"[808 ATTACK] sub_flux {sub_flux:.3f} > th {sub_thresh:.3f} ({(sub_flux/max(1e-4,sub_thresh)):.2f}x) -> punch"
        elif is_kick_beat:
            decision_summary = f"[KICK TRIG] punch {kick_flux:.3f} > th {dynamic_thresh:.3f} (PLL phi={self.beat_phase:.2f}) -> strobe"
        elif is_snare_beat:
            decision_summary = f"[SNARE CRACK] high {high_flux:.3f} > th {high_thresh:.3f} -> secondary accent"
        elif is_melodic_beat:
            decision_summary = f"[MELODIC NOTE] Drums idle {drum_quiet_sec:.1f}s -> {note_lbl} flux {melodic_flux:.3f} > {mel_thresh:.3f}"
        elif not is_attack_transient and curr_sub_bass > sub_gate:
            decision_summary = f"[808 TAIL GATED] Sustain {curr_sub_bass:.2f} blocked (<1.35x attack) -> black cut"
        elif is_c3_active and is_hihat_beat:
            decision_summary = f"[HIHAT GATED] c3.0 suppressed hat ({hihat_flux:.3f}) -> clean blackout"
        elif is_c3_active and drums_active:
            decision_summary = f"[DRUM PRIORITY] Watching kick {kick_flux:.2f}/{dynamic_thresh:.2f}, snare {high_flux:.2f}/{high_thresh:.2f} -> black"
        else:
            decision_summary = f"[MELODIC IDLE] Watching {melodic_flux:.2f}/{mel_thresh:.2f} + drums -> black gap"

        self._last_engine_brain = {
            "raw_rms": float(raw_rms),
            "raw_peak": float(raw_peak),
            "rolling_peak": float(self.rolling_peak),
            "agc_gain": float(total_gain),
            "user_gain": float(self.user_gain),
            "user_sensitivity": float(self.user_sensitivity),
            "is_silent": False,
            "curr_sub_bass": float(curr_sub_bass),
            "curr_kick": float(curr_kick),
            "curr_bass": float(curr_bass),
            "curr_mid": float(curr_mid),
            "curr_high": float(curr_high),
            "curr_total": float(curr_total),
            "sub_flux": float(sub_flux),
            "sub_thresh": float(sub_thresh),
            "kick_flux": float(kick_flux),
            "bass_flux": float(bass_flux),
            "dynamic_thresh": float(dynamic_thresh),
            "high_flux": float(high_flux),
            "high_thresh": float(high_thresh),
            "hihat_flux": float(hihat_flux),
            "hihat_thresh": float(hihat_thresh),
            "mid_flux": float(mid_flux),
            "bin_mel_flux": float(bin_mel_flux),
            "melodic_energy": float(melodic_energy),
            "melodic_flux": float(melodic_flux),
            "mel_thresh": float(mel_thresh),
            "raw_surge": bool(raw_surge),
            "hfc_flux": float(hfc_flux),
            "mean_hfc": float(mean_hfc),
            "is_attack_transient": bool(is_attack_transient),
            "drums_active": bool(drums_active),
            "drum_quiet_sec": float(min(99.9, drum_quiet_sec)),
            "drum_window_sec": float(drum_window_sec),
            "kick_cd_rem": float(kick_cd_rem),
            "snare_cd_rem": float(snare_cd_rem),
            "drop_cd_rem": float(drop_cd_rem),
            "eff_bpm": float(eff_bpm),
            "api_bpm": float(self.api_bpm),
            "estimated_bpm": float(self.estimated_bpm),
            "bpm_source": str(self.bpm_source),
            "beat_phase": float(self.beat_phase),
            "grid_mult": float(grid_mult),
            "is_downbeat": bool(self.is_on_grid_downbeat),
            "is_backbeat": bool(self.is_on_grid_backbeat),
            "hihat_gated_c3": bool(is_c3_active),
            "decision_summary": decision_summary,
        }

        # 10. Perceptual Loudness Curve for Visual Meters (Power curve mapping)
        # Raw RMS energies map into punchy 0% - 100% meter heights
        target_sub = min(1.0, float((curr_sub_bass * 2.8) ** 0.55))
        target_bass = min(1.0, float((curr_bass * 2.6) ** 0.55))
        target_mid = min(1.0, float((curr_mid * 3.2) ** 0.60))
        target_high = min(1.0, float((curr_high * 4.0) ** 0.65))
        target_hihat = min(1.0, float((curr_hihat * 5.0) ** 0.70))
        target_total = min(1.0, float((curr_total * 2.8) ** 0.60))

        rise_rate = 0.80 if self.overdrive_mode else 0.70
        decay_rate = 0.18 if self.overdrive_mode else 0.14

        self.sub_bass_level = self._smooth_level(self.sub_bass_level, target_sub, rise_rate, decay_rate)
        self.bass_level = self._smooth_level(self.bass_level, target_bass, rise_rate, decay_rate)
        self.mid_level = self._smooth_level(self.mid_level, target_mid, rise_rate, decay_rate)
        self.high_level = self._smooth_level(self.high_level, target_high, rise_rate, decay_rate)
        self.hihat_level = self._smooth_level(self.hihat_level, target_hihat, rise_rate, decay_rate)
        self.total_level = self._smooth_level(self.total_level, target_total, rise_rate, decay_rate)

        # 11. 24-Band Spectrum Visualizer Bars
        for i, (b_start, b_end) in enumerate(self.band_ranges):
            segment = fft_mag[b_start:b_end]
            if len(segment) > 0:
                band_energy = float(np.sqrt(np.mean(segment**2)))
                weight = 2.4 + (i * 0.35)
                # Power curve for vibrant bar movement
                target = min(1.0, float((band_energy * weight) ** 0.65))
            else:
                target = 0.0

            if target > self.spectrum_bars[i]:
                self.spectrum_bars[i] = target
            else:
                self.spectrum_bars[i] = max(0.0, self.spectrum_bars[i] * 0.84)

        # 12. Melody & 12-Semitone Pitch Chroma Extraction
        raw_chroma = np.zeros(12, dtype=np.float32)
        if len(self.chroma_valid_indices) > 0 and len(self.chroma_bin_pitch_classes) > 0:
            for bin_idx, pitch_class in zip(self.chroma_valid_indices, self.chroma_bin_pitch_classes):
                if bin_idx < len(fft_mag):
                    raw_chroma[pitch_class] += fft_mag[bin_idx]

        chroma_sum = float(np.sum(raw_chroma))
        if chroma_sum > 0.001:
            norm_chroma = raw_chroma / chroma_sum
            # Instantaneous top pitch from current frame
            self.dominant_pitch_idx = int(np.argmax(norm_chroma))
            # Secondary harmonic pitch
            sorted_pitches = np.argsort(norm_chroma)[::-1]
            self.secondary_pitch_idx = int(sorted_pitches[1]) if len(sorted_pitches) > 1 else (self.dominant_pitch_idx + 7) % 12
            # Exponential smoothing on chroma vector
            self.chroma_vector = self.chroma_vector * 0.60 + norm_chroma * 0.40
            # Pitch confidence: ratio of top pitch over mean pitch
            mean_c = float(np.mean(norm_chroma))
            self.pitch_confidence = min(1.0, max(0.0, float((norm_chroma[self.dominant_pitch_idx] - mean_c) * 3.5)))

            dominant_note = self.note_names[self.dominant_pitch_idx]
            secondary_note = self.note_names[self.secondary_pitch_idx]
            interval = (self.secondary_pitch_idx - self.dominant_pitch_idx) % 12
            if interval == 7:
                self.harmonic_progression = f"5th Interval ({dominant_note} -> {secondary_note})"
            elif interval == 5:
                self.harmonic_progression = f"4th Interval ({dominant_note} -> {secondary_note})"
            elif interval in (3, 4):
                self.harmonic_progression = f"3rd Interval ({dominant_note} -> {secondary_note})"
            else:
                self.harmonic_progression = f"Tonic Lock [{dominant_note}]"

            if (self.dominant_pitch_idx != self.prev_dominant_pitch
                    and self.pitch_confidence > 0.35
                    and (now - self.last_pitch_log_time >= 0.50)):
                self.last_pitch_log_time = now
                self.prev_dominant_pitch = self.dominant_pitch_idx
                self._log_event(f"[HARMONY] Pitch shift to {dominant_note} (conf {int(self.pitch_confidence*100)}%) -> secondary accent updated")
        else:
            self.chroma_vector *= 0.85
            self.pitch_confidence = 0.0
            self.secondary_pitch_idx = (self.dominant_pitch_idx + 7) % 12
            self.harmonic_progression = f"Tonic Lock [{self.note_names[self.dominant_pitch_idx]}]"

        # 13. Intelligent Song Section Tracking (Verse, Buildup, Chorus)
        # Volume-independent, multi-measure phrase analysis with Schmitt-trigger hysteresis
        norm_rms = float(np.sqrt(np.mean(norm_audio**2)))

        if self.phrase_energy == 0.0:
            self.phrase_energy = curr_total
            self.long_energy = curr_total
            self.smoothed_section_rms = norm_rms
        else:
            # Phrase energy smooths over ~1.2s (~50 chunks)
            self.phrase_energy = self.phrase_energy * 0.96 + curr_total * 0.04
            # Long-term baseline smooths over ~8.0s (~350 chunks)
            self.long_energy = self.long_energy * 0.996 + curr_total * 0.004
            self.smoothed_section_rms = self.smoothed_section_rms * 0.94 + norm_rms * 0.06

        self.macro_energy_history.append(self.phrase_energy)
        self.long_energy_history.append(self.long_energy)
        self.high_energy_history.append(curr_high)

        energy_ratio = self.phrase_energy / max(0.01, self.long_energy)

        # High-frequency riser trend over recent ~30 frames (~0.7s)
        recent_high = list(self.high_energy_history)[-30:] if len(self.high_energy_history) >= 15 else []
        is_rising = False
        if len(recent_high) >= 15:
            first_half = float(np.mean(recent_high[:len(recent_high) // 2]))
            second_half = float(np.mean(recent_high[len(recent_high) // 2:]))
            is_rising = (second_half > first_half * 1.20) and (second_half > 0.025)

        # Timeline prior (when Spotify or OS media is reporting position/duration)
        in_chorus_zone = False
        in_buildup_zone = False
        if self.timeline_progress is not None and self.timeline_is_playing and self.timeline_duration > 25.0:
            p = self.timeline_progress
            in_chorus_zone = (0.28 <= p <= 0.46) or (0.64 <= p <= 0.88)
            in_buildup_zone = (0.22 <= p < 0.28) or (0.57 <= p < 0.64)

        # 1. Chorus Entry & Exit Hysteresis:
        # Requires true phrase-level energy surge, heavy sub-bass / wall-of-sound, or drop event
        # Prevents a single isolated kick in a verse from spuriously flipping to Chorus
        chorus_entry = (
            (energy_ratio > 1.20 and (curr_sub_bass > 0.06 or curr_total > 0.12))
            or (in_chorus_zone and energy_ratio > 1.08 and curr_total > 0.08)
            or (curr_total > 0.40 and curr_sub_bass > 0.12)
            or (raw_rms > 0.35 and curr_sub_bass > 0.10)
            or (is_drop and curr_total > 0.15)
        )
        chorus_exit = (energy_ratio < 0.92) or (curr_total < 0.03)

        # 2. Buildup Entry & Exit Hysteresis:
        buildup_entry = (not chorus_entry) and (
            (is_rising and curr_high > 0.02)
            or (in_buildup_zone and (is_rising or energy_ratio > 1.05))
        )

        # Update hold timers
        if self.chorus_hold_frames > 0:
            self.chorus_hold_frames -= 1
        if self.buildup_hold_frames > 0:
            self.buildup_hold_frames -= 1

        # State transition with hysteresis locking
        if chorus_entry:
            self.is_chorus = True
            self.is_buildup = False
            self.is_verse = False
            self.section_name = "CHORUS"
            self.chorus_hold_frames = 140   # Hold chorus for at least ~3.2 seconds
        elif self.is_chorus and self.chorus_hold_frames > 0:
            self.is_chorus = True
            self.is_buildup = False
            self.is_verse = False
            self.section_name = "CHORUS"
        elif buildup_entry:
            self.is_chorus = False
            self.is_buildup = True
            self.is_verse = False
            self.section_name = "BUILDUP"
            self.buildup_hold_frames = 80   # Hold buildup for at least ~1.8 seconds
        elif self.is_buildup and self.buildup_hold_frames > 0:
            self.is_chorus = False
            self.is_buildup = True
            self.is_verse = False
            self.section_name = "BUILDUP"
        else:
            self.is_chorus = False
            self.is_buildup = False
            self.is_verse = True
            self.section_name = "VERSE"

        # Section state transition with hysteresis locking
        prev_sec = getattr(self, "_prev_logged_section", None)
        if self.section_name != prev_sec:
            self._prev_logged_section = self.section_name
            self._log_event(f"[SECTION] {self.section_name} active (energy ratio {energy_ratio:.2f}x)")

        # Continuous section energy scalar for dynamic modulation
        if self.is_chorus:
            self.section_energy = max(1.25, min(2.0, energy_ratio * 1.15))
        elif self.is_buildup:
            self.section_energy = max(1.05, min(1.4, energy_ratio * 1.05))
        else:
            self.section_energy = max(0.5, min(1.0, energy_ratio * 0.95))

        # Macro Section Probabilities (Verse, Buildup, Chorus, Breakdown)
        raw_chorus_p = max(0.0, min(1.0, (energy_ratio - 0.95) * 1.5 + (0.35 if self.is_chorus else 0.0) + (curr_sub_bass * 0.4)))
        raw_buildup_p = max(0.0, min(1.0, (0.5 if is_rising else 0.0) + (0.35 if self.is_buildup else 0.0) + (0.2 if in_buildup_zone else 0.0)))
        raw_breakdown_p = max(0.0, min(1.0, (0.05 - curr_total) * 18.0 if curr_total < 0.05 else 0.0))
        raw_verse_p = max(0.1, 1.0 - raw_chorus_p - raw_buildup_p - raw_breakdown_p)
        p_sum = raw_chorus_p + raw_buildup_p + raw_breakdown_p + raw_verse_p
        p_c = int(round((raw_chorus_p / p_sum) * 100))
        p_b = int(round((raw_buildup_p / p_sum) * 100))
        p_br = int(round((raw_breakdown_p / p_sum) * 100))
        p_v = max(0, 100 - p_c - p_b - p_br)
        self.section_probs = {"verse": p_v, "buildup": p_b, "chorus": p_c, "breakdown": p_br}
        self.chorus_burst_multiplier = float(self.section_energy if self.is_chorus else 1.0)
        sub_mean_ref = max(1e-4, sub_mean if 'sub_mean' in locals() else 0.1)
        self.transient_ratio = float(sub_flux / sub_mean_ref)

        return {
            "is_kick": is_kick_beat,
            "is_808": is_808,
            "is_snare": is_snare_beat,
            "is_hihat": False if is_c3_active else is_hihat_beat,
            "is_drop": is_drop,
            "is_melodic": is_melodic_beat,
            "kick_strength": float(kick_strength),
            "snare_strength": float(snare_strength),
            "drop_strength": float(drop_strength),
            "melodic_strength": float(melodic_strength),
            "beat_phase": float(self.beat_phase),
            "is_downbeat": bool(self.is_on_grid_downbeat),
            "is_backbeat": bool(self.is_on_grid_backbeat),
            "sub_bass_level": min(1.0, float(self.sub_bass_level)),
            "bass_level": min(1.0, float(self.bass_level)),
            "mid_level": min(1.0, float(self.mid_level)),
            "high_level": min(1.0, float(self.high_level)),
            "hihat_level": min(1.0, float(self.hihat_level)),
            "total_level": min(1.0, float(self.total_level)),
            "spectrum_bars": self.spectrum_bars,
            "bpm": float(self.api_bpm if self.api_bpm >= 45.0 else self.estimated_bpm),
            "bpm_confidence": float(0.96 if self.api_bpm >= 45.0 else self.bpm_confidence),
            "bpm_source": str(self.bpm_source),
            "api_bpm": float(self.api_bpm),
            "overdrive": self.overdrive_mode,
            "raw_peak": float(self.raw_input_peak),
            "agc_gain": float(self.current_agc_gain),
            "preamp_gain": float(self.user_gain),
            "chroma": self.chroma_vector,
            "pitch_idx": int(self.dominant_pitch_idx),
            "secondary_pitch_idx": int(self.secondary_pitch_idx),
            "pitch_name": self.note_names[self.dominant_pitch_idx],
            "pitch_confidence": float(self.pitch_confidence),
            "is_chorus": self.is_chorus,
            "is_buildup": self.is_buildup,
            "is_verse": self.is_verse,
            "section_name": self.section_name,
            "section_energy": float(self.section_energy),
            "section_probs": dict(self.section_probs),
            "chorus_burst_multiplier": float(self.chorus_burst_multiplier),
            "harmonic_progression": str(self.harmonic_progression),
            "transient_ratio": float(self.transient_ratio),
            "phase_error": float(self.phase_error),
            "phase_drift_ms": float(self.phase_drift_ms),
            "tempo_stability": float(self.tempo_stability),
            "telemetry_logs": list(self.telemetry_logs),
            "dynamic_thresh": float(dynamic_thresh) if 'dynamic_thresh' in locals() else 0.0,
            "high_thresh": float(high_thresh) if 'high_thresh' in locals() else 0.0,
            "sub_thresh": float(sub_thresh) if 'sub_thresh' in locals() else 0.0,
            "bass_flux": float(bass_flux) if 'bass_flux' in locals() else 0.0,
            "high_flux": float(high_flux) if 'high_flux' in locals() else 0.0,
            "sub_flux": float(sub_flux) if 'sub_flux' in locals() else 0.0,
            "grid_mult": float(grid_mult) if 'grid_mult' in locals() else 1.0,
            "is_attack_transient": bool(is_attack_transient) if 'is_attack_transient' in locals() else True,
            "melodic_flux": float(melodic_flux) if 'melodic_flux' in locals() else 0.0,
            "mel_thresh": float(mel_thresh) if 'mel_thresh' in locals() else 0.018,
            "engine_name": (self.engine_mode if is_smart_active else "colors1.0"),
            "engine_brain": dict(getattr(self, "_last_engine_brain", {})),
        }

    def _update_autocorr_bpm(self):
        """Estimate true song tempo from onset flux peak spacing in colors3.0 when API BPM is absent."""
        if len(self.onset_history) < 40:
            return
        t0 = self.onset_history[-1][0]
        recent = [(t, v) for (t, v) in self.onset_history if (t0 - t) <= 3.8]
        if len(recent) < 30:
            return

        vals = np.array([v for _, v in recent], dtype=np.float32)
        times = np.array([t for t, _ in recent], dtype=np.float32)
        med = float(np.median(vals))
        thresh = med + float(np.std(vals)) * 1.15
        peaks = [float(times[i]) for i in range(1, len(vals) - 1)
                 if vals[i] > thresh and vals[i] >= vals[i - 1] and vals[i] >= vals[i + 1]]
        if len(peaks) < 4:
            return

        best_bpm = 0.0
        best_score = 0.0
        for cand_bpm in range(72, 176, 2):
            period = 60.0 / cand_bpm
            score = 0.0
            for idx in range(len(peaks)):
                for j in range(idx + 1, len(peaks)):
                    dt = peaks[j] - peaks[idx]
                    if dt > period * 4.5:
                        break
                    phase_err = abs((dt / period) - round(dt / period))
                    if phase_err < 0.08:
                        score += (1.0 - phase_err * 8.0)
            if score > best_score:
                best_score = score
                best_bpm = float(cand_bpm)

        if best_bpm > 0.0 and best_score >= 3.0:
            if self.estimated_bpm == 0.0:
                self.estimated_bpm = best_bpm
            else:
                # Avoid erratic flips; blend smoothly
                if abs(best_bpm - self.estimated_bpm) <= 22.0 or self.bpm_confidence < 0.50:
                    self.estimated_bpm = self.estimated_bpm * 0.65 + best_bpm * 0.35
            self.bpm_confidence = max(self.bpm_confidence, min(0.92, best_score / max(4.0, len(peaks) * 1.2)))

    def _smooth_level(self, current, target, rise_rate, decay_rate):
        if target > current:
            return current + (target - current) * rise_rate
        else:
            return max(0.0, current - (current - target) * decay_rate)

    def _update_bpm(self, now):
        if len(self.beat_timestamps) > 0:
            last_t = self.beat_timestamps[-1]
            interval = now - last_t
            if 0.18 <= interval <= 1.50:
                self.beat_timestamps.append(now)
            elif interval > 2.0:
                self.beat_timestamps.clear()
                self.beat_timestamps.append(now)
                return
        else:
            self.beat_timestamps.append(now)

        if len(self.beat_timestamps) >= 4:
            intervals = [
                self.beat_timestamps[i] - self.beat_timestamps[i - 1]
                for i in range(1, len(self.beat_timestamps))
            ]
            median_interval = float(np.median(intervals))
            if median_interval > 0.01:
                raw_bpm = 60.0 / median_interval
                if raw_bpm < 70 and raw_bpm * 2 <= 180:
                    raw_bpm *= 2
                elif raw_bpm > 190 and raw_bpm / 2 >= 70:
                    raw_bpm /= 2

                if self.estimated_bpm == 0.0:
                    self.estimated_bpm = raw_bpm
                else:
                    self.estimated_bpm = self.estimated_bpm * 0.70 + raw_bpm * 0.30

                std_interval = float(np.std(intervals))
                self.bpm_confidence = max(0.0, min(1.0, 1.0 - (std_interval / median_interval)))
                if self.bpm_confidence > 0.40 and abs(self.estimated_bpm - getattr(self, "_prev_logged_bpm", 0.0)) >= 4.0:
                    self._prev_logged_bpm = self.estimated_bpm
                    self._log_event(f"[PLL SYNC] BPM {self.estimated_bpm:.1f} locked (conf {self.bpm_confidence:.2f})")
