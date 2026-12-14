from __future__ import annotations

import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .keepout import inspect_all_keepout_zones
from .models import ComponentInfo, ProjectSnapshot
from .pdf_tools import compact_pdf_toc_index
from .value_parser import is_gnd_net, mil_to_mm, parse_capacitance_uf, parse_resistance_ohm

# Purely generic universal electronics pin-role patterns (ZERO chip-model hardcoding!)
POWER_PIN_RE = re.compile(
    r"^(?:V?IN(?:[_-][A-Z0-9]+|\d*)|V?OUT(?:[_-][A-Z0-9]+|\d*)|"
    r"(?:[A-Z0-9_]+_)?(?:VCC|VDD|AVDD|DVDD|PVDD|IOVDD|AVCC|PVCC|VIN|VOUT)[A-Z0-9_-]*|"
    r"IOVDD[A-Z0-9_-]*|AVCC[A-Z0-9_-]*|PVCC[A-Z0-9_-]*|VM\d*|VBB\d*|VPWR\d*|VCP\d*|"
    r"VBAT\d*|VBUS\d*|V3|VCL\d*|VREFH?\d*\+?|"
    r"\+?3V3|\+?5V|\+?1V8|\+?2V8|\+?3\.3V)$",
    re.I,
)
POWER_OUT_PIN_RE = re.compile(r"^(?:(?:VREG_)?(?:V?OUT\d*|SW\d*|LX\d*|PHASE\d*))$", re.I)
GND_PIN_RE = re.compile(
    r"^(?:(?:[A-Z0-9]+_)?(?:GND|VSS|AGND|DGND|PGND|AVSS|DVSS|VREFL)[A-Z0-9_-]*|EP|PAD)$",
    re.I,
)
NC_PIN_RE = re.compile(r"^(?:NC\d*|N/C|DNC)$", re.I)
RESET_ONLY_RE = re.compile(r"(?:^N?RST(?:[_-]?[NL])?#?$|^N?RESET(?:[_-]?[NL])?#?$|^RES$|^RUN$|^LRESET#?$|^PERSTB$)", re.I)
ENABLE_ONLY_RE = re.compile(
    r"(?:^EN(?:[_-]?[NL])?#?$|^CE(?:[_-]?[NL])?#?$|^SHDN(?:[_-]?[NL])?#?$|^ON/?OFF$|^ON_OFF$|^ONOFF$|"
    r"^N?SLEEP#?$|^STBY#?$|^MUTE#?$|^SD#?$)",
    re.I,
)
MCU_BOOT_PIN_RE = re.compile(r"(?:BOOT\d+$)", re.I)
RESET_BOOT_PIN_RE = re.compile(
    r"(?:^N?RST(?:[_-]?[NL])?#?$|^N?RESET(?:[_-]?[NL])?#?$|^RES$|^RUN$|^LRESET#?$|^PERSTB$|"
    r"^EN(?:[_-]?[NL])?#?$|^CE(?:[_-]?[NL])?#?$|^SHDN(?:[_-]?[NL])?#?$|^ON/?OFF$|^ON_OFF$|^ONOFF$|"
    r"^N?SLEEP#?$|^STBY#?$|^MUTE#?$|^SD#?$|"
    r"^N?FAULT#?$|BOOT\d+$)",
    re.I,
)
INTERNAL_CAP_PIN_RE = re.compile(
    r"^(?:VCAP(?:[_-]?\d+)?|TOCAP\d*|CEXT\d*|VREG_?CAP\d*|LDO_?CAP\d*|CBP\d*|BYP(?:ASS)?\d*)$",
    re.I,
)
REF_RES_PIN_RE = re.compile(r"^(?:EXRES\d*|RSET\d*|RBIAS\d*|IREF\d*|REXT\d*)$", re.I)
DCDC_FB_PIN_RE = re.compile(r"^(?:(?:VREG_)?(?:V?FB\d*|FEEDBACK\d*|COMP\d*))$", re.I)
DCDC_SW_PIN_RE = re.compile(r"^(?:(?:VREG_)?(?:SW\d*|LX\d*|PHASE\d*))$", re.I)
DCDC_BOOT_PIN_RE = re.compile(r"^(?:BST\d*|BOOT\d*)$", re.I)
DIFF_BUS_PIN_RE = re.compile(r"^(?:CAN_?H|CAN_?L|RS485_?[AB])$", re.I)
RS485_CTRL_PIN_RE = re.compile(r"^(?:RO|DI|DE|RE#?|/RE|nRE)$", re.I)
SIGNAL_OUT_PIN_RE = re.compile(r"(?:^\d*OUT\d*$|OUT\d*$|_OUT$)", re.I)
ANALOG_IN_PIN_RE = re.compile(r"(?:^\d*IN[+-]$|IN[+-]$)", re.I)
CLOCK_PIN_RE = re.compile(r"(?:OSC\d*_?(?:IN|OUT)|XTAL|XC?IN|XC?OUT|CLK)", re.I)


def _clean_pin_name(sname: str) -> str:
    """Normalize EasyEDA active-low tildes (~RE~ -> RE) and surrounding whitespace."""
    s = (sname or "").strip()
    if len(s) >= 2 and s.startswith("~") and s.endswith("~"):
        s = s[1:-1].strip()
    elif s.startswith("~"):
        s = s[1:].strip()
    return s


def _strip_pin_parens(sname: str) -> str:
    """Strip mechanical/alias parenthetical annotations like 'VOUT(TAB)' -> 'VOUT', 'PB2-BOOT1(PB2)' -> 'PB2-BOOT1'."""
    return re.sub(r"\([^)]*\)", "", _clean_pin_name(sname)).strip()


def _matches_pin_tokens(sname: str, pattern: re.Pattern[str], *, any_token: bool = False) -> bool:
    """Match pin names including parenthesized/hyphenated/slash-separated aliases."""
    raw = _clean_pin_name(sname)
    stripped = _strip_pin_parens(raw)
    if pattern.match(raw) or (stripped and pattern.match(stripped)):
        return True
    if any_token:
        tokens = [tok.strip() for tok in re.split(r"[/,\s()\-]+", raw) if tok.strip()]
        return any(pattern.match(tok) for tok in tokens)
    if "/" in stripped:
        tokens = [tok.strip() for tok in stripped.split("/") if tok.strip()]
        return bool(tokens) and all(pattern.match(tok) for tok in tokens)
    return False


@dataclass
class EngineeringBaselines:
    local_decoupling_max_mm: float = 5.0
    bulk_cap_max_mm: float = 10.0
    reset_cap_max_mm: float = 5.0
    hf_cap_max_uf: float = 0.11
    bulk_cap_min_uf: float = 0.47


