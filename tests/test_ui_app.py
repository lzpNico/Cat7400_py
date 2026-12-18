import unittest
import json
import queue
import socket
import errno
import threading
import tkinter as tk
import tempfile
from pathlib import Path
from unittest.mock import MagicMock, Mock, call, patch

from ui_app import CATApp, load_eibi_schedule, locator_to_coordinates
from cat4om_protocol import CAT4OMController
from dx_cluster_client import DXClusterClient, parse_dx_spot_line
from local_gemma import ScanDecision
from radio_audio import AudioDSPFeatures


class CATAppHeaderLayoutTests(unittest.TestCase):
    def test_connection_buttons_follow_sync_vfo_and_are_adjacent(self):
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        app = CATApp.__new__(CATApp)
        app.root = root
        app.cfg = {}
        app._toggle_radio_from_header = Mock()
        app._toggle_dx_from_header = Mock()
        app.open_settings = Mock()
        app.open_memory_window = Mock()
        app.open_propagation_window = Mock()
        app._on_connection_mode_change = Mock()
        app._update_clock = Mock()

        app._build_header()
        header = root.winfo_children()[0]
        packed_widgets = header.pack_slaves()
        sync_index = next(
            index for index, widget in enumerate(packed_widgets)
            if widget.cget("text") == "Sync VFO"
        )

        self.assertEqual(packed_widgets[sync_index + 1], app.btn_connect)
        self.assertEqual(packed_widgets[sync_index + 2], app.dx_connect_btn)
        self.assertEqual(
            app.btn_connect.cget("bg"), app.dx_connect_btn.cget("bg")
        )


class CATAppShutdownTests(unittest.TestCase):
    def test_worker_ui_dispatch_queues_without_touching_tk(self):
        app = CATApp.__new__(CATApp)
        app.root = Mock()
        app._ui_thread_id = threading.get_ident() - 1
        app._ui_callbacks = queue.Queue()
        app._closing = False
        callback = Mock()

        app._dispatch_to_ui(callback, "result")

        app.root.after.assert_not_called()
        queued_callback, args = app._ui_callbacks.get_nowait()
        self.assertIs(queued_callback, callback)
        self.assertEqual(args, ("result",))

    def test_worker_ui_dispatch_drops_callbacks_while_closing(self):
        app = CATApp.__new__(CATApp)
        app.root = Mock()
        app._ui_thread_id = threading.get_ident() - 1
        app._ui_callbacks = queue.Queue()
        app._closing = True

        app._dispatch_to_ui(Mock())

        app.root.after.assert_not_called()
        self.assertTrue(app._ui_callbacks.empty())

    def test_window_close_stops_polling_and_closes_the_rig(self):
        app = CATApp.__new__(CATApp)
        app.root = Mock()
        rig = Mock()
        app.rig = rig
        app.running = True
        app.scanning = True
        app.tuning = True

        app._on_close()

        self.assertFalse(app.running)
        self.assertFalse(app.scanning)
        self.assertFalse(app.tuning)
        self.assertIsNone(app.rig)
        rig.close.assert_called_once_with()
        app.root.destroy.assert_called_once_with()

    def test_window_close_disconnects_dx_cluster_without_toggling_reconnect(self):
        app = CATApp.__new__(CATApp)
        app.root = Mock()
        app.rig = None
        app.running = False
        app.scanning = False
        app.tuning = False
        app.dx_connected = True
        app.dx_client = Mock()
        app.dx_client.connected = False
        app._disconnect_dx_cluster = Mock()
        app.toggle_dx_cluster = Mock()

        app._on_close()

        app._disconnect_dx_cluster.assert_called_once_with()
        app.toggle_dx_cluster.assert_not_called()
        app.root.destroy.assert_called_once_with()

    def test_radio_workers_are_tracked_and_joined_on_shutdown(self):
        app = CATApp.__new__(CATApp)
        app._radio_threads = set()
        app._radio_thread_lock = threading.Lock()
        app._radio_stop_event = threading.Event()
        started = threading.Event()

        def worker():
            started.set()
            app._radio_stop_event.wait()

        thread = app._start_radio_thread(worker)
        self.assertTrue(started.wait(timeout=1))
        app._stop_radio_threads()

        self.assertFalse(thread.is_alive())
        self.assertTrue(app._radio_stop_event.is_set())


class CATAppVFOClickTests(unittest.TestCase):
    def test_vfo_label_click_copies_and_selects_vfo(self):
        app = CATApp.__new__(CATApp)
        app.running = True
        app.rig = Mock()
        app.rig.select_vfo.return_value = True
        app.active_vfo = "A"
        app.last_freq = 14074000
        app.vfo_a_hz = 14074000
        app.vfo_b_hz = 14200000
        app.freq_input = Mock()
        app.root = Mock()
        app.vfo_delta_var = Mock()
        app.vfo_a_big_var = Mock()
        app.vfo_b_sub_var = Mock()
        app.vfo_a_big_lbl = Mock()
        app.vfo_b_sub_lbl = Mock()
        app.vfo_a_hz_lbl = Mock()
        app.vfo_b_hz_lbl = Mock()
        app.vfo_a_badge = Mock()
        app.vfo_b_badge = Mock()
        app._vfo_copy_hint = ""

        app._on_vfo_row_click("B")

        app.rig.select_vfo.assert_called_once_with("B")
        app.freq_input.delete.assert_called_once_with(0, tk.END)
        app.freq_input.insert.assert_called_once()
        self.assertEqual(app.active_vfo, "B")
        self.assertEqual(app.last_freq, 14200000)
        self.assertEqual(
            app.vfo_a_big_lbl.config.call_args.kwargs["font"],
            ("Consolas", 13, "bold"),
        )
        self.assertEqual(
            app.vfo_b_sub_lbl.config.call_args.kwargs["font"],
            ("Consolas", 24, "bold"),
        )


class CATAppVFOProbeTests(unittest.TestCase):
    def test_probe_restores_original_vfo_after_frequency_read_failure(self):
        app = CATApp.__new__(CATApp)
        app.running = True
        app.rig = Mock()
        app.rig.select_vfo.side_effect = [True, True]
        app.rig.get_frequency.side_effect = OSError("frequency read failed")
        app.active_vfo = "A"
        app.scanning = False
        app.probing_vfo = False
        app.root = Mock()
        app._start_radio_thread = lambda target: target()
        app._update_vfo_ab_labels = Mock()

        with patch("ui_app.time.sleep"), patch(
            "ui_app.messagebox.showerror"
        ) as showerror:
            app.probe_inactive_vfo()
            scheduled = app.root.after.call_args.args
            scheduled[1](*scheduled[2:])

        self.assertEqual(
            app.rig.select_vfo.call_args_list,
            [call("B"), call("A")],
        )
        self.assertFalse(app.probing_vfo)
        showerror.assert_called_once()


class CATAppScopeCursorTests(unittest.TestCase):
    def test_motion_readout_formats_nearest_scanned_s_meter_point(self):
        app = CATApp.__new__(CATApp)
        app.scope_canvas = Mock()
        app.scope_canvas.winfo_width.return_value = 600
        app.scope_canvas.winfo_height.return_value = 200
        app.scope_cursor_x = 300
        app.scope_points = [(14_000_000, 180), (14_010_000, 60)]
        app.scope_cursor_info_var = Mock()
        app._scope_frequency_at_x = Mock(return_value=14_000_000)

        app._draw_scope_cursor()

        app.scope_cursor_info_var.set.assert_called_once_with(
            "Band Scope  •  14000.000 kHz  •  S-meter S9+26dB"
        )
        app.scope_canvas.create_line.assert_called_once()
        app.scope_canvas.create_text.assert_not_called()


class CATAppScopeVFOMarkerTests(unittest.TestCase):
    def make_app(self):
        app = CATApp.__new__(CATApp)
        app.scope_canvas = Mock()
        app.scope_canvas.winfo_width.return_value = 600
        app.scope_canvas.winfo_height.return_value = 200
        app.span_combo = Mock()
        app.span_combo.get.return_value = "10"
        app.scope_center_hz = 14_000_000
        app.scope_view_center_hz = 14_005_000
        app.running = True
        app.active_vfo = "B"
        app.vfo_a_hz = 14_000_000
        app.vfo_b_hz = 14_010_000
        return app

    def test_marker_tracks_active_vfo_and_panned_scope_center(self):
        app = self.make_app()

        app._draw_scope_vfo_marker()

        app.scope_canvas.create_line.assert_called_once()
        line = app.scope_canvas.create_line.call_args
        self.assertEqual(line.args[0], 442)
        self.assertEqual(line.kwargs["tags"], ("scope_vfo_marker",))
        self.assertEqual(
            app.scope_canvas.create_text.call_args.kwargs["text"], "VFO B"
        )

    def test_marker_is_removed_outside_visible_span_or_when_disconnected(self):
        app = self.make_app()
        app.vfo_b_hz = 14_015_001

        app._draw_scope_vfo_marker()

        app.scope_canvas.delete.assert_called_once_with("scope_vfo_marker")
        app.scope_canvas.create_line.assert_not_called()

        app.vfo_b_hz = 14_010_000
        app.running = False
        app._draw_scope_vfo_marker()
        app.scope_canvas.create_line.assert_not_called()

    def test_vfo_updates_schedule_marker_redraw_only_when_state_changes(self):
        app = self.make_app()
        app.root = Mock()
        app.vfo_a_big_var = Mock()
        app.vfo_b_sub_var = Mock()
        app.vfo_a_big_lbl = Mock()
        app.vfo_b_sub_lbl = Mock()
        app.vfo_a_hz_lbl = Mock()
        app.vfo_b_hz_lbl = Mock()

        app._update_vfo_ab_labels()
        app._update_vfo_ab_labels()
        app.root.after.assert_called_once_with(0, app._draw_scope_vfo_marker)

        app.active_vfo = "A"
        app._update_vfo_ab_labels()
        self.assertEqual(app.root.after.call_count, 2)


