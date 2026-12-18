import unittest
from unittest.mock import patch

import numpy as np

from radio_audio import (
    RadioAudioError,
    analyze_audio_samples,
    capture_input_audio,
    list_input_devices,
)


class AudioDSPTests(unittest.TestCase):
    def test_detects_tone_and_voice_band_energy(self):
        sample_rate = 8000
        time_axis = np.arange(sample_rate) / sample_rate
        samples = 0.25 * np.sin(2 * np.pi * 1000 * time_axis)

        features = analyze_audio_samples(samples, sample_rate)

        self.assertFalse(features.is_silent)
        self.assertAlmostEqual(features.dominant_frequency_hz, 1000, delta=2)
        self.assertGreater(features.voice_band_energy_percent, 99)
        self.assertGreater(features.occupied_bandwidth_90_hz, 0)
        self.assertLess(features.occupied_bandwidth_90_hz, 20)
        metrics = features.as_dict()
        self.assertIn("occupied_bandwidth_90_hz", metrics)
        self.assertIn("estimated_snr_db", metrics)
        self.assertAlmostEqual(features.rms_dbfs, -15.05, delta=0.2)

    def test_zero_audio_is_reported_as_silent(self):
        features = analyze_audio_samples(np.zeros((8000, 2)), 8000)

        self.assertTrue(features.is_silent)
        self.assertEqual(features.occupied_bandwidth_90_hz, 0.0)
        self.assertIsNone(features.estimated_snr_db)
        self.assertIsNone(features.as_dict()["estimated_snr_db"])
        self.assertIn("Nessun audio rilevabile", features.summary())

    def test_spectral_snr_estimate_uses_captured_voice_band_noise_floor(self):
        sample_rate = 8000
        time_axis = np.arange(sample_rate) / sample_rate
        rng = np.random.default_rng(42)
        samples = (
            0.15 * np.sin(2 * np.pi * 1000 * time_axis)
            + 0.01 * rng.standard_normal(sample_rate)
        )

        features = analyze_audio_samples(samples, sample_rate)

        self.assertIsNotNone(features.estimated_snr_db)
        self.assertGreater(features.estimated_snr_db, 0)
        self.assertIn("SNR spettrale stimato", features.summary())

    def test_stereo_channels_in_opposite_phase_do_not_cancel(self):
        sample_rate = 8000
        time_axis = np.arange(sample_rate) / sample_rate
        tone = 0.25 * np.sin(2 * np.pi * 1000 * time_axis)
        samples = np.column_stack((tone, -tone))

        features = analyze_audio_samples(samples, sample_rate)

        self.assertFalse(features.is_silent)
        self.assertAlmostEqual(features.dominant_frequency_hz, 1000, delta=2)
        self.assertAlmostEqual(features.rms_dbfs, -15.05, delta=0.2)

    def test_rejects_empty_capture(self):
        with self.assertRaises(RadioAudioError):
            analyze_audio_samples(np.empty((0, 2)), 48000)

    def test_selects_wasapi_input_and_records_two_channels(self):
        devices = [
            {
                "name": "Microfono (2- USB Audio CODEC )",
                "max_input_channels": 2,
                "hostapi": 0,
                "default_samplerate": 44100.0,
            },
            {
                "name": "Microfono (2- USB Audio CODEC )",
                "max_input_channels": 2,
                "hostapi": 1,
                "default_samplerate": 48000.0,
            },
        ]
        host_apis = [{"name": "MME"}, {"name": "Windows WASAPI"}]
        recording = np.zeros((9600, 2), dtype=np.float32)

        with (
            patch("radio_audio.sounddevice.query_devices", return_value=devices),
            patch("radio_audio.sounddevice.query_hostapis", return_value=host_apis),
            patch("radio_audio.sounddevice.rec", return_value=recording) as record,
        ):
            capture_input_audio("2- USB Audio CODEC", duration_seconds=0.2)

        self.assertEqual(record.call_args.kwargs["device"], 1)
        self.assertEqual(record.call_args.kwargs["samplerate"], 48000)
        self.assertEqual(record.call_args.kwargs["channels"], 2)

    def test_lists_unique_input_names_and_excludes_output_devices(self):
        devices = [
            {"name": "USB Audio", "max_input_channels": 2},
            {"name": "USB Audio", "max_input_channels": 1},
            {"name": "Speakers", "max_input_channels": 0},
            {"name": "Line In", "max_input_channels": 1},
        ]
        with patch("radio_audio.sounddevice.query_devices", return_value=devices):
            self.assertEqual(list_input_devices(), ["USB Audio", "Line In"])

    def test_exact_device_name_wins_over_a_partial_name_match(self):
        devices = [
            {
                "name": "USB Microphone",
                "max_input_channels": 1,
                "hostapi": 0,
                "default_samplerate": 44100.0,
            },
            {
                "name": "USB Microphone 2",
                "max_input_channels": 1,
                "hostapi": 1,
                "default_samplerate": 48000.0,
            },
        ]
        recording = np.zeros((1600, 1), dtype=np.float32)
        with (
            patch("radio_audio.sounddevice.query_devices", return_value=devices),
            patch(
                "radio_audio.sounddevice.query_hostapis",
                return_value=[{"name": "MME"}, {"name": "Windows WASAPI"}],
            ),
            patch("radio_audio.sounddevice.rec", return_value=recording) as record,
        ):
            capture_input_audio("USB Microphone", duration_seconds=0.2)

        self.assertEqual(record.call_args.kwargs["device"], 0)

    def test_retries_input_with_another_host_api_after_stream_error(self):
        devices = [
            {
                "name": "Microfono (2- USB Audio CODEC )",
                "max_input_channels": 2,
                "hostapi": 0,
                "default_samplerate": 44100.0,
            },
            {
                "name": "Microfono (2- USB Audio CODEC )",
                "max_input_channels": 2,
                "hostapi": 1,
                "default_samplerate": 48000.0,
            },
        ]
        host_apis = [{"name": "Windows DirectSound"}, {"name": "Windows WASAPI"}]
        recording = np.zeros((8820, 2), dtype=np.float32)

        with (
            patch("radio_audio.sounddevice.query_devices", return_value=devices),
            patch("radio_audio.sounddevice.query_hostapis", return_value=host_apis),
            patch(
                "radio_audio.sounddevice.rec",
                side_effect=[OSError("WASAPI stream failed"), recording],
            ) as record,
        ):
            features = capture_input_audio(
                "2- USB Audio CODEC", duration_seconds=0.2
            )

        self.assertEqual(record.call_count, 2)
        self.assertEqual(record.call_args_list[0].kwargs["device"], 1)
        self.assertEqual(record.call_args_list[1].kwargs["device"], 0)
        self.assertEqual(features.sample_rate, 44100)


if __name__ == "__main__":
    unittest.main()
