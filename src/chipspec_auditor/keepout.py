from __future__ import annotations

import math
from typing import Any

from .models import KeepoutZone, ProjectSnapshot


def _point_to_seg_dist(px: float, py: float, x1: float, y1: float, x2: float, y2: float) -> float:
    dx, dy = x2 - x1, y2 - y1
    len_sq = dx * dx + dy * dy
    if len_sq < 1e-12:
        return math.hypot(px - x1, py - y1)
    t = max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / len_sq))
    return math.hypot(px - (x1 + t * dx), py - (y1 + t * dy))


def _point_in_polygon(px: float, py: float, poly: list[tuple[float, float]]) -> bool:
    """Exact ray-casting point-in-polygon test supporting arbitrary concave / L-shaped polygons."""
    inside = False
    n = len(poly)
    if n < 3:
        return False
    x1, y1 = poly[-1]
    for x2, y2 in poly:
        # Check on-edge boundary first
        if _point_to_seg_dist(px, py, x1, y1, x2, y2) <= 1e-9:
            return True
        if (y1 > py) != (y2 > py):
            x_int = x1 + (py - y1) * (x2 - x1) / (y2 - y1)
            if px < x_int:
                inside = not inside
        x1, y1 = x2, y2
    return inside


def _segments_intersect(
    ax: float, ay: float, bx: float, by: float,
    cx: float, cy: float, dx: float, dy: float,
) -> bool:
    def _orient(px: float, py: float, qx: float, qy: float, rx: float, ry: float) -> float:
        return (qx - px) * (ry - py) - (qy - py) * (rx - px)

    def _on_seg(px: float, py: float, qx: float, qy: float, rx: float, ry: float) -> bool:
        return min(px, rx) - 1e-9 <= qx <= max(px, rx) + 1e-9 and min(py, ry) - 1e-9 <= qy <= max(py, ry) + 1e-9

    o1 = _orient(ax, ay, bx, by, cx, cy)
    o2 = _orient(ax, ay, bx, by, dx, dy)
    o3 = _orient(cx, cy, dx, dy, ax, ay)
    o4 = _orient(cx, cy, dx, dy, bx, by)

    if (o1 > 1e-12 and o2 < -1e-12 or o1 < -1e-12 and o2 > 1e-12) and (
        o3 > 1e-12 and o4 < -1e-12 or o3 < -1e-12 and o4 > 1e-12
    ):
        return True
    if abs(o1) <= 1e-12 and _on_seg(ax, ay, cx, cy, bx, by):
        return True
    if abs(o2) <= 1e-12 and _on_seg(ax, ay, dx, dy, bx, by):
        return True
    if abs(o3) <= 1e-12 and _on_seg(cx, cy, ax, ay, dx, dy):
        return True
    if abs(o4) <= 1e-12 and _on_seg(cx, cy, bx, by, dx, dy):
        return True
    return False


def _seg_to_seg_dist(
    ax: float, ay: float, bx: float, by: float,
    cx: float, cy: float, dx: float, dy: float,
) -> float:
    if _segments_intersect(ax, ay, bx, by, cx, cy, dx, dy):
        return 0.0
    return min(
        _point_to_seg_dist(ax, ay, cx, cy, dx, dy),
        _point_to_seg_dist(bx, by, cx, cy, dx, dy),
        _point_to_seg_dist(cx, cy, ax, ay, bx, by),
        _point_to_seg_dist(dx, dy, ax, ay, bx, by),
    )


def _point_to_poly_dist(px: float, py: float, poly: list[tuple[float, float]]) -> float:
    if _point_in_polygon(px, py, poly):
        return 0.0
    best = float("inf")
    x1, y1 = poly[-1]
    for x2, y2 in poly:
        best = min(best, _point_to_seg_dist(px, py, x1, y1, x2, y2))
        x1, y1 = x2, y2
    return best


def _seg_intersects_polygon(
    x1: float, y1: float, x2: float, y2: float, poly: list[tuple[float, float]], pad_margin: float = 0.0
) -> bool:
    if _point_in_polygon(x1, y1, poly) or _point_in_polygon(x2, y2, poly):
        return True
    px1, py1 = poly[-1]
    for px2, py2 in poly:
        if _seg_to_seg_dist(x1, y1, x2, y2, px1, py1, px2, py2) <= pad_margin:
            return True
        px1, py1 = px2, py2
    return False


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


