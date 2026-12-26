import unittest

from tests import _bootstrap  # noqa: F401
from kavach_shared.bus import InMemoryBus
from kavach_shared.schemas import Track, Topics
from kavach_shared.zones import Zone, ZoneRegistry
from gateway_service.auth.abac import PolicyEngine
from gateway_service.routes.action_center import ActionCenter
from fusion_service.trajectory_estimator import CivilCorridorMonitor, TrajectoryEstimator


class TestTrajectoryEstimator(unittest.TestCase):
    def test_predicts_15_30_60s_waypoints_for_moving_vessel_aircraft_and_drone(self):
        est = TrajectoryEstimator()
        for domain, cls, vn, ve, alt_km in [
            ("SEA", "VESSEL", 5.0, 10.0, 0.0),
            ("AIR", "AIRCRAFT", 120.0, 160.0, 9.0),
            ("AIR", "UAV_DRONE", 10.0, 12.0, 0.15),
        ]:
            t = Track(track_id=f"T-{cls}", domain=domain, lat=18.50, lon=72.50,
                      vel_n_mps=vn, vel_e_mps=ve, cls=cls, last_ts=100.0, altitude_km=alt_km, pos_sigma_m=20.0)
            wps = est.observe(t)
            self.assertEqual([w["horizon_s"] for w in wps], [15, 30, 60])
            self.assertGreater(wps[0]["lat"], 18.50)
            self.assertGreater(wps[0]["lon"], 72.50)
            self.assertLess(wps[0]["uncertainty_radius_m"], wps[1]["uncertainty_radius_m"])
            self.assertLess(wps[1]["uncertainty_radius_m"], wps[2]["uncertainty_radius_m"])
            self.assertGreater(wps[0]["speed_mps"], 0.0)

    def test_kalman_converges_on_constant_velocity_track(self):
        from kavach_shared.geo import from_local_m, haversine_m
        est = TrajectoryEstimator()
        lat0, lon0, vn, ve = 18.50, 72.50, 10.0, 0.0
        for step in range(10):
            ts = 100.0 + step * 5.0
            lat, lon = from_local_m(lat0, lon0, vn * (step * 5.0), 0.0)
            wps = est.observe(Track(track_id="CV-1", domain="SEA", lat=lat, lon=lon,
                                    vel_n_mps=vn, vel_e_mps=ve, cls="VESSEL", last_ts=ts, pos_sigma_m=10.0))
        wp60 = wps[2]
        true_lat, true_lon = from_local_m(lat0, lon0, vn * (9 * 5.0 + 60.0), 0.0)
        err_m = haversine_m(wp60["lat"], wp60["lon"], true_lat, true_lon)
        self.assertLess(err_m, 120.0)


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
