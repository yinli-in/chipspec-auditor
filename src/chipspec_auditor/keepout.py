from __future__ import annotations

from typing import Any

from .models import KeepoutZone, ProjectSnapshot


def _seg_intersects_rect(
    x1: float, y1: float, x2: float, y2: float,
    rx1: float, ry1: float, rx2: float, ry2: float,
) -> bool:
    if max(x1, x2) < rx1 or min(x1, x2) > rx2 or max(y1, y2) < ry1 or min(y1, y2) > ry2:
        return False
    dx, dy = x2 - x1, y2 - y1
    p = [-dx, dx, -dy, dy]
    q = [x1 - rx1, rx2 - x1, y1 - ry1, ry2 - y1]
    u1, u2 = 0.0, 1.0
    for pi, qi in zip(p, q):
        if abs(pi) < 1e-12:
            if qi < 0:
                return False
        else:
            t = qi / pi
            if pi < 0:
                u1 = max(u1, t)
            else:
                u2 = min(u2, t)
    return u1 <= u2


def _rect_overlaps(
    ax1: float, ay1: float, ax2: float, ay2: float,
    bx1: float, by1: float, bx2: float, by2: float,
) -> bool:
    return not (ax2 < bx1 or ax1 > bx2 or ay2 < by1 or ay1 > by2)


# EasyEDA Pro layer 12 = Multi-Layer (applies across all copper layers: Top=1, Bottom=2, Inner=15..46)
MULTI_LAYER_ID = 12


def _layer_matches(item_layer: int | None, target_layers: set[int]) -> bool:
    if item_layer is None:
        return False
    if MULTI_LAYER_ID in target_layers:
        return item_layer in (1, 2, MULTI_LAYER_ID) or (15 <= item_layer <= 46)
    return item_layer in target_layers


def inspect_region_keepout(
    snapshot: ProjectSnapshot,
    x1_mil: float,
    y1_mil: float,
    x2_mil: float,
    y2_mil: float,
    layers: list[int],
    zone_id: str = "custom_region",
    description: str = "",
    prohibit_types: list[str] | None = None,
) -> dict[str, Any]:
    """
    Zero-hallucination physical scan of traces, vias, copper pours, and component pads inside a PCB keepout region.
    Automatically expands EasyEDA Multi-Layer (layer=12) across all copper layers and respects `prohibit_types`
    when specified (so copper-only keepouts do not falsely flag traces/vias, and multi-layer antenna keepouts are never missed).
    """
    rx1, rx2 = min(x1_mil, x2_mil), max(x1_mil, x2_mil)
    ry1, ry2 = min(y1_mil, y2_mil), max(y1_mil, y2_mil)
    layer_set = set(layers)
    ptypes = {str(p).upper() for p in (prohibit_types or []) if str(p).strip()}

    check_traces = (not ptypes) or bool(ptypes & {"TRACK", "TRACE", "ROUTING", "LINE", "ALL"})
    check_vias = (not ptypes) or bool(ptypes & {"VIA", "TRACK", "ROUTING", "ALL"})
    check_pours = (not ptypes) or bool(ptypes & {"COPPER", "POUR", "FILL", "PLANE", "ALL"})

    intruding_lines = [
        {
            "id": t.trace_id,
            "net": t.net,
            "layer": t.layer,
            "start_mil": [t.start_x_mil, t.start_y_mil],
            "end_mil": [t.end_x_mil, t.end_y_mil],
            "width_mil": t.width_mil,
        }
        for t in snapshot.traces
        if check_traces
        and _layer_matches(t.layer, layer_set)
        and _seg_intersects_rect(t.start_x_mil, t.start_y_mil, t.end_x_mil, t.end_y_mil, rx1, ry1, rx2, ry2)
    ]

    intruding_vias = [
        {
            "id": v.via_id,
            "net": v.net,
            "center_mil": [v.center_x_mil, v.center_y_mil],
            "via_diameter_mil": v.via_diameter_mil,
        }
        for v in snapshot.vias
        if check_vias
        and (rx1 - v.via_diameter_mil / 2.0 <= v.center_x_mil <= rx2 + v.via_diameter_mil / 2.0)
        and (ry1 - v.via_diameter_mil / 2.0 <= v.center_y_mil <= ry2 + v.via_diameter_mil / 2.0)
    ]

    zone_area = max((rx2 - rx1) * (ry2 - ry1), 1.0)
    intruding_pours = []
    if check_pours:
        for pr in snapshot.pours:
            if _layer_matches(pr.layer, layer_set) and _rect_overlaps(pr.x1_mil, pr.y1_mil, pr.x2_mil, pr.y2_mil, rx1, ry1, rx2, ry2):
                pour_area = max((pr.x2_mil - pr.x1_mil) * (pr.y2_mil - pr.y1_mil), 1.0)
                is_board_outline = (snapshot.mode != "json_snapshot") and (pour_area > zone_area * 4.0)
                intruding_pours.append({
                    "id": pr.pour_id,
                    "net": pr.net,
                    "layer": pr.layer,
                    "bbox_mil": [pr.x1_mil, pr.y1_mil, pr.x2_mil, pr.y2_mil],
                    "is_outer_pour_boundary_only": is_board_outline,
                })

    pads_in_region = []
    for c in snapshot.components:
        for pnum, pad in c.pads.items():
            if pad.x_mil is None or pad.y_mil is None:
                continue
            if _layer_matches(pad.layer, layer_set) and (rx1 <= pad.x_mil <= rx2) and (ry1 <= pad.y_mil <= ry2):
                pads_in_region.append({
                    "designator": c.designator,
                    "kind": c.kind,
                    "pad": pnum,
                    "net": pad.net,
                    "pos_mil": [pad.x_mil, pad.y_mil],
                })

    has_hard_intrusion = bool(
        intruding_lines
        or intruding_vias
        or any(not p.get("is_outer_pour_boundary_only") for p in intruding_pours)
    )
    return {
        "zone_id": zone_id,
        "description": description,
        "layers": sorted(layer_set),
        "multi_layer_expanded": MULTI_LAYER_ID in layer_set,
        "prohibit_types": sorted(ptypes),
        "region_mil": [rx1, ry1, rx2, ry2],
        "has_hard_intrusion": has_hard_intrusion,
        "intruding_lines": intruding_lines,
        "intruding_vias": intruding_vias,
        "intruding_pours": intruding_pours,
        "pads_in_region": pads_in_region,
    }


