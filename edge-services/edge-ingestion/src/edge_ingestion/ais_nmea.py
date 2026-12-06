"""AIS NMEA 0183 (!AIVDM/!AIVDO) decoder for position reports (types 1,2,3 and 18) + encoder (for simulators/tests)."""
from __future__ import annotations

from typing import Any, Dict, Optional


class AisDecodeError(ValueError):
    pass


def _checksum(body: str) -> str:
    c = 0
    for ch in body:
        c ^= ord(ch)
    return f"{c:02X}"


def _bits(payload: str) -> str:
    out = []
    for ch in payload:
        v = ord(ch) - 48
        if v > 40:
            v -= 8
        if not 0 <= v < 64:
            raise AisDecodeError("invalid payload character")
        out.append(f"{v:06b}")
    return "".join(out)


def _u(bits: str, a: int, n: int) -> int:
    return int(bits[a:a + n], 2)


def _s(bits: str, a: int, n: int) -> int:
    v = _u(bits, a, n)
    return v - (1 << n) if v & (1 << (n - 1)) else v


def decode_nmea(sentence: str) -> Optional[Dict[str, Any]]:
    """Return {'mmsi','lat','lon','sog_kn','cog','msg_type'} or None for unsupported/no-position messages.
    Raises AisDecodeError on bad checksum / malformed input."""
    s = sentence.strip()
    if not s.startswith(("!AIVDM", "!AIVDO")) or "*" not in s:
        raise AisDecodeError("not an AIVDM sentence")
    body, _, cs = s[1:].partition("*")
    if _checksum(body).upper() != cs[:2].upper():
        raise AisDecodeError("checksum mismatch")
    f = body.split(",")
    if len(f) < 7:
        raise AisDecodeError("too few fields")
    if f[1] != "1" or f[2] != "1":
        return None                                  # multi-sentence messages not needed for position types
    bits = _bits(f[5])
    mtype = _u(bits, 0, 6)
    if mtype in (1, 2, 3) and len(bits) >= 137:
        mmsi, sog, lon, lat, cog = _u(bits, 8, 30), _u(bits, 50, 10), _s(bits, 61, 28), _s(bits, 89, 27), _u(bits, 116, 12)
    elif mtype == 18 and len(bits) >= 133:
        mmsi, sog, lon, lat, cog = _u(bits, 8, 30), _u(bits, 46, 10), _s(bits, 57, 28), _s(bits, 85, 27), _u(bits, 112, 12)
    else:
        return None
    if lon == 0x6791AC0 or lat == 0x3412140 or abs(lon) > 108000000 or abs(lat) > 54000000:
        return None                                  # "position not available"
    return {"msg_type": mtype, "mmsi": f"{mmsi:09d}", "lat": lat / 600000.0, "lon": lon / 600000.0,
            "sog_kn": None if sog == 1023 else sog / 10.0, "cog": None if cog == 3600 else cog / 10.0}


def encode_position_report(mmsi: int, lat: float, lon: float, sog_kn: float = 0.0, cog: float = 0.0, channel: str = "A") -> str:
    """Build a type-1 !AIVDM sentence (used by the simulator and round-trip tests)."""
    def u(v, n): return format(int(v) & ((1 << n) - 1), f"0{n}b")
    bits = (u(1, 6) + u(0, 2) + u(mmsi, 30) + u(0, 4) + u(-128, 8) + u(round(sog_kn * 10), 10) + u(0, 1)
            + u(round(lon * 600000), 28) + u(round(lat * 600000), 27) + u(round(cog * 10), 12) + u(511, 9) + u(60, 6)
            + u(0, 2) + u(0, 3) + u(0, 1) + u(0, 19))
    bits += "0" * (-len(bits) % 6)
    payload = ""
    for i in range(0, len(bits), 6):
        v = int(bits[i:i + 6], 2)
        payload += chr(v + 48 + (8 if v > 39 else 0))
    body = f"AIVDM,1,1,,{channel},{payload},0"
    return f"!{body}*{_checksum(body)}"
