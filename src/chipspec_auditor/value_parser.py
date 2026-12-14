from __future__ import annotations

import re
import unicodedata

_DNP_TOKEN_RE = re.compile(
    r"(?:^|[\s(/,_\-\[\]])(?:DNP|DNI|NM|NC|DNS|NO[\s_-]?STUFF|DO[\s_-]?NOT[\s_-]?(?:POPULATE|MOUNT|INSTALL)|"
    r"NOT[\s_-]?(?:MOUNTED|POPULATED|INSTALLED)|UNPOPULATED)(?:$|[\s)/,_\-\[\]])|"
    r"(?:空贴|不焊|不贴|未贴|预留不焊|贴片不焊)",
    re.IGNORECASE,
)

# European capacitor notation: 2u2, 4n7, 2p2, 10u5 (including trailing suffix like /16V)
_CAP_EU_RE = re.compile(
    r"(?:^|[\s(/,])(?P<int>\d+)(?P<unit>p|n|u|µ|μ)(?P<frac>\d+)(?:f)?(?=$|[\s)/,%±])",
    re.IGNORECASE,
)
# Standard capacitor notation with optional trailing 'F' (e.g. 100nF, 100n, 10μF/16V/X7R/0603, 0.1u)
_CAP_STD_RE = re.compile(
    r"(?:^|[\s(/,])(?P<val>\d+(?:\.\d+)?)\s*(?:(?P<unit>p|n|u|µ|μ|m)\s*f|(?P<unit_nof>p|n|u|µ|μ))(?=$|[\s)/,%±])",
    re.IGNORECASE,
)
# Bare Farad (e.g. 1F supercap)
_CAP_BARE_F_RE = re.compile(r"(?:^|[\s(/,])(?P<val>\d+(?:\.\d+)?)\s*f(?=$|[\s)/,%±])", re.IGNORECASE)
# 3-digit EIA ceramic capacitor code with unambiguous nF/uF multiplier 2..6
# (e.g. 104 -> 0.1uF, 105 -> 1uF, 106 -> 10uF, 472 -> 4.7nF, 103 -> 10nF; excludes ambiguous 100/220)
_CAP_EIA3_RE = re.compile(r"^(?P<sig>[1-9]\d)(?P<mult>[2-6])$")

# European resistor notation: 4K7, 5R1, 1M2, 4K7/1%, 0R5
_RES_EU_RE = re.compile(
    r"(?:^|[\s(/,])(?P<int>\d+)(?P<unit>[rRkKmMgG])(?P<frac>\d+)(?:Ω|ω|ohm)?(?=$|[\s)/,%±])"
)
# Standard resistor notation (case-sensitive on m vs M so 10mΩ = 0.01Ω milliohm while 10MΩ = 10e6Ω Megaohm!)
_RES_STD_RE = re.compile(
    r"(?:^|[\s(/,])(?P<val>\d+(?:\.\d+)?)\s*(?P<unit>[kKmMgGrR])?\s*(?P<ohm>Ω|ω|ohm)?(?=$|[\s)/,%±])"
)

_VOLT_RE = re.compile(r"(?P<val>\d+(?:\.\d+)?)\s*v\b", re.IGNORECASE)

_GND_EXACT = {"gnd", "agnd", "dgnd", "pgnd", "gnd_d", "gnd_a", "vss", "avss", "dvss", "0v"}


def _norm_text(text: str | None) -> str:
    if not text:
        return ""
    return unicodedata.normalize("NFKC", str(text)).strip()


def is_dnp_text(text: str | None) -> bool:
    """Detect Do-Not-Populate / NC / NM / 空贴 / 不焊 markers in a component value or name string."""
    s = _norm_text(text)
    if not s:
        return False
    return bool(_DNP_TOKEN_RE.search(s))


def parse_capacitance_uf(text: str | None) -> float | None:
    """
    Parse capacitor values into microfarads (uF):
    supports '100nF', '100n', '2u2', '4n7', '2p2', '10μF/16V/X7R/0603', fullwidth '１００ｎＦ', and 3-digit EIA codes ('104', '105', '472').
    """
    s = _norm_text(text)
    if not s:
        return None

    # 1. European notation (2u2, 4n7, 2p2)
    eu = _CAP_EU_RE.search(s)
    if eu:
        val = float(f"{eu.group('int')}.{eu.group('frac')}")
        u = eu.group("unit").lower()
        if u == "p":
            return round(val * 1e-6, 12)
        if u == "n":
            return round(val * 1e-3, 12)
        return val  # u / µ / μ

    # 2. Standard notation with or without trailing 'F' (100nF, 100n, 10μF/16V/X7R/0603)
    m = _CAP_STD_RE.search(s)
    if m:
        val = float(m.group("val"))
        unit = (m.group("unit") or m.group("unit_nof") or "").lower()
        if unit == "p":
            return round(val * 1e-6, 12)
        if unit == "n":
            return round(val * 1e-3, 12)
        if unit in ("u", "µ", "μ"):
            return val
        if unit == "m":
            return val * 1e3

    # 3. Bare Farad (1F)
    mf = _CAP_BARE_F_RE.search(s)
    if mf:
        return float(mf.group("val")) * 1e6

    # 4. Standalone 3-digit EIA ceramic cap code (e.g. 104 -> 10*10^4 pF = 0.1uF)
    eia = _CAP_EIA3_RE.fullmatch(s)
    if eia:
        pf = int(eia.group("sig")) * (10 ** int(eia.group("mult")))
        return round(pf * 1e-6, 12)

    return None


def parse_resistance_ohm(text: str | None) -> float | None:
    """
    Parse resistor values into ohms:
    supports '0R', '0Ω', '4K7', '4K7/1%', '5R1', '0.10R 1%', '10mΩ' (milliohm), '10MΩ' (Megaohm),
    and '10kΩ ±1%'. Bare unitless numbers like '100' return None to avoid guessing between literal ohms and EIA codes.
    """
    s = _norm_text(text)
    if not s:
        return None

    # 1. European notation (4K7, 5R1, 1M2, 0R5, including with tolerance/package suffixes)
    eu = _RES_EU_RE.search(s)
    if eu:
        val = float(f"{eu.group('int')}.{eu.group('frac')}")
        u = eu.group("unit")
        if u in ("k", "K"):
            return val * 1e3
        if u == "M":
            return val * 1e6
        if u == "m":
            return round(val * 1e-3, 9)
        if u in ("g", "G"):
            return val * 1e9
        return val  # r / R

    # 2. Standard notation (distinguish lowercase 'm' milliohm vs uppercase 'M' Megaohm!)
    for m in _RES_STD_RE.finditer(s):
        val = float(m.group("val"))
        unit = m.group("unit") or ""
        ohm = m.group("ohm") or ""
        if not unit and not ohm:
            continue
        if unit in ("k", "K"):
            return val * 1e3
        if unit == "M":
            return val * 1e6
        if unit == "m":
            return round(val * 1e-3, 9)
        if unit in ("g", "G"):
            return val * 1e9
        return val  # R / r / bare Ω

    return None


def parse_voltage_v(text: str | None) -> float | None:
    """Parse voltage hints like '5V', '+3V3', '3.3V', '25V' into volts."""
    s = _norm_text(text)
    if not s:
        return None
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
