"""Observed civil aviation corridor notifications."""
from __future__ import annotations

from typing import Dict, List, Set

from .schemas import Event, Track
from .zones import ZoneRegistry


class CivilCorridorMonitor:
    """Emit one notification when a high-altitude telemetry track enters a corridor."""

    def __init__(self, zones: ZoneRegistry):
        self.zones = zones
        self._inside: Dict[str, Set[str]] = {}

    def observe(self, track: Track) -> List[Event]:
        if track.domain != "HIGH_ALTITUDE_TELEMETRY":
            return []
        current = {
            zone.zone_id: zone for zone in self.zones.containing(track.lat, track.lon, track.domain)
            if zone.kind == "CORRIDOR"
        }
        previous = self._inside.get(track.track_id, set())
        self._inside[track.track_id] = set(current)
        return [
            Event(
                type="AIRSPACE_CORRIDOR_NOTIFICATION",
                severity="WARN",
                summary="Observed high-altitude telemetry entered civil corridor %s" % zone.name,
                entity_ids=[track.track_id],
                ts=track.last_ts,
                origin_ingest_ts=track.origin_ingest_ts,
                details={
                    "corridor_id": zone.zone_id,
                    "corridor_name": zone.name,
                    "lat": track.lat,
                    "lon": track.lon,
                    "observed_only": True,
                },
            )
            for zone_id, zone in current.items()
            if zone_id not in previous
        ]
