import unittest
import json
from unittest.mock import MagicMock, Mock, patch

from local_gemma import LocalGemmaAssistant


class LocalGemmaAssistantTests(unittest.TestCase):
    def setUp(self):
        self.assistant = LocalGemmaAssistant()
        self.samples = [
            (14_000_000, 10),
            (14_001_000, 15),
            (14_002_000, 50),
        ]

    def test_ollama_request_enforces_valid_json_output(self):
        response = MagicMock()
        response.__enter__.return_value = response
        response.read.return_value = (
            b'{"message":{"content":"{\\"ok\\": true}"}}'
        )
        schema = {
            "type": "object",
            "properties": {"ok": {"type": "boolean"}},
            "required": ["ok"],
            "additionalProperties": False,
        }

        with patch("local_gemma.urllib.request.urlopen", return_value=response) as urlopen:
            result = self.assistant._ask_ollama_json(
                "Rispondi in JSON", response_schema=schema
            )

        payload = json.loads(urlopen.call_args.args[0].data)
        self.assertEqual(payload["format"], schema)
        self.assertEqual(payload["model"], "gemma")
        self.assertTrue(payload["stream"] is False)
        self.assertEqual(result, {"ok": True})

    def test_lists_installed_ollama_models(self):
        response = MagicMock()
        response.__enter__.return_value = response
        response.read.return_value = (
            b'{"models":[{"name":"gemma3:latest"},{"name":"qwen3:8b"}]}'
        )

        with patch(
            "local_gemma.urllib.request.urlopen", return_value=response
        ) as urlopen:
            models = self.assistant.list_models()

        request = urlopen.call_args.args[0]
        self.assertEqual(request.full_url, "http://127.0.0.1:11434/api/tags")
        self.assertEqual(urlopen.call_args.kwargs["timeout"], 3.0)
        self.assertEqual(models, ["gemma3:latest", "qwen3:8b"])

    def test_rejects_malformed_ollama_model_list(self):
        response = MagicMock()
        response.__enter__.return_value = response
        response.read.return_value = b'{"models":[{"model":"gemma3"}]}'

        with patch("local_gemma.urllib.request.urlopen", return_value=response):
            with self.assertRaisesRegex(ValueError, "formato non valido"):
                self.assistant.list_models()

    def test_disabled_gemma_uses_local_rules_without_requesting_model(self):
        self.assistant._ask_ollama_json = Mock()

        decision = self.assistant.analyze_sweep(
            14_001_000,
            2,
            1,
            "USB",
            self.samples,
            use_gemma=False,
        )

        self.assistant._ask_ollama_json.assert_not_called()
        self.assertEqual(decision.action, "hold")
        self.assertEqual(decision.target_khz, 14002.0)

    def test_local_fallback_does_not_hold_on_only_known_qrm_peaks(self):
        samples = [
            (14_002_000, 10),
            (14_002_500, 15),
            (14_003_000, 50),
        ]
        for frequency_hz, _ in samples:
            self.assistant.mark_qrm(frequency_hz / 1000.0)

        decision = self.assistant._local_rule_fallback(samples)

        self.assertEqual(decision.action, "continue")
        self.assertEqual(decision.signal_type, "QRM memorizzato")

    def test_skip_recommendation_is_remembered_as_qrm(self):
        self.assistant._ask_ollama_json = Mock(return_value={
            "action": "skip",
            "target_khz": 14002.0,
            "signal_type": "Portante",
            "reason": "Portante stabile",
        })

        decision = self.assistant.analyze_sweep(
            14_001_000, 2, 1, "USB", self.samples
        )

        self.assertIn("valori testuali in italiano", self.assistant._ask_ollama_json.call_args.args[0])
        self.assertEqual(decision.action, "skip")
        self.assertTrue(self.assistant.is_known_qrm(14002.0))

    def test_out_of_sweep_target_is_replaced_by_measured_peak(self):
        self.assistant._ask_ollama_json = Mock(return_value={
            "action": "hold",
            "target_khz": 15000.0,
        })

        decision = self.assistant.analyze_sweep(
            14_001_000, 2, 1, "USB", self.samples
        )

        self.assertEqual(decision.target_khz, 14002.0)

    def test_scan_compares_nearby_dx_spots_with_meter_peaks(self):
        self.assistant._ask_ollama_json = Mock(return_value={
            "action": "hold",
            "target_khz": 14002.0,
            "reason": "Picco vicino allo spot",
        })
        spots = [{
            "dx": "EA1ABC",
            "freq": 14002.0,
            "mode": "FT8",
            "band": "20m",
            "comment": "CQ DX",
        }]

        decision = self.assistant.analyze_sweep(
            14_001_000,
            2,
            1,
            "USB",
            self.samples,
            dx_spots=spots,
        )

        self.assertIn("EA1ABC", decision.cluster_info[0])
        self.assertIn("picco vicino", decision.cluster_info[0])
        self.assertIn("EA1ABC", self.assistant._ask_ollama_json.call_args.args[0])

    def test_dx_spot_outside_sweep_is_not_reported_as_match(self):
        decision = self.assistant.analyze_sweep(
            14_001_000,
            2,
            1,
            "USB",
            self.samples,
            use_gemma=False,
            dx_spots=[{"dx": "EA1ABC", "freq": 14010.0}],
        )

        self.assertEqual(decision.cluster_info, [])

    def test_audio_dsp_features_and_nearby_cluster_are_sent_to_gemma(self):
        self.assistant._ask_ollama_json = Mock(return_value={
            "signal_type": "Tono regolare",
            "dsp_tip": "Riduci il rumore",
            "recommended_filter": "FIL2",
            "recommended_pbt1": -10,
            "recommended_pbt2": 10,
            "reason": "Energia concentrata nella banda vocale",
        })
        metrics = {
            "rms_dbfs": -28.0,
            "energy_300_3400_hz_percent": 82.0,
            "occupied_bandwidth_90_hz": 2400.0,
            "estimated_snr_db": 12.5,
            "silent": False,
        }
        spots = [{
            "dx": "EA1ABC",
            "freq": 14074.0,
            "mode": "FT8",
            "band": "20m",
            "comment": "CQ",
        }]

        decision = self.assistant.analyze_audio_features(
            14_074_000,
            "USB",
            metrics,
            "2 s di audio",
            dx_spots=spots,
            current_filter="FIL2",
            current_pbt_pair=(128, 128),
        )

        prompt = self.assistant._ask_ollama_json.call_args.args[0]
        self.assertIn("EA1ABC", prompt)
        self.assertIn("rms_dbfs", prompt)
        self.assertIn("Banda occupata al 90%: 2400 Hz", prompt)
        self.assertIn("SNR spettrale stimato: 12.5 dB", prompt)
        self.assertIn("non una misura calibrata", prompt)
        self.assertIn("Filtro IC-7400 attualmente selezionato: FIL2", prompt)
        self.assertIn("PBT1/PBT2 attuali: +0/+0", prompt)
        self.assertIn("-125..+125", prompt)
        self.assertIn("valori consigliati PBT1 e PBT2", prompt)
        self.assertIn("restituisci null per entrambi i valori", prompt)
        self.assertIn("non inventare offset predefiniti come +8/+8", prompt)
        self.assertIn("FIL1: 3000 Hz", prompt)
        self.assertIn("FIL2: 2400 Hz", prompt)
        self.assertIn("non cambiare i controlli", prompt)
        self.assertIn("valori testuali del JSON", prompt)
        self.assertEqual(decision.signal_type, "Tono regolare")
        self.assertEqual(decision.recommended_filter, "FIL2")
        self.assertEqual(decision.recommended_pbt1, -10)
        self.assertEqual(decision.recommended_pbt2, 10)
        self.assertEqual(decision.audio_summary, "2 s di audio")
        self.assertIn("EA1ABC", decision.cluster_info[0])

    def test_silent_audio_skips_model_request(self):
        self.assistant._ask_ollama_json = Mock()

        decision = self.assistant.analyze_audio_features(
            14_074_000,
            "USB",
            {"silent": True},
            "Nessun audio",
        )

        self.assistant._ask_ollama_json.assert_not_called()
        self.assertEqual(decision.signal_type, "Audio assente")

    def test_strong_signal_pbt_recommendations_stay_near_center(self):
        self.assistant._ask_ollama_json = Mock(return_value={
            "signal_type": "Segnale forte",
            "dsp_tip": "Riduci solo il disturbo laterale",
            "recommended_filter": "FIL2",
            "recommended_pbt1": -125,
            "recommended_pbt2": 125,
            "reason": "Il segnale utile resta centrato",
        })

        decision = self.assistant.analyze_audio_features(
            14_074_000,
            "USB",
            {"rms_dbfs": -18.0, "peak_dbfs": -8.0, "silent": False},
            "Segnale forte",
        )

        prompt = self.assistant._ask_ollama_json.call_args.args[0]
        self.assertIn("Banda occupata al 90%: non disponibile", prompt)
        self.assertIn("SNR spettrale stimato: non disponibile", prompt)
        self.assertEqual(decision.recommended_pbt1, -16)
        self.assertEqual(decision.recommended_pbt2, 16)

    def test_equal_nonzero_pbt_recommendations_are_withheld(self):
        self.assistant._ask_ollama_json = Mock(return_value={
            "signal_type": "Voce",
            "dsp_tip": "Ascolto chiaro",
            "recommended_filter": "FIL2",
            "recommended_pbt1": 8,
            "recommended_pbt2": 8,
            "reason": "Segnale presente",
        })

        decision = self.assistant.analyze_audio_features(
            14_074_000,
            "USB",
            {"rms_dbfs": -28.0, "silent": False},
            "Audio presente",
        )

        self.assertIsNone(decision.recommended_pbt1)
        self.assertIsNone(decision.recommended_pbt2)


    def test_model_connection_error_returns_fallback_and_exposes_error(self):
        self.assistant._ask_ollama_json = Mock(
            side_effect=ConnectionError("Ollama offline")
        )

        decision = self.assistant.analyze_sweep(
            14_001_000, 2, 1, "USB", self.samples
        )

        self.assertEqual(decision.action, "hold")
        self.assertEqual(self.assistant.last_error, "Ollama offline")

    def test_malformed_model_response_returns_fallback_and_exposes_error(self):
        self.assistant._ask_ollama_json = Mock(
            side_effect=ValueError("Ollama non ha restituito risultati.")
        )

        decision = self.assistant.analyze_sweep(
            14_001_000, 2, 1, "USB", self.samples
        )

        self.assertEqual(decision.action, "hold")
        self.assertIn("non ha restituito risultati", self.assistant.last_error)

    def test_memory_label_uses_model_result_and_falls_back_when_unavailable(self):
        self.assistant._ask_ollama_json = Mock(
            return_value={"label": "20m FT8"}
        )

        self.assertEqual(
            self.assistant.suggest_memory_label(14_074_000, "USB"), "20m FT8"
        )
        self.assistant._ask_ollama_json.assert_called_once()

        self.assistant._ask_ollama_json.side_effect = TimeoutError(
            "Ollama timeout"
        )
        self.assertEqual(
            self.assistant.suggest_memory_label(14_074_000, "USB"), "14074.0k"
        )
        self.assertEqual(self.assistant.last_error, "Ollama timeout")


if __name__ == "__main__":
    unittest.main()