def _is_power_rail_net(net: str) -> bool:
    n = (net or "").strip().upper()
    if not n or is_gnd_net(n):
        return False
    return bool(
        re.match(
            r"^(?:\+?V?\d+(?:\.\d+)?V[A-Z0-9_]*|\+?\d+V\d+[A-Z0-9_]*|P\d+(?:\.\d+)?V[A-Z0-9_]*|"
            r"VCC|VDD|VBUS|VIN|VOUT|VBAT|VREF|VSYS|SYS(?:_PWR|_V\w*)?|AVDD|DVDD|PVDD|"
            r"[A-Z0-9]+_(?:\+?\d+(?:\.\d+)?V\w*|\+?\d+V\d+\w*|VCC\w*|VDD\w*|AVDD\w*|DVDD\w*|PVDD\w*|VBUS\w*|VIN\w*|VOUT\w*|VBAT\w*))",
            n,
        )
    )


def get_net_2hop_subgraph(
    snapshot: ProjectSnapshot,
    net_name: str,
    exclude_designator: str | None = None,
    *,
    max_hop1: int = 12,
    max_hop2_peers: int = 10,
) -> dict[str, Any]:
    if not net_name:
        return {"net": "", "hop1": [], "hop2": {}}
    hop1: list[dict[str, Any]] = []
    secondary_nets: set[str] = set()
    secondary_power_rails: set[str] = set()

    for c in snapshot.components:
        if exclude_designator and c.designator == exclude_designator:
            continue
        mp = [pnum for pnum, p in c.pads.items() if p.net == net_name]
        if mp:
            # Keep other_nets compact (cap at 6 pins for large ICs so 1000-pin CPUs never blow up payloads)
            other_items = [(pnum, p.net) for pnum, p in c.pads.items() if pnum not in mp and p.net]
            other_nets = dict(other_items[:6])
            if len(other_items) > 6:
                other_nets["_truncated_other_pins"] = f"+{len(other_items) - 6} more"
            hop1.append({
                "designator": c.designator,
                "kind": c.kind,
                "value": c.value_raw,
                "mfr": c.manufacturer_part,
                "pads": {pnum: c.pads[pnum].symbol_name or pnum for pnum in mp[:6]},
                "other_nets": other_nets,
            })
            if len(c.pads) == 2:
                for p in c.pads.values():
                    if p.net and p.net != net_name and not is_gnd_net(p.net):
                        if _is_power_rail_net(p.net):
                            secondary_power_rails.add(p.net)
                        else:
                            secondary_nets.add(p.net)

    hop2: dict[str, Any] = {}
    for pnet in sorted(secondary_power_rails):
        hop2[pnet] = [{"rail_summary": f"Power rail '{pnet}' (global rail peers omitted to prevent payload bloat)"}]

    for snet in sorted(secondary_nets):
        peers = []
        for c in snapshot.components:
            mp = [pnum for pnum, p in c.pads.items() if p.net == snet]
            if mp:
                # Only include matching pads + up to 4 connected neighbor pads (never dump 1700-pin CPUs!)
                shown_pads = {pnum: f"{c.pads[pnum].symbol_name or pnum}={c.pads[pnum].net}" for pnum in mp[:4]}
                for pnum, p in c.pads.items():
                    if pnum not in shown_pads and p.net:
                        shown_pads[pnum] = f"{p.symbol_name or pnum}={p.net}"
                        if len(shown_pads) >= 6:
                            break
                peers.append({
                    "designator": c.designator,
                    "kind": c.kind,
                    "value": c.value_raw,
                    "all_nets": shown_pads,
                })
        if len(peers) > max_hop2_peers:
            hop2[snet] = peers[:max_hop2_peers] + [{"_truncated_peers": f"+{len(peers) - max_hop2_peers} more peers on '{snet}'"}]
        else:
            hop2[snet] = peers

    res: dict[str, Any] = {"net": net_name, "hop1": hop1[:max_hop1], "hop2": hop2}
    if len(hop1) > max_hop1:
        res["hop1_total"] = len(hop1)
    return res


def find_caps_to_gnd(
    snapshot: ProjectSnapshot,
    net_name: str,
    ref_x: float | None,
    ref_y: float | None,
    *,
    max_caps: int = 8,
    extra_gnd_nets: set[str] | None = None,
) -> list[dict[str, Any]]:
    if not net_name:
        return []
    gnd_extra = extra_gnd_nets or set()

    def _is_ref_gnd(n: str) -> bool:
        return is_gnd_net(n) or (n in gnd_extra)

    found: list[dict[str, Any]] = []
    for c in snapshot.components:
        if not c.is_capacitor or len(c.pads) != 2:
            continue
        p_vals = list(c.pads.values())
        n0, n1 = p_vals[0].net, p_vals[1].net
        mp = None
        if n0 == net_name and _is_ref_gnd(n1):
            mp = p_vals[0]
        elif n1 == net_name and _is_ref_gnd(n0):
            mp = p_vals[1]
        if mp:
            d_mm = None
            if ref_x is not None and ref_y is not None and mp.x_mil is not None and mp.y_mil is not None:
                d_mm = round(mil_to_mm(math.hypot(mp.x_mil - ref_x, mp.y_mil - ref_y)), 2)
            found.append({
                "designator": c.designator,
                "lcsc_part": c.lcsc_part,
                "value": c.value_raw,
                "cap_uf": parse_capacitance_uf(c.value_raw),
                "distance_mm": d_mm,
            })
    found.sort(key=lambda x: (x["distance_mm"] is None, x["distance_mm"] if x["distance_mm"] is not None else 1e9))
    return found[:max_caps]


def _find_resistors_between_nets(
    snapshot: ProjectSnapshot,
    net_a: str,
    net_b: str | None = None,
    *,
    to_gnd: bool = False,
    extra_gnd_nets: set[str] | None = None,
    ref_x: float | None = None,
    ref_y: float | None = None,
) -> list[dict[str, Any]]:
    """Find 2-pin resistors between net_a and either net_b or any GND net."""
    if not net_a:
        return []
    gnd_extra = {g.strip().upper() for g in (extra_gnd_nets or set()) if g and g.strip()}

    def _is_gnd(n: str) -> bool:
        return is_gnd_net(n) or (n.strip().upper() in gnd_extra)

    found: list[dict[str, Any]] = []
    for c in snapshot.components:
        if not c.is_resistor or len(c.pads) != 2:
            continue
        p_vals = list(c.pads.values())
        n0, n1 = p_vals[0].net, p_vals[1].net
        mp = None
        if to_gnd:
            if n0 == net_a and _is_gnd(n1):
                mp = p_vals[0]
            elif n1 == net_a and _is_gnd(n0):
                mp = p_vals[1]
        elif net_b:
            if n0 == net_a and n1 == net_b:
                mp = p_vals[0]
            elif n1 == net_a and n0 == net_b:
                mp = p_vals[1]
        if mp is not None:
            entry: dict[str, Any] = {
                "designator": c.designator,
                "value": c.value_raw,
                "resistance_ohm": parse_resistance_ohm(c.value_raw),
            }
            if ref_x is not None and ref_y is not None and mp.x_mil is not None and mp.y_mil is not None:
                entry["distance_mm"] = round(mil_to_mm(math.hypot(mp.x_mil - ref_x, mp.y_mil - ref_y)), 2)
            found.append(entry)
    return found


