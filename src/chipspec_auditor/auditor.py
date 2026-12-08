from __future__ import annotations

import math
from typing import Any

from .models import AuditReport, ComponentInfo, Finding, PadInfo, ProjectSnapshot, Status
from .value_parser import is_gnd_net, mil_to_mm, parse_capacitance_uf, parse_resistance_ohm, parse_voltage_v


def match_chipspec(comp: ComponentInfo, specs: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Match a component to a ChipSpec strictly by LCSC C-number first, then exact Manufacturer Part."""
    cnum = (comp.lcsc_part or "").strip().upper()
    mfr = (comp.manufacturer_part or "").strip().upper()

    if cnum:
        for spec in specs:
            if cnum in {x.upper() for x in spec["match"].get("lcsc_parts", [])}:
                return spec

    if mfr:
        for spec in specs:
            if mfr in {x.upper() for x in spec["match"].get("manufacturer_parts", [])}:
                return spec

    return None


def _pad_distance_mm(p1: PadInfo, p2: PadInfo) -> float | None:
    if p1.x_mil is None or p1.y_mil is None or p2.x_mil is None or p2.y_mil is None:
        return None
    return mil_to_mm(math.hypot(p1.x_mil - p2.x_mil, p1.y_mil - p2.y_mil))


def _find_two_pin_passives_between(
    components: list[ComponentInfo],
    ic_comp: ComponentInfo,
    net_a: str,
    net_b_predicate,
    kind: str,  # "cap" | "res"
) -> list[tuple[ComponentInfo, PadInfo, PadInfo]]:
    """Find 2-pad capacitors or resistors connected between net_a and any net matching net_b_predicate."""
    matches: list[tuple[ComponentInfo, PadInfo, PadInfo]] = []
    for comp in components:
        if comp.primitive_id == ic_comp.primitive_id and comp.designator == ic_comp.designator:
            continue
        if len(comp.pads) != 2:
            continue
        if kind == "cap" and not comp.is_capacitor:
            continue
        if kind == "res" and not comp.is_resistor:
            continue
        pads = list(comp.pads.values())
        p0, p1 = pads[0], pads[1]
        if p0.net == net_a and net_b_predicate(p1.net):
            matches.append((comp, p0, p1))
        elif p1.net == net_a and net_b_predicate(p0.net):
            matches.append((comp, p1, p0))
    return matches


def _eval_pin_not_floating(
    comp: ComponentInfo, spec: dict[str, Any], rule: dict[str, Any]
) -> Finding:
    pnum = str(rule["params"]["pin"])
    pad = comp.pads.get(pnum)
    if pad is None:
        return Finding(
            rule_id=rule["id"], spec_id=spec["spec_id"], component=comp.designator,
            lcsc_part=comp.lcsc_part, domain=rule["domain"], status=Status.UNKNOWN,
            title=rule["title"],
            message=f"{comp.designator} 缺少焊盘 {pnum} 数据，无法判定是否悬空。",
            datasheet_ref=rule["datasheet_ref"],
            evidence={"pin": pnum, "available_pads": sorted(comp.pads.keys())},
        )
    if not pad.net.strip():
        return Finding(
            rule_id=rule["id"], spec_id=spec["spec_id"], component=comp.designator,
            lcsc_part=comp.lcsc_part, domain=rule["domain"], status=Status.FAIL,
            title=rule["title"],
            message=f"{comp.designator} Pin {pnum} ({spec['pins'][pnum]['name']}) 当前悬空（无网络连接）。",
            datasheet_ref=rule["datasheet_ref"],
            evidence={"pin": pnum, "net": ""},
            focus_mil=(pad.x_mil, pad.y_mil) if pad.x_mil is not None and pad.y_mil is not None else None,
        )
    return Finding(
        rule_id=rule["id"], spec_id=spec["spec_id"], component=comp.designator,
        lcsc_part=comp.lcsc_part, domain=rule["domain"], status=Status.PASS,
        title=rule["title"],
        message=f"{comp.designator} Pin {pnum} 已连接至网络 '{pad.net}'。",
        datasheet_ref=rule["datasheet_ref"],
        evidence={"pin": pnum, "net": pad.net},
    )


def _eval_pin_must_connect_gnd(
    comp: ComponentInfo, spec: dict[str, Any], rule: dict[str, Any]
) -> Finding:
    pnum = str(rule["params"]["pin"])
    pad = comp.pads.get(pnum)
    if pad is None:
        return Finding(
            rule_id=rule["id"], spec_id=spec["spec_id"], component=comp.designator,
            lcsc_part=comp.lcsc_part, domain=rule["domain"], status=Status.UNKNOWN,
            title=rule["title"],
            message=f"{comp.designator} 缺少焊盘 {pnum} 数据。",
            datasheet_ref=rule["datasheet_ref"],
            evidence={"pin": pnum},
        )
    if not pad.net.strip():
        return Finding(
            rule_id=rule["id"], spec_id=spec["spec_id"], component=comp.designator,
            lcsc_part=comp.lcsc_part, domain=rule["domain"], status=Status.FAIL,
            title=rule["title"],
            message=f"{comp.designator} GND 引脚 Pin {pnum} 悬空未接地。",
            datasheet_ref=rule["datasheet_ref"],
            evidence={"pin": pnum, "net": ""},
            focus_mil=(pad.x_mil, pad.y_mil) if pad.x_mil is not None and pad.y_mil is not None else None,
        )
    if is_gnd_net(pad.net):
        return Finding(
            rule_id=rule["id"], spec_id=spec["spec_id"], component=comp.designator,
            lcsc_part=comp.lcsc_part, domain=rule["domain"], status=Status.PASS,
            title=rule["title"],
            message=f"{comp.designator} Pin {pnum} 已连接至地网络 '{pad.net}'。",
            datasheet_ref=rule["datasheet_ref"],
            evidence={"pin": pnum, "net": pad.net},
        )
    return Finding(
        rule_id=rule["id"], spec_id=spec["spec_id"], component=comp.designator,
        lcsc_part=comp.lcsc_part, domain=rule["domain"], status=Status.UNKNOWN,
        title=rule["title"],
        message=f"{comp.designator} Pin {pnum} 连接至非标准命名网络 '{pad.net}'，无法确定是否为地网络，请人工核查。",
        datasheet_ref=rule["datasheet_ref"],
        evidence={"pin": pnum, "net": pad.net},
        highlight_net=pad.net,
        focus_mil=(pad.x_mil, pad.y_mil) if pad.x_mil is not None and pad.y_mil is not None else None,
    )


def _eval_decoupling_cap(
    comp: ComponentInfo,
    all_comps: list[ComponentInfo],
    spec: dict[str, Any],
    rule: dict[str, Any],
    *,
    override_pin: str | None = None,
    override_gnd_pin: str | None = None,
    override_min_uf: float | None = None,
    override_max_mm: float | None = None,
) -> Finding:
    pnum = str(override_pin or rule["params"]["pin"])
    gnd_pnum = str(override_gnd_pin or rule["params"]["gnd_pin"])
    min_uf = float(override_min_uf if override_min_uf is not None else rule["params"].get("min_capacitance_uf", 0.1))
    max_mm = float(override_max_mm if override_max_mm is not None else rule["params"].get("max_distance_mm", 4.0))

    ic_pad = comp.pads.get(pnum)
    gnd_pad = comp.pads.get(gnd_pnum)
    if ic_pad is None or not ic_pad.net.strip():
        return Finding(
            rule_id=rule["id"], spec_id=spec["spec_id"], component=comp.designator,
            lcsc_part=comp.lcsc_part, domain=rule["domain"], status=Status.FAIL if ic_pad else Status.UNKNOWN,
            title=rule["title"],
            message=f"{comp.designator} Pin {pnum} 无网络连接或缺少焊盘信息。",
            datasheet_ref=rule["datasheet_ref"],
            evidence={"pin": pnum},
        )

    gnd_net = gnd_pad.net if (gnd_pad and gnd_pad.net.strip()) else None
    gnd_pred = (lambda n: n == gnd_net) if gnd_net else is_gnd_net

    candidates = _find_two_pin_passives_between(all_comps, comp, ic_pad.net, gnd_pred, kind="cap")
    if not candidates:
        return Finding(
            rule_id=rule["id"], spec_id=spec["spec_id"], component=comp.designator,
            lcsc_part=comp.lcsc_part, domain=rule["domain"], status=Status.FAIL,
            title=rule["title"],
            message=f"{comp.designator} Pin {pnum} (网络 '{ic_pad.net}') 未检测到跨接至地网络的去耦电容。",
            datasheet_ref=rule["datasheet_ref"],
            evidence={"pin": pnum, "net": ic_pad.net, "gnd_net": gnd_net, "candidates": []},
            highlight_net=ic_pad.net,
            focus_mil=(ic_pad.x_mil, ic_pad.y_mil) if ic_pad.x_mil is not None and ic_pad.y_mil is not None else None,
        )

    evaluated: list[dict[str, Any]] = []
    any_missing_val = False
    any_missing_coord = False
    for cap, cap_pwr_pad, _ in candidates:
        cap_uf = parse_capacitance_uf(cap.value_raw)
        if cap_uf is None:
            any_missing_val = True
        dist_mm = _pad_distance_mm(ic_pad, cap_pwr_pad)
        if dist_mm is None:
            any_missing_coord = True
        same_layer = (
            (ic_pad.layer == cap_pwr_pad.layer)
            if (ic_pad.layer is not None and cap_pwr_pad.layer is not None)
            else None
        )
        evaluated.append({
            "designator": cap.designator,
            "lcsc_part": cap.lcsc_part,
            "value_raw": cap.value_raw,
            "capacitance_uf": cap_uf,
            "distance_mm": round(dist_mm, 2) if dist_mm is not None else None,
            "same_layer": same_layer,
            "coord_source": cap_pwr_pad.coord_source,
        })

    evaluated.sort(key=lambda x: (x["distance_mm"] is None, x["distance_mm"] if x["distance_mm"] is not None else 1e9))

    # Look for any capacitor that meets BOTH capacitance >= min_uf AND distance <= max_mm
    passing_both = [
        e for e in evaluated
        if e["capacitance_uf"] is not None and e["capacitance_uf"] >= min_uf * 0.95
        and e["distance_mm"] is not None and e["distance_mm"] <= max_mm
    ]
    if passing_both:
        best = passing_both[0]
        return Finding(
            rule_id=rule["id"], spec_id=spec["spec_id"], component=comp.designator,
            lcsc_part=comp.lcsc_part, domain=rule["domain"], status=Status.PASS,
            title=rule["title"],
            message=(
                f"{comp.designator} Pin {pnum} ('{ic_pad.net}') 就近匹配到去耦电容 {best['designator']} "
                f"({best['value_raw']})，焊盘距 {best['distance_mm']:.2f} mm <= {max_mm:.1f} mm。"
            ),
            datasheet_ref=rule["datasheet_ref"],
            evidence={"pin": pnum, "net": ic_pad.net, "best": best, "candidates": evaluated[:5]},
        )

    # Check if there's a close cap whose value is unparseable -> UNKNOWN (never guess!)
    close_unknown_val = [
        e for e in evaluated
        if e["capacitance_uf"] is None and e["distance_mm"] is not None and e["distance_mm"] <= max_mm
    ]
    if close_unknown_val or any_missing_coord:
        return Finding(
            rule_id=rule["id"], spec_id=spec["spec_id"], component=comp.designator,
            lcsc_part=comp.lcsc_part, domain=rule["domain"], status=Status.UNKNOWN,
            title=rule["title"],
            message=(
                f"{comp.designator} Pin {pnum} ('{ic_pad.net}') 附近存在电容，但缺少可解析容值或精确焊盘坐标，"
                f"无法确定是否满足 >= {min_uf} uF 且 <= {max_mm:.1f} mm。"
            ),
            datasheet_ref=rule["datasheet_ref"],
            evidence={"pin": pnum, "net": ic_pad.net, "candidates": evaluated[:5]},
            highlight_net=ic_pad.net,
            focus_mil=(ic_pad.x_mil, ic_pad.y_mil) if ic_pad.x_mil is not None and ic_pad.y_mil is not None else None,
        )

    nearest = evaluated[0]
    if nearest["distance_mm"] is not None and nearest["distance_mm"] > max_mm:
        reason = (
            f"最近去耦电容 {nearest['designator']} ({nearest['value_raw']}) 焊盘距为 "
            f"{nearest['distance_mm']:.2f} mm，超过手册推荐阈值 {max_mm:.1f} mm"
        )
    else:
        reason = (
            f"近端电容 {nearest['designator']} 容值为 {nearest['value_raw']}，"
            f"低于手册要求的最小容值 {min_uf} uF"
        )

    return Finding(
        rule_id=rule["id"], spec_id=spec["spec_id"], component=comp.designator,
        lcsc_part=comp.lcsc_part, domain=rule["domain"], status=Status.FAIL,
        title=rule["title"],
        message=f"{comp.designator} Pin {pnum} ('{ic_pad.net}') 布局/选型不达标：{reason}。",
        datasheet_ref=rule["datasheet_ref"],
        evidence={"pin": pnum, "net": ic_pad.net, "nearest": nearest, "candidates": evaluated[:5], "min_uf": min_uf, "max_mm": max_mm},
        highlight_net=ic_pad.net,
        focus_mil=(ic_pad.x_mil, ic_pad.y_mil) if ic_pad.x_mil is not None and ic_pad.y_mil is not None else None,
    )


def _eval_v3_mode_decoupling(
    comp: ComponentInfo,
    all_comps: list[ComponentInfo],
    spec: dict[str, Any],
    rule: dict[str, Any],
) -> Finding:
    vcc_pin = str(rule["params"]["vcc_pin"])
    v3_pin = str(rule["params"]["v3_pin"])
    gnd_pin = str(rule["params"]["gnd_pin"])
    min_uf_5v = float(rule["params"].get("min_capacitance_uf_5v", 0.0047))
    max_mm = float(rule["params"].get("max_distance_mm", 4.0))

    p_vcc = comp.pads.get(vcc_pin)
    p_v3 = comp.pads.get(v3_pin)
    if not p_vcc or not p_v3:
        return Finding(
            rule_id=rule["id"], spec_id=spec["spec_id"], component=comp.designator,
            lcsc_part=comp.lcsc_part, domain=rule["domain"], status=Status.UNKNOWN,
            title=rule["title"],
            message=f"{comp.designator} 缺少 VCC(Pin {vcc_pin}) 或 V3(Pin {v3_pin}) 焊盘数据。",
            datasheet_ref=rule["datasheet_ref"],
        )

    vcc_v = parse_voltage_v(p_vcc.net)
    tied = bool(p_vcc.net and p_v3.net and p_vcc.net == p_v3.net)

    # Case 1: Explicitly 3.3V supply rail
    if vcc_v is not None and abs(vcc_v - 3.3) <= 0.25:
        if not tied:
            return Finding(
                rule_id=rule["id"], spec_id=spec["spec_id"], component=comp.designator,
                lcsc_part=comp.lcsc_part, domain=rule["domain"], status=Status.FAIL,
                title=rule["title"],
                message=f"{comp.designator} 工作在 3.3V ('{p_vcc.net}')，手册要求 V3(Pin {v3_pin}) 必须直连 VCC(Pin {vcc_pin})，当前 V3 网络为 '{p_v3.net}'。",
                datasheet_ref=rule["datasheet_ref"],
                evidence={"vcc_net": p_vcc.net, "v3_net": p_v3.net, "inferred_vcc_v": vcc_v},
                highlight_net=p_v3.net or p_vcc.net,
                focus_mil=(p_v3.x_mil, p_v3.y_mil) if p_v3.x_mil is not None and p_v3.y_mil is not None else None,
            )
        # Also verify decoupling near V3/VCC rail in 3.3V mode
        f = _eval_decoupling_cap(
            comp, all_comps, spec, rule,
            override_pin=v3_pin, override_gnd_pin=gnd_pin,
            override_min_uf=0.1, override_max_mm=max_mm,
        )
        if f.status == Status.PASS:
            f.message = f"{comp.designator} 3.3V 模式下 V3(Pin {v3_pin}) 已直连 VCC('{p_vcc.net}') 且近端退耦达标：" + f.message
        else:
            f.message = f"{comp.designator} 3.3V 模式下 V3 已直连 VCC('{p_vcc.net}')，但近端退耦异常：" + f.message
        return f

    # Case 2: Explicitly 5V supply rail
    if vcc_v is not None and abs(vcc_v - 5.0) <= 0.4:
        if tied:
            return Finding(
                rule_id=rule["id"], spec_id=spec["spec_id"], component=comp.designator,
                lcsc_part=comp.lcsc_part, domain=rule["domain"], status=Status.FAIL,
                title=rule["title"],
                message=f"{comp.designator} 工作在 5V ('{p_vcc.net}')，禁止将 V3(Pin {v3_pin}) 直连 5V VCC，应独立接 >= 4.7nF 退耦电容至 GND！",
                datasheet_ref=rule["datasheet_ref"],
                evidence={"vcc_net": p_vcc.net, "v3_net": p_v3.net, "inferred_vcc_v": vcc_v},
                highlight_net=p_v3.net,
                focus_mil=(p_v3.x_mil, p_v3.y_mil) if p_v3.x_mil is not None and p_v3.y_mil is not None else None,
            )
        return _eval_decoupling_cap(
            comp, all_comps, spec, rule,
            override_pin=v3_pin, override_gnd_pin=gnd_pin,
            override_min_uf=min_uf_5v, override_max_mm=max_mm,
        )

    # Case 3: Supply voltage cannot be unambiguously inferred from VCC net name -> UNKNOWN
    return Finding(
        rule_id=rule["id"], spec_id=spec["spec_id"], component=comp.designator,
        lcsc_part=comp.lcsc_part, domain=rule["domain"], status=Status.UNKNOWN,
        title=rule["title"],
        message=(
            f"{comp.designator} 的 VCC(Pin {vcc_pin}) 网络名为 '{p_vcc.net}'，无法确定是 3.3V 还是 5V 供电"
            f"（V3 当前网络 '{p_v3.net}'），请人工确认供电电压。"
        ),
        datasheet_ref=rule["datasheet_ref"],
        evidence={"vcc_net": p_vcc.net, "v3_net": p_v3.net, "tied": tied},
        highlight_net=p_vcc.net or None,
    )


def _eval_feedback_divider(
    comp: ComponentInfo,
    all_comps: list[ComponentInfo],
    spec: dict[str, Any],
    rule: dict[str, Any],
) -> Finding:
    fb_pin = str(rule["params"]["fb_pin"])
    vout_pin = str(rule["params"]["vout_pin"])
    gnd_pin = str(rule["params"]["gnd_pin"])
    vref = float(rule["params"]["vref_v"])
    tol_pct = float(rule["params"].get("tolerance_pct", 5.0))

    p_fb = comp.pads.get(fb_pin)
    p_vout = comp.pads.get(vout_pin)
    p_gnd = comp.pads.get(gnd_pin)
    if not p_fb or not p_fb.net or not p_vout or not p_vout.net:
        return Finding(
            rule_id=rule["id"], spec_id=spec["spec_id"], component=comp.designator,
            lcsc_part=comp.lcsc_part, domain=rule["domain"], status=Status.UNKNOWN,
            title=rule["title"],
            message=f"{comp.designator} 缺少 FB/VOUT 网络信息，无法反算分压输出电压。",
            datasheet_ref=rule["datasheet_ref"],
        )

    gnd_net = p_gnd.net if (p_gnd and p_gnd.net) else None
    gnd_pred = (lambda n: n == gnd_net) if gnd_net else is_gnd_net

    r_tops = _find_two_pin_passives_between(all_comps, comp, p_fb.net, lambda n: n == p_vout.net, kind="res")
    r_bots = _find_two_pin_passives_between(all_comps, comp, p_fb.net, gnd_pred, kind="res")

    if len(r_tops) != 1 or len(r_bots) != 1:
        return Finding(
            rule_id=rule["id"], spec_id=spec["spec_id"], component=comp.designator,
            lcsc_part=comp.lcsc_part, domain=rule["domain"], status=Status.UNKNOWN,
            title=rule["title"],
            message=(
                f"{comp.designator} FB 分压拓扑非单一上下电阻（检测到上电阻 {len(r_tops)} 颗、下电阻 {len(r_bots)} 颗），"
                f"可能存在串联/并联微调或外接反馈网络，标为 UNKNOWN。"
            ),
            datasheet_ref=rule["datasheet_ref"],
            evidence={
                "r_tops": [c.designator for c, _, _ in r_tops],
                "r_bots": [c.designator for c, _, _ in r_bots],
            },
        )

    rt_comp = r_tops[0][0]
    rb_comp = r_bots[0][0]
    rt_ohm = parse_resistance_ohm(rt_comp.value_raw)
    rb_ohm = parse_resistance_ohm(rb_comp.value_raw)
    if rt_ohm is None or rb_ohm is None or rb_ohm <= 0:
        return Finding(
            rule_id=rule["id"], spec_id=spec["spec_id"], component=comp.designator,
            lcsc_part=comp.lcsc_part, domain=rule["domain"], status=Status.UNKNOWN,
            title=rule["title"],
            message=f"{comp.designator} 分压电阻 {rt_comp.designator}({rt_comp.value_raw}) / {rb_comp.designator}({rb_comp.value_raw}) 阻值无法解析。",
            datasheet_ref=rule["datasheet_ref"],
        )

    calc_v = vref * (1.0 + rt_ohm / rb_ohm)
    target_v = parse_voltage_v(p_vout.net)
    if target_v is None:
        return Finding(
            rule_id=rule["id"], spec_id=spec["spec_id"], component=comp.designator,
            lcsc_part=comp.lcsc_part, domain=rule["domain"], status=Status.UNKNOWN,
            title=rule["title"],
            message=f"{comp.designator} 反算输出电压为 {calc_v:.3f}V，但输出网络名 '{p_vout.net}' 未标注目标电压，请人工核对。",
            datasheet_ref=rule["datasheet_ref"],
            evidence={"calc_v": round(calc_v, 3), "r_top": rt_comp.designator, "r_bot": rb_comp.designator},
        )

    err_pct = abs(calc_v - target_v) / target_v * 100.0
    if err_pct <= tol_pct:
        return Finding(
            rule_id=rule["id"], spec_id=spec["spec_id"], component=comp.designator,
            lcsc_part=comp.lcsc_part, domain=rule["domain"], status=Status.PASS,
            title=rule["title"],
            message=f"{comp.designator} 分压反算输出 {calc_v:.3f}V 与目标网络 '{p_vout.net}'({target_v:.2f}V) 偏差 {err_pct:.2f}% <= {tol_pct:.1f}%。",
            datasheet_ref=rule["datasheet_ref"],
            evidence={"calc_v": round(calc_v, 3), "target_v": target_v, "error_pct": round(err_pct, 2)},
        )
    return Finding(
        rule_id=rule["id"], spec_id=spec["spec_id"], component=comp.designator,
        lcsc_part=comp.lcsc_part, domain=rule["domain"], status=Status.FAIL,
        title=rule["title"],
        message=(
            f"{comp.designator} 分压反算输出 {calc_v:.3f}V 严重偏离目标网络 '{p_vout.net}'({target_v:.2f}V)，"
            f"偏差 {err_pct:.2f}% > {tol_pct:.1f}%（{rt_comp.designator}={rt_comp.value_raw}, {rb_comp.designator}={rb_comp.value_raw}）。"
        ),
        datasheet_ref=rule["datasheet_ref"],
        evidence={"calc_v": round(calc_v, 3), "target_v": target_v, "error_pct": round(err_pct, 2), "r_top": rt_comp.designator, "r_bot": rb_comp.designator},
        highlight_net=p_fb.net,
        focus_mil=(p_fb.x_mil, p_fb.y_mil) if p_fb.x_mil is not None and p_fb.y_mil is not None else None,
    )


def audit_snapshot(snapshot: ProjectSnapshot, specs: list[dict[str, Any]]) -> AuditReport:
    report = AuditReport(
        project_name=snapshot.project_name,
        project_path=snapshot.project_path,
        mode=snapshot.mode,
        warnings=list(snapshot.warnings),
    )

    for comp in snapshot.components:
        spec = match_chipspec(comp, specs)
        if spec is None:
            continue

        report.matched_ics.append({
            "designator": comp.designator,
            "lcsc_part": comp.lcsc_part,
            "manufacturer_part": comp.manufacturer_part,
            "footprint": comp.footprint_name,
            "spec_id": spec["spec_id"],
            "datasheet": spec["datasheet"]["document"],
        })

        for rule in spec["rules"]:
            kind = rule["kind"]
            if kind == "pin_not_floating":
                finding = _eval_pin_not_floating(comp, spec, rule)
            elif kind == "pin_must_connect_gnd":
                finding = _eval_pin_must_connect_gnd(comp, spec, rule)
            elif kind == "decoupling_cap":
                finding = _eval_decoupling_cap(comp, snapshot.components, spec, rule)
            elif kind == "v3_mode_decoupling":
                finding = _eval_v3_mode_decoupling(comp, snapshot.components, spec, rule)
            elif kind == "feedback_divider":
                finding = _eval_feedback_divider(comp, snapshot.components, spec, rule)
            else:
                finding = Finding(
                    rule_id=rule["id"], spec_id=spec["spec_id"], component=comp.designator,
                    lcsc_part=comp.lcsc_part, domain=rule["domain"], status=Status.UNKNOWN,
                    title=rule["title"], message=f"未实现的规则类型: {kind}",
                    datasheet_ref=rule["datasheet_ref"],
                )
            report.findings.append(finding)

    return report
