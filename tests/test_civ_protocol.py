import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import MagicMock, Mock, call, patch

from civ_protocol import DEFAULT_BAUD, IC7400Controller, load_config, save_config


class ControllerInitializationTests(unittest.TestCase):
    def test_opens_with_19200_8n1_and_control_lines_high(self):
        events = []

        class SerialStub:
            def __init__(self, **kwargs):
                self._rts = False
                self._dtr = False
                self._port = kwargs["port"]
                events.append(("created", kwargs))

            @property
            def rts(self):
                return self._rts

            @rts.setter
            def rts(self, value):
                self._rts = value
                events.append(("rts", value))

            @property
            def dtr(self):
                return self._dtr

            @dtr.setter
            def dtr(self, value):
                self._dtr = value
                events.append(("dtr", value))

            @property
            def port(self):
                return self._port

            @port.setter
            def port(self, value):
                self._port = value
                events.append(("port", value))

            def open(self):
                events.append(("open", self._rts, self._dtr))

        with patch("civ_protocol.serial.Serial", SerialStub):
            controller = IC7400Controller("COM3", DEFAULT_BAUD, 0x66)

        kwargs = events[0][1]
        self.assertEqual(kwargs["baudrate"], 19200)
        self.assertEqual(kwargs["bytesize"], 8)
        self.assertEqual(kwargs["parity"], "N")
        self.assertEqual(kwargs["stopbits"], 1)
        self.assertEqual(events[-1], ("open", True, True))
        self.assertEqual(controller.ser.port, "COM3")

    def test_config_uses_19200_when_no_saved_config_exists(self):
        with patch("civ_protocol.os.path.exists", return_value=False):
            config = load_config("unused.json")

        self.assertEqual(config["baud"], 19200)
        self.assertEqual(config["gemma_model"], "gemma")
        self.assertEqual(
            config["gemma_base_url"], "http://127.0.0.1:11434"
        )
        self.assertEqual(
            config["audio_input_device"], "2- USB Audio CODEC"
        )

    def test_config_save_is_atomic_and_preserves_existing_keys(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            path.write_text('{"port":"COM9","baud":9600}', encoding="utf-8")

            save_config(str(path), {"baud": 19200})

            self.assertEqual(
                json.loads(path.read_text(encoding="utf-8")),
                {"port": "COM9", "baud": 19200},
            )

    def test_config_save_does_not_overwrite_malformed_existing_json(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            original = "{invalid"
            path.write_text(original, encoding="utf-8")

            with self.assertRaises(json.JSONDecodeError):
                save_config(str(path), {"baud": 19200})

            self.assertEqual(path.read_text(encoding="utf-8"), original)


class ControllerCloseTests(unittest.TestCase):
    def setUp(self):
        self.controller = IC7400Controller.__new__(IC7400Controller)
        self.controller.lock = threading.Lock()
        self.controller._closed = False
        self.controller.ser = Mock()

    def test_close_waits_for_an_in_progress_command(self):
        entered = threading.Event()
        proceed = threading.Event()

        def enter_close_lock():
            entered.set()
            if not proceed.wait(timeout=1):
                raise TimeoutError("test did not release close gate")

        gate = MagicMock()
        gate.__enter__.side_effect = enter_close_lock
        gate.__exit__.return_value = False
        self.controller.lock = gate
        close_thread = threading.Thread(target=self.controller.close)
        close_thread.start()
        try:
            self.assertTrue(entered.wait(timeout=1))
            self.assertFalse(self.controller.ser.close.called)
        finally:
            proceed.set()
            close_thread.join(timeout=1)

        self.assertFalse(close_thread.is_alive())
        self.controller.ser.close.assert_called_once_with()

    def test_commands_are_rejected_after_close(self):
        self.controller.close()

        with self.assertRaisesRegex(RuntimeError, "CAT controller is closed"):
            self.controller.send_command(0x03)

        self.controller.ser.write.assert_not_called()

    def test_close_is_idempotent(self):
        close_sequence = []
        self.controller.ser.flush.side_effect = lambda: close_sequence.append("flush")
        self.controller.ser.close.side_effect = lambda: close_sequence.append("close")

        self.controller.close()
        self.controller.close()

        self.assertEqual(close_sequence, ["flush", "close"])
        self.controller.ser.flush.assert_called_once_with()
        self.controller.ser.close.assert_called_once_with()
        self.assertFalse(self.controller.ser.rts)
        self.assertFalse(self.controller.ser.dtr)

    def test_close_can_be_retried_after_a_failure(self):
        self.controller.ser.close.side_effect = [OSError("close failed"), None]

        with self.assertRaisesRegex(OSError, "close failed"):
            self.controller.close()

        self.assertFalse(self.controller._closed)
        self.controller.close()

        self.assertTrue(self.controller._closed)
        self.assertEqual(self.controller.ser.close.call_count, 2)


class RecallBandStackTests(unittest.TestCase):
    def setUp(self):
        self.controller = IC7400Controller.__new__(IC7400Controller)

    def test_recalls_stored_frequency_and_mode_without_writing_stack_data(self):
        bsr_response = bytes.fromhex(
            "FE FE E0 66 1A 01 05 01 00 40 07 14 00 01 01 00 FD"
        )
        acknowledgement = bytes.fromhex("FE FE E0 66 FB FD")
        self.controller.send_command = Mock(
            side_effect=[
                bsr_response,
                acknowledgement,
                acknowledgement,
                acknowledgement,
            ]
        )

        self.assertTrue(self.controller.recall_band_stack(5))

        calls = self.controller.send_command.call_args_list
        self.assertEqual(calls[0].args, (0x1A,))
        self.assertEqual(
            calls[0].kwargs,
            {"subcmd": 0x01, "data": bytes((5, 1))},
        )
        self.assertEqual(calls[1].args, (0x05,))
        self.assertEqual(
            calls[1].kwargs,
            {"data": bytes.fromhex("00 40 07 14 00")},
        )
        self.assertEqual(calls[2].args, (0x1A,))
        self.assertEqual(
            calls[2].kwargs,
            {"subcmd": 0x06, "data": bytes((0x00,))},
        )
        self.assertEqual(calls[3].args, (0x06,))
        self.assertEqual(calls[3].kwargs, {"data": bytes((0x01, 0x01))})


    def test_rejects_a_response_for_a_different_band(self):
        response = bytes.fromhex(
            "FE FE E0 66 1A 01 04 01 00 40 07 14 00 01 01 00 FD"
        )
        self.controller.send_command = Mock(return_value=response)

        self.assertFalse(self.controller.recall_band_stack(5))
        self.controller.send_command.assert_called_once()

    def test_rejects_band_codes_without_a_supported_bsr(self):
        self.controller.send_command = Mock()

        with self.assertRaises(ValueError):
            self.controller.recall_band_stack(13)

        self.controller.send_command.assert_not_called()

    def test_encodes_two_digit_band_codes_as_bcd(self):
        acknowledgement = bytes.fromhex("FE FE E0 66 FB FD")

        for band_code, encoded_band in ((10, 0x10), (11, 0x11), (12, 0x12)):
            with self.subTest(band_code=band_code):
                response = (
                    bytes.fromhex("FE FE E0 66 1A 01")
                    + bytes((encoded_band, 0x01))
                    + bytes.fromhex("00 40 07 14 00 01 01 00 FD")
                )
                self.controller.send_command = Mock(
                    side_effect=[
                        response,
                        acknowledgement,
                        acknowledgement,
                        acknowledgement,
                    ]
                )

                self.assertTrue(self.controller.recall_band_stack(band_code))
                self.assertEqual(
                    self.controller.send_command.call_args_list[0].kwargs["data"],
                    bytes((encoded_band, 0x01)),
                )


class DigitalModeTests(unittest.TestCase):
    def test_sets_cw_reverse_mode_and_disables_data(self):
        controller = IC7400Controller.__new__(IC7400Controller)
        acknowledgement = bytes.fromhex("FE FE E0 66 FB FD")
        controller.send_command = Mock(side_effect=[acknowledgement, acknowledgement])

        self.assertTrue(controller.set_mode_and_filter("CW-R", "FIL2"))
        self.assertEqual(
            controller.send_command.call_args_list,
            [
                    call(0x1A, subcmd=0x06, data=bytes((0x00,))),
                    call(0x06, data=bytes((0x07, 0x02))),
            ],
        )

    def test_sets_each_data_sideband_with_base_mode_then_data1(self):
        controller = IC7400Controller.__new__(IC7400Controller)
        acknowledgement = bytes.fromhex("FE FE E0 66 FB FD")

        for digital_mode, base_code in (("LSB-D", 0x00), ("USB-D", 0x01)):
            with self.subTest(mode=digital_mode):
                controller.send_command = Mock(
                    side_effect=[acknowledgement, acknowledgement]
                )

                self.assertTrue(
                    controller.set_mode_and_filter(digital_mode, "FIL2")
                )
                self.assertEqual(
                    controller.send_command.call_args_list,
                    [
                        call(0x06, data=bytes((base_code, 0x02))),
                        call(0x1A, subcmd=0x06, data=bytes((0x01,))),
                    ],
                )

    def test_reads_data_mode_and_reports_digital_sideband(self):
        controller = IC7400Controller.__new__(IC7400Controller)
        controller.send_command = Mock(
            side_effect=[
                bytes.fromhex("FE FE E0 66 04 01 02 FD"),
                bytes.fromhex("FE FE E0 66 1A 06 01 FD"),
            ]
        )

        self.assertEqual(controller.get_mode_and_filter(), ("USB-D", "FIL2"))

    def test_sets_both_pbt_values_using_civ_bcd(self):
        controller = IC7400Controller.__new__(IC7400Controller)
        acknowledgement = bytes.fromhex("FE FE E0 66 FB FD")
        controller.send_command = Mock(return_value=acknowledgement)

        self.assertTrue(controller.set_twin_pbt_pair(118, 138))

        self.assertEqual(
            controller.send_command.call_args_list,
            [
                call(0x14, subcmd=0x07, data=bytes((0x01, 0x18))),
                call(0x14, subcmd=0x08, data=bytes((0x01, 0x38))),
            ],
        )

    def test_rejects_out_of_range_pbt_value(self):
        controller = IC7400Controller.__new__(IC7400Controller)
        controller.send_command = Mock()

        with self.assertRaises(ValueError):
            controller.set_twin_pbt_pair(256, 128)

        controller.send_command.assert_not_called()


if __name__ == "__main__":
    unittest.main()