class CATAppFrequencyKeypadTests(unittest.TestCase):
    def test_numeric_key_appends_to_the_frequency_entry(self):
        app = CATApp.__new__(CATApp)
        app.freq_input = Mock()
        app.freq_input.get.return_value = "14074"
        app.freq_input.selection_present.return_value = False

        app._frequency_key("5")

        app.freq_input.insert.assert_called_once_with(tk.END, "5")
        app.freq_input.icursor.assert_called_once_with(tk.END)

    def test_keypad_ignores_a_second_decimal_separator(self):
        app = CATApp.__new__(CATApp)
        app.freq_input = Mock()
        app.freq_input.get.return_value = "14074.0"
        app.freq_input.selection_present.return_value = False

        app._frequency_key(".")

        app.freq_input.insert.assert_not_called()


class CATAppQuickControlTests(unittest.TestCase):
    def test_mhz_step_can_be_selected(self):
        app = CATApp.__new__(CATApp)
        app.vfo_step_buttons = {
            10_000: Mock(),
            1_000_000: Mock(),
        }

        app._select_vfo_step(1_000_000)

        self.assertEqual(app.vfo_step_hz, 1_000_000)
        app.vfo_step_buttons[1_000_000].config.assert_called_once()

    def test_vfo_mousewheel_uses_selected_step_direction(self):
        app = CATApp.__new__(CATApp)
        app._step_active_frequency = Mock()

        self.assertEqual(
            app._on_vfo_mousewheel(Mock(delta=120, num=None)),
            "break",
        )
        app._step_active_frequency.assert_called_once_with(1)

        app._step_active_frequency.reset_mock()
        self.assertEqual(
            app._on_vfo_mousewheel(Mock(delta=-120, num=None)),
            "break",
        )
        app._step_active_frequency.assert_called_once_with(-1)

    def test_vfo_mousewheel_supports_x11_button_events(self):
        app = CATApp.__new__(CATApp)
        app._step_active_frequency = Mock()

        app._on_vfo_mousewheel(Mock(delta=0, num=4))
        app._step_active_frequency.assert_called_once_with(1)

        app._step_active_frequency.reset_mock()
        app._on_vfo_mousewheel(Mock(delta=0, num=5))
        app._step_active_frequency.assert_called_once_with(-1)

    def test_vfo_mousewheel_is_bound_to_the_panel_and_its_children(self):
        app = CATApp.__new__(CATApp)
        child = Mock()
        child.winfo_children.return_value = []
        panel = Mock()
        panel.winfo_children.return_value = [child]

        app._bind_vfo_mousewheel(panel)

        expected_sequences = ("<MouseWheel>", "<Button-4>", "<Button-5>")
        for widget in (panel, child):
            self.assertEqual(
                tuple(call.args[0] for call in widget.bind.call_args_list),
                expected_sequences,
            )
            self.assertTrue(
                all(call.kwargs == {"add": "+"} for call in widget.bind.call_args_list)
            )

    def test_frequency_step_adjusts_active_frequency_by_selected_increment(self):
        app = CATApp.__new__(CATApp)
        app.frequency_stepping = False
        app.scanning = False
        app.running = True
        app.rig = Mock()
        app.rig.get_frequency.return_value = 14074000
        app.rig.set_frequency.return_value = True
        app.vfo_step_hz = 1_000_000
        app.root = Mock()
        app._start_radio_thread = Mock(side_effect=lambda target: target())
        app._update_quick_controls_state = Mock()

        app._step_active_frequency(1)

        app.rig.set_frequency.assert_called_once_with(15074000)
        app.root.after.assert_called_once_with(
            0, app._finish_frequency_step, 15074000, None
        )

    def test_cat4om_without_set_vfo_disables_ab_and_split_controls(self):
        app = CATApp.__new__(CATApp)
        app.running = True
        app.scanning = False
        app.band_switching = False
        app.probing_vfo = False
        app.frequency_stepping = False
        app.rig = CAT4OMController.__new__(CAT4OMController)
        app.rig._supports = Mock(return_value=False)
        app.rig.get_frequency = Mock()
        app.rig.set_frequency = Mock()
        app.rig.select_vfo = Mock()
        app.btn_step_down = Mock()
        app.btn_step_up = Mock()
        app.btn_vfo_ab = Mock()
        app.btn_split = Mock()
        app.quick_control_hint_var = Mock()

        app._update_quick_controls_state()

        app.btn_vfo_ab.config.assert_called_once_with(state="disabled")
        app.btn_split.config.assert_called_once_with(state="disabled")
        app.quick_control_hint_var.set.assert_called_once_with(
            "SPLIT non supportato dal backend attivo"
        )

    def test_gemma_summary_shows_filter_and_pbt_offsets(self):
        advice = ScanDecision(
            action="hold",
            recommended_filter="FIL2",
            recommended_pbt1=6,
            recommended_pbt2=-4,
        )

        self.assertEqual(
            CATApp._format_gemma_advice_summary(advice),
            "FIL2 • P1:+6 • P2:-4",
        )


