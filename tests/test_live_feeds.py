import asyncio
import json
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from tests import _bootstrap  # noqa: F401
from ingestion_service.live_feeds import (
    FeedUnavailable,
    LiveFeeds,
    aisstream_message_to_detection,
    aisstream_message_to_track,
    fetch_opensky_states,
    opensky_state_to_detection,
    opensky_state_to_track,
)


class TestLiveFeedNormalization(unittest.TestCase):
    def test_opensky_state_vector_becomes_civil_aircraft_detection(self):
        state = ["abc123", " TEST01 ", None, 1700000000, 0, 72.8, 18.5, 12000.0,
                 False, 205.0, 90.0, 0.0, None, 12100.0, False, False, 0]
        detection = opensky_state_to_detection(state, ts=1700000001)
        self.assertEqual(detection.domain, "AIR")
        self.assertEqual(detection.identifiers, {"icao": "abc123", "callsign": "TEST01"})
        self.assertEqual((detection.lat, detection.lon, detection.alt_m), (18.5, 72.8, 12000.0))
        self.assertAlmostEqual(detection.vel_e_mps, 205.0)
        self.assertAlmostEqual(detection.vel_n_mps, 0.0, places=5)
        track = opensky_state_to_track(state, ts=1700000001)
        self.assertEqual(track.domain, "AIR")
        self.assertEqual(track.identifiers["icao"], "abc123")
        self.assertEqual(track.altitude_km, 12.0)
        self.assertIsNone(opensky_state_to_detection(state[:6], ts=1700000001))
        self.assertIsNone(opensky_state_to_detection(dict(state="invalid"), ts=1700000001))

    def test_aisstream_position_report_is_normalized_and_checked(self):
        message = {
            "MetaData": {"MMSI": 419000001, "time_utc": "2024-01-01T00:00:00Z"},
            "Message": {"PositionReport": {"Latitude": 18.5, "Longitude": 72.8, "Sog": 12.0,
                                           "TrueHeading": 91}},
        }
        detection = aisstream_message_to_detection(message)
        self.assertEqual(detection.domain, "SEA")
        self.assertEqual(detection.identifiers["mmsi"], "419000001")
        self.assertEqual(detection.ts, 1704067200.0)
        self.assertGreater(detection.vel_e_mps, 0.0)
        self.assertLess(detection.vel_n_mps, 0.0)
        self.assertEqual(aisstream_message_to_track(message).domain, "SEA")
        self.assertIsNone(aisstream_message_to_detection({"Message": {"PositionReport": {"Latitude": 91, "Longitude": 0}}}))

    def test_opensky_rate_limit_is_explicitly_reported(self):
        error = HTTPError("https://opensky-network.org", 429, "rate limited", {}, None)
        with patch("ingestion_service.live_feeds.urlopen", side_effect=error):
            with self.assertRaisesRegex(FeedUnavailable, "rate limit"):
                fetch_opensky_states()

    def test_offline_default_fallback_emits_fictional_air_and_sea_tracks(self):
        emitted = []
        feeds = LiveFeeds(emitted.append, enabled=False, clock=lambda: 1700000000)
        self.assertEqual(feeds.emit_fallback_once(), 2)
        self.assertEqual({d.domain for d in emitted}, {"AIR", "SEA"})
        self.assertTrue(all(d.classification == "UNCLASSIFIED" for d in emitted))

    def test_failed_live_feed_falls_back_and_remains_cancellable(self):
        async def exercise():
            emitted = []
            feeds = LiveFeeds(emitted.append, enabled=True, fallback_interval_s=0.1, clock=lambda: 1700000000)
            with patch("ingestion_service.live_feeds.fetch_opensky_states", side_effect=FeedUnavailable("offline")):
                task = asyncio.create_task(feeds._run_opensky())
                await asyncio.sleep(0.02)
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
            self.assertEqual({d.domain for d in emitted}, {"AIR", "SEA"})

        asyncio.run(exercise())

    def test_aisstream_subscription_uses_environment_key_argument(self):
        class FakeWebSocket:
            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc, tb):
                return False

            async def send(self, payload):
                subscriptions.append(json.loads(payload))

            def __aiter__(self):
                async def messages():
                    yield json.dumps({"Message": {"PositionReport": {"Latitude": 1, "Longitude": 2}}})
                return messages()

        async def exercise():
            from ingestion_service.live_feeds import iter_aisstream
            with patch("websockets.connect", return_value=FakeWebSocket()):
                messages = []
                try:
                    async for message in iter_aisstream("test-api-key"):
                        messages.append(message)
                except FeedUnavailable:
                    pass
                return messages

        subscriptions = []
        messages = asyncio.run(exercise())
        self.assertEqual(subscriptions[0]["APIKey"], "test-api-key")
        self.assertEqual(subscriptions[0]["FilterMessageTypes"], ["PositionReport"])
        self.assertEqual(len(messages), 1)


if __name__ == "__main__":
    unittest.main()
