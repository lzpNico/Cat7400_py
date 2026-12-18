import unittest
from unittest.mock import Mock, call

from scanner_controller import ScannerController


class ScannerControllerTests(unittest.TestCase):
    def test_scan_streams_samples_and_returns_to_center_frequency(self):
        rig = Mock()
        rig.get_smeter.side_effect = [20, 35, 50]
        on_points = Mock()
        scanner = ScannerController(sleep=Mock())

        result = scanner.scan(
            rig,
            14_074_000,
            [14_073_000, 14_074_000, 14_075_000],
            lambda: True,
            on_points=on_points,
        )

        self.assertEqual(
            result.points,
            ((14_073_000, 20), (14_074_000, 35), (14_075_000, 50)),
        )
        self.assertTrue(result.completed)
        self.assertEqual(rig.set_frequency.call_args_list[-1].args, (14_074_000,))
        self.assertEqual(on_points.call_count, 3)

    def test_interrupted_scan_does_not_restore_center_or_report_complete(self):
        rig = Mock()
        rig.get_smeter.return_value = 30
        scanner = ScannerController(sleep=Mock())
        states = iter((True, False, False, False))

        result = scanner.scan(
            rig,
            7_074_000,
            [7_073_000, 7_074_000],
            lambda: next(states, False),
        )

        self.assertEqual(result.points, ((7_073_000, 30),))
        self.assertFalse(result.completed)
        rig.set_frequency.assert_called_once_with(7_073_000)

    def test_failed_sample_still_attempts_center_restore(self):
        rig = Mock()
        rig.get_smeter.side_effect = OSError("CAT read failed")
        scanner = ScannerController(sleep=Mock())

        with self.assertRaisesRegex(OSError, "CAT read failed"):
            scanner.scan(rig, 14_074_000, [14_073_000], lambda: True)

        self.assertEqual(
            rig.set_frequency.call_args_list,
            [call(14_073_000), call(14_074_000)],
        )

    def test_center_restore_failure_is_reported(self):
        rig = Mock()
        rig.get_smeter.return_value = 30
        rig.set_frequency.side_effect = [True, OSError("restore failed")]
        scanner = ScannerController(sleep=Mock())

        with self.assertRaisesRegex(OSError, "restore failed"):
            scanner.scan(rig, 14_074_000, [14_073_000], lambda: True)


if __name__ == "__main__":
    unittest.main()
