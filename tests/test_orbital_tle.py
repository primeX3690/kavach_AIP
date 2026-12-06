import math
import sys
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from tests import _bootstrap  # noqa: F401
from edge_ingestion.orbital_tle import (
    OrbitalTLE,
    TLE,
    TLEError,
    load_bundled_tles,
    parse_tles,
    propagate_tle,
)


class TestOrbitalTLE(unittest.TestCase):
    def test_bundled_tle_parses_and_propagates_to_a_valid_orbit_position(self):
        tle = load_bundled_tles()[0]
        position = propagate_tle(tle, datetime(2025, 1, 1, tzinfo=timezone.utc))
        self.assertEqual(tle.norad_id, "99999")
        self.assertTrue(-90 <= position["lat"] <= 90)
        self.assertTrue(-180 <= position["lon"] <= 180)
        self.assertTrue(300 <= position["altitude_km"] <= 1500)
        self.assertTrue(6.0 <= position["velocity_kms"] <= 9.0)

    def test_keplerian_fallback_produces_finite_position_without_sgp4(self):
        tle = load_bundled_tles()[0]
        when = datetime(2025, 1, 1, tzinfo=timezone.utc)
        with patch.dict(sys.modules, {"sgp4": None, "sgp4.api": None}):
            position = propagate_tle(tle, when)
        self.assertTrue(all(math.isfinite(value) for value in position.values()))
        self.assertTrue(-90 <= position["lat"] <= 90)
        self.assertTrue(-180 <= position["lon"] <= 180)
        self.assertTrue(6.0 <= position["velocity_kms"] <= 9.0)

    def test_parser_rejects_mismatched_satellite_numbers_and_bad_checksum(self):
        tle = load_bundled_tles()[0]
        with self.assertRaises(TLEError):
            parse_tles("\n".join([tle.name, tle.line1, tle.line2[:2] + "12345" + tle.line2[7:]]))
        with self.assertRaises(TLEError):
            corrupted = TLE(tle.name, tle.line1[:-1] + str((int(tle.line1[-1]) + 1) % 10), tle.line2)
            parse_tles("\n".join([corrupted.name, corrupted.line1, corrupted.line2]))

    def test_orbital_track_output_includes_domain_and_repeated_positions(self):
        instant = datetime(2025, 1, 1, tzinfo=timezone.utc)
        tracks = OrbitalTLE().positions(instant)
        self.assertEqual(len(tracks), 1)
        self.assertEqual(tracks[0]["domain"], "ORBITAL_SATELLITE")
        self.assertEqual(tracks[0]["last_ts"], instant.timestamp())
        self.assertIn("altitude_km", tracks[0])


if __name__ == "__main__":
    unittest.main()