def _find_diff_termination_resistors(
    snapshot: ProjectSnapshot,
    pos_net: str,
    neg_net: str,
    *,
    max_hops: int = 3,
) -> list[dict[str, Any]]:
    """
    Find differential bus termination resistors (e.g. 120Ohm CAN/RS485) both directly between
    (pos_net, neg_net) AND across series industrial protection elements:
      - 4-pin common-mode chokes (IND/OTHER with 2 pads on the bus pair and 2 pads on the protected side)
      - 2-pin series protection (ferrite beads/inductors, PTCs/fuses, low-ohm <=50Ohm series resistors, jumpers)
      - Switchable termination (a resistor in series with a 2-pin jumper/header between the bus pair)
    """
    if not pos_net or not neg_net or pos_net == neg_net:
        return []

    def _is_non_bus_rail(n: str) -> bool:
        return (not n) or is_gnd_net(n) or _is_power_rail_net(n)

    def _is_series_pass_2pin(c: ComponentInfo) -> bool:
        if len(c.pads) != 2:
            return False
        if c.kind == "IND":
            return True
        if c.is_resistor:
            ohm = parse_resistance_ohm(c.value_raw)
            return ohm is not None and ohm <= 50.0
        # PTC / Fuse / Ferrite bead / 2-pin jumper/header
        des_u = c.designator.upper()
        meta = f"{c.manufacturer_part or ''} {c.value_raw or ''} {c.footprint_name or ''}".lower()
        if des_u.startswith(("F", "PTC", "FB", "JP", "J", "P")) or any(
            kw in meta for kw in ("ptc", "fuse", "ferrite", "bead", "jumper", "choke")
        ):
            return True
        return False

    results: list[dict[str, Any]] = []
    seen_res: set[str] = set()
    visited_pairs: set[frozenset[str]] = {frozenset((pos_net, neg_net))}
    frontier: list[tuple[str, str, list[str], int]] = [(pos_net, neg_net, [], 1)]

    while frontier:
        p_net, n_net, via_path, depth = frontier.pop(0)
        # 1. Direct resistors bridging current pair (p_net, n_net)
        for r in _find_resistors_between_nets(snapshot, p_net, n_net):
            if r["designator"] in seen_res:
                continue
            seen_res.add(r["designator"])
            r_out = dict(r)
            r_out["hop_depth"] = depth
            r_out["via_path"] = list(via_path)
            r_out["bridged_nets"] = [p_net, n_net]
            results.append(r_out)

        # 2. Switchable termination: 2-pin resistor (>=50Ohm) + 2-pin jumper/switch in series between (p_net, n_net)
        for c in snapshot.components:
            if not c.is_resistor or len(c.pads) != 2 or c.designator in seen_res:
                continue
            r_ohm_cand = parse_resistance_ohm(c.value_raw)
            if r_ohm_cand is not None and r_ohm_cand < 50.0:
                continue
            p_vals = list(c.pads.values())
            rn0, rn1 = p_vals[0].net, p_vals[1].net
            mid_net = None
            target_net = None
            if rn0 == p_net and not _is_non_bus_rail(rn1) and rn1 != n_net:
                mid_net, target_net = rn1, n_net
            elif rn1 == p_net and not _is_non_bus_rail(rn0) and rn0 != n_net:
                mid_net, target_net = rn0, n_net
            elif rn0 == n_net and not _is_non_bus_rail(rn1) and rn1 != p_net:
                mid_net, target_net = rn1, p_net
            elif rn1 == n_net and not _is_non_bus_rail(rn0) and rn0 != p_net:
                mid_net, target_net = rn0, p_net
            if mid_net and target_net:
                for sw in snapshot.components:
                    if sw.designator == c.designator or len(sw.pads) != 2:
                        continue
                    snets = {p.net for p in sw.pads.values()}
                    if snets == {mid_net, target_net} and (
                        sw.kind == "CONN" or sw.designator.upper().startswith(("J", "P", "JP", "SW", "S"))
                    ):
                        seen_res.add(c.designator)
                        results.append({
                            "designator": c.designator,
                            "value": c.value_raw,
                            "resistance_ohm": parse_resistance_ohm(c.value_raw),
                            "hop_depth": depth + 1,
                            "via_path": via_path + [f"{sw.designator}(JUMPER/SWITCH)"],
                            "bridged_nets": [p_net, n_net],
                            "switchable_termination": True,
                        })
                        break

        if depth >= max_hops:
            continue

        # 3. Penetrate 4-pin common-mode chokes bridging (p_net, n_net) -> protected pair (p2, n2)
        for c in snapshot.components:
            if len(c.pads) == 4 and c.kind in ("IND", "OTHER"):
                c_nets = [p.net for p in c.pads.values() if p.net]
                if p_net in c_nets and n_net in c_nets:
                    other_nets = sorted({n for n in c_nets if n not in (p_net, n_net) and not _is_non_bus_rail(n)})
                    if len(other_nets) == 2:
                        pair_key = frozenset(other_nets)
                        if pair_key not in visited_pairs:
                            visited_pairs.add(pair_key)
                            frontier.append((other_nets[0], other_nets[1], via_path + [f"{c.designator}({c.kind})"], depth + 1))

        # 4. Penetrate 2-pin series protection (ferrite/PTC/fuse/<=50Ohm series R) on p_net and n_net
        p_nexts: list[tuple[str, str]] = []
        n_nexts: list[tuple[str, str]] = []
        for c in snapshot.components:
            if not _is_series_pass_2pin(c):
                continue
            p_vals = list(c.pads.values())
            cn0, cn1 = p_vals[0].net, p_vals[1].net
            if cn0 == p_net and not _is_non_bus_rail(cn1) and cn1 != n_net:
                p_nexts.append((cn1, f"{c.designator}({c.kind})"))
            elif cn1 == p_net and not _is_non_bus_rail(cn0) and cn0 != n_net:
                p_nexts.append((cn0, f"{c.designator}({c.kind})"))
            if cn0 == n_net and not _is_non_bus_rail(cn1) and cn1 != p_net:
                n_nexts.append((cn1, f"{c.designator}({c.kind})"))
            elif cn1 == n_net and not _is_non_bus_rail(cn0) and cn0 != p_net:
                n_nexts.append((cn0, f"{c.designator}({c.kind})"))
        for pn2, pv in p_nexts:
            for nn2, nv in n_nexts:
                if pn2 != nn2:
                    pair_key = frozenset((pn2, nn2))
                    if pair_key not in visited_pairs:
                        visited_pairs.add(pair_key)
                        frontier.append((pn2, nn2, via_path + [f"{pv}/{nv}"], depth + 1))
        # Also allow asymmetric single-leg advance (e.g. one leg has a PTC/series resistor)
        for pn2, pv in p_nexts:
            pair_key = frozenset((pn2, n_net))
            if pair_key not in visited_pairs:
                visited_pairs.add(pair_key)
                frontier.append((pn2, n_net, via_path + [pv], depth + 1))
        for nn2, nv in n_nexts:
            pair_key = frozenset((p_net, nn2))
            if pair_key not in visited_pairs:
                visited_pairs.add(pair_key)
                frontier.append((p_net, nn2, via_path + [nv], depth + 1))

    return results


