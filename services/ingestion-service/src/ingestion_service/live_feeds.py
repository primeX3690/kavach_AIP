"""Opt-in public civil aviation and maritime telemetry feeds.

The connector is inert unless ENABLE_LIVE_FEEDS is true. When a live source is
unavailable, or not configured, it emits deterministic fictional demo records.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import math
import os
import time
from datetime import datetime
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from kavach_shared.schemas import Detection, Track

LOG = logging.getLogger(__name__)
OPENSKY_URL = "https://opensky-network.org/api/states/all"
AISSTREAM_URL = "wss://stream.aisstream.io/v0/stream"


class FeedUnavailable(RuntimeError):
    """A feed could not be reached or returned a service/rate-limit error."""


def _finite_number(value: Any) -> Optional[float]:
    if isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def _timestamp(value: Any, default: float) -> float:
    if value is None:
        return default
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError, OverflowError):
        return default


def _velocity_components(speed_mps: Optional[float], course_deg: Optional[float]) -> Tuple[Optional[float], Optional[float]]:
    if speed_mps is None or course_deg is None or speed_mps < 0:
        return None, None
    radians = math.radians(course_deg % 360.0)
    return speed_mps * math.cos(radians), speed_mps * math.sin(radians)


def opensky_state_to_detection(state: Any, ts: Optional[float] = None) -> Optional[Detection]:
    """Normalize an OpenSky state-vector array or mapping into a civil-aircraft Detection."""
    now = time.time() if ts is None else ts
    if isinstance(state, (list, tuple)):
        if len(state) < 11:
            return None
        record = {
            "icao24": state[0], "callsign": state[1], "longitude": state[5], "latitude": state[6],
            "baro_altitude": state[7], "velocity": state[9], "true_track": state[10],
            "time_position": state[3],
        }
    elif isinstance(state, dict):
        record = state
    else:
        return None

    lat = _finite_number(record.get("latitude", record.get("lat")))
    lon = _finite_number(record.get("longitude", record.get("lon")))
    icao = str(record.get("icao24", record.get("icao", ""))).strip().lower()
    if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    if len(icao) != 6 or any(char not in "0123456789abcdef" for char in icao):
        return None

    observed_ts = _timestamp(record.get("time_position", record.get("ts")), now)
    identifiers = {"icao": icao}
    callsign = str(record.get("callsign") or "").strip()
    if callsign:
        identifiers["callsign"] = callsign
    alt_m = _finite_number(record.get("baro_altitude", record.get("alt_m"))) or 0.0
    vel_n, vel_e = _velocity_components(_finite_number(record.get("velocity", record.get("gs_mps"))),
                                        _finite_number(record.get("true_track", record.get("track"))))
    return Detection(
        sensor_id="opensky-public", domain="AIR", ts=observed_ts, lat=lat, lon=lon,
        alt_m=max(0.0, alt_m), cls="AIRCRAFT", confidence=0.9, pos_sigma_m=100.0,
        identifiers=identifiers, classification="UNCLASSIFIED", vel_n_mps=vel_n, vel_e_mps=vel_e,
    )


def aisstream_message_to_detection(message: Dict[str, Any], ts: Optional[float] = None) -> Optional[Detection]:
    """Normalize an AISStream PositionReport message into a vessel Detection."""
    now = time.time() if ts is None else ts
    metadata = message.get("MetaData") or {}
    report = (message.get("Message") or {}).get("PositionReport") or message.get("PositionReport") or {}
    mmsi_value = metadata.get("MMSI", report.get("UserID", report.get("MMSI")))
    if mmsi_value is None:
        return None
    try:
        mmsi = str(int(mmsi_value)).zfill(9)
    except (TypeError, ValueError, OverflowError):
        return None
    if len(mmsi) != 9:
        return None
    lat = _finite_number(report.get("Latitude", report.get("lat")))
    lon = _finite_number(report.get("Longitude", report.get("lon")))
    if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    speed_knots = _finite_number(report.get("Sog", report.get("sog_kn")))
    course = _finite_number(report.get("Cog", report.get("cog")))
    if course is None or course >= 360:
        course = _finite_number(report.get("TrueHeading", report.get("heading")))
    vel_n, vel_e = _velocity_components(speed_knots * 0.514444 if speed_knots is not None else None, course)
    return Detection(
        sensor_id="aisstream-public", domain="SEA", ts=_timestamp(metadata.get("time_utc"), now),
        lat=lat, lon=lon, cls="VESSEL", confidence=0.9, pos_sigma_m=50.0,
        identifiers={"mmsi": mmsi}, classification="UNCLASSIFIED", vel_n_mps=vel_n, vel_e_mps=vel_e,
    )


def _detection_to_track(detection: Detection) -> Track:
    velocity = math.hypot(detection.vel_n_mps or 0.0, detection.vel_e_mps or 0.0)
    return Track(
        track_id="LIVE-" + next(iter(detection.identifiers.values()), detection.detection_id),
        domain=detection.domain, lat=detection.lat, lon=detection.lon,
        vel_n_mps=detection.vel_n_mps or 0.0, vel_e_mps=detection.vel_e_mps or 0.0,
        cls=detection.cls, confidence=detection.confidence, status="CONFIRMED",
        first_ts=detection.ts, last_ts=detection.ts, hits=1, pos_sigma_m=detection.pos_sigma_m,
        sensors=[detection.sensor_id], domains=[detection.domain], identifiers=dict(detection.identifiers),
        classification=detection.classification, origin_ingest_ts=detection.ingest_ts,
        altitude_km=detection.alt_m / 1000.0, velocity_kms=velocity / 1000.0,
    )


def opensky_state_to_track(state: Any, ts: Optional[float] = None) -> Optional[Track]:
    detection = opensky_state_to_detection(state, ts)
    return _detection_to_track(detection) if detection else None


def aisstream_message_to_track(message: Dict[str, Any], ts: Optional[float] = None) -> Optional[Track]:
    detection = aisstream_message_to_detection(message, ts)
    return _detection_to_track(detection) if detection else None


def fetch_opensky_states(bbox: Optional[Tuple[float, float, float, float]] = None,
                         timeout: float = 10.0) -> List[Any]:
    """Fetch one public OpenSky response; bbox order is min_lat, min_lon, max_lat, max_lon."""
    params: Dict[str, Any] = {}
    if bbox:
        lamin, lomin, lamax, lomax = bbox
        if not (-90 <= lamin < lamax <= 90 and -180 <= lomin < lomax <= 180):
            raise ValueError("invalid OpenSky bounding box")
        params = {"lamin": lamin, "lomin": lomin, "lamax": lamax, "lomax": lomax}
    request = Request(OPENSKY_URL + ("?" + urlencode(params) if params else ""), headers={"User-Agent": "KAVACH-AIP civil telemetry demo"})
    username, password = os.environ.get("OPENSKY_USERNAME"), os.environ.get("OPENSKY_PASSWORD")
    if username and password:
        token = base64.b64encode((username + ":" + password).encode("utf-8")).decode("ascii")
        request.add_header("Authorization", "Basic " + token)
    try:
        with urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        if exc.code == 429:
            raise FeedUnavailable("OpenSky rate limit reached") from exc
        raise FeedUnavailable("OpenSky returned HTTP %s" % exc.code) from exc
    except (URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
        raise FeedUnavailable("OpenSky request failed: %s" % exc) from exc
    states = payload.get("states") if isinstance(payload, dict) else None
    if states is None:
        return []
    if not isinstance(states, list):
        raise FeedUnavailable("OpenSky response has an invalid states field")
    return states


async def iter_aisstream(api_key: str, bounding_boxes=None):
    """Yield decoded AISStream JSON messages; websockets is imported only when enabled."""
    if not api_key:
        raise FeedUnavailable("AISSTREAM_API_KEY is not configured")
    try:
        import websockets
        from websockets.exceptions import WebSocketException
    except ImportError as exc:
        raise FeedUnavailable("install the optional websockets package to enable AISStream") from exc

    boxes = bounding_boxes or [[[-90, -180], [90, 180]]]
    try:
        async with websockets.connect(AISSTREAM_URL) as websocket:
            await websocket.send(json.dumps({
                "APIKey": api_key,
                "BoundingBoxes": boxes,
                "FilterMessageTypes": ["PositionReport"],
            }))
            async for raw in websocket:
                try:
                    message = json.loads(raw)
                except (TypeError, json.JSONDecodeError) as exc:
                    LOG.warning("Ignoring malformed AISStream message: %s", exc)
                    continue
                if isinstance(message, dict):
                    yield message
    except asyncio.CancelledError:
        raise
    except (OSError, asyncio.TimeoutError, WebSocketException) as exc:
        raise FeedUnavailable("AISStream connection failed: %s" % exc) from exc
    raise FeedUnavailable("AISStream connection closed")


def _demo_detections(now: Optional[float] = None) -> Iterable[Detection]:
    # Import lazily so simulation CLI dependencies are not loaded for live-only runs.
    from tools.edge_sim import offline_demo_records
    for record in offline_demo_records(now):
        yield Detection.from_dict(record)


class LiveFeeds:
    """Run opt-in OpenSky/AISStream clients and report detections to a callback."""

    def __init__(self, on_detection: Callable[[Detection], None], enabled: Optional[bool] = None,
                 bbox: Optional[Tuple[float, float, float, float]] = None, poll_interval_s: float = 15.0,
                 fallback_interval_s: float = 5.0, clock: Callable[[], float] = time.time):
        self.on_detection = on_detection
        self.enabled = (os.environ.get("ENABLE_LIVE_FEEDS", "").lower() == "true") if enabled is None else enabled
        self.bbox, self.poll_interval_s = bbox, max(1.0, poll_interval_s)
        self.fallback_interval_s, self.clock = max(0.1, fallback_interval_s), clock

    def emit_fallback_once(self) -> int:
        detections = list(_demo_detections(self.clock()))
        for detection in detections:
            self.on_detection(detection)
        return len(detections)

    async def _fallback(self, source: str) -> None:
        LOG.warning("%s unavailable; switching to synthetic offline telemetry", source)
        while True:
            self.emit_fallback_once()
            await asyncio.sleep(self.fallback_interval_s)

    async def _run_opensky(self) -> None:
        try:
            while True:
                states = await asyncio.to_thread(fetch_opensky_states, self.bbox)
                now = self.clock()
                for state in states:
                    detection = opensky_state_to_detection(state, now)
                    if detection:
                        self.on_detection(detection)
                await asyncio.sleep(self.poll_interval_s)
        except asyncio.CancelledError:
            raise
        except (FeedUnavailable, OSError, TimeoutError) as exc:
            LOG.warning("OpenSky feed stopped: %s", exc)
            await self._fallback("OpenSky")

    async def _run_aisstream(self) -> None:
        try:
            async for message in iter_aisstream(os.environ.get("AISSTREAM_API_KEY", "")):
                detection = aisstream_message_to_detection(message, self.clock())
                if detection:
                    self.on_detection(detection)
        except asyncio.CancelledError:
            raise
        except (FeedUnavailable, OSError, TimeoutError) as exc:
            LOG.warning("AISStream feed stopped: %s", exc)
            await self._fallback("AISStream")

    async def run(self) -> None:
        """Run feeds until cancelled; simulation remains the default offline behavior."""
        if not self.enabled:
            await self._fallback("live feeds disabled")
            return
        await asyncio.gather(self._run_opensky(), self._run_aisstream())