class CATAppStationSettingsTests(unittest.TestCase):
    def test_maidenhead_coordinates_use_center_and_support_precision(self):
        test_cases = (
            ("JN61", 41.5, 13.0),
            ("jn61ab", 41.0625, 12.0416666667),
            ("JJ00AA00", 0.0020833333, 0.0041666667),
            ("AA00", -89.5, -179.0),
        )
        for locator, expected_latitude, expected_longitude in test_cases:
            with self.subTest(locator=locator):
                latitude, longitude = locator_to_coordinates(locator)
                self.assertAlmostEqual(latitude, expected_latitude, places=6)
                self.assertAlmostEqual(longitude, expected_longitude, places=6)

    def test_invalid_locator_rejected(self):
        for locator in ("", "JN6", "SN61", "JN61YY", "JN61AB1", "JN٦١"):
            with self.subTest(locator=locator):
                with self.assertRaises(ValueError):
                    locator_to_coordinates(locator)

    def test_station_tab_displays_coordinates_and_persists_config(self):
        root = tk.Tk()
        app = CATApp.__new__(CATApp)
        app.root = root
        app.cfg = {}
        app._on_connection_mode_change = Mock()
        app._dx_server_labels = Mock(return_value=[])
        app._set_connection_inputs_state = Mock()
        try:
            with tempfile.TemporaryDirectory() as temp_dir:
                config_path = Path(temp_dir) / "config.json"
                config_path.write_text(
                    '{"port": "COM9", "gemma_enabled": true}', encoding="utf-8"
                )
                with patch("ui_app.CONFIG_FILE", str(config_path)), patch(
                    "ui_app.list_input_devices",
                    return_value=["Microfono (2- USB Audio CODEC )"],
                ):
                    app.open_settings()
                    self.assertEqual(
                        [app._settings_notebook.tab(tab, "text")
                         for tab in app._settings_notebook.tabs()],
                        ["Radio", "DX Cluster", "Stazione", "Audio", "Ollama"],
                    )
                    app.station_callsign_var.set(" test1 ")
                    app.station_locator_var.set(" jn61ab ")
                    self.assertEqual(
                        app.station_coordinates_var.get(),
                        "41.062500° N, 12.041667° E",
                    )
                    app.save_station_info()
                    data = json.loads(config_path.read_text(encoding="utf-8"))
                    self.assertEqual(data["station_callsign"], "TEST1")
                    self.assertEqual(data["station_locator"], "JN61AB")
                    self.assertEqual(data["port"], "COM9")
                    self.assertTrue(data["gemma_enabled"])
                    app._settings_window.destroy()
                    app.open_settings()
                    self.assertEqual(app.station_locator_var.get(), "JN61AB")
                    self.assertEqual(
                        app.station_coordinates_var.get(),
                        "41.062500° N, 12.041667° E",
                    )
        finally:
            root.destroy()

    def test_audio_device_selection_is_saved_to_config(self):
        app = CATApp.__new__(CATApp)
        app.cfg = {}
        app.audio_input_device_var = Mock()
        app.audio_input_device_var.get.return_value = "USB Audio Input"
        app._audio_input_devices = ["USB Audio Input"]
        app._settings_window = Mock()
        app.audio_input_status_var = Mock()

        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "config.json"
            config_path.write_text('{"port": "COM9"}', encoding="utf-8")
            with patch("ui_app.CONFIG_FILE", str(config_path)):
                app.save_audio_input_device()

            data = json.loads(config_path.read_text(encoding="utf-8"))

        self.assertEqual(data["audio_input_device"], "USB Audio Input")
        self.assertEqual(data["port"], "COM9")
        self.assertEqual(app.cfg["audio_input_device"], "USB Audio Input")
        app.audio_input_status_var.set.assert_called_once_with(
            "Ingresso salvato: USB Audio Input"
        )

    def test_ollama_model_selection_is_saved_and_applied(self):
        app = CATApp.__new__(CATApp)
        app.cfg = {}
        app.gemma_model_var = Mock()
        app.gemma_model_var.get.return_value = "qwen3:8b"
        app._ollama_models = ["gemma3:latest", "qwen3:8b"]
        app._settings_window = Mock()
        app.gemma_assistant = Mock()
        app.ollama_model_status_var = Mock()

        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "config.json"
            config_path.write_text('{"port": "COM9"}', encoding="utf-8")
            with patch("ui_app.CONFIG_FILE", str(config_path)):
                app.save_ollama_model()

            data = json.loads(config_path.read_text(encoding="utf-8"))

        self.assertEqual(data["gemma_model"], "qwen3:8b")
        self.assertEqual(data["port"], "COM9")
        self.assertEqual(app.cfg["gemma_model"], "qwen3:8b")
        self.assertEqual(app.gemma_assistant.model, "qwen3:8b")
        app.ollama_model_status_var.set.assert_called_once_with(
            "Modello salvato: qwen3:8b"
        )

    def test_ollama_model_refresh_loads_installed_models(self):
        app = CATApp.__new__(CATApp)
        app.gemma_model_var = Mock()
        app.gemma_model_var.get.return_value = "gemma3:latest"
        app.gemma_model_combo = Mock()
        app.gemma_assistant = Mock()
        app.gemma_assistant.list_models.return_value = [
            "gemma3:latest",
            "qwen3:8b",
        ]
        app.ollama_model_status_var = Mock()

        app._refresh_ollama_models()

        self.assertEqual(app._ollama_models, ["gemma3:latest", "qwen3:8b"])
        app.gemma_model_combo.configure.assert_called_once_with(
            values=["gemma3:latest", "qwen3:8b"]
        )
        app.ollama_model_status_var.set.assert_called_once_with(
            "2 modelli disponibili."
        )

    def test_invalid_locator_is_not_saved(self):
        app = CATApp.__new__(CATApp)
        app.station_callsign_var = Mock()
        app.station_callsign_var.get.return_value = "TEST1"
        app.station_locator_var = Mock()
        app.station_locator_var.get.return_value = "JN6"
        app._settings_window = Mock()

        with patch("ui_app.save_station_settings") as save, patch(
            "ui_app.messagebox.showwarning"
        ) as warning:
            app.save_station_info()

        warning.assert_called_once()
        save.assert_not_called()

    def test_station_save_reports_invalid_config_without_overwriting_it(self):
        app = CATApp.__new__(CATApp)
        app.station_callsign_var = Mock()
        app.station_callsign_var.get.return_value = "TEST1"
        app.station_locator_var = Mock()
        app.station_locator_var.get.return_value = "JN61"
        app._settings_window = Mock()
        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "config.json"
            config_path.write_text("{", encoding="utf-8")
            with patch("ui_app.CONFIG_FILE", str(config_path)), patch(
                "ui_app.messagebox.showerror"
            ) as error:
                app.save_station_info()

            error.assert_called_once()
            self.assertEqual(config_path.read_text(encoding="utf-8"), "{")


class CATAppHeaderConnectionTests(unittest.TestCase):
    def test_radio_header_connects_without_opening_settings_when_configured(self):
        app = CATApp.__new__(CATApp)
        app.running = False
        app.cfg = {"port": "COM3", "baud": 19200, "civ_addr": "66h"}
        app.connection_mode_combo = Mock()
        app.connection_mode_combo.get.return_value = "Diretta"
        app.toggle_connect = Mock()
        app.open_settings = Mock()

        app._toggle_radio_from_header()

        app.toggle_connect.assert_called_once_with()
        app.open_settings.assert_not_called()

    def test_radio_header_opens_settings_when_required_config_is_missing(self):
        app = CATApp.__new__(CATApp)
        app.running = False
        app.cfg = {"port": "", "civ_addr": ""}
        app.connection_mode_combo = Mock()
        app.connection_mode_combo.get.return_value = "Diretta"
        app._settings_tab_exists = Mock(return_value=False)
        app.open_settings = Mock()

        with patch("ui_app.load_config", return_value=app.cfg):
            app._toggle_radio_from_header()

        app.open_settings.assert_called_once_with()

    def test_dx_header_connects_without_opening_settings_when_configured(self):
        app = CATApp.__new__(CATApp)
        app.toggle_dx_cluster = Mock()

        app._toggle_dx_from_header()

        app.toggle_dx_cluster.assert_called_once_with()

    def test_radio_header_reconnects_after_disconnect(self):
        app = CATApp.__new__(CATApp)
        app.running = False
        app.cfg = {"port": "COM3", "baud": 19200, "civ_addr": "66h"}
        app.connection_mode_combo = Mock()
        app.connection_mode_combo.get.return_value = "Diretta"
        app.port_entry = None
        app.civ_entry = None
        app.toggle_connect = Mock()
        app.open_settings = Mock()

        app._toggle_radio_from_header()

        app.toggle_connect.assert_called_once_with()
        app.open_settings.assert_not_called()

    def test_dx_header_reconnects_after_disconnect(self):
        app = CATApp.__new__(CATApp)
        app.toggle_dx_cluster = Mock()

        app._toggle_dx_from_header()

        app.toggle_dx_cluster.assert_called_once_with()

    def test_dx_header_ignores_stale_app_connected_state(self):
        app = CATApp.__new__(CATApp)
        app.toggle_dx_cluster = Mock()

        app._toggle_dx_from_header()

        app.toggle_dx_cluster.assert_called_once_with()

    def test_dx_header_disconnects_using_client_state(self):
        app = CATApp.__new__(CATApp)
        app.toggle_dx_cluster = Mock()

        app._toggle_dx_from_header()

        app.toggle_dx_cluster.assert_called_once_with()

    def test_connection_inputs_ignore_widgets_destroyed_by_settings_close(self):
        app = CATApp.__new__(CATApp)
        app.connection_mode_combo = Mock()
        app.connection_mode_combo.winfo_exists.return_value = True
        stale_entry = Mock()
        stale_entry.winfo_exists.return_value = False
        app.port_entry = stale_entry
        app.civ_entry = stale_entry
        app.baud_combo = stale_entry
        app.cat4om_host_entry = stale_entry
        app.cat4om_port_entry = stale_entry
        app.cat4om_radio_entry = stale_entry
        app.cat4om_password_entry = stale_entry

        app._set_connection_inputs_state(False)

        stale_entry.config.assert_not_called()

    def test_toggle_dx_uses_saved_config_after_settings_closed(self):
        app = CATApp.__new__(CATApp)
        app.dx_connected = False
        app.cfg = {}
        app.dx_host_entry = None
        app.dx_port_entry = None
        app.dx_call_entry = None
        app.dx_pass_entry = None
        app.dx_servers = []
        app.dx_status_var = Mock()
        app.dx_login_sent = False
        app.dx_thread = None
        app._set_dx_connect_label = Mock()
        app.dx_server_combo = None
        app.dx_client = Mock()
        app.dx_client.connected = False

        with patch("ui_app.load_config", return_value={
            "dx_host": "cluster.example",
            "dx_port": 7373,
            "dx_call": "",
            "dx_password": "",
        }), patch("ui_app.save_config"):
            app.toggle_dx_cluster()

        app.dx_client.start.assert_called_once_with(
            "cluster.example", 7373, "", ""
        )

    def test_toggle_dx_disconnects_when_client_is_connected_but_app_flag_is_false(self):
        app = CATApp.__new__(CATApp)
        app.dx_connected = False
        app.cfg = {}
        app.dx_client = Mock()
        app.dx_client.connected = True
        app.dx_status_var = Mock()
        app._set_dx_connect_label = Mock()

        with patch("ui_app.load_config", return_value={}):
            app.toggle_dx_cluster()

        app.dx_client.disconnect.assert_called_once_with()
        self.assertFalse(app.dx_connected)
        app._set_dx_connect_label.assert_called_once_with(False)

    def test_toggle_dx_reconnects_when_app_flag_is_stale_but_client_is_disconnected(self):
        app = CATApp.__new__(CATApp)
        app.dx_connected = True
        app.cfg = {}
        app.dx_client = Mock()
        app.dx_client.connected = False
        app._start_dx_cluster_connection = Mock()

        app.toggle_dx_cluster()

        app._start_dx_cluster_connection.assert_called_once_with()