def discover_usb_typec_checks(snapshot: ProjectSnapshot) -> list[dict[str, Any]]:
    """
    Zero-hardcoding universal USB Type-C CC1/CC2 5.1kOhm pull-down verification for CONN components.
    Detects: shared CC1/CC2 short (breaks C-to-C cables), floating CC pins, and Rd resistance check (~5.1kOhm).
    """
    checks: list[dict[str, Any]] = []
    for c in snapshot.components:
        cc_map: dict[str, tuple[str, str]] = {}
        for pnum, pad in c.pads.items():
            sn = (pad.symbol_name or "").strip().upper()
            if sn in ("CC1", "CC2"):
                cc_map[sn] = (pnum, pad.net.strip())
        if not cc_map:
            continue
        cc1_pin, cc1_net = cc_map.get("CC1", ("", ""))
        cc2_pin, cc2_net = cc_map.get("CC2", ("", ""))
        cc1_res = _find_resistors_between_nets(snapshot, cc1_net, to_gnd=True) if cc1_net else []
        cc2_res = _find_resistors_between_nets(snapshot, cc2_net, to_gnd=True) if cc2_net else []

        def _has_5k1(rlist: list[dict[str, Any]]) -> bool:
            return any(r["resistance_ohm"] is not None and 4500.0 <= r["resistance_ohm"] <= 5600.0 for r in rlist)

        shorted = bool(cc1_net and cc2_net and cc1_net == cc2_net)
        if shorted:
            flag = "CC1_CC2_SHORTED_TOGETHER"
        elif not cc1_net or not cc2_net:
            flag = "FLOATING_CC_PIN"
        elif _has_5k1(cc1_res) and _has_5k1(cc2_res):
            flag = "VALID_DUAL_5K1_SINK"
        else:
            flag = "NON_5K1_OR_ACTIVE_PD_CC"

        checks.append({
            "task_id": f"{c.designator}_USB_TYPEC_CC",
            "category": "usb_typec_cc",
            "designator": c.designator,
            "manufacturer_part": c.manufacturer_part,
            "cc1": {"pin": cc1_pin, "net": cc1_net, "gnd_resistors": cc1_res, "net_2hop": get_net_2hop_subgraph(snapshot, cc1_net, exclude_designator=c.designator) if cc1_net else {}},
            "cc2": {"pin": cc2_pin, "net": cc2_net, "gnd_resistors": cc2_res, "net_2hop": get_net_2hop_subgraph(snapshot, cc2_net, exclude_designator=c.designator) if cc2_net else {}},
            "deterministic_cc_flag": flag,
        })
    return checks


def evaluate_power_cap_baseline(caps: list[dict[str, Any]], b: EngineeringBaselines) -> dict[str, Any]:
    """
    Parallel-cap-safe deterministic engineering layout baseline (explicitly separated from datasheet text!).
    Protects valid parallel decoupling: close HF cap (<=100nF within 5mm) + nearby bulk cap (<=10mm) -> WITHIN_BASELINE.
    """
    if not caps:
        return {
            "deterministic_layout_flag": "MISSING_CAP",
            "engineering_baseline_mm": b.local_decoupling_max_mm,
            "baseline_note": "No decoupling capacitor to GND found on this power rail.",
        }
    with_dist = [c for c in caps if c["distance_mm"] is not None]
    if not with_dist:
        return {
            "deterministic_layout_flag": "NO_COORDINATES",
            "engineering_baseline_mm": b.local_decoupling_max_mm,
            "baseline_note": "Capacitors found in netlist, but PCB coordinates are unavailable.",
        }
    nearest = with_dist[0]
    within_local = [c for c in with_dist if c["distance_mm"] <= b.local_decoupling_max_mm]
    if not within_local:
        return {
            "deterministic_layout_flag": "EXCEEDS_BASELINE",
            "engineering_baseline_mm": b.local_decoupling_max_mm,
            "nearest_mm": nearest["distance_mm"],
            "baseline_note": (
                f"Engineering PCB baseline (NOT a datasheet number): nearest cap {nearest['designator']} "
                f"is {nearest['distance_mm']}mm > {b.local_decoupling_max_mm}mm. Keep datasheet qualitative text separate."
            ),
        }

    hf_close = [c for c in within_local if c["cap_uf"] is not None and c["cap_uf"] <= b.hf_cap_max_uf]
    bulk_nearby = [
        c for c in with_dist
        if c["cap_uf"] is not None and c["cap_uf"] >= b.bulk_cap_min_uf and c["distance_mm"] <= b.bulk_cap_max_mm
    ]
    if hf_close and bulk_nearby:
        return {
            "deterministic_layout_flag": "WITHIN_BASELINE",
            "engineering_baseline_mm": b.local_decoupling_max_mm,
            "parallel_decoupling_ok": True,
            "baseline_note": (
                f"Parallel decoupling within engineering baseline: HF cap {hf_close[0]['designator']} ({hf_close[0]['value']}) "
                f"@ {hf_close[0]['distance_mm']}mm <= {b.local_decoupling_max_mm}mm + bulk cap {bulk_nearby[0]['designator']} "
                f"({bulk_nearby[0]['value']}) @ {bulk_nearby[0]['distance_mm']}mm <= {b.bulk_cap_max_mm}mm."
            ),
        }
    return {
        "deterministic_layout_flag": "WITHIN_BASELINE",
        "engineering_baseline_mm": b.local_decoupling_max_mm,
        "nearest_mm": nearest["distance_mm"],
        "baseline_note": f"Nearest cap {nearest['designator']} ({nearest['value']}) @ {nearest['distance_mm']}mm <= {b.local_decoupling_max_mm}mm.",
    }


