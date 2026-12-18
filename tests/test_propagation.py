import io
import json
import queue
import tempfile
import threading
import tkinter as tk
import unittest
import urllib.error
import urllib.parse
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import Mock, patch

from local_gemma import LocalGemmaAssistant
from propagation import (
    distance_and_bearing, fetch_psk_reports, locator_to_coordinates, summarize_psk_reports,
)
from propagation_window import PropagationWindow, _propagation_worker
from ui_app import CATApp
from widgets import THEME


XML = b"""<receptionReports>
  <receptionReport senderLocator="JN65AB" receiverLocator="FN42hn" frequency="14074000"
                   mode="FT8" sNR="-10" receiverDXCC="United States" receiverDXCCCode="K" />
  <receptionReport senderLocator="PM95aa" receiverLocator="JN65CD" frequency="14074000"
                   mode="FT8" sNR="-20" senderDXCC="Japan" senderDXCCCode="JA" />
  <receptionReport senderLocator="JN65AB" frequency="14075000" mode="FT8" sNR="bad" />
  <receptionReport senderLocator="JN65AB" receiverLocator="IO91aa" frequency="7074000"
                   mode="FT4" />
  <receptionReport senderLocator="FN42" receiverLocator="IO91" isSender="1"
                   frequency="14074000" mode="FT8" />
  <receptionReport senderLocator="JN65AB" frequency="invalid" mode="FT8" />
</receptionReports>"""


