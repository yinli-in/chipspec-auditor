from __future__ import annotations

import re

_CAP_RE = re.compile(
    r"(?P<val>\d+(?:\.\d+)?)\s*(?P<unit>p|n|u|µ|μ|m)?\s*f\b",
    re.IGNORECASE,
)

_RES_RE = re.compile(
    r"(?P<val>\d+(?:\.\d+)?)\s*(?P<unit>k|m|g|r)?\s*(?:ω|ohm|Ω)?\b",
    re.IGNORECASE,
)

_VOLT_RE = re.compile(r"(?P<val>\d+(?:\.\d+)?)\s*v\b", re.IGNORECASE)

_GND_EXACT = {"gnd", "agnd", "dgnd", "pgnd", "gnd_d", "gnd_a", "vss", "avss", "dvss", "0v"}


def parse_capacitance_uf(text: str | None) -> float | None:
    """Parse capacitor value strings like '100nF', '1uF', '4.7µF/25V', '10pF' into microfarads (uF)."""
    if not text:
        return None
    m = _CAP_RE.search(text.strip())
    if not m:
        return None
    val = float(m.group("val"))
    unit = (m.group("unit") or "").lower()
    if unit == "p":
        return val * 1e-6
    if unit == "n":
        return val * 1e-3
    if unit in ("u", "µ", "μ"):
        return val
    if unit == "m":
        return val * 1e3
    return val * 1e6  # bare F


def parse_resistance_ohm(text: str | None) -> float | None:
    """Parse resistor values like '10k', '5.1kΩ', '4.7K', '100R', '22MΩ', '0Ω' into ohms."""
    if not text:
        return None
    s = text.strip()
    # Handle European notation like 4K7, 5R1, 1M2
    eu = re.fullmatch(r"(\d+)([rRkKmM])(\d+)(?:Ω|ω|ohm)?", s)
    if eu:
        val = float(f"{eu.group(1)}.{eu.group(3)}")
        u = eu.group(2).lower()
        return val * (1e3 if u == "k" else 1e6 if u == "m" else 1.0)

    # Require either explicit unit or ohm symbol so arbitrary numbers don't falsely parse
    m = re.search(r"(\d+(?:\.\d+)?)\s*([kKmMgGrR])?\s*(Ω|ω|ohm)?", s)
    if not m:
        return None
    val = float(m.group(1))
    unit = (m.group(2) or "").lower()
    ohm = m.group(3)
    if not unit and not ohm:
        return None
    if unit == "k":
        return val * 1e3
    if unit == "m":
        return val * 1e6
    if unit == "g":
        return val * 1e9
    return val


def parse_voltage_v(text: str | None) -> float | None:
    """Parse voltage hints like '5V', '+3V3', '3.3V', '25V' into volts."""
    if not text:
        return None
    s = text.strip()
    # Handle +3V3 / 3V3 / 1V8 notation
    v_mid = re.search(r"(?:^|[^0-9])(\d+)[vV](\d+)(?:$|[^0-9])", s)
    if v_mid:
        return float(f"{v_mid.group(1)}.{v_mid.group(2)}")
    m = _VOLT_RE.search(s)
    if m:
        return float(m.group("val"))
    return None


def is_gnd_net(net_name: str | None) -> bool:
    if not net_name:
        return False
    n = net_name.strip().lower()
    if n in _GND_EXACT:
        return True
    return n.startswith(("gnd", "pgnd", "agnd", "dgnd")) or n.endswith("_gnd")


def mil_to_mm(mil: float) -> float:
    return mil * 0.0254