def _find_downstream_ics_on_regulator_out(snapshot: ProjectSnapshot, ic: ComponentInfo) -> list[dict[str, Any]]:
    out_loads: list[dict[str, Any]] = []
    for pnum, pad in ic.pads.items():
        sname = (pad.symbol_name or "").strip()
        net = pad.net.strip()
        if POWER_OUT_PIN_RE.match(sname) and _is_power_rail_net(net):
            fed_ics = [
                f"{other.designator}({other.manufacturer_part or other.lcsc_part or ''})"
                for other in snapshot.components
                if other.designator != ic.designator and other.kind == "IC"
                and any(op.net == net for op in other.pads.values())
            ]
            if fed_ics:
                out_loads.append({"out_pin": f"Pin {pnum}({sname})", "rail": net, "downstream_ics": fed_ics})
    return out_loads


def discover_ic_tasks(
    snapshot: ProjectSnapshot, ic: ComponentInfo, baselines: EngineeringBaselines | None = None
) -> list[dict[str, Any]]:
    """Zero chip-model hardcoding discovery driven solely by universal symbol pin roles & 2-hop topology."""
    b = baselines or EngineeringBaselines()
    tasks: list[dict[str, Any]] = []
    floating_analog: list[str] = []

    # Detect generically whether this IC is a switching DC-DC regulator or RS485/CAN transceiver
    ic_sym_names = {_clean_pin_name(p.symbol_name or "").upper() for p in ic.pads.values() if p.symbol_name}
    ic_sym_stripped = {_strip_pin_parens(p.symbol_name or "").upper() for p in ic.pads.values() if p.symbol_name}
    is_switching_reg = any(DCDC_SW_PIN_RE.match(s) or DCDC_FB_PIN_RE.match(s) for s in ic_sym_stripped)
    is_rs485_ic = any(RS485_CTRL_PIN_RE.match(s) for s in ic_sym_names) and ({"A", "B"} <= ic_sym_names)
    # Include the IC's own GND pin net(s) (e.g. BAT_N on battery-protection ICs like DW01+G!)
    ic_gnd_nets = {
        p.net.strip()
        for p in ic.pads.values()
        if p.net.strip() and p.symbol_name and _matches_pin_tokens(p.symbol_name.strip(), GND_PIN_RE)
    }

    # Check differential industrial bus pair (CANH/CANL or RS485 A/B), penetrating chokes/PTCs/series R
    diff_pair_nets: dict[str, tuple[str, str]] = {}
    for pnum, pad in ic.pads.items():
        sn = _clean_pin_name(pad.symbol_name or "").upper()
        if sn in ("CANH", "CAN_H", "CANL", "CAN_L", "RS485_A", "RS485_B") or (is_rs485_ic and sn in ("A", "B")):
            diff_pair_nets[sn] = (pnum, pad.net.strip())
    for pos_k, neg_k, bus_label in (("CANH", "CANL", "CAN"), ("CAN_H", "CAN_L", "CAN"), ("RS485_A", "RS485_B", "RS485"), ("A", "B", "RS485")):
        if pos_k in diff_pair_nets and neg_k in diff_pair_nets:
            p_pos, n_pos = diff_pair_nets[pos_k]
            p_neg, n_neg = diff_pair_nets[neg_k]
            term_res = _find_diff_termination_resistors(snapshot, n_pos, n_neg) if (n_pos and n_neg) else []
            tasks.append({
                "task_id": f"{ic.designator}_{bus_label}_DIFF_BUS",
                "category": "industrial_bus_interface",
                "bus_type": bus_label,
                "pos_pin": f"Pin {p_pos}({pos_k})={n_pos}",
                "neg_pin": f"Pin {p_neg}({neg_k})={n_neg}",
                "termination_resistors_between_pair": term_res,
                "pos_2hop": get_net_2hop_subgraph(snapshot, n_pos, exclude_designator=ic.designator) if n_pos else {},
                "neg_2hop": get_net_2hop_subgraph(snapshot, n_neg, exclude_designator=ic.designator) if n_neg else {},
            })
            break

    # Active crystal oscillator pair (OSC_IN/OSC_OUT, XI/XO, XTAL1/XTAL2, XIN/XOUT)
    xtal_pin_map: dict[str, tuple[str, Any]] = {}
    for pnum, pad in ic.pads.items():
        s_clean = _strip_pin_parens(pad.symbol_name or "").upper()
        tokens = [tok for tok in re.split(r"[/,\s()\-]+", s_clean) if tok]
        for tok in tokens:
            if tok in ("OSC_IN", "OSC_OUT", "OSC32_IN", "OSC32_OUT", "XI", "XO", "XIN", "XOUT", "XTAL1", "XTAL2"):
                xtal_pin_map.setdefault(tok, (pnum, pad))
    for k_in, k_out, label in (
        ("OSC_IN", "OSC_OUT", "HSE_OSC"),
        ("OSC32_IN", "OSC32_OUT", "LSE_OSC32"),
        ("XI", "XO", "XTAL"),
        ("XIN", "XOUT", "XTAL"),
        ("XTAL1", "XTAL2", "XTAL"),
    ):
        if k_in in xtal_pin_map and k_out in xtal_pin_map:
            p_in, pad_in = xtal_pin_map[k_in]
            p_out, pad_out = xtal_pin_map[k_out]
            n_in, n_out = pad_in.net.strip(), pad_out.net.strip()
            if n_in and n_out:
                xtals = [
                    {"designator": c.designator, "part": c.manufacturer_part or c.value_raw}
                    for c in snapshot.components
                    if (c.kind == "XTAL" or c.designator.upper().startswith(("X", "Y")))
                    and {n_in, n_out}.issubset({op.net for op in c.pads.values()})
                ]
                caps_in = find_caps_to_gnd(snapshot, n_in, pad_in.x_mil, pad_in.y_mil, extra_gnd_nets=ic_gnd_nets)
                caps_out = find_caps_to_gnd(snapshot, n_out, pad_out.x_mil, pad_out.y_mil, extra_gnd_nets=ic_gnd_nets)
                fb_res = _find_resistors_between_nets(snapshot, n_in, n_out)
                tasks.append({
                    "task_id": f"{ic.designator}_{label}_XTAL_OSC",
                    "category": "crystal_oscillator",
                    "pin_in": f"Pin {p_in}({pad_in.symbol_name})={n_in}",
                    "pin_out": f"Pin {p_out}({pad_out.symbol_name})={n_out}",
                    "crystals_detected": xtals,
                    "load_caps_in": caps_in,
                    "load_caps_out": caps_out,
                    "parallel_feedback_resistors": fb_res,
                })

    for pnum, pad in ic.pads.items():
        sname = _clean_pin_name(pad.symbol_name or "")
        s_base = _strip_pin_parens(sname)
        net = pad.net.strip()
        if not sname or NC_PIN_RE.match(s_base) or _matches_pin_tokens(sname, GND_PIN_RE):
            continue

        # Internal LDO / core stabilization capacitor pins (e.g. STM32 VCAP_1/VCAP_2, W5500 TOCAP, BYP)
        if _matches_pin_tokens(sname, INTERNAL_CAP_PIN_RE):
            caps = find_caps_to_gnd(snapshot, net, pad.x_mil, pad.y_mil, extra_gnd_nets=ic_gnd_nets) if net else []
            tasks.append({
                "task_id": f"{ic.designator}_PIN{pnum}_{sname}_INTERNAL_CAP",
                "category": "internal_regulator_cap",
                "pin": pnum,
                "symbol": sname,
                "net": net,
                "caps_to_gnd": caps,
                "layout_baseline": (
                    {"deterministic_layout_flag": "FLOATING_INTERNAL_CAP_PIN", "baseline_note": f"Internal regulator cap pin {sname} is unconnected."}
                    if not net else evaluate_power_cap_baseline(caps, b)
                ),
            })
            continue

        # External precision bias/reference resistor pins (e.g. W5500 EXRES1, PHY RSET/RBIAS)
        if _matches_pin_tokens(sname, REF_RES_PIN_RE):
            ref_res = (
                _find_resistors_between_nets(
                    snapshot, net, to_gnd=True, extra_gnd_nets=ic_gnd_nets, ref_x=pad.x_mil, ref_y=pad.y_mil
                )
                if net else []
            )
            tasks.append({
                "task_id": f"{ic.designator}_PIN{pnum}_{sname}_REF_RESISTOR",
                "category": "external_reference_resistor",
                "pin": pnum,
                "symbol": sname,
                "net": net,
                "resistors_to_gnd": ref_res,
                "net_2hop": get_net_2hop_subgraph(snapshot, net, exclude_designator=ic.designator) if net else {"net": "", "hop1": [], "hop2": {}},
            })
            continue

        # DC-DC switching regulator specific universal roles (FB/FEEDBACK, SW/PHASE/OUTPUT, BST/BOOT)
        if is_switching_reg and DCDC_FB_PIN_RE.match(s_base) and net:
            tasks.append({
                "task_id": f"{ic.designator}_PIN{pnum}_{sname}_DCDC_FEEDBACK",
                "category": "dcdc_feedback",
                "pin": pnum,
                "symbol": sname,
                "net": net,
                "net_2hop": get_net_2hop_subgraph(snapshot, net, exclude_designator=ic.designator),
            })
            continue

        if is_switching_reg and (DCDC_SW_PIN_RE.match(s_base) or s_base.upper() == "OUTPUT") and net:
            tasks.append({
                "task_id": f"{ic.designator}_PIN{pnum}_{sname}_DCDC_SWITCH",
                "category": "dcdc_switch_node",
                "pin": pnum,
                "symbol": sname,
                "net": net,
                "net_2hop": get_net_2hop_subgraph(snapshot, net, exclude_designator=ic.designator),
            })
            continue

        if is_switching_reg and DCDC_BOOT_PIN_RE.match(s_base):
            tasks.append({
                "task_id": f"{ic.designator}_PIN{pnum}_{sname}_DCDC_BOOTSTRAP",
                "category": "dcdc_bootstrap",
                "pin": pnum,
                "symbol": sname,
                "net": net,
                "net_2hop": get_net_2hop_subgraph(snapshot, net, exclude_designator=ic.designator) if net else {"net": "", "hop1": [], "hop2": {}},
            })
            continue

        if _matches_pin_tokens(sname, POWER_PIN_RE):
            if not net:
                # Bare VREF (without '+') is often an optional reference OUTPUT (e.g. CAN transceiver VCC/2 Vref)
                is_bare_vref = s_base.upper() == "VREF"
                flag_name = "FLOATING_OPTIONAL_VREF" if is_bare_vref else "FLOATING_POWER_PIN"
                note_text = (
                    f"Reference pin {sname} is unconnected; check datasheet whether it is an optional VREF output (may float) or mandatory input."
                    if is_bare_vref
                    else f"Power pin {sname} has no net connected in the netlist."
                )
                tasks.append({
                    "task_id": f"{ic.designator}_PIN{pnum}_{sname}_POWER_FLOATING",
                    "category": "power_decoupling",
                    "pin": pnum,
                    "symbol": sname,
                    "net": "",
                    "floating_power_pin": not is_bare_vref,
                    "caps_to_gnd": [],
                    "layout_baseline": {
                        "deterministic_layout_flag": flag_name,
                        "baseline_note": note_text,
                    },
                })
                continue
            if not is_gnd_net(net) and net not in ic_gnd_nets:
                caps = find_caps_to_gnd(snapshot, net, pad.x_mil, pad.y_mil, extra_gnd_nets=ic_gnd_nets)
                if _is_power_rail_net(net) or caps:
                    tasks.append({
                        "task_id": f"{ic.designator}_PIN{pnum}_{sname}_DECOUPLING",
                        "category": "power_decoupling",
                        "pin": pnum,
                        "symbol": sname,
                        "net": net,
                        "caps_to_gnd": caps,
                        "layout_baseline": evaluate_power_cap_baseline(caps, b),
                    })
                    continue

        if _matches_pin_tokens(sname, RESET_BOOT_PIN_RE, any_token=True):
            tied_to_rail = bool(net and (_is_power_rail_net(net) or is_gnd_net(net) or net in ic_gnd_nets))
            # Only collect dedicated RC/reset caps when NOT tied directly to a global power/GND rail
            caps = find_caps_to_gnd(snapshot, net, pad.x_mil, pad.y_mil, extra_gnd_nets=ic_gnd_nets) if (net and not tied_to_rail) else []
            sub = (
                {"net": net, "rail_summary": f"Tied directly to rail '{net}' (global rail peers omitted)"}
                if tied_to_rail
                else (get_net_2hop_subgraph(snapshot, net, exclude_designator=ic.designator) if net else {"net": "", "hop1": [], "hop2": {}})
            )
            entry: dict[str, Any] = {
                "task_id": f"{ic.designator}_PIN{pnum}_{sname}_CTRL",
                "category": "control_reset_boot",
                "pin": pnum,
                "symbol": sname,
                "net": net,
                "caps_to_gnd": caps,
                "net_2hop": sub,
            }
            if tied_to_rail:
                entry["tied_to_power_rail"] = net
            if (_matches_pin_tokens(sname, RESET_ONLY_RE, any_token=True) or _matches_pin_tokens(sname, ENABLE_ONLY_RE, any_token=True)) and caps and caps[0]["distance_mm"] is not None:
                nearest = caps[0]
                if nearest["distance_mm"] > b.reset_cap_max_mm:
                    entry["layout_baseline"] = {
                        "deterministic_layout_flag": "EXCEEDS_BASELINE",
                        "engineering_baseline_mm": b.reset_cap_max_mm,
                        "nearest_mm": nearest["distance_mm"],
                        "baseline_note": (
                            f"Engineering PCB baseline (NOT a datasheet number): reset/RC cap {nearest['designator']} "
                            f"is {nearest['distance_mm']}mm > {b.reset_cap_max_mm}mm. Keep datasheet qualitative text separate."
                        ),
                    }
                else:
                    entry["layout_baseline"] = {
                        "deterministic_layout_flag": "WITHIN_BASELINE",
                        "engineering_baseline_mm": b.reset_cap_max_mm,
                        "nearest_mm": nearest["distance_mm"],
                    }
            if ENABLE_ONLY_RE.search(sname) and not net:
                downstream = _find_downstream_ics_on_regulator_out(snapshot, ic)
                if downstream:
                    entry["downstream_power_loads"] = downstream
                    entry["functional_warning"] = (
                        "Unconnected enable pin on a regulator feeding active downstream ICs; "
                        "verify in datasheet whether leaving EN open disables the regulator."
                    )
            tasks.append(entry)
            continue

        if SIGNAL_OUT_PIN_RE.search(sname) and not _is_power_rail_net(net) and not CLOCK_PIN_RE.search(sname):
            if net:
                tasks.append({
                    "task_id": f"{ic.designator}_PIN{pnum}_{sname}_OUTPUT_LOAD",
                    "category": "signal_output_topology",
                    "pin": pnum,
                    "symbol": sname,
                    "net": net,
                    "net_2hop": get_net_2hop_subgraph(snapshot, net, exclude_designator=ic.designator),
                })
            else:
                floating_analog.append(f"Pin {pnum}({sname})")
            continue

        if not net and ANALOG_IN_PIN_RE.search(sname):
            floating_analog.append(f"Pin {pnum}({sname})")

    if floating_analog:
        tasks.append({
            "task_id": f"{ic.designator}_FLOATING_UNUSED_PINS",
            "category": "floating_unused_pins",
            "pins": floating_analog,
        })

    return tasks