def _build_spatial_index(snapshot: ProjectSnapshot, cell_mil: float = 250.0) -> dict[str, Any]:
    """Build a lightweight 2D spatial grid index for fast O(1)-average keepout zone queries on 100k+ trace boards."""
    inv = 1.0 / cell_mil
    trace_grid: dict[tuple[int, int], list[int]] = {}
    for idx, t in enumerate(snapshot.traces):
        hw = max(t.width_mil, 0.0) * 0.5
        tx1 = (t.start_x_mil if t.start_x_mil <= t.end_x_mil else t.end_x_mil) - hw
        tx2 = (t.end_x_mil if t.start_x_mil <= t.end_x_mil else t.start_x_mil) + hw
        ty1 = (t.start_y_mil if t.start_y_mil <= t.end_y_mil else t.end_y_mil) - hw
        ty2 = (t.end_y_mil if t.start_y_mil <= t.end_y_mil else t.start_y_mil) + hw
        gx1, gx2 = int(math.floor(tx1 * inv)), int(math.floor(tx2 * inv))
        gy1, gy2 = int(math.floor(ty1 * inv)), int(math.floor(ty2 * inv))
        if (gx2 - gx1 + 1) * (gy2 - gy1 + 1) <= 64:
            for gx in range(gx1, gx2 + 1):
                for gy in range(gy1, gy2 + 1):
                    trace_grid.setdefault((gx, gy), []).append(idx)
        else:
            trace_grid.setdefault((-999999, -999999), []).append(idx)

    via_grid: dict[tuple[int, int], list[int]] = {}
    for idx, v in enumerate(snapshot.vias):
        vr = max(v.via_diameter_mil, 0.0) * 0.5
        gx1, gx2 = int(math.floor((v.center_x_mil - vr) * inv)), int(math.floor((v.center_x_mil + vr) * inv))
        gy1, gy2 = int(math.floor((v.center_y_mil - vr) * inv)), int(math.floor((v.center_y_mil + vr) * inv))
        for gx in range(gx1, gx2 + 1):
            for gy in range(gy1, gy2 + 1):
                via_grid.setdefault((gx, gy), []).append(idx)

    pad_grid: dict[tuple[int, int], list[tuple[Any, str, Any]]] = {}
    for c in snapshot.components:
        for pnum, pad in c.pads.items():
            if pad.x_mil is None or pad.y_mil is None:
                continue
            gx, gy = int(math.floor(pad.x_mil * inv)), int(math.floor(pad.y_mil * inv))
            pad_grid.setdefault((gx, gy), []).append((c, pnum, pad))

    return {
        "inv": inv,
        "trace_grid": trace_grid,
        "via_grid": via_grid,
        "pad_grid": pad_grid,
    }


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
    circle_center_mil: tuple[float, float] | None = None,
    circle_radius_mil: float | None = None,
    polygon_mil: list[tuple[float, float]] | None = None,
    _spatial_index: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    Zero-hallucination physical scan of traces, vias, copper pours, and component pads inside a PCB keepout region.
    Automatically expands EasyEDA Multi-Layer (layer=12) across all copper layers, supports exact circular
    and arbitrary concave/L-shaped polygon PROHIBIT geometry (preventing AABB notch/corner false positives),
    and respects `prohibit_types`.
    """
    rx1, rx2 = min(x1_mil, x2_mil), max(x1_mil, x2_mil)
    ry1, ry2 = min(y1_mil, y2_mil), max(y1_mil, y2_mil)
    layer_set = set(layers)
    ptypes = {str(p).upper() for p in (prohibit_types or []) if str(p).strip()}
    is_circle = circle_center_mil is not None and circle_radius_mil is not None and circle_radius_mil > 0.0
    is_poly = (not is_circle) and bool(polygon_mil) and len(polygon_mil or []) >= 3
    geom_kind = "circle" if is_circle else ("polygon" if is_poly else "rect")

    check_traces = (not ptypes) or bool(ptypes & {"TRACK", "TRACE", "ROUTING", "LINE", "ALL"})
    check_vias = (not ptypes) or bool(ptypes & {"VIA", "TRACK", "ROUTING", "ALL"})
    check_pours = (not ptypes) or bool(ptypes & {"COPPER", "POUR", "FILL", "PLANE", "ALL"})

    def _trace_hits(t) -> bool:
        if is_circle:
            assert circle_center_mil is not None and circle_radius_mil is not None
            cx, cy = circle_center_mil
            return _point_to_seg_dist(cx, cy, t.start_x_mil, t.start_y_mil, t.end_x_mil, t.end_y_mil) <= (
                circle_radius_mil + max(t.width_mil, 0.0) / 2.0
            )
        if is_poly:
            assert polygon_mil is not None
            # Quick AABB reject before exact concave polygon edge/interior check
            hw = max(t.width_mil, 0.0) / 2.0
            if not _seg_intersects_rect(
                t.start_x_mil, t.start_y_mil, t.end_x_mil, t.end_y_mil,
                rx1 - hw, ry1 - hw, rx2 + hw, ry2 + hw,
            ):
                return False
            return _seg_intersects_polygon(t.start_x_mil, t.start_y_mil, t.end_x_mil, t.end_y_mil, polygon_mil, pad_margin=hw)
        return _seg_intersects_rect(t.start_x_mil, t.start_y_mil, t.end_x_mil, t.end_y_mil, rx1, ry1, rx2, ry2)

    def _via_hits(v) -> bool:
        vr = max(v.via_diameter_mil, 0.0) / 2.0
        if is_circle:
            assert circle_center_mil is not None and circle_radius_mil is not None
            cx, cy = circle_center_mil
            return math.hypot(v.center_x_mil - cx, v.center_y_mil - cy) <= (circle_radius_mil + vr)
        if is_poly:
            assert polygon_mil is not None
            if not ((rx1 - vr <= v.center_x_mil <= rx2 + vr) and (ry1 - vr <= v.center_y_mil <= ry2 + vr)):
                return False
            return _point_to_poly_dist(v.center_x_mil, v.center_y_mil, polygon_mil) <= vr
        return (rx1 - vr <= v.center_x_mil <= rx2 + vr) and (ry1 - vr <= v.center_y_mil <= ry2 + vr)

    def _pad_hits(px: float, py: float) -> bool:
        if is_circle:
            assert circle_center_mil is not None and circle_radius_mil is not None
            cx, cy = circle_center_mil
            return math.hypot(px - cx, py - cy) <= circle_radius_mil
        if is_poly:
            assert polygon_mil is not None
            if not ((rx1 <= px <= rx2) and (ry1 <= py <= ry2)):
                return False
            return _point_in_polygon(px, py, polygon_mil)
        return (rx1 <= px <= rx2) and (ry1 <= py <= ry2)

    if _spatial_index is not None:
        inv = _spatial_index["inv"]
        gx1, gx2 = int(math.floor(rx1 * inv)), int(math.floor(rx2 * inv))
        gy1, gy2 = int(math.floor(ry1 * inv)), int(math.floor(ry2 * inv))
        cand_t_ids: set[int] = set(_spatial_index["trace_grid"].get((-999999, -999999), ()))
        cand_v_ids: set[int] = set()
        cand_pads: list[tuple[Any, str, Any]] | None = []
        tgrid = _spatial_index["trace_grid"]
        vgrid = _spatial_index["via_grid"]
        pgrid = _spatial_index["pad_grid"]
        for gx in range(gx1, gx2 + 1):
            for gy in range(gy1, gy2 + 1):
                key = (gx, gy)
                if key in tgrid:
                    cand_t_ids.update(tgrid[key])
                if key in vgrid:
                    cand_v_ids.update(vgrid[key])
                if key in pgrid:
                    cand_pads.extend(pgrid[key])
        cand_traces = [snapshot.traces[i] for i in sorted(cand_t_ids)]
        cand_vias = [snapshot.vias[i] for i in sorted(cand_v_ids)]
    else:
        cand_traces = snapshot.traces
        cand_vias = snapshot.vias
        cand_pads = None

    intruding_lines = [
        {
            "id": t.trace_id,
            "net": t.net,
            "layer": t.layer,
            "start_mil": [t.start_x_mil, t.start_y_mil],
            "end_mil": [t.end_x_mil, t.end_y_mil],
            "width_mil": t.width_mil,
        }
        for t in cand_traces
        if check_traces
        and _layer_matches(t.layer, layer_set)
        and _trace_hits(t)
    ]

    intruding_vias = [
        {
            "id": v.via_id,
            "net": v.net,
            "center_mil": [v.center_x_mil, v.center_y_mil],
            "via_diameter_mil": v.via_diameter_mil,
        }
        for v in cand_vias
        if check_vias and _via_hits(v)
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
    if cand_pads is not None:
        for c, pnum, pad in cand_pads:
            if _layer_matches(pad.layer, layer_set) and _pad_hits(pad.x_mil, pad.y_mil):
                pads_in_region.append({
                    "designator": c.designator,
                    "kind": c.kind,
                    "pad": pnum,
                    "net": pad.net,
                    "pos_mil": [pad.x_mil, pad.y_mil],
                })
    else:
        for c in snapshot.components:
            for pnum, pad in c.pads.items():
                if pad.x_mil is None or pad.y_mil is None:
                    continue
                if _layer_matches(pad.layer, layer_set) and _pad_hits(pad.x_mil, pad.y_mil):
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
        "geometry": geom_kind,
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
    if not snapshot.keepout_zones:
        return []
    sidx = (
        _build_spatial_index(snapshot)
        if (len(snapshot.keepout_zones) >= 2 and (len(snapshot.traces) + len(snapshot.vias)) >= 500)
        else None
    )
    return [
        inspect_region_keepout(
            snapshot, z.x1_mil, z.y1_mil, z.x2_mil, z.y2_mil, [z.layer],
            zone_id=z.zone_id, description=z.description, prohibit_types=z.prohibit_types,
            circle_center_mil=z.circle_center_mil, circle_radius_mil=z.circle_radius_mil,
            polygon_mil=z.polygon_mil,
            _spatial_index=sidx,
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
