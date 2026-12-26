import math

R_EARTH = 6371000.0
WGS84_A = 6378137.0
WGS84_F = 1.0 / 298.257223563
WGS84_E2 = WGS84_F * (2.0 - WGS84_F)
WGS84_EP2 = WGS84_E2 / (1.0 - WGS84_E2)
UTM_K0 = 0.9996

_MGRS_LAT_BANDS = "CDEFGHJKLMNPQRSTUVWX"
_MGRS_COL_SETS = ("ABCDEFGH", "JKLMNPQR", "STUVWXYZ")
_MGRS_ROW_SETS = ("ABCDEFGHJKLMNPQRSTUV", "FGHJKLMNPQRSTUVABCDE")


def haversine_m(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dphi, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * R_EARTH * math.asin(math.sqrt(a))


def bearing_deg(lat1, lon1, lat2, lon2):
    """Initial great-circle bearing from (lat1, lon1) to (lat2, lon2) in [0, 360)."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return (math.degrees(math.atan2(y, x)) + 360.0) % 360.0


def to_local_m(lat0, lon0, lat, lon):
    """(north_m, east_m) of a point relative to origin (equirectangular, fine for <~100 km)."""
    n = math.radians(lat - lat0) * R_EARTH
    e = math.radians(lon - lon0) * R_EARTH * math.cos(math.radians(lat0))
    return n, e


def from_local_m(lat0, lon0, n, e):
    lat = lat0 + math.degrees(n / R_EARTH)
    lon = lon0 + math.degrees(e / (R_EARTH * math.cos(math.radians(lat0))))
    return lat, lon


def _utm_zone(lat: float, lon: float) -> int:
    lon_norm = ((lon + 180.0) % 360.0) - 180.0
    zone = int((lon_norm + 180.0) // 6) + 1
    if 56.0 <= lat < 64.0 and 3.0 <= lon_norm < 12.0:
        return 32
    if 72.0 <= lat < 84.0:
        if 0.0 <= lon_norm < 9.0:
            return 31
        if 9.0 <= lon_norm < 21.0:
            return 33
        if 21.0 <= lon_norm < 33.0:
            return 35
        if 33.0 <= lon_norm < 42.0:
            return 37
    return max(1, min(60, zone))


def latlon_to_utm(lat: float, lon: float):
    """Convert WGS84 (lat, lon) to (zone, band, easting_m, northing_m)."""
    if not (-80.0 <= lat <= 84.0):
        raise ValueError("UTM/MGRS supported for latitudes in [-80, 84]")
    zone = _utm_zone(lat, lon)
    band_idx = min(len(_MGRS_LAT_BANDS) - 1, max(0, int((lat + 80.0) // 8)))
    band = _MGRS_LAT_BANDS[band_idx]

    lat_rad = math.radians(lat)
    lon_norm = ((lon + 180.0) % 360.0) - 180.0
    lon0_rad = math.radians((zone - 1) * 6 - 180 + 3)
    dl = math.radians(lon_norm) - lon0_rad

    sin_l, cos_l, tan_l = math.sin(lat_rad), math.cos(lat_rad), math.tan(lat_rad)
    N = WGS84_A / math.sqrt(1.0 - WGS84_E2 * sin_l * sin_l)
    T = tan_l * tan_l
    C = WGS84_EP2 * cos_l * cos_l
    A = cos_l * dl

    e2 = WGS84_E2
    M = WGS84_A * (
        (1.0 - e2 / 4.0 - 3.0 * e2 * e2 / 64.0 - 5.0 * e2 ** 3 / 256.0) * lat_rad
        - (3.0 * e2 / 8.0 + 3.0 * e2 * e2 / 32.0 + 45.0 * e2 ** 3 / 1024.0) * math.sin(2.0 * lat_rad)
        + (15.0 * e2 * e2 / 256.0 + 45.0 * e2 ** 3 / 1024.0) * math.sin(4.0 * lat_rad)
        - (35.0 * e2 ** 3 / 3072.0) * math.sin(6.0 * lat_rad)
    )
    easting = UTM_K0 * N * (
        A + (1.0 - T + C) * A ** 3 / 6.0
        + (5.0 - 18.0 * T + T * T + 72.0 * C - 58.0 * WGS84_EP2) * A ** 5 / 120.0
    ) + 500000.0
    northing = UTM_K0 * (
        M + N * tan_l * (
            A * A / 2.0
            + (5.0 - T + 9.0 * C + 4.0 * C * C) * A ** 4 / 24.0
            + (61.0 - 58.0 * T + T * T + 600.0 * C - 330.0 * WGS84_EP2) * A ** 6 / 720.0
        )
    )
    if lat < 0:
        northing += 10000000.0
    return zone, band, easting, northing


def latlon_to_mgrs(lat: float, lon: float, precision: int = 5) -> str:
    """Pure-Python WGS84 (lat, lon) to Military Grid Reference System (MGRS) string.

    precision: 1..5 (5 = 1 m, 4 = 10 m, 3 = 100 m, 2 = 1 km, 1 = 10 km).
    """
    if not (1 <= precision <= 5):
        raise ValueError("precision must be 1..5")
    if lat < -80.0 or lat > 84.0:
        # Polar fallback descriptor
        hemi = "N" if lat >= 0 else "S"
        return f"UPS{hemi} {abs(lat):.2f} {lon:.2f}"
    zone, band, easting, northing = latlon_to_utm(lat, lon)
    col_set = _MGRS_COL_SETS[(zone - 1) % 3]
    row_set = _MGRS_ROW_SETS[(zone - 1) % 2]
    col_idx = max(0, min(7, int(easting // 100000) - 1))
    row_idx = int(northing // 100000) % 20
    sq = col_set[col_idx] + row_set[row_idx]
    e_rem = int(easting) % 100000
    n_rem = int(northing) % 100000
    scale = 10 ** (5 - precision)
    e_str = str(e_rem // scale).zfill(precision)
    n_str = str(n_rem // scale).zfill(precision)
    return f"{zone:02d}{band} {sq} {e_str} {n_str}"


def polygon_centroid(polygon) -> tuple[float, float]:
    """Simple arithmetic centroid of a [(lat, lon), ...] polygon."""
    pts = list(polygon)
    if not pts:
        return 0.0, 0.0
    return sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts)