def discover_board(snapshot: ProjectSnapshot, baselines: EngineeringBaselines | None = None) -> dict[str, Any]:
    """Single-call deterministic whole-board discovery."""
    b = baselines or EngineeringBaselines()
    ics_overview = []
    for c in snapshot.components:
        if c.kind != "IC":
            continue
        tasks = discover_ic_tasks(snapshot, c, b)
        ics_overview.append({
            "designator": c.designator,
            "lcsc_part": c.lcsc_part,
            "manufacturer_part": c.manufacturer_part,
            "footprint": c.footprint_name,
            "pdf_id": c.pdf_id,
            "has_datasheet_url": bool(c.datasheet_url),
            "discovered_task_ids": [t["task_id"] for t in tasks],
        })
    compact_keepouts = []
    for kz in inspect_all_keepout_zones(snapshot):
        entry = dict(kz)
        for list_key in ("intruding_lines", "intruding_vias", "intruding_pours", "pads_in_region"):
            items = entry.get(list_key, [])
            if len(items) > 10:
                entry[f"{list_key}_total"] = len(items)
                entry[list_key] = items[:10]
        compact_keepouts.append(entry)

    return {
        "board_name": snapshot.project_name,
        "mode": snapshot.mode,
        "engineering_baselines_mm": {
            "local_decoupling_max_mm": b.local_decoupling_max_mm,
            "bulk_cap_max_mm": b.bulk_cap_max_mm,
            "reset_cap_max_mm": b.reset_cap_max_mm,
            "note": "Engineering baselines are tool-level layout thresholds and MUST NOT be misattributed to manufacturer datasheets.",
        },
        "ics": ics_overview,
        "usb_typec_checks": discover_usb_typec_checks(snapshot),
        "keepout_audits": compact_keepouts,
        "warnings": list(snapshot.warnings),
    }