def inspect_all_keepout_zones(snapshot: ProjectSnapshot) -> list[dict[str, Any]]:
    return [
        inspect_region_keepout(
            snapshot, z.x1_mil, z.y1_mil, z.x2_mil, z.y2_mil, [z.layer],
            zone_id=z.zone_id, description=z.description, prohibit_types=z.prohibit_types,
        )
        for z in snapshot.keepout_zones
    ]


def diff_audit_reports(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    """Compute a deterministic before/after verification diff showing resolved FAILs, regressions, and status transitions."""
    b_items = {f["task_id"]: f for f in before.get("findings", []) if "task_id" in f}
    a_items = {f["task_id"]: f for f in after.get("findings", []) if "task_id" in f}
    all_ids = sorted(set(b_items.keys()) | set(a_items.keys()))

    resolved: list[dict[str, Any]] = []
    regressed: list[dict[str, Any]] = []
    unchanged_fail: list[str] = []
    transitions: list[dict[str, Any]] = []

    for tid in all_ids:
        bf = b_items.get(tid)
        af = a_items.get(tid)
        bs = bf.get("status") if bf else None
        as_ = af.get("status") if af else None
        if bs != as_:
            entry = {
                "task_id": tid,
                "before_status": bs,
                "after_status": as_,
                "before_evidence": bf.get("tool_evidence") if bf else None,
                "after_evidence": af.get("tool_evidence") if af else None,
            }
            transitions.append(entry)
            if bs == "FAIL" and as_ == "PASS":
                resolved.append(entry)
            elif bs != "FAIL" and as_ == "FAIL":
                regressed.append(entry)
        elif bs == "FAIL":
            unchanged_fail.append(tid)

    before_fails = sum(1 for f in b_items.values() if f.get("status") == "FAIL")
    after_fails = sum(1 for f in a_items.values() if f.get("status") == "FAIL")
    return {
        "before_fail_count": before_fails,
        "after_fail_count": after_fails,
        "delta_fails": after_fails - before_fails,
        "all_fails_cleared": after_fails == 0 and before_fails > 0,
        "resolved": resolved,
        "regressed": regressed,
        "remaining_fails": unchanged_fail,
        "transitions": transitions,
    }
