import unittest

from tests import _bootstrap  # noqa: F401
from kavach_shared.bus import InMemoryBus
from kavach_shared.schemas import Track, Topics
from kavach_shared.zones import Zone, ZoneRegistry
from gateway_service.auth.abac import PolicyEngine
from gateway_service.routes.action_center import ActionCenter
from fusion_service.trajectory_estimator import CivilCorridorMonitor


class TestCivilCorridorNotifications(unittest.TestCase):
    def setUp(self):
        self.corridor = Zone(
            "CIVIL-CORRIDOR-1", "Demo civil corridor", "CORRIDOR",
            [(18.4, 72.7), (18.4, 72.9), (18.6, 72.9), (18.6, 72.7)],
            applies_to=["HIGH_ALTITUDE_TELEMETRY"],
        )
        self.zones = ZoneRegistry([self.corridor])

    def track(self, track_id="BALLOON-1", domain="HIGH_ALTITUDE_TELEMETRY", lat=18.5, lon=72.8, ts=10):
        return Track(track_id=track_id, domain=domain, lat=lat, lon=lon, last_ts=ts, cls="WEATHER_BALLOON")

    def test_monitor_reports_observed_entry_once_and_allows_reentry(self):
        monitor = CivilCorridorMonitor(self.zones)
        first = monitor.observe(self.track())
        self.assertEqual(len(first), 1)
        self.assertEqual(first[0].type, "AIRSPACE_CORRIDOR_NOTIFICATION")
        self.assertTrue(first[0].details["observed_only"])
        self.assertEqual(monitor.observe(self.track(ts=11)), [])
        self.assertEqual(monitor.observe(self.track(lat=18.2, lon=72.8, ts=12)), [])
        self.assertEqual(len(monitor.observe(self.track(ts=13))), 1)

    def test_action_center_publishes_corridor_event_from_track_updates(self):
        bus = InMemoryBus()
        actions = ActionCenter(bus, PolicyEngine(None), corridors=self.zones)
        events = []
        bus.subscribe(Topics.EVENT, lambda subject, event: events.append(event))
        actions.start()
        bus.publish(Topics.TRACK_UPDATED, self.track().to_dict())
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["type"], "AIRSPACE_CORRIDOR_NOTIFICATION")
        self.assertEqual(events[0]["details"]["corridor_id"], "CIVIL-CORRIDOR-1")

    def test_non_high_altitude_track_does_not_trigger_notification(self):
        monitor = CivilCorridorMonitor(self.zones)
        self.assertEqual(monitor.observe(self.track(domain="AIR")), [])


if __name__ == "__main__":
    unittest.main()
