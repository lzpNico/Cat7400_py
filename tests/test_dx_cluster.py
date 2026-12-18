import unittest

from dx_cluster import COUNTRY_BY_PREFIX, country_for_callsign, infer_mode


class CountryForCallsignTests(unittest.TestCase):
    def test_common_prefixes_map_to_their_countries(self):
        expected = {
            "EA1ABC": "Spagna",
            "F5ABC": "Francia",
            "VK2ABC": "Australia",
            "RW1A": "Russia",
            "R7AM": "Russia",
        }
        for callsign, country in expected.items():
            with self.subTest(callsign=callsign):
                self.assertEqual(country_for_callsign(callsign)[1], country)

    def test_portable_country_suffix_overrides_home_callsign(self):
        expected = {
            "IK2ABC/EA": "Spagna",
            "IK2ABC/F5": "Francia",
            "IK2ABC/VK": "Australia",
        }
        for callsign, country in expected.items():
            with self.subTest(callsign=callsign):
                self.assertEqual(country_for_callsign(callsign)[1], country)

    def test_portable_prefix_country_is_used(self):
        self.assertEqual(country_for_callsign("EA/IK2ABC")[1], "Spagna")

    def test_full_portable_callsign_uses_the_last_operating_call(self):
        self.assertEqual(
            country_for_callsign("IK2ABC/EA1ABC")[1], "Spagna"
        )

    def test_corrects_territory_prefix_flags(self):
        expected = {
            "TK5XX": ("🇫🇷", "Corsica"),
            "CU2XX": ("🇵🇹", "Azzorre"),
            "FT5XX": ("🇹🇫", "Terre australi e antartiche francesi"),
        }
        for callsign, location in expected.items():
            with self.subTest(callsign=callsign):
                self.assertEqual(country_for_callsign(callsign), location)

    def test_infers_common_ft8_segments_without_spot_comments(self):
        for frequency_khz in (3573.0, 7074.0, 14074.0, 18100.0):
            with self.subTest(frequency_khz=frequency_khz):
                self.assertEqual(infer_mode(frequency_khz), "FT8")

    def test_infers_cw_and_phone_subbands_without_overgeneralizing(self):
        expected = {
            7030.0: "CW",
            7050.0: "LSB",
            14025.0: "CW",
            14200.0: "USB",
            21020.0: "CW",
            21200.0: "USB",
        }
        for frequency_khz, mode in expected.items():
            with self.subTest(frequency_khz=frequency_khz):
                self.assertEqual(infer_mode(frequency_khz), mode)

    def test_japanese_german_and_french_special_prefixes_are_recognized(self):
        expected = {
            "JF1SQC": "Giappone",
            "DJ6JJ": "Germania",
            "DG7RBV": "Germania",
            "TM5C": "Francia",
        }
        for callsign, country in expected.items():
            with self.subTest(callsign=callsign):
                self.assertEqual(country_for_callsign(callsign)[1], country)

    def test_country_by_prefix_has_no_duplicate_prefixes(self):
        prefixes = [entry[0] for entry in COUNTRY_BY_PREFIX]
        self.assertEqual(len(prefixes), len(set(prefixes)))