def inspect_ic_context(
    snapshot: ProjectSnapshot,
    designators: list[str],
    pdf_dir: Path | None = None,
    baselines: EngineeringBaselines | None = None,
) -> dict[str, Any]:
    """Batched multi-IC context with deduplicated compact PDF TOC index (zero bulky page dumps)."""
    b = baselines or EngineeringBaselines()
    by_des = {c.designator.upper(): c for c in snapshot.components}
    ics_out = []
    pdf_indices: dict[str, dict[str, Any]] = {}

    for des in designators:
        ic = by_des.get(des.upper())
        if ic is None:
            ics_out.append({"designator": des, "error": "IC not found"})
            continue
        pid = ic.pdf_id
        if pid and pid not in pdf_indices and pdf_dir is not None:
            pdf_file = pdf_dir / f"{pid}.pdf"
            if pdf_file.exists():
                try:
                    pdf_indices[pid] = compact_pdf_toc_index(pdf_file, pid)
                except Exception as exc:
                    pdf_indices[pid] = {"pdf_id": pid, "error": str(exc)}
            else:
                pdf_indices[pid] = {
                    "pdf_id": pid,
                    "warning": "MISSING_PDF",
                    "note": f"Expected local PDF '{pid}.pdf' not found in pdf_dir; fetch it or mark findings UNKNOWN with pdf_id=null.",
                }
        ics_out.append({
            "designator": ic.designator,
            "lcsc_part": ic.lcsc_part,
            "manufacturer_part": ic.manufacturer_part,
            "footprint": ic.footprint_name,
            "pdf_id": pid,
            "pads": {k: {"sym": v.symbol_name, "net": v.net} for k, v in ic.pads.items()},
            "discovered_tasks": discover_ic_tasks(snapshot, ic, b),
        })
    return {"ics": ics_out, "deduplicated_pdf_toc_index": pdf_indices}