class CATAppBandStackRecallTests(unittest.TestCase):
    def test_band_recall_reads_the_new_frequency_for_scope_centering(self):
        app = CATApp.__new__(CATApp)
        app.running = True
        app.rig = Mock()
        app.rig.recall_band_stack.return_value = True
        app.rig.get_frequency.return_value = 14074000
        app.scanning = False
        app.band_switching = False
        app._update_band_buttons_state = Mock()
        app.root = Mock()

        with patch("ui_app.threading.Thread") as thread:
            app.recall_band_stack(5)
            thread.call_args.kwargs["target"]()

        app.rig.get_frequency.assert_called_once_with()
        app.root.after.assert_called_once_with(
            0, app._finish_band_stack_recall, None, 14074000
        )

    def test_successful_recall_updates_vfo_and_recenters_scope(self):
        app = CATApp.__new__(CATApp)
        app.band_switching = True
        app._update_band_buttons_state = Mock()
        app.active_vfo = "A"
        app.last_freq = 28074000
        app.vfo_a_hz = 28074000
        app.vfo_b_hz = 21000000
        app._update_vfo_ab_labels = Mock()
        app.freq_input = Mock()
        app.scope_center_hz = 28074000
        app.scope_view_center_hz = 27000000
        app.scope_points = [(28074000, 50)]
        app.draw_scope_graph = Mock()

        app._finish_band_stack_recall(None, 14074000)

        self.assertEqual(app.last_freq, 14074000)
        self.assertEqual(app.vfo_a_hz, 14074000)
        self.assertEqual(app.vfo_b_hz, 21000000)
        self.assertEqual(app.scope_center_hz, 14074000)
        self.assertEqual(app.scope_view_center_hz, 14074000)
        self.assertEqual(app.scope_points, [])
        app.freq_input.insert.assert_called_once_with(0, "14074.0")
        app.draw_scope_graph.assert_called_once_with()


class CATAppDXClusterTests(unittest.TestCase):
    def test_parser_accepts_mhz_and_khz_frequency_formats(self):
        for line, expected in (
            ("DX de IZ2XYZ: 14.074 EA1ABC FT8", 14074.0),
            ("DX de IZ2XYZ: 14074.0 EA1ABC FT8", 14074.0),
            ("DX de IZ2XYZ: 7.074 EA1ABC FT8", 7074.0),
        ):
            with self.subTest(line=line):
                _, spot = parse_dx_spot_line(line)
                self.assertIsNotNone(spot)
                self.assertEqual(spot["freq"], expected)

    def test_disconnect_closes_socket_during_nonblocking_connection(self):
        client = DXClusterClient(
            dispatch=lambda callback, *args: callback(*args),
            on_line=Mock(),
            on_connected=Mock(),
            on_error=Mock(),
            on_disconnected=Mock(),
        )

        sock = Mock()
        sock.connect_ex.return_value = errno.EINPROGRESS

        def disconnect_on_select(*_args):
            client.disconnect()
            return [], [], []

        with patch(
            "dx_cluster_client.socket.getaddrinfo",
            return_value=[(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("127.0.0.1", 7373))],
        ), patch("dx_cluster_client.socket.socket", return_value=sock), patch(
            "dx_cluster_client.select.select", side_effect=disconnect_on_select
        ), patch("dx_cluster_client.socket.create_connection") as create_connection:
            client.start("cluster.example", 7373, "", "")
            client.thread.join(timeout=1)

        create_connection.assert_not_called()
        sock.close.assert_called()
        self.assertFalse(client.connected)
        self.assertIsNone(client.socket)

    def test_portable_dx_call_is_assigned_its_operating_country(self):
        app = CATApp.__new__(CATApp)
        app.dx_spots = []
        app._append_dx_log = Mock()
        app._refresh_dx_spots = Mock()

        app._process_dx_line("DX de IZ2XYZ: 14074.0 IK2ABC/EA FT8")

        self.assertEqual(app.dx_spots[0]["dx"], "IK2ABC/EA")
        self.assertEqual(app.dx_spots[0]["country"], "Spagna")

    def test_append_dx_log_restores_disabled_state(self):
        app = CATApp.__new__(CATApp)
        app.dx_log = Mock()
        app.dx_log.get.return_value = "line\n"

        app._append_dx_log("DX de TEST")

        self.assertEqual(
            [call.kwargs["state"] for call in app.dx_log.configure.call_args_list],
            ["normal", "disabled"],
        )
        app.dx_log.insert.assert_called_once_with(tk.END, "DX de TEST\n")

    def test_cluster_row_places_dx_before_spotter(self):
        app = CATApp.__new__(CATApp)
        app.dx_time_tree = Mock()
        app.dx_time_tree.get_children.return_value = []
        app.dx_tree = Mock()
        app.dx_tree.get_children.return_value = []
        app.dx_spots = [{
            "time": "0819Z",
            "country": "Giappone",
            "dx": "JF1SQC",
            "spotter": "VK6DW",
            "band": "10m",
            "mode": "USB",
            "freq": 28444.5,
            "comment": "USB",
            "flag": "🇯🇵",
        }]
        app._dx_flag_image = Mock(return_value=None)

        app._refresh_dx_spots()

        values = app.dx_tree.insert.call_args.kwargs["values"]
        self.assertEqual(
            values,
            ("Giappone", "JF1SQC", "VK6DW", "10m", "USB", "28444.500", "USB"),
        )

    def test_comma_decimal_frequency_does_not_become_the_dx_callsign(self):
        app = CATApp.__new__(CATApp)
        app.dx_spots = []
        app._append_dx_log = Mock()
        app._refresh_dx_spots = Mock()

        app._process_dx_line("DX de G4TRA: 28485,9000 9A1CBM")

        self.assertEqual(app.dx_spots[0]["freq"], 28485.9)
        self.assertEqual(app.dx_spots[0]["dx"], "9A1CBM")
        self.assertEqual(app.dx_spots[0]["country"], "Croazia")

    def test_trailing_cluster_time_and_invalid_bytes_are_not_shown_as_comment(self):
        app = CATApp.__new__(CATApp)
        app.dx_spots = []
        app._append_dx_log = Mock()
        app._refresh_dx_spots = Mock()

        app._process_dx_line(
            "DX de IZ0VQU: 21020.0 5H1LM "
            "73's de IZ0VQU in JN61HT 0819Z\ufffd\x01\x02"
        )

        self.assertEqual(app.dx_spots[0]["time"], "0819Z")
        self.assertEqual(
            app.dx_spots[0]["comment"],
            "73's de IZ0VQU in JN61HT",
        )
        self.assertEqual(app.dx_spots[0]["country"], "Tanzania")


