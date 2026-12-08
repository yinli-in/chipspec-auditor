from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

from .models import ComponentInfo, PadInfo, ProjectSnapshot


def _parse_e2_stream(file_path: Path) -> list[dict[str, Any]]:
    docs: list[dict[str, Any]] = []
    cur: dict[str, Any] | None = None
    with file_path.open("r", encoding="utf-8", errors="ignore") as f:
        for raw_line in f:
            line = raw_line.strip()
            if "||" not in line:
                continue
            head_s, payload_s = line.split("||", 1)
            payload_s = payload_s.rstrip("|")
            try:
                head = json.loads(head_s)
                payload = json.loads(payload_s)
            except json.JSONDecodeError:
                continue
            if head.get("type") == "DOCHEAD":
                cur = {"head": payload, "records": []}
                docs.append(cur)
            elif cur is not None:
                cur["records"].append((head, payload))
    return docs


def _resolve_project_dir(project_path: Path) -> tuple[Path, str]:
    p = project_path.resolve()
    if p.is_file() and p.suffix.lower() == ".eprj3":
        return p.parent, p.stem
    if p.is_dir():
        eprj_files = list(p.glob("*.eprj3"))
        if eprj_files:
            return p, eprj_files[0].stem
        return p, p.name
    raise FileNotFoundError(f"Project path does not exist or is not an .eprj3 project: {project_path}")


def _extract_value_raw(dev_attrs: dict[str, Any], comp_attrs: dict[str, Any]) -> str | None:
    for key in ("Value", "Capacitance", "Resistance", "Inductance"):
        val = comp_attrs.get(key) or dev_attrs.get(key)
        if val and str(val).strip():
            return str(val).strip()
    return None


def _transform_local_pad(
    cx: float,
    cy: float,
    angle_deg: float,
    layer_id: int,
    lx: float,
    ly: float,
) -> tuple[float, float]:
    # Bottom layer components mirror local X before CCW rotation
    mx = -lx if layer_id == 2 else lx
    rad = math.radians(angle_deg)
    cos_a = math.cos(rad)
    sin_a = math.sin(rad)
    ax = cx + mx * cos_a - ly * sin_a
    ay = cy + mx * sin_a + ly * cos_a
    return ax, ay


def parse_eprj3_offline(project_path: str | Path) -> ProjectSnapshot:
    """Parse an .eprj3 folder project offline from its embedded .epcb2 records."""
    proj_dir, proj_name = _resolve_project_dir(Path(project_path))
    pcb_files = sorted((proj_dir / "pcb").glob("*.epcb2")) if (proj_dir / "pcb").exists() else []

    snapshot = ProjectSnapshot(
        project_name=proj_name,
        project_path=str(Path(project_path).resolve()).replace("\\", "/"),
        mode="offline_only",
    )

    if not pcb_files:
        snapshot.warnings.append(f"No .epcb2 file found under {proj_dir / 'pcb'}")
        return snapshot

    pcb_file = pcb_files[0]
    if len(pcb_files) > 1:
        snapshot.warnings.append(f"Multiple .epcb2 files found; auditing the first one: {pcb_file.name}")

    docs = _parse_e2_stream(pcb_file)
    devices: dict[str, dict[str, Any]] = {}
    footprints: dict[str, dict[str, Any]] = {}
    pcb_main: dict[str, Any] | None = None

    for doc in docs:
        dt = doc["head"].get("docType")
        uuid = doc["head"].get("uuid", "")
        if dt == "DEVICE":
            for head, payload in doc["records"]:
                if head.get("type") == "META":
                    devices[uuid] = payload
                    break
        elif dt == "FOOTPRINT":
            title = ""
            pads: dict[str, tuple[float, float, int]] = {}
            for head, payload in doc["records"]:
                t = head.get("type")
                if t == "META":
                    title = str(payload.get("title", ""))
                elif t == "PAD":
                    pnum = str(payload.get("num", ""))
                    if pnum:
                        pads[pnum] = (
                            float(payload.get("centerX", 0.0)),
                            float(payload.get("centerY", 0.0)),
                            int(payload.get("layerId", 1) or 1),
                        )
            footprints[uuid] = {"title": title, "pads": pads}
        elif dt == "PCB":
            pcb_main = doc

    if pcb_main is None:
        snapshot.warnings.append(f"No main PCB document found inside {pcb_file.name}")
        return snapshot

    raw_comps: dict[str, dict[str, Any]] = {}
    comp_attrs: dict[str, dict[str, str]] = {}
    pad_nets: dict[str, dict[str, str]] = {}

    for head, payload in pcb_main["records"]:
        t = head.get("type")
        if t == "COMPONENT":
            raw_comps[str(head.get("id"))] = payload
        elif t == "ATTR":
            parent_id = str(payload.get("parentId", ""))
            key = str(payload.get("key", ""))
            val = payload.get("value")
            if parent_id and key and val is not None:
                comp_attrs.setdefault(parent_id, {})[key] = str(val)
        elif t == "PAD_NET":
            rid = str(head.get("id", ""))
            if rid.startswith("["):
                try:
                    arr = json.loads(rid)
                    if len(arr) >= 3:
                        pad_nets.setdefault(str(arr[1]), {})[str(arr[2])] = str(payload.get("padNet", ""))
                except json.JSONDecodeError:
                    pass

    for cid, cp in raw_comps.items():
        attrs = comp_attrs.get(cid, {})
        des = attrs.get("Designator", cid)
        dev_meta = devices.get(attrs.get("Device", ""), {})
        dev_attrs = dev_meta.get("attributes", {}) if isinstance(dev_meta, dict) else {}
        fp_info = footprints.get(attrs.get("Footprint", ""), {})

        cx = float(cp.get("x", 0.0))
        cy = float(cp.get("y", 0.0))
        angle = float(cp.get("angle", 0.0) or 0.0)
        layer_id = int(cp.get("layerId", 1) or 1)

        c_pads: dict[str, PadInfo] = {}
        fp_pads: dict[str, tuple[float, float, int]] = fp_info.get("pads", {})
        net_map = pad_nets.get(cid, {})

        all_pad_nums = set(fp_pads.keys()) | set(net_map.keys())
        for pnum in sorted(all_pad_nums):
            net_name = net_map.get(pnum, "")
            if pnum in fp_pads:
                lx, ly, pad_layer = fp_pads[pnum]
                ax, ay = _transform_local_pad(cx, cy, angle, layer_id, lx, ly)
                eff_layer = 2 if (layer_id == 2 and pad_layer == 1) else (1 if (layer_id == 2 and pad_layer == 2) else pad_layer)
                c_pads[pnum] = PadInfo(
                    pad_number=pnum,
                    net=net_name,
                    x_mil=round(ax, 3),
                    y_mil=round(ay, 3),
                    layer=eff_layer,
                    coord_source="offline_rotated",
                )
            else:
                c_pads[pnum] = PadInfo(pad_number=pnum, net=net_name, coord_source="none")

        snapshot.components.append(
            ComponentInfo(
                primitive_id=cid,
                designator=des,
                lcsc_part=dev_attrs.get("Supplier Part") or None,
                manufacturer_part=dev_attrs.get("Manufacturer Part") or dev_meta.get("title") or None,
                footprint_name=fp_info.get("title") or None,
                value_raw=_extract_value_raw(dev_attrs, attrs),
                datasheet_url=dev_attrs.get("Datasheet") or None,
                x_mil=cx,
                y_mil=cy,
                rotation_deg=angle,
                layer=layer_id,
                pads=c_pads,
            )
        )

    return snapshot