def diff_audit_snapshots(
    before_snapshot: ProjectSnapshot,
    after_snapshot: ProjectSnapshot,
    baselines: EngineeringBaselines | None = None,
) -> dict[str, Any]:
    """
    Millimeter-level deterministic before/after verification diff directly between two board snapshots
    (.eprj3 or .json): compares cap distances (delta_mm), layout baseline flags, floating EN rails,
    signal output 2-hop topologies, and physical keepout intrusion counts.
    """
    b = baselines or EngineeringBaselines()

    def _collect_tasks(snap: ProjectSnapshot) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for comp in snap.components:
            if comp.kind != "IC":
                continue
            for t in discover_ic_tasks(snap, comp, b):
                out[t["task_id"]] = t
        return out

    b_tasks = _collect_tasks(before_snapshot)
    a_tasks = _collect_tasks(after_snapshot)
    all_tids = sorted(set(b_tasks.keys()) | set(a_tasks.keys()))

    distance_deltas_mm: list[dict[str, Any]] = []
    resolved_flags: list[dict[str, Any]] = []
    regressed_flags: list[dict[str, Any]] = []
    remaining_flags: list[dict[str, Any]] = []
    en_pin_changes: list[dict[str, Any]] = []
    topology_changes: list[dict[str, Any]] = []

    bad_flags = {"EXCEEDS_BASELINE", "MISSING_CAP"}

    for tid in all_tids:
        bt = b_tasks.get(tid)
        at = a_tasks.get(tid)

        # 1. Millimeter-level distance & layout baseline comparison
        b_bl = (bt or {}).get("layout_baseline") or {}
        a_bl = (at or {}).get("layout_baseline") or {}
        b_flag = b_bl.get("deterministic_layout_flag")
        a_flag = a_bl.get("deterministic_layout_flag")

        b_caps = (bt or {}).get("caps_to_gnd") or []
        a_caps = (at or {}).get("caps_to_gnd") or []
        b_mm = b_caps[0]["distance_mm"] if b_caps and b_caps[0].get("distance_mm") is not None else None
        a_mm = a_caps[0]["distance_mm"] if a_caps and a_caps[0].get("distance_mm") is not None else None

        if b_flag is not None or a_flag is not None or b_mm != a_mm:
            delta_mm = round(a_mm - b_mm, 2) if (b_mm is not None and a_mm is not None) else None
            row = {
                "task_id": tid,
                "before_nearest_mm": b_mm,
                "after_nearest_mm": a_mm,
                "delta_mm": delta_mm,
                "before_flag": b_flag,
                "after_flag": a_flag,
            }
            if delta_mm is not None and abs(delta_mm) > 0.0 or b_flag != a_flag:
                distance_deltas_mm.append(row)
            if b_flag in bad_flags and a_flag == "WITHIN_BASELINE":
                resolved_flags.append(row)
            elif b_flag not in bad_flags and a_flag in bad_flags:
                regressed_flags.append(row)
            elif a_flag in bad_flags:
                remaining_flags.append(row)

        # 2. Floating EN pin with downstream power load changes
        if (bt and bt.get("category") == "control_reset_boot") or (at and at.get("category") == "control_reset_boot"):
            b_net = (bt or {}).get("net", "")
            a_net = (at or {}).get("net", "")
            b_warn = bool((bt or {}).get("downstream_power_loads"))
            a_warn = bool((at or {}).get("downstream_power_loads"))
            if b_net != a_net or b_warn != a_warn:
                change = {
                    "task_id": tid,
                    "before_net": b_net,
                    "after_net": a_net,
                    "before_floating_regulator_warning": b_warn,
                    "after_floating_regulator_warning": a_warn,
                }
                en_pin_changes.append(change)
                if b_warn and not a_warn:
                    resolved_flags.append({"task_id": tid, "before_flag": "FLOATING_EN_STARVES_LOADS", "after_flag": f"TIED_TO_{a_net}"})
                elif not b_warn and a_warn:
                    regressed_flags.append({"task_id": tid, "before_flag": f"TIED_TO_{b_net}", "after_flag": "FLOATING_EN_STARVES_LOADS"})
            elif a_warn:
                remaining_flags.append({"task_id": tid, "before_flag": "FLOATING_EN_STARVES_LOADS", "after_flag": "FLOATING_EN_STARVES_LOADS"})

        # 3. Signal output 1-hop / 2-hop topology changes (e.g., adding a pull-up resistor)
        if (bt and bt.get("category") == "signal_output_topology") or (at and at.get("category") == "signal_output_topology"):
            b_h1 = sorted(x["designator"] for x in ((bt or {}).get("net_2hop") or {}).get("hop1", []))
            a_h1 = sorted(x["designator"] for x in ((at or {}).get("net_2hop") or {}).get("hop1", []))
            if b_h1 != a_h1:
                topology_changes.append({
                    "task_id": tid,
                    "before_hop1_components": b_h1,
                    "after_hop1_components": a_h1,
                    "added": sorted(set(a_h1) - set(b_h1)),
                    "removed": sorted(set(b_h1) - set(a_h1)),
                })

    # 4. Physical keepout zone intrusion deltas
    b_kz = {z["zone_id"]: z for z in inspect_all_keepout_zones(before_snapshot)}
    a_kz = {z["zone_id"]: z for z in inspect_all_keepout_zones(after_snapshot)}
    keepout_deltas: list[dict[str, Any]] = []
    remaining_keepout_intrusions = 0

    for zid in sorted(set(b_kz.keys()) | set(a_kz.keys())):
        bz = b_kz.get(zid)
        az = a_kz.get(zid)
        b_cnt = (
            len(bz["intruding_lines"]) + len(bz["intruding_vias"]) + len(bz["intruding_pours"])
            if bz else 0
        )
        a_cnt = (
            len(az["intruding_lines"]) + len(az["intruding_vias"]) + len(az["intruding_pours"])
            if az else 0
        )
        remaining_keepout_intrusions += a_cnt
        entry = {
            "zone_id": zid,
            "before_intrusion_count": b_cnt,
            "after_intrusion_count": a_cnt,
            "delta_intrusions": a_cnt - b_cnt,
            "cleared": b_cnt > 0 and a_cnt == 0,
        }
        keepout_deltas.append(entry)
        if b_cnt > 0 and a_cnt == 0:
            resolved_flags.append({"task_id": f"KEEPOUT_{zid}", "before_flag": f"INTRUSIONS_{b_cnt}", "after_flag": "CLEAN"})
        elif b_cnt == 0 and a_cnt > 0:
            regressed_flags.append({"task_id": f"KEEPOUT_{zid}", "before_flag": "CLEAN", "after_flag": f"INTRUSIONS_{a_cnt}"})
        elif a_cnt > 0:
            remaining_flags.append({"task_id": f"KEEPOUT_{zid}", "before_flag": f"INTRUSIONS_{b_cnt}", "after_flag": f"INTRUSIONS_{a_cnt}"})

    return {
        "before_board": before_snapshot.project_name,
        "after_board": after_snapshot.project_name,
        "resolved_count": len(resolved_flags),
        "regressed_count": len(regressed_flags),
        "remaining_issue_count": len(remaining_flags),
        "all_baseline_issues_cleared": len(remaining_flags) == 0 and len(resolved_flags) > 0,
        "distance_deltas_mm": distance_deltas_mm,
        "en_pin_changes": en_pin_changes,
        "topology_changes": topology_changes,
        "keepout_deltas": keepout_deltas,
        "resolved_flags": resolved_flags,
        "regressed_flags": regressed_flags,
        "remaining_flags": remaining_flags,
    }