class CATAppMemoryWindowTests(unittest.TestCase):
    def make_eibi_tuning_app(self):
        app = CATApp.__new__(CATApp)
        app.eibi_tree = Mock()
        app.eibi_tree.identify_region.return_value = "cell"
        app.eibi_tree.identify_column.return_value = "#1"
        app.eibi_tree.identify_row.return_value = "item1"
        app.eibi_tree.item.return_value = ("15550.250",)
        app.running = True
        app.rig = Mock()
        app.rig.set_frequency.return_value = True
        app.scanning = False
        app.band_switching = False
        app.probing_vfo = False
        app.frequency_stepping = False
        app.root = Mock()
        app._memory_window = Mock()
        app._update_quick_controls_state = Mock()
        app._start_radio_thread = Mock(side_effect=lambda target: target())
        return app

    def test_eibi_frequency_click_tunes_radio_in_hz(self):
        app = self.make_eibi_tuning_app()

        app._on_eibi_frequency_click(Mock(x=20, y=40))

        app.rig.set_frequency.assert_called_once_with(15_550_250)
        app.rig.set_mode_and_filter.assert_not_called()
        app.root.after.assert_called_once_with(
            0, app._finish_eibi_frequency, app.rig, 15_550_250, None
        )

    def test_eibi_click_outside_frequency_column_does_not_tune(self):
        app = self.make_eibi_tuning_app()
        app.eibi_tree.identify_column.return_value = "#2"

        app._on_eibi_frequency_click(Mock(x=100, y=40))

        app.rig.set_frequency.assert_not_called()

    def test_eibi_click_disconnected_warns_without_tuning(self):
        app = self.make_eibi_tuning_app()
        app.running = False

        with patch("ui_app.messagebox.showwarning") as warning:
            app._on_eibi_frequency_click(Mock(x=20, y=40))

        warning.assert_called_once()
        app.rig.set_frequency.assert_not_called()

    def test_eibi_radio_rejection_is_reported_without_updating_frequency(self):
        app = self.make_eibi_tuning_app()
        app.rig.set_frequency.return_value = False

        app._on_eibi_frequency_click(Mock(x=20, y=40))
        callback_args = app.root.after.call_args.args
        app._record_vfo_frequency = Mock()
        with patch("ui_app.messagebox.showerror") as error:
            callback_args[1](*callback_args[2:])

        error.assert_called_once()
        app._record_vfo_frequency.assert_not_called()
        self.assertFalse(app.frequency_stepping)

    def test_eibi_scrollbars_are_visible_in_real_window(self):
        root = tk.Tk()
        app = CATApp.__new__(CATApp)
        app.root = root
        app.memories = []
        app.eibi_schedule = []
        app.eibi_status = "Nessun file caricato"
        try:
            dialog = app.open_memory_window()
            notebook = app.eibi_tree.master.master.master.master.master
            notebook.select(1)
            root.update()

            self.assertTrue(app.eibi_vertical_scrollbar.winfo_ismapped())
            self.assertTrue(app.eibi_horizontal_scrollbar.winfo_ismapped())
            self.assertGreater(app.eibi_vertical_scrollbar.winfo_height(), 1)
            self.assertGreater(app.eibi_horizontal_scrollbar.winfo_width(), 1)
            dialog.destroy()
        finally:
            root.destroy()

    def test_eibi_frequency_cell_click_in_real_window_tunes_radio(self):
        root = tk.Tk()
        app = self.make_eibi_tuning_app()
        app.root = root
        del app._memory_window
        app.memories = []
        app.eibi_status = "File caricato"
        app.eibi_schedule = [{
            "frequency_khz": 15550.25,
            "time": "0000-2400",
            "days": "",
            "itu": "G",
            "station": "Radio",
            "language": "",
            "target": "",
            "remarks": "",
            "power": "",
            "start": "",
            "stop": "",
        }]
        app._record_vfo_frequency = Mock()
        app.freq_input = Mock()
        try:
            dialog = app.open_memory_window()
            app.eibi_tree.master.master.master.master.master.select(1)
            root.update()
            item = app.eibi_tree.get_children()[0]
            x, y, width, height = app.eibi_tree.bbox(item, "#1")
            app.eibi_tree.event_generate(
                "<ButtonPress-1>", x=x + width // 2, y=y + height // 2
            )
            app.eibi_tree.event_generate(
                "<ButtonRelease-1>", x=x + width // 2, y=y + height // 2
            )
            root.update()

            app.rig.set_frequency.assert_called_once_with(15_550_250)
            app._record_vfo_frequency.assert_called_once_with(15_550_250)
            dialog.destroy()
        finally:
            root.destroy()

    def test_open_memory_window_focuses_existing_window(self):
        app = CATApp.__new__(CATApp)
        memory_window = Mock()
        memory_window.winfo_exists.return_value = True
        app._memory_window = memory_window

        self.assertIs(app.open_memory_window(), memory_window)

        memory_window.lift.assert_called_once_with()
        memory_window.focus_set.assert_called_once_with()

    def test_scope_memory_can_be_saved_when_memory_window_is_closed(self):
        app = CATApp.__new__(CATApp)
        app.memories = []
        app.current_mode = "USB"
        app.current_filter = "FIL1"

        with patch("ui_app.save_memories") as save_memories:
            app._add_memory(14_074_000, "20m")

        self.assertEqual(app.memories, [{
            "name": "20m",
            "freq_hz": 14_074_000,
            "mode": "USB",
            "filter": "FIL1",
        }])
        save_memories.assert_called_once()

    def test_eibi_csv_import_reads_cp1252_headers_and_keeps_schedule_fields(self):
        csv_content = (
            "kHz:75;Time(UTC):93;Days:59;ITU:49;Station:201;Lng:49;"
            "Target:62;Remarks:135;P:35;Start:60;Stop:60;\n"
            "15.55;1800-2000;1-7;E;Radio España;Español;EUR;Programa;100;;\n"
        ).encode("cp1252")
        with tempfile.TemporaryDirectory() as temp_dir:
            csv_path = Path(temp_dir) / "eibi.csv"
            csv_path.write_bytes(csv_content)

            schedule, skipped = load_eibi_schedule(str(csv_path))

        self.assertEqual(skipped, 0)
        self.assertEqual(len(schedule), 1)
        self.assertEqual(schedule[0]["frequency_khz"], 15.55)
        self.assertEqual(schedule[0]["time"], "1800-2000")
        self.assertEqual(schedule[0]["station"], "Radio España")
        self.assertEqual(schedule[0]["language"], "Español")

    def test_eibi_csv_requires_a_frequency_column(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            csv_path = Path(temp_dir) / "invalid.csv"
            csv_path.write_text("Station;Time\nRadio;1200-1300\n", encoding="utf-8")

            with self.assertRaisesRegex(ValueError, "frequenza kHz"):
                load_eibi_schedule(str(csv_path))

    def test_imported_eibi_schedule_restores_without_original_csv(self):
        app = CATApp.__new__(CATApp)
        app._memory_window = Mock()
        app.eibi_status_var = Mock()
        app.refresh_eibi_schedule = Mock()
        with tempfile.TemporaryDirectory() as temp_dir:
            csv_path = Path(temp_dir) / "eibi.csv"
            csv_path.write_text(
                "kHz:75;Station:201;Time(UTC):93;\n"
                "15550.25;Radio;1800-2000;\n",
                encoding="utf-8",
            )
            saved_path = Path(temp_dir) / "saved.json"
            with patch("ui_app.EIBI_SCHEDULE_FILE", str(saved_path)), patch(
                "ui_app.filedialog.askopenfilename", return_value=str(csv_path)
            ):
                app.load_eibi_csv()
                csv_path.unlink()
                restored = CATApp.__new__(CATApp)
                restored.root = Mock()
                restored.eibi_schedule = []
                restored.eibi_status = "Nessun file caricato"
                restored._restore_eibi_schedule()

            self.assertEqual(restored.eibi_schedule, app.eibi_schedule)
            self.assertEqual(restored.eibi_schedule[0]["frequency_khz"], 15550.25)
            self.assertEqual(restored.eibi_status, app.eibi_status)

    def test_eibi_import_save_failure_preserves_previous_schedule(self):
        app = CATApp.__new__(CATApp)
        app._memory_window = Mock()
        app.eibi_schedule = [{"station": "Precedente"}]
        app.eibi_status = "Precedente"
        app.eibi_status_var = Mock()
        app.refresh_eibi_schedule = Mock()
        with patch("ui_app.filedialog.askopenfilename", return_value="new.csv"), patch(
            "ui_app.load_eibi_schedule", return_value=([{"station": "Nuova"}], 0)
        ), patch("ui_app.save_eibi_schedule", side_effect=OSError("Disco pieno")), patch(
            "ui_app.messagebox.showerror"
        ) as show_error:
            app.load_eibi_csv()

        self.assertEqual(app.eibi_schedule, [{"station": "Precedente"}])
        self.assertEqual(app.eibi_status, "Precedente")
        self.assertIn("Disco pieno", show_error.call_args.args[1])
        app.refresh_eibi_schedule.assert_not_called()

    def test_eibi_restore_reports_corrupt_saved_data(self):
        app = CATApp.__new__(CATApp)
        app.root = Mock()
        app.eibi_schedule = []
        with tempfile.TemporaryDirectory() as temp_dir:
            saved_path = Path(temp_dir) / "saved.json"
            saved_path.write_text("{", encoding="utf-8")
            with patch("ui_app.EIBI_SCHEDULE_FILE", str(saved_path)), patch(
                "ui_app.messagebox.showerror"
            ) as show_error:
                app._restore_eibi_schedule()

        show_error.assert_called_once()
        self.assertEqual(app.eibi_status, "Errore nel ripristino EIBI")


class CATAppScopeSpotClickTests(unittest.TestCase):
    def test_clicking_scope_spot_tunes_to_its_frequency(self):
        app = CATApp.__new__(CATApp)
        app.scope_canvas = Mock()
        app.scope_canvas.gettags.return_value = ("dx_spot_label", "dxspot_14074000")
        app.running = True
        app.rig = Mock()
        app.freq_input = Mock()
        app.scanning = True
        event = Mock(widget=app.scope_canvas)

        with patch("ui_app.threading.Thread") as thread:
            result = app._on_scope_spot_click(event)

        self.assertEqual(result, "break")
        app.freq_input.delete.assert_called_once_with(0, tk.END)
        app.freq_input.insert.assert_called_once_with(0, "14074.0")
        self.assertFalse(app.scanning)
        thread.assert_called_once()
        thread.return_value.start.assert_called_once_with()
        thread.call_args.kwargs["target"]()
        app.rig.set_frequency.assert_called_once_with(14074000)


class CATAppScopeZoomTests(unittest.TestCase):
    def make_app(self, current_index):
        app = CATApp.__new__(CATApp)
        app.span_combo = Mock()
        app.span_combo.current.return_value = current_index
        app.draw_scope_graph = Mock()
        return app

    def test_mousewheel_in_zooms_in_and_redraws_scope(self):
        app = self.make_app(2)

        result = app._on_scope_mousewheel(Mock(delta=120, num=None, state=0))

        self.assertEqual(result, "break")
        app.span_combo.current.assert_any_call(1)
        app.draw_scope_graph.assert_called_once_with()

    def test_mousewheel_out_zooms_out_on_x11(self):
        app = self.make_app(2)

        result = app._on_scope_mousewheel(Mock(delta=0, num=5, state=0))

        self.assertEqual(result, "break")
        app.span_combo.current.assert_any_call(3)
        app.draw_scope_graph.assert_called_once_with()

    def test_zoom_stops_at_the_narrowest_span(self):
        app = self.make_app(0)

        result = app._on_scope_mousewheel(Mock(delta=120, num=None, state=0))

        self.assertEqual(result, "break")
        app.span_combo.current.assert_called_once_with()
        app.draw_scope_graph.assert_not_called()


class CATAppScopePanTests(unittest.TestCase):
    def make_app(self, view_center_hz=1_000_000):
        app = CATApp.__new__(CATApp)
        app.scope_points = [
            (975_000, 30),
            (1_000_000, 50),
            (1_025_000, 70),
        ]
        app.scope_center_hz = 1_000_000
        app.scope_view_center_hz = view_center_hz
        app.span_combo = Mock()
        app.span_combo.get.return_value = "10"
        app.draw_scope_graph = Mock()
        return app

    def test_shift_mousewheel_pans_right_through_the_sampled_band(self):
        app = self.make_app()

        result = app._on_scope_mousewheel(Mock(delta=-120, state=1, num=None))

        self.assertEqual(result, "break")
        self.assertEqual(app.scope_view_center_hz, 1_005_000)
        self.assertEqual(app.scope_center_hz, 1_000_000)
        app.draw_scope_graph.assert_called_once_with()

    def test_horizontal_wheel_button_pans_and_stays_within_sampled_band(self):
        app = self.make_app(view_center_hz=1_015_000)

        result = app._on_scope_mousewheel(Mock(delta=-120, state=1, num=None))

        self.assertEqual(result, "break")
        self.assertEqual(app.scope_view_center_hz, 1_015_000)
        app.draw_scope_graph.assert_not_called()

    def test_click_after_panning_qsys_to_the_frequency_under_the_cursor(self):
        app = self.make_app(view_center_hz=1_005_000)
        app.scope_points = [
            (990_000, 30),
            (995_000, 40),
            (1_000_000, 50),
            (1_005_000, 60),
            (1_010_000, 70),
        ]
        app.scope_canvas = Mock()
        app.scope_canvas.winfo_width.return_value = 600
        app.running = True
        app.rig = Mock()
        app._qsy_scope_frequency = Mock()

        app.on_scope_click(Mock(x=350))

        app._qsy_scope_frequency.assert_called_once_with(
            1_006_761, precise_input=True
        )

    def test_scope_redraw_uses_the_panned_view_center(self):
        app = CATApp.__new__(CATApp)
        app.span_combo = Mock()
        app.span_combo.get.return_value = "10"
        app.scope_canvas = Mock()
        app.scope_points = []
        app.scope_center_hz = 1_000_000
        app.scope_view_center_hz = 1_005_000

        with patch("ui_app.render_scope_canvas") as render_scope:
            app.draw_scope_graph()

        render_scope.assert_called_once_with(
            app.scope_canvas, [], 1_005_000, 10.0, ()
        )


class CATAppScopeInteractionTests(unittest.TestCase):
    def test_motion_displays_the_frequency_under_the_cursor(self):
        app = CATApp.__new__(CATApp)
        app.scope_canvas = Mock()
        app.scope_canvas.winfo_width.return_value = 600
        app.scope_canvas.winfo_height.return_value = 300
        app.span_combo = Mock()
        app.span_combo.get.return_value = "10"
        app.scope_center_hz = 14_074_000
        app.scope_view_center_hz = 14_074_000
        app.scope_cursor_x = None
        app.scope_points = []
        app.scope_cursor_info_var = Mock()

        app._on_scope_motion(Mock(x=300))

        self.assertEqual(app.scope_cursor_frequency_hz, 14_074_000)
        app.scope_cursor_info_var.set.assert_called_once_with(
            "Band Scope  •  14074.000 kHz  •  S-meter --"
        )
        app.scope_canvas.create_text.assert_not_called()
        app._on_scope_leave()
        self.assertEqual(app.scope_cursor_frequency_hz, 14_074_000)

    def test_peak_action_marks_local_maxima_and_can_clear_them(self):
        app = CATApp.__new__(CATApp)
        app.scope_points = [
            (1_000_000, 10),
            (1_001_000, 50),
            (1_002_000, 30),
            (1_003_000, 60),
            (1_004_000, 60),
            (1_005_000, 5),
        ]
        app.scope_peaks_marked = False
        app.scope_peak_frequencies = []
        app.btn_scope_peaks = Mock()
        app.draw_scope_graph = Mock()

        app.mark_scope_peaks()

        self.assertEqual(
            app.scope_peak_frequencies, [1_001_000, 1_003_000]
        )
        self.assertTrue(app.scope_peaks_marked)
        app.mark_scope_peaks()
        self.assertEqual(app.scope_peak_frequencies, [])
        self.assertFalse(app.scope_peaks_marked)

    def test_saving_scope_point_prompts_for_a_name_and_saves_nearest_sample(self):
        app = CATApp.__new__(CATApp)
        app.scope_points = [(14_074_000, 20), (14_075_000, 70)]
        app.scope_cursor_x = 300
        app.scope_canvas = Mock()
        app.scope_canvas.winfo_width.return_value = 600
        app.span_combo = Mock()
        app.span_combo.get.return_value = "10"
        app.scope_center_hz = 14_075_000
        app.scope_view_center_hz = 14_075_000
        app.scope_cursor_frequency_hz = 14_075_000
        app.root = Mock()
        app.current_mode = "USB"
        app.current_filter = "FIL2"
        app.memories = []
        app.mem_name_entry = Mock()
        app.refresh_memory_list = Mock()

        with patch(
            "ui_app.simpledialog.askstring", return_value="Contest"
        ) as ask_name, patch("ui_app.save_memories") as save_memories:
            app._on_scope_leave()
            app.save_scope_frequency_memory()

        self.assertIn("14075.000 kHz", ask_name.call_args.args[1])
        self.assertEqual(app.memories, [{
            "name": "Contest",
            "freq_hz": 14_075_000,
            "mode": "USB",
            "filter": "FIL2",
        }])
        save_memories.assert_called_once()


class CATAppDXFilterTests(unittest.TestCase):
    def make_app(self):
        app = CATApp.__new__(CATApp)
        app.dx_spots = [
            {"time": "1201Z", "dx": "EA1AAA", "spotter": "IK1X", "country": "Spagna",
             "freq": 14074.0, "band": "20m", "mode": "FT8", "comment": "", "flag": ""},
            {"time": "1200Z", "dx": "EA1AAA", "spotter": "IK2Y", "country": "Spagna",
             "freq": 14075.0, "band": "20m", "mode": "FT8", "comment": "", "flag": ""},
            {"time": "1159Z", "dx": "IK2ABC", "spotter": "EA1X", "country": "Italia",
             "freq": 14076.0, "band": "20m", "mode": "FT8", "comment": "", "flag": ""},
            {"time": "1158Z", "dx": "JA1XYZ", "spotter": "IK1X", "country": "Giappone",
             "freq": 14077.0, "band": "20m", "mode": "FT8", "comment": "", "flag": ""},
        ]
        app.dx_time_tree = Mock()
        app.dx_time_tree.get_children.return_value = ()
        app.dx_tree = Mock()
        app.dx_tree.get_children.return_value = ()
        app.dx_filter_entry = Mock()
        app.dx_filter_entry.get.return_value = ""
        app.dx_band_filter = Mock()
        app.dx_band_filter.get.return_value = "Tutte"
        app.dx_mode_filter = Mock()
        app.dx_mode_filter.get.return_value = "Tutti"
        app.dx_qualification_filter = Mock()
        app.dx_prefix_filter = Mock()
        app.dx_prefix_filter.get.return_value = ""
        app.dx_favorites = {"JA1XYZ"}
        app._dx_flag_image = Mock(return_value=None)
        return app

    def test_new_and_prefix_filters_keep_one_row_per_callsign(self):
        app = self.make_app()
        app.dx_qualification_filter.get.return_value = "Nuovi (unici)"
        app.dx_prefix_filter.get.return_value = "I"

        app._refresh_dx_spots()

        inserted = [
            call.kwargs["values"][1]
            for call in app.dx_tree.insert.call_args_list
        ]
        self.assertEqual(inserted, ["IK2ABC"])

    def test_favorites_filter_shows_saved_favorite_callsigns(self):
        app = self.make_app()
        app.dx_qualification_filter.get.return_value = "Preferiti"

        app._refresh_dx_spots()

        inserted = [
            call.kwargs["values"][1]
            for call in app.dx_tree.insert.call_args_list
        ]
        self.assertEqual(inserted, ["JA1XYZ"])

    def test_selected_callsign_can_be_added_to_persisted_favorites(self):
        app = self.make_app()
        app.dx_tree.selection.return_value = ("spot-2",)
        app.cfg = {}
        app._refresh_dx_spots = Mock()

        with patch("ui_app.save_config") as save_config:
            app.toggle_dx_favorite()

        self.assertIn("IK2ABC", app.dx_favorites)
        save_config.assert_called_once()
        self.assertEqual(
            save_config.call_args.args[1],
            {"dx_favorites": ["IK2ABC", "JA1XYZ"]},
        )


class CATAppScopeScanGemmaTests(unittest.TestCase):
    def test_disabling_gemma_preserves_result_until_cleared(self):
        app = CATApp.__new__(CATApp)
        app.gemma_enabled_var = Mock()
        app.gemma_enabled_var.get.return_value = False
        app.cfg = {}
        app.gemma_results = ["Risultato precedente"]
        app.gemma_progress = ""
        app.gemma_status_var = Mock()
        app.gemma_status_var.get.return_value = "Risultato precedente"

        with patch("ui_app.save_config"):
            app._on_gemma_toggle()

        app.gemma_status_var.set.assert_not_called()

        app.clear_gemma_result()

        app.gemma_status_var.set.assert_called_once_with("")
        self.assertEqual(app.gemma_results, [])

    def test_gemma_decisions_are_appended_with_a_separator(self):
        app = CATApp.__new__(CATApp)
        app.gemma_results = []
        app.gemma_progress = ""
        app.gemma_status_var = Mock()

        app._show_gemma_decision(
            ScanDecision(action="continue", reason="Primo risultato"),
            None,
        )
        app._show_gemma_decision(
            ScanDecision(action="hold", reason="Secondo risultato"),
            None,
        )

        status = app.gemma_status_var.set.call_args.args[0]
        self.assertIn("Primo risultato", status)
        self.assertIn("Secondo risultato", status)
        self.assertIn("\n\n--------------\n\n", status)
        self.assertEqual(len(app.gemma_results), 2)

    def test_gemma_status_updates_the_scrollable_text_widget(self):
        app = CATApp.__new__(CATApp)
        app.gemma_status_var = Mock()
        app.gemma_status_var.get.return_value = "Risultato Gemma"
        app.gemma_result_text = Mock()

        app._sync_gemma_result()

        app.gemma_result_text.delete.assert_called_once_with("1.0", tk.END)
        app.gemma_result_text.insert.assert_called_once_with(
            "1.0", "Risultato Gemma"
        )
        app.gemma_result_text.yview_moveto.assert_called_once_with(1)

    def test_gemma_status_applies_section_tags_and_keeps_scroll_at_bottom(self):
        app = CATApp.__new__(CATApp)
        app.gemma_status_var = Mock()
        app.gemma_status_var.get.return_value = (
            "Origine: risposta Gemma\n"
            "Rilevamento: FT8\n"
            "Consiglio DSP: ridurre il rumore\n"
            "Spot DX:\n"
            "- EA1ABC 14002.0 kHz"
        )
        app.gemma_result_text = Mock()

        app._sync_gemma_result()

        tags = [call.args for call in app.gemma_result_text.tag_add.call_args_list]
        self.assertIn(("gemma_origin", "1.0", "1.end"), tags)
        self.assertIn(("gemma_detection", "2.0", "2.end"), tags)
        self.assertIn(("gemma_dsp", "3.0", "3.end"), tags)
        self.assertIn(("gemma_spot", "4.0", "4.end"), tags)
        self.assertIn(("gemma_spot", "5.0", "5.end"), tags)
        app.gemma_result_text.yview_moveto.assert_called_once_with(1)

    def test_gemma_status_includes_local_model_error(self):
        app = CATApp.__new__(CATApp)
        app.gemma_results = []
        app.gemma_progress = ""
        app.gemma_status_var = Mock()

        app._show_gemma_decision(
            ScanDecision(
                action="continue",
                reason="Nessun picco",
                cluster_info=["EA1ABC 14002.0 kHz (FT8, 20m)"],
            ),
            "The read operation timed out",
        )

        status = app.gemma_status_var.set.call_args.args[0]
        self.assertIn("The read operation timed out", status)
        self.assertIn("fallback locale", status)
        self.assertIn("EA1ABC", status)

    def test_audio_capture_features_are_sent_to_local_gemma(self):
        app = CATApp.__new__(CATApp)
        app.root = Mock()
        app.gemma_assistant = Mock()
        decision = ScanDecision(
            action="continue",
            audio_summary="2 s; RMS -28 dBFS",
        )
        app.gemma_assistant.analyze_audio_features.return_value = decision
        app.gemma_assistant.last_error = None
        features = AudioDSPFeatures(
            sample_rate=48000,
            duration_seconds=2.0,
            rms_dbfs=-28.0,
            peak_dbfs=-10.0,
            activity_percent=85.0,
            voice_band_energy_percent=70.0,
            dominant_frequency_hz=800.0,
            spectral_flatness=0.2,
            occupied_bandwidth_90_hz=2400.0,
            estimated_snr_db=12.5,
            clipped_percent=0.0,
        )
        spots = [{"dx": "EA1ABC", "freq": 14074.0}]

        with patch("ui_app.capture_input_audio", return_value=features):
            app._run_audio_analysis(
                14_074_000,
                "USB",
                spots,
                "2- USB Audio CODEC",
                "FIL2",
                (118, 138),
            )

        app.gemma_assistant.analyze_audio_features.assert_called_once_with(
            14_074_000,
            "USB",
            features.as_dict(),
            features.summary(),
            dx_spots=spots,
            current_filter="FIL2",
            current_pbt_pair=(118, 138),
        )
        app.root.after.assert_called_once_with(
            0, app._finish_audio_analysis, decision, None
        )

    def test_apply_gemma_advice_sets_filter_and_converts_pbt_offsets(self):
        app = CATApp.__new__(CATApp)
        app.gemma_filter_advice = ScanDecision(
            action="continue",
            recommended_filter="FIL2",
            recommended_pbt1=-10,
            recommended_pbt2=8,
        )
        app.gemma_advice_applying = False
        app.running = True
        app.scanning = False
        app.band_switching = False
        app.current_mode = "USB"
        app.rig = Mock()
        app.rig.set_mode_and_filter.return_value = True
        app.root = Mock()

        with patch(
            "ui_app.threading.Thread",
            side_effect=lambda target, daemon: Mock(start=target),
        ):
            app.apply_gemma_filter_advice()

        app.rig.set_mode_and_filter.assert_called_once_with("USB", "FIL2")
        app.rig.set_twin_pbt_pair.assert_called_once_with(118, 136)
        app.root.after.assert_called_once_with(
            0,
            app._finish_apply_gemma_advice,
            "FIL2",
            (118, 136),
            None,
        )

    def test_successful_gemma_advice_application_does_not_show_confirmation(self):
        app = CATApp.__new__(CATApp)
        app.gemma_advice_applying = True
        app.current_mode = "USB"
        app.current_filter = "FIL1"
        app.pbt_pair = None
        app._update_mode_filter_buttons = Mock()
        app.draw_filter_graph = Mock()
        app._update_gemma_advice_button_state = Mock()

        with patch("ui_app.messagebox.showinfo") as showinfo:
            app._finish_apply_gemma_advice("FIL2", (118, 136), None)

        self.assertFalse(app.gemma_advice_applying)
        self.assertEqual(app.current_filter, "FIL2")
        self.assertEqual(app.pbt_pair, (118, 136))
        app.draw_filter_graph.assert_called_once_with("USB", "FIL2", (118, 136))
        showinfo.assert_not_called()

    def test_manual_audio_analysis_starts_when_prerequisites_are_met(self):
        app = CATApp.__new__(CATApp)
        app.gemma_results = []
        app.gemma_progress = ""
        app.audio_analyzing = False
        app.scanning = False
        app.band_switching = False
        app.gemma_busy = False
        app.running = True
        app.rig = Mock()
        app.gemma_enabled_var = Mock()
        app.gemma_enabled_var.get.return_value = True
        app.last_freq = 14_074_000
        app.current_mode = "USB"
        app.current_filter = "FIL2"
        app.pbt_pair = None
        app.dx_spots = []
        app.cfg = {"audio_input_device": "2- USB Audio CODEC"}
        app.btn_audio_analyze = Mock()
        app.gemma_status_var = Mock()

        with patch("ui_app.threading.Thread") as thread:
            app.analyze_current_audio()

        app.btn_audio_analyze.config.assert_called_once_with(state=tk.DISABLED)
        thread.assert_called_once()
        self.assertEqual(
            thread.call_args.kwargs["target"].__name__,
            "_run_audio_analysis",
        )
        self.assertEqual(
            thread.call_args.kwargs["args"],
            (14_074_000, "USB", [], "2- USB Audio CODEC", "FIL2", None),
        )

    def test_completed_scan_analyzes_samples_after_restoring_center_frequency(self):
        app = CATApp.__new__(CATApp)
        app.running = True
        app.scanning = True
        events = []
        app.rig = Mock()
        app.rig.set_frequency.side_effect = lambda frequency: events.append(
            ("frequency", frequency)
        )
        app.rig.get_smeter.side_effect = [20, 55]
        app.root = Mock()
        app.btn_scan = Mock()
        app._update_band_buttons_state = Mock()
        app.draw_scope_graph = Mock()
        app.scope_points = []
        app.gemma_assistant = Mock()
        cluster_spots = [{
            "dx": "EA1ABC",
            "freq": 14001.0,
            "mode": "FT8",
        }]
        decision = ScanDecision(action="hold", target_khz=14001.0)
        app.gemma_assistant.analyze_sweep.return_value = decision
        app.gemma_assistant.last_error = None
        app.gemma_assistant.analyze_sweep.side_effect = lambda *args, **kwargs: (
            events.append(("analysis", args[4])) or decision
        )

        with patch("ui_app.time.sleep"):
            app._run_scope_scan(
                14_000_500,
                [14_000_000, 14_001_000],
                1.0,
                0.5,
                "USB",
                True,
                cluster_spots,
            )

        self.assertEqual(
            events,
            [
                ("frequency", 14_000_000),
                ("frequency", 14_001_000),
                ("frequency", 14_000_500),
                ("analysis", [(14_000_000, 20), (14_001_000, 55)]),
            ],
        )
        app.root.after.assert_any_call(
            0, app._show_gemma_decision, decision, None
        )
        self.assertEqual(
            app.gemma_assistant.analyze_sweep.call_args.kwargs["dx_spots"],
            cluster_spots,
        )

    def test_disabled_gemma_does_not_analyze_completed_scan(self):
        app = CATApp.__new__(CATApp)
        app.running = True
        app.scanning = True
        app.rig = Mock()
        app.rig.get_smeter.return_value = 20
        app.root = Mock()
        app.btn_scan = Mock()
        app._update_band_buttons_state = Mock()
        app.draw_scope_graph = Mock()
        app.scope_points = []
        app.gemma_assistant = Mock()

        with patch("ui_app.time.sleep"):
            app._run_scope_scan(
                14_000_000,
                [14_000_000],
                1.0,
                1.0,
                "USB",
                False,
                [],
            )

        app.gemma_assistant.analyze_sweep.assert_not_called()


class CATAppDXSpotQSYTests(unittest.TestCase):
    def test_selecting_a_cluster_spot_tunes_to_its_frequency_and_mode(self):
        app = CATApp.__new__(CATApp)
        app.dx_tree = Mock()
        app.dx_tree.item.return_value = (
            "Giappone", "JF1SQC", "VK6DW", "10m", "CW", "21020.0", "comment"
        )
        app.dx_tree.selection.return_value = ("spot-0",)
        app.freq_input = Mock()
        app.running = True
        app.rig = Mock()
        app.current_filter = "FIL2"
        app.current_mode = "USB"
        app.pbt_pair = None
        app.root = Mock()
        app._update_mode_filter_buttons = Mock()
        app.draw_filter_graph = Mock()
        event = Mock(widget=app.dx_tree)

        with patch("ui_app.threading.Thread") as thread:
            app._qsy_from_dx_spot(event)

        app.freq_input.delete.assert_called_once_with(0, tk.END)
        app.freq_input.insert.assert_called_once_with(0, "21020")
        self.assertEqual(thread.call_count, 2)
        forward_call = thread.call_args_list[0]
        self.assertEqual(
            forward_call.kwargs["target"].__name__, "_send_call_to_log4om"
        )
        self.assertEqual(forward_call.kwargs["args"], ("JF1SQC",))
        thread.call_args_list[1].kwargs["target"]()
        app.rig.set_frequency.assert_called_once_with(21020000)
        app.rig.set_mode_and_filter.assert_called_once_with("CW", "FIL2")

    def test_qsy_rejects_bands_the_ic7400_cannot_tune(self):
        app = CATApp.__new__(CATApp)
        app.dx_tree = Mock()
        app.dx_tree.item.return_value = (
            "Stati Uniti", "W1ABC", "K2XYZ", "70cm", "FM", "432100.0", "comment"
        )
        app.dx_tree.selection.return_value = ("spot-0",)
        app.freq_input = Mock()
        app.running = True
        app.rig = Mock()
        event = Mock(widget=app.dx_tree)

        with patch("ui_app.messagebox.showwarning") as warning, patch(
            "ui_app.threading.Thread"
        ) as thread:
            app._qsy_from_dx_spot(event)

        warning.assert_called_once()
        app.rig.set_frequency.assert_not_called()
        thread.assert_called_once()

    def test_selecting_a_spot_forwards_callsign_without_a_radio_connection(self):
        app = CATApp.__new__(CATApp)
        app.dx_tree = Mock()
        app.dx_tree.item.return_value = (
            "Giappone", "JF1SQC", "VK6DW", "10m", "CW", "21020.0", "comment"
        )
        app.dx_tree.selection.return_value = ("spot-0",)
        app.freq_input = Mock()
        app.running = False
        app.rig = None
        event = Mock(widget=app.dx_tree)

        with patch("ui_app.threading.Thread") as thread, patch(
            "ui_app.messagebox.showwarning"
        ):
            app._qsy_from_dx_spot(event)

        thread.assert_called_once()
        self.assertEqual(
            thread.call_args.kwargs["target"].__name__, "_send_call_to_log4om"
        )
        self.assertEqual(thread.call_args.kwargs["args"], ("JF1SQC",))

    def test_qsy_spot_tracks_log4om_thread_for_shutdown_cleanup(self):
        app = CATApp.__new__(CATApp)
        app.dx_tree = Mock()
        app.dx_tree.item.return_value = (
            "Giappone", "JF1SQC", "VK6DW", "10m", "CW", "21020.0", "comment"
        )
        app.dx_tree.selection.return_value = ("spot-0",)
        app.freq_input = Mock()
        app.running = False
        app.rig = None
        app._radio_threads = set()
        app._radio_thread_lock = threading.Lock()
        app._radio_stop_event = threading.Event()
        gate = threading.Event()
        app._send_call_to_log4om = lambda _call: gate.wait(timeout=1.0)
        event = Mock(widget=app.dx_tree)

        with patch("ui_app.messagebox.showwarning"):
            app._qsy_from_dx_spot(event)

        self.assertEqual(len(app._radio_threads), 1)
        tracked_thread = next(iter(app._radio_threads))
        gate.set()
        app._stop_radio_threads()
        self.assertFalse(tracked_thread.is_alive())

    def test_log4om_receives_callsign_only_after_alive_response(self):
        app = CATApp.__new__(CATApp)
        app.cfg = {}
        app.root = Mock()
        app._append_dx_log = Mock()
        sock = MagicMock()
        sock.__enter__.return_value = sock
        sock.recvfrom.return_value = (b"<Alive/>", ("127.0.0.1", 2241))

        with patch("dx_cluster_client.socket.socket", return_value=sock):
            app._send_call_to_log4om("JF1SQC")

        self.assertEqual(sock.sendto.call_count, 2)
        alive_xml = sock.sendto.call_args_list[0].args[0].decode("utf-8")
        callsign_xml = sock.sendto.call_args_list[1].args[0].decode("utf-8")
        self.assertIn("<RemoteControlMessage>Alive</RemoteControlMessage>", alive_xml)
        self.assertIn(
            "<RemoteControlMessage>SetCallsign</RemoteControlMessage>", callsign_xml
        )
        self.assertIn("<Callsign>JF1SQC</Callsign>", callsign_xml)
        app.root.after.assert_called_once_with(
            0, app._append_dx_log, "Nominativo JF1SQC inviato a Log4OM."
        )

    def test_log4om_is_not_sent_a_callsign_when_alive_probe_times_out(self):
        app = CATApp.__new__(CATApp)
        app.cfg = {}
        app.root = Mock()
        app._append_dx_log = Mock()
        sock = MagicMock()
        sock.__enter__.return_value = sock
        sock.recvfrom.side_effect = socket.timeout

        with patch("dx_cluster_client.socket.socket", return_value=sock):
            app._send_call_to_log4om("JF1SQC")

        sock.sendto.assert_called_once()
        app.root.after.assert_called_once()
        self.assertIn("non risponde", app.root.after.call_args.args[2])

    def test_log4om_callsign_is_xml_escaped(self):
        app = CATApp.__new__(CATApp)
        app.cfg = {}
        app.root = Mock()
        app._append_dx_log = Mock()
        sock = MagicMock()
        sock.__enter__.return_value = sock
        sock.recvfrom.return_value = (b"<Alive/>", ("127.0.0.1", 2241))

        with patch("dx_cluster_client.socket.socket", return_value=sock):
            app._send_call_to_log4om("A&B")

        callsign_xml = sock.sendto.call_args_list[1].args[0].decode("utf-8")
        self.assertIn("<Callsign>A&amp;B</Callsign>", callsign_xml)


class CATAppDigitalModeTests(unittest.TestCase):
    def test_digital_button_preserves_and_toggles_the_current_sideband(self):
        for current_mode, expected_mode in (
            ("USB", "USB-D"),
            ("LSB", "LSB-D"),
            ("USB-D", "USB"),
            ("LSB-D", "LSB"),
            ("RTTY", "USB-D"),
        ):
            with self.subTest(current_mode=current_mode):
                app = CATApp.__new__(CATApp)
                app.current_mode = current_mode
                app.select_mode = Mock()

                app.toggle_digital_mode()

                app.select_mode.assert_called_once_with(expected_mode)

    def test_mode_filter_update_syncs_lcd_badges(self):
        app = CATApp.__new__(CATApp)
        app.mode_buttons = {}
        app.filter_buttons = {}
        app.current_mode = "USB-D"
        app.current_filter = "FIL1"
        app.lcd_mode_var = Mock()
        app.lcd_filter_var = Mock()

        app._update_mode_filter_buttons()

        app.lcd_mode_var.set.assert_called_once_with("USB-D")
        app.lcd_filter_var.set.assert_called_once_with("FIL1 [3.0 kHz]")
