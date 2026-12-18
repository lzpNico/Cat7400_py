import unittest

from dx_cluster import COUNTRY_BY_PREFIX, country_for_callsign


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