class PropagationDataTests(unittest.TestCase):
    def test_locator_and_path_calculations(self):
        self.assertEqual(locator_to_coordinates("jj00"), (0.5, 1.0))
        lat, lon = locator_to_coordinates("JJ00AA00AA")
        self.assertAlmostEqual(lat, 1 / 11520)
        self.assertAlmostEqual(lon, 1 / 5760)
        for invalid in ("JN6", "JN65YY", "JN65AB12ZZ", "JN٦٥"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                locator_to_coordinates(invalid)
        distance, bearing = distance_and_bearing((0, 0), (0, 90))
        self.assertAlmostEqual(distance, 10007.54, places=1)
        self.assertAlmostEqual(bearing, 90)
        self.assertEqual(distance_and_bearing((1, 2), (1, 2)), (0, None))

    def test_xml_groups_direction_snr_missing_and_filter(self):
        reports = list(ET.fromstring(XML))
        summary = summarize_psk_reports("JN65AB", reports)
        self.assertEqual(summary["skipped"], 2)
        groups = {item["band"]: item for item in summary["groups"]}
        group = groups["20m"]
        self.assertEqual((group["count"], group["outgoing_count"], group["incoming_count"]), (3, 2, 1))
        self.assertEqual((group["snr_mean"], group["snr_max"]), (-15, -10))
        self.assertEqual((group["dx_tx_count"], group["dx_rx_count"]), (1, 1))
        self.assertEqual(group["invalid_snr"], 1)
        self.assertEqual(group["missing_locator"], 1)
        self.assertEqual(group["outgoing_max"]["area"], "K / United States")
        self.assertEqual(group["incoming_max"]["area"], "JA / Japan")
        self.assertEqual(group["sample_frequency_hz"], 14074000)
        self.assertIsNone(groups["40m"]["snr_mean"])
        self.assertEqual(
            (groups["40m"]["local_tx_count"], groups["40m"]["dx_tx_count"]),
            (0, 0),
        )
        self.assertEqual([g["band"] for g in summarize_psk_reports("JN65", reports, "40m")["groups"]], ["40m"])

    def test_distance_range_counts_classify_local_and_dx_paths(self):
        report = ET.fromstring(
            '<receptionReport senderLocator="JN65AB" receiverLocator="JN65AC" '
            'frequency="14074000" mode="CW" />'
        )
        group = summarize_psk_reports("JN65", [report])["groups"][0]
        self.assertEqual(group["local_tx_count"], 1)
        self.assertEqual(group["dx_tx_count"], 0)

    def test_fetch_uses_documented_grid_band_and_timeout(self):
        response = io.BytesIO(XML)
        with patch("propagation.urllib.request.urlopen", return_value=response) as urlopen:
            result = fetch_psk_reports("jn65ab", 15, "20m")
        request = urlopen.call_args.args[0]
        params = urllib.parse.parse_qs(urllib.parse.urlsplit(request.full_url).query)
        self.assertEqual(params["callsign"], ["JN65"])
        self.assertEqual(params["modify"], ["grid"])
        self.assertEqual(params["flowStartSeconds"], ["-900"])
        self.assertEqual(params["frange"], ["14000000-14350000"])
        self.assertEqual(urlopen.call_args.kwargs["timeout"], 20)
        self.assertEqual(result["groups"][0]["band"], "20m")

    def test_fetch_rejects_bad_response_and_marks_limit(self):
        with patch("propagation.urllib.request.urlopen", return_value=io.BytesIO(b"<error/>")):
            with self.assertRaises(ValueError):
                fetch_psk_reports("JN65", 15)
        with patch("propagation.urllib.request.urlopen", return_value=io.BytesIO(b"<invalid")):
            with self.assertRaises(ET.ParseError):
                fetch_psk_reports("JN65", 15)
        with patch("propagation.PSK_REPORT_LIMIT", 6), patch(
            "propagation.urllib.request.urlopen", return_value=io.BytesIO(XML)
        ):
            self.assertTrue(fetch_psk_reports("JN65", 15)["truncated"])

    def test_api_flags_can_identify_a_local_side_without_locator(self):
        report = ET.fromstring(
            '<receptionReport isReceiver="1" senderLocator="FN42hn" '
            'frequency="14074000" mode="FT8" />'
        )
        group = summarize_psk_reports("JN65", [report])["groups"][0]
        self.assertEqual((group["outgoing_count"], group["incoming_count"]), (0, 1))
        self.assertEqual(group["incoming_max"]["locator"], "FN42HN")

    def test_saving_locator_preserves_existing_station_and_settings(self):
        app = CATApp.__new__(CATApp)
        app.cfg = {}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            path.write_text('{"station_callsign":"TEST1","port":"COM9"}', encoding="utf-8")
            with patch("ui_app.CONFIG_FILE", str(path)):
                app.save_propagation_locator("JN65AB")
            saved = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(saved, {"station_callsign": "TEST1", "port": "COM9", "station_locator": "JN65AB"})
        self.assertEqual(app.cfg["station_locator"], "JN65AB")


class PropagationAssistantTests(unittest.TestCase):
    def setUp(self):
        self.summary = summarize_psk_reports("JN65", list(ET.fromstring(XML)))
        self.assistant = LocalGemmaAssistant()

    def test_schema_and_success(self):
        result = {
            "best_bands": ["20m"], "local_bands": ["40m"],
            "local_modes": ["CW"], "dx_bands": ["20m"],
            "dx_modes": ["FT8"], "dx_opportunities": ["Giappone"],
            "recommended_modes": ["FT8"], "rf_dsp_tip": "Riduci il rumore",
            "reason": "Report osservati.",
        }
        with patch.object(self.assistant, "_ask_ollama_json", return_value=result) as ask:
            advice = self.assistant.analyze_propagation(self.summary, {"mode": "USB"})
        self.assertEqual(advice.source, "Gemma")
        self.assertEqual(advice.best_bands, ["20m"])
        self.assertEqual(ask.call_args.kwargs["response_schema"]["required"], list(result))
        prompt = ask.call_args.args[0]
        self.assertIn("non necessariamente", prompt)
        self.assertIn("differenza TX-RX", prompt)
        self.assertIn("azimut numerico in gradi", prompt)
        self.assertIn("preamplificatore o attenuatore", prompt)
        self.assertIn("SNR medio/massimo", prompt)
        self.assertIn("fino a 500 km", prompt)
        self.assertIn("da 3000 km", prompt)

    def test_fallback_for_unreachable_or_invalid_response(self):
        for response in (urllib.error.URLError("offline"), {"best_bands": "20m"}, []):
            with self.subTest(response=response):
                mock = Mock(side_effect=response) if isinstance(response, Exception) else Mock(return_value=response)
                self.assistant._ask_ollama_json = mock
                advice = self.assistant.analyze_propagation(self.summary)
                self.assertEqual(advice.source, "Analisi locale")
                self.assertTrue(advice.error)
                self.assertIn("20m: 3 report", advice.best_bands)
                self.assertTrue(any("Japan" in path for path in advice.dx_opportunities))
                self.assertIn("PBT1/PBT2", advice.rf_dsp_tip)
                self.assertIn("bande osservate 20m, 40m", advice.rf_dsp_tip)
                self.assertEqual(advice.dx_bands, ["20m: 2 percorsi DX"])

    def test_empty_data_does_not_invent_or_call_ai(self):
        self.assistant._ask_ollama_json = Mock()
        advice = self.assistant.analyze_propagation({"groups": []})
        self.assertEqual(advice.best_bands, [])
        self.assertEqual(advice.dx_opportunities, [])
        self.assistant._ask_ollama_json.assert_not_called()


class PropagationWindowTests(unittest.TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.root.withdraw()
        self.app = Mock()
        self.app.root = self.root
        self.app.cfg = {"station_locator": "JN65"}
        self.app._psk_last_request = float("-inf")
        self.app.gemma_assistant = LocalGemmaAssistant()
        self.app.last_freq = 14074000
        self.app.current_mode = "USB"

    def tearDown(self):
        self.root.destroy()

    def test_refresh_button_text_stays_readable_when_disabled(self):
        window = PropagationWindow(self.app)
        window.refresh_button.configure(state=tk.DISABLED)
        self.assertEqual(window.refresh_button.cget("disabledforeground"), THEME["fg"])
        window.destroy()

    def test_cooldown_shared_between_windows(self):
        first = PropagationWindow(self.app)
        with patch("propagation_window.time.monotonic", return_value=100), patch(
            "propagation_window.threading.Thread"
        ) as thread:
            first.refresh()
            thread.return_value.start.assert_called_once()
        first.destroy()
        second = PropagationWindow(self.app)
        with patch("propagation_window.time.monotonic", return_value=101), patch(
            "propagation_window.messagebox.showwarning"
        ) as warning, patch("propagation_window.threading.Thread") as thread:
            second.refresh()
            warning.assert_called_once()
            thread.assert_not_called()
        self.app.save_propagation_locator.assert_called_once_with("JN65")
        second.destroy()

    def test_closing_window_during_worker_has_no_tk_callback(self):
        window = PropagationWindow(self.app)
        started = threading.Event()
        release = threading.Event()
        errors = []
        self.root.report_callback_exception = lambda *args: errors.append(args)

        def fetch(*args):
            started.set()
            release.wait(2)
            return {"groups": [], "grid": "JN65", "skipped": 0, "truncated": False}

        with patch("propagation_window.fetch_psk_reports", side_effect=fetch):
            window.refresh()
            self.assertTrue(started.wait(1))
            window.destroy()
            release.set()
            self.root.update()
        self.assertEqual(errors, [])

    def test_worker_reports_network_errors(self):
        messages = queue.Queue()
        with patch("propagation_window.fetch_psk_reports", side_effect=TimeoutError("timeout")):
            _propagation_worker(messages, "JN65", 15, None, "gemma", "http://localhost", {})
        kind, text = messages.get_nowait()
        self.assertEqual(kind, "error")
        self.assertIn("timeout", text)

    def test_result_selection_tunes_observed_frequency(self):
        window = PropagationWindow(self.app)
        summary = summarize_psk_reports("JN65", list(ET.fromstring(XML)))
        with patch.object(
            LocalGemmaAssistant, "_ask_ollama_json", side_effect=TimeoutError("offline")
        ):
            advice = LocalGemmaAssistant().analyze_propagation(summary)
        window._show_result(summary, advice)
        window.table.selection_set("1")
        window.tune_selected()
        self.app.tune_propagation_frequency.assert_called_once_with(14074000)
        self.assertIn("United States", window.result.get("1.0", "end"))
        result_text = window.result.get("1.0", "end")
        self.assertIn("20m FT8: 3 report; TX 2, RX 1 (differenza TX-RX +1)", result_text)
        self.assertIn("SNR medio/max -15.0 / -10.0 dB", result_text)
        self.assertIn("QSO LOCALI - fino a 500 km: bande", result_text)
        self.assertIn("QSO DX - da 3000 km: modi", result_text)
        self.assertIn("PERCORSI DX PIU' LUNGHI", result_text)
        self.assertIn("10", str(window.result.cget("font")))
        window.destroy()

    def test_radio_tune_confirms_success_and_surfaces_failure(self):
        app = CATApp.__new__(CATApp)
        app.root = Mock()
        app._propagation_window = Mock()
        app.rig = Mock()
        app.rig.set_frequency.return_value = True
        app.running = True
        app.scanning = app.band_switching = app.probing_vfo = app.frequency_stepping = False
        app._update_quick_controls_state = Mock()
        app._start_radio_thread = lambda worker: worker()
        app._record_vfo_frequency = Mock()
        app.freq_input = Mock()

        app.tune_propagation_frequency(14074000)
        app.rig.set_frequency.assert_called_once_with(14074000)
        callback = app.root.after.call_args.args
        callback[1](*callback[2:])
        self.assertEqual(app.last_freq, 14074000)
        self.assertFalse(app.frequency_stepping)

        app.rig.set_frequency.return_value = False
        app.tune_propagation_frequency(7074000)
        callback = app.root.after.call_args.args
        with patch("ui_app.messagebox.showerror") as error:
            callback[1](*callback[2:])
        error.assert_called_once()
        self.assertEqual(app.last_freq, 14074000)


if __name__ == "__main__":
    unittest.main()
