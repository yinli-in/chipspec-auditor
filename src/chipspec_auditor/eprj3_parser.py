from __future__ import annotations

import json
import math
import re
import zipfile
from pathlib import Path
from typing import Any, Iterable

from .models import (
    ComponentInfo,
    KeepoutZone,
    PadInfo,
    PourInfo,
    ProjectSnapshot,
    TraceSegment,
    ViaInfo,
)
from .value_parser import is_dnp_text


def _safe_float(val: Any, default: float = 0.0) -> tuple[float, bool]:
    if val is None:
        return default, True
    try:
        return float(val), True
    except (TypeError, ValueError):
        return default, False


def _safe_int(val: Any, default: int = 1) -> tuple[int, bool]:
    if val is None:
        return default, True
    try:
        return int(val), True
    except (TypeError, ValueError):
        return default, False


def _parse_e2_lines(lines: Iterable[str]) -> list[dict[str, Any]]:
    docs: list[dict[str, Any]] = []
    cur: dict[str, Any] | None = None
    for raw_line in lines:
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


def _parse_e2_stream(file_path: Path) -> list[dict[str, Any]]:
    with file_path.open("r", encoding="utf-8", errors="ignore") as f:
        return _parse_e2_lines(f)


MAX_EPRO2_UNCOMPRESSED_BYTES = 128 * 1024 * 1024  # 128 MiB streaming Zip-Bomb cap


def _load_epro2_docs(archive_path: Path) -> tuple[str, list[dict[str, Any]]]:
    """Read an EasyEDA Pro .epro2 ZIP archive containing an .epru document stream directly offline (with Zip-Bomb protection)."""
    if not zipfile.is_zipfile(archive_path):
        raise ValueError(f"Archive '{archive_path.name}' is not a valid .epro2 ZIP container.")
    with zipfile.ZipFile(archive_path, "r") as zf:
        epru_names = [n for n in zf.namelist() if n.lower().endswith(".epru")]
        if not epru_names:
            raise ValueError(
                f"Archive '{archive_path.name}' does not contain an .epru stream. "
                "Open it in JLCEDA Pro v4.1+ and save/export as an .eprj3 folder project first."
            )
        epru_name = sorted(epru_names, key=lambda n: -zf.getinfo(n).file_size)[0]
        info = zf.getinfo(epru_name)
        if info.file_size > MAX_EPRO2_UNCOMPRESSED_BYTES:
            raise ValueError(
                f"ZIP_BOMB_REJECTED: '{epru_name}' declares uncompressed size {info.file_size} bytes "
                f"(exceeds safety cap {MAX_EPRO2_UNCOMPRESSED_BYTES} bytes)."
            )
        chunks: list[bytes] = []
        total = 0
        with zf.open(info, "r") as zfh:
            while True:
                buf = zfh.read(65536)
                if not buf:
                    break
                total += len(buf)
                if total > MAX_EPRO2_UNCOMPRESSED_BYTES:
                    raise ValueError(
                        f"ZIP_BOMB_REJECTED: '{epru_name}' decompressed stream exceeded {MAX_EPRO2_UNCOMPRESSED_BYTES} bytes."
                    )
                chunks.append(buf)
        raw_text = b"".join(chunks).decode("utf-8", errors="ignore")
        return archive_path.stem, _parse_e2_lines(raw_text.splitlines())


def _resolve_project_dir(project_path: Path) -> tuple[Path, str]:
    p = project_path.resolve()
    if p.is_file() and p.suffix.lower() == ".epro":
        raise ValueError(
            f"Archive format '{p.suffix}' is a legacy EasyEDA Pro archive rather than an unpacked .eprj3 folder. "
            "Open it in JLCEDA Pro v4.1+ and save/export as an .eprj3 folder project first."
        )
    if p.is_file() and p.suffix.lower() == ".eprj3":
        return p.parent, p.stem
    if p.is_dir():
        eprj_files = list(p.glob("*.eprj3"))
        if eprj_files:
            return p, eprj_files[0].stem
        return p, p.name
    raise FileNotFoundError(f"Project path does not exist or is not an .eprj3/.epro2 project: {project_path}")


def _extract_value_raw(dev_attrs: dict[str, Any], comp_attrs: dict[str, Any]) -> str | None:
    for key in ("Value", "Capacitance", "Resistance", "Inductance"):
        val = comp_attrs.get(key) or dev_attrs.get(key)
        if val and str(val).strip():
            return str(val).strip()
    return None


_CONN_DESIGNATOR_RE = re.compile(
    r"^(?:USB|CN|CON|CONN|J|P|H|SATA|DIMM|HDMI|DP|VGA|RJ|LAN|AUDIO|FAUDIO|DEBUG|DBG|FPC|SIM|SD|TF|BAT|PWR|ATXPWR|DC|JACK|JTAG|SWD)\d*",
    re.I,
)
_MECH_CONN_ONLY_KEYWORDS = (
    "pinheader", "pin2x", "pin1x", "phonejack", "ddr4", "ddr3", "dimm",
    "rj45", "wafer", "jst-", "xh2.54", "ph2.0", "header 2x", "header_2",
    "db2e", "kf301", "kf2edg", "kf128", "phoenix", "terminal", "btb-", "board-to-board",
)
_SURGE_DIODE_ONLY_KEYWORDS = (
    "3r090", "gdt", "gas discharge", "tvs", "esd", "smbj", "smaj", "smcj", "pesd",
    "b5819", "ss34", "sk106", "schottky", "diode", "rectifier", "sod-", "sma(", "smb(", "smc(",
    "bsmd", "ptc", "fuse", "ant3216", "antenna", "ftc2520", "inductor", "电感", "保险丝", "天线",
)
_CONN_META_KEYWORDS = (
    *_MECH_CONN_ONLY_KEYWORDS,
    "header", "socket", "jack", "connector", "sata", "type-c", "hdmi", "fpc", "terminal",
)
_DISCRETE_DESIGNATOR_RE = re.compile(r"^(?:Q|VT|MOS|D|TVS|ESD|DZ|SW|KEY|BTN|S|FB|TP|MH|M|F|PTC|NTC|BZ|SPK|ANT)\d*", re.I)
_IC_DESIGNATOR_RE = re.compile(r"^(?:U|IC|AU|SU|PU|DU|MCU|CPU|SOC)\d+", re.I)


_GRAPHIC_ONLY_KEYWORDS = (
    "二维码", "qrcode", "qr_code", "logo", "fiducial", "markpoint", "silkscreen",
    "螺丝", "screw", "standoff", "mounting",
)


def _infer_component_kind(
    designator: str,
    pad_count: int,
    dev_attrs: dict[str, Any],
    *,
    mfr_part: str = "",
    footprint_name: str = "",
) -> str:
    d = designator.strip().upper()
    part_fp_blob = f"{mfr_part} {footprint_name}".lower()
    meta_blob = f"{part_fp_blob} {dev_attrs.get('LCSC Part Name', '')}".lower()

    if any(kw in part_fp_blob for kw in _GRAPHIC_ONLY_KEYWORDS):
        return "OTHER"

    if d.startswith("C") and not d.startswith(("CN", "CON", "CG", "CPU")):
        return "CAP"
    if d.startswith("R") and not d.startswith(("RN", "RJ")):
        return "RES"
    if d.startswith("L") and not d.startswith(("LED", "LAN")):
        return "IND"
    if d.startswith("LED"):
        return "LED"
    if d.startswith(("X", "Y")):
        return "XTAL"
    if _CONN_DESIGNATOR_RE.match(d):
        return "CONN"
    if _IC_DESIGNATOR_RE.match(d):
        if pad_count == 0:
            return "OTHER"
        if any(kw in part_fp_blob for kw in _MECH_CONN_ONLY_KEYWORDS):
            return "CONN"
        if pad_count <= 3 and (
            any(kw in meta_blob for kw in _SURGE_DIODE_ONLY_KEYWORDS)
            or bool(dev_attrs.get("Inductance"))
        ):
            return "OTHER"
        return "IC"
    if any(kw in meta_blob for kw in _CONN_META_KEYWORDS):
        return "CONN"
    if _DISCRETE_DESIGNATOR_RE.match(d):
        return "OTHER"
    if dev_attrs.get("Capacitance"):
        return "CAP"
    if dev_attrs.get("Resistance"):
        return "RES"
    if pad_count >= 8:
        return "IC"
    return "OTHER"


def _extract_symbol_pin_map(doc: dict[str, Any]) -> tuple[str, str, dict[str, str]]:
    """Extract (uuid, title, {pin_number: pin_name}) from a SYMBOL document in .epcb2/.esch2/.epru (order-independent)."""
    uuid = str(doc["head"].get("uuid", "") or "")
    title = ""
    pin_ids: set[str] = set()
    all_attrs: dict[str, dict[str, str]] = {}
    for head, payload in doc["records"]:
        t = head.get("type")
        if t == "META":
            title = str(payload.get("title", "") or "")
        elif t == "PIN":
            pid = str(head.get("id", ""))
            if pid:
                pin_ids.add(pid)
        elif t == "ATTR":
            parent_id = str(payload.get("parentId", ""))
            if parent_id:
                all_attrs.setdefault(parent_id, {})[str(payload.get("key", ""))] = str(payload.get("value", ""))
    pin_map: dict[str, str] = {}
    # Two-pass join: ATTR records may precede PIN records in user-library / imported symbols (e.g. MAX485/SP3485)!
    for pid in pin_ids:
        attrs = all_attrs.get(pid, {})
        pnum = (attrs.get("Pin Number") or attrs.get("NUMBER") or "").strip()
        pname = (attrs.get("Pin Name") or attrs.get("NAME") or "").strip()
        if pnum and pname:
            pin_map[pnum] = pname
    return uuid, title, pin_map


_MULTI_UNIT_SUFFIX_RE = re.compile(r"^([A-Za-z_]+\d+)(?:[.:_-]\d+|[A-Za-z])$")


def _base_designator(des: str) -> str:
    """Strip multi-unit schematic sub-unit suffixes (e.g. 'U1.1', 'U1.2', 'U1:2', 'U1A', 'IC2B' -> 'U1', 'IC2')."""
    s = (des or "").strip()
    m = _MULTI_UNIT_SUFFIX_RE.match(s)
    return m.group(1) if m else s


def _collect_schematic_symbol_maps(
    proj_dir: Path,
) -> tuple[dict[str, dict[str, str]], dict[str, dict[str, str]], dict[str, list[str]], dict[str, list[str]]]:
    """
    Scan all schematic .esch2 sheets (covering both sch/**/*.esch2 and sheet/*.esch2) to collect:
    - symbols_by_uuid: {symbol_uuid: {pin_number: pin_name}}
    - symbols_by_title: {symbol_title: {pin_number: pin_name}}
    - designator_to_symbol_uuids: {designator_or_base: [symbol_uuid, ...]} (merges multi-unit U1.1/U1.2/U1A/U1B!)
    - device_to_symbol_uuids: {device_uuid: [symbol_uuid, ...]}
    """
    symbols_by_uuid: dict[str, dict[str, str]] = {}
    symbols_by_title: dict[str, dict[str, str]] = {}
    designator_to_symbol_uuids: dict[str, list[str]] = {}
    device_to_symbol_uuids: dict[str, list[str]] = {}

    def _add_unique(mapping: dict[str, list[str]], key: str, val: str) -> None:
        lst = mapping.setdefault(key, [])
        if val not in lst:
            lst.append(val)

    esch_files = sorted(proj_dir.rglob("*.esch2"))
    for esch_file in esch_files:
        for doc in _parse_e2_stream(esch_file):
            dt = doc["head"].get("docType")
            if dt == "SYMBOL":
                uuid, title, pin_map = _extract_symbol_pin_map(doc)
                if uuid and pin_map:
                    symbols_by_uuid.setdefault(uuid, {}).update(pin_map)
                if title and pin_map:
                    symbols_by_title.setdefault(title, {}).update(pin_map)
            elif dt in ("SCH_PAGE", "SCH", "SHEET"):
                comp_attrs: dict[str, dict[str, str]] = {}
                for head, payload in doc["records"]:
                    if head.get("type") == "ATTR":
                        parent_id = str(payload.get("parentId", ""))
                        key = str(payload.get("key", ""))
                        val = payload.get("value")
                        if parent_id and key and val is not None:
                            comp_attrs.setdefault(parent_id, {})[key] = str(val)
                for attrs in comp_attrs.values():
                    sym_uuid = attrs.get("Symbol", "").strip()
                    des = attrs.get("Designator", "").strip()
                    dev_uuid = attrs.get("Device", "").strip()
                    if sym_uuid:
                        if des:
                            _add_unique(designator_to_symbol_uuids, des, sym_uuid)
                            base_d = _base_designator(des)
                            if base_d != des:
                                _add_unique(designator_to_symbol_uuids, base_d, sym_uuid)
                        if dev_uuid:
                            _add_unique(device_to_symbol_uuids, dev_uuid, sym_uuid)
    return symbols_by_uuid, symbols_by_title, designator_to_symbol_uuids, device_to_symbol_uuids


def _transform_local_pad(
    cx: float,
    cy: float,
    angle_deg: float,
    layer_id: int,
    lx: float,
    ly: float,
) -> tuple[float, float]:
    # Verified empirically against live lceda-pro 4.1.126 across layer=2 angles 0/90/180/270 deg:
    # flipping a component to Bottom Layer (layerId==2) mirrors local Y (my = -ly), then rotates by +angle.
    my = -ly if layer_id == 2 else ly
    rad = math.radians(angle_deg)
    cos_a = math.cos(rad)
    sin_a = math.sin(rad)
    ax = cx + lx * cos_a - my * sin_a
    ay = cy + lx * sin_a + my * cos_a
    return ax, ay


def _bbox_from_path(path_obj: Any) -> tuple[float, float, float, float] | None:
    """Extract conservative axis-aligned bounding box (x1, y1, x2, y2) iteratively (immune to deep-nesting RecursionError)."""
    xs: list[float] = []
    ys: list[float] = []
    stack: list[Any] = [path_obj]
    visited = 0
    max_nodes = 200_000

    while stack and visited < max_nodes:
        node = stack.pop()
        visited += 1
        if not isinstance(node, list) or not node:
            continue
        if isinstance(node[0], list):
            for sub in reversed(node):
                stack.append(sub)
            continue
        # Circle format: ["CIRCLE", cx, cy, radius] (e.g. mounting-hole or circular PROHIBIT keepout)
        if node[0] == "CIRCLE" and len(node) >= 4 and all(isinstance(v, (int, float)) for v in node[1:4]):
            cx, cy, r = float(node[1]), float(node[2]), abs(float(node[3]))
            xs.extend([cx - r, cx + r])
            ys.extend([cy - r, cy + r])
            continue
        # Rectangle format: ["R", x, y, width, height, ...]
        if node[0] == "R" and len(node) >= 5 and all(isinstance(v, (int, float)) for v in node[1:5]):
            x, y, w, h = float(node[1]), float(node[2]), float(node[3]), float(node[4])
            xs.extend([x, x + w])
            ys.extend([y - h, y])
            continue
        # Polyline format: [x0, y0, "L", x1, y1, x2, y2, ...]
        i = 0
        while i < len(node):
            item = node[i]
            if isinstance(item, str):
                if item == "ARC" and i + 3 < len(node):
                    if isinstance(node[i + 2], (int, float)) and isinstance(node[i + 3], (int, float)):
                        xs.append(float(node[i + 2]))
                        ys.append(float(node[i + 3]))
                    i += 4
                    continue
                i += 1
                continue
            if i + 1 < len(node) and isinstance(item, (int, float)) and isinstance(node[i + 1], (int, float)):
                xs.append(float(item))
                ys.append(float(node[i + 1]))
                i += 2
            else:
                i += 1

    if not xs or not ys:
        return None
    return min(xs), min(ys), max(xs), max(ys)


def _polygon_from_path(path_obj: Any) -> list[tuple[float, float]] | None:
    """Extract ordered polygon vertices [(x, y), ...] from an EasyEDA polyline path (e.g. [x0, y0, 'L', x1, y1, ...])."""
    if not isinstance(path_obj, list) or not path_obj:
        return None
    sub = path_obj[0] if isinstance(path_obj[0], list) else path_obj
    if not isinstance(sub, list) or not sub:
        return None
    if sub[0] in ("R", "CIRCLE"):
        return None
    pts: list[tuple[float, float]] = []
    i = 0
    while i < len(sub):
        item = sub[i]
        if isinstance(item, str):
            if item == "ARC" and i + 3 < len(sub):
                if isinstance(sub[i + 2], (int, float)) and isinstance(sub[i + 3], (int, float)):
                    pts.append((float(sub[i + 2]), float(sub[i + 3])))
                i += 4
                continue
            i += 1
            continue
        if i + 1 < len(sub) and isinstance(item, (int, float)) and isinstance(sub[i + 1], (int, float)):
            pts.append((float(item), float(sub[i + 1])))
            i += 2
        else:
            i += 1
    # Remove duplicate consecutive vertices or duplicate closing vertex
    cleaned: list[tuple[float, float]] = []
    for pt in pts:
        if not cleaned or (abs(pt[0] - cleaned[-1][0]) > 1e-6 or abs(pt[1] - cleaned[-1][1]) > 1e-6):
            cleaned.append(pt)
    if len(cleaned) >= 2 and abs(cleaned[0][0] - cleaned[-1][0]) <= 1e-6 and abs(cleaned[0][1] - cleaned[-1][1]) <= 1e-6:
        cleaned.pop()
    return cleaned if len(cleaned) >= 3 else None


def _detect_dnp_flag(attrs: dict[str, str], dev_attrs: dict[str, Any], value_raw: str | None) -> bool:
    """Detect DNP / NC / NM / 空贴 / Add into BOM=No placeholder components."""
    for key in ("Add into BOM", "Add into bom", "Mount", "Populate", "SMT"):
        val = str(attrs.get(key) or dev_attrs.get(key) or "").strip().lower()
        if val in ("no", "false", "0", "dnp", "nc"):
            return True
    for key in ("DNP", "DNI", "Not Mounted"):
        val = str(attrs.get(key) or dev_attrs.get(key) or "").strip().lower()
        if val in ("yes", "true", "1", "dnp"):
            return True
    if is_dnp_text(value_raw) or is_dnp_text(attrs.get("Name")) or is_dnp_text(attrs.get("Comment")):
        return True
    return False


def load_json_snapshot(json_path: str | Path) -> ProjectSnapshot:
    """Load a portable JSON board snapshot (used for offline benchmarks, examples, and unit tests)."""
    p = Path(json_path).resolve()
    raw = json.loads(p.read_text(encoding="utf-8-sig"))
    snap = ProjectSnapshot(
        project_name=raw.get("board_name") or p.stem,
        project_path=str(p).replace("\\", "/"),
        mode="json_snapshot",
    )
    for c in raw.get("components", []):
        pads: dict[str, PadInfo] = {}
        for pnum, pv in c.get("pads", {}).items():
            pads[str(pnum)] = PadInfo(
                pad_number=str(pnum),
                net=str(pv.get("net", "")),
                symbol_name=pv.get("symbol_name"),
                x_mil=float(pv["x_mil"]) if pv.get("x_mil") is not None else None,
                y_mil=float(pv["y_mil"]) if pv.get("y_mil") is not None else None,
                layer=int(pv["layer"]) if pv.get("layer") is not None else 1,
                coord_source="cli_rotated",
            )
        snap.components.append(
            ComponentInfo(
                primitive_id=str(c.get("primitive_id") or c["designator"]),
                designator=str(c["designator"]),
                kind=str(c.get("kind") or "OTHER"),
                lcsc_part=c.get("lcsc_part"),
                manufacturer_part=c.get("manufacturer_part"),
                footprint_name=c.get("footprint"),
                value_raw=str(c["value"]) if c.get("value") is not None else None,
                datasheet_url=c.get("datasheet_url"),
                pdf_id=c.get("pdf_id") or c.get("manufacturer_part") or c.get("lcsc_part"),
                layer=int(c.get("layer", 1) or 1),
                pads=pads,
                dnp=bool(c.get("dnp")) or is_dnp_text(str(c["value"]) if c.get("value") is not None else None),
            )
        )
    for ln in (raw.get("lines") or raw.get("traces") or []):
        snap.traces.append(
            TraceSegment(
                trace_id=str(ln["id"]),
                net=str(ln.get("net", "")),
                layer=int(ln.get("layer", 1)),
                start_x_mil=float(ln["startX"] if "startX" in ln else ln["start_x_mil"]),
                start_y_mil=float(ln["startY"] if "startY" in ln else ln["start_y_mil"]),
                end_x_mil=float(ln["endX"] if "endX" in ln else ln["end_x_mil"]),
                end_y_mil=float(ln["endY"] if "endY" in ln else ln["end_y_mil"]),
                width_mil=float(ln.get("width", ln.get("width_mil", 0.0))),
            )
        )
    for v in raw.get("vias", []):
        snap.vias.append(
            ViaInfo(
                via_id=str(v["id"]),
                net=str(v.get("net", "")),
                center_x_mil=float(v["centerX"]),
                center_y_mil=float(v["centerY"]),
                via_diameter_mil=float(v.get("viaDiameter", 20.0)),
                hole_diameter_mil=float(v.get("holeDiameter", 12.0)),
            )
        )
    for pr in raw.get("pours", []):
        snap.pours.append(
            PourInfo(
                pour_id=str(pr["id"]),
                net=str(pr.get("net", "")),
                layer=int(pr.get("layer", 1)),
                x1_mil=float(pr["x1_mil"]),
                y1_mil=float(pr["y1_mil"]),
                x2_mil=float(pr["x2_mil"]),
                y2_mil=float(pr["y2_mil"]),
            )
        )
    for kz in raw.get("keepout_zones", []):
        snap.keepout_zones.append(
            KeepoutZone(
                zone_id=str(kz["zone_id"]),
                layer=int(kz.get("layer", 1)),
                x1_mil=float(kz["x1_mil"]),
                y1_mil=float(kz["y1_mil"]),
                x2_mil=float(kz["x2_mil"]),
                y2_mil=float(kz["y2_mil"]),
                description=str(kz.get("description", "")),
                prohibit_types=list(kz.get("prohibit_types", ["COPPER", "TRACE", "VIA"])),
                polygon_mil=[(float(pt[0]), float(pt[1])) for pt in kz["polygon_mil"]] if kz.get("polygon_mil") else None,
            )
        )
    return snap


def parse_eprj3_offline(project_path: str | Path) -> ProjectSnapshot:
    """Parse an .eprj3 folder project, .epro2 archive, or portable .json snapshot offline."""
    p = Path(project_path)
    if p.is_file() and p.suffix.lower() == ".json":
        return load_json_snapshot(p)

    is_epro2 = p.is_file() and p.suffix.lower() == ".epro2"
    if is_epro2:
        proj_name, docs = _load_epro2_docs(p.resolve())
        source_label = p.name
        snapshot = ProjectSnapshot(
            project_name=proj_name,
            project_path=str(p.resolve()).replace("\\", "/"),
            mode="offline_only",
        )
        symbols_by_uuid: dict[str, dict[str, str]] = {}
        symbols_by_title: dict[str, dict[str, str]] = {}
        des_to_sym_uuid: dict[str, str] = {}
        dev_to_sym_uuid: dict[str, str] = {}
    else:
        proj_dir, proj_name = _resolve_project_dir(p)
        pcb_files = sorted((proj_dir / "pcb").glob("*.epcb2")) if (proj_dir / "pcb").exists() else []

        snapshot = ProjectSnapshot(
            project_name=proj_name,
            project_path=str(p.resolve()).replace("\\", "/"),
            mode="offline_only",
        )

        if not pcb_files:
            snapshot.warnings.append(f"No .epcb2 file found under {proj_dir / 'pcb'}")
            return snapshot

        # Prefer non-CBB main PCB files, breaking ties by largest file size (avoids picking tiny CBB1.epcb2 stubs!)
        pcb_files_ranked = sorted(
            pcb_files,
            key=lambda f: (f.stem.upper().startswith("CBB"), -f.stat().st_size, f.name.lower()),
        )
        pcb_file = pcb_files_ranked[0]
        source_label = pcb_file.name
        if len(pcb_files) > 1:
            snapshot.warnings.append(f"Multiple .epcb2 files found; auditing main PCB: {pcb_file.name}")

        docs = _parse_e2_stream(pcb_file)
        # Seed symbol pin maps from schematic *.esch2 sheets first (sch/**/*.esch2 and sheet/*.esch2),
        # then merge with embedded SYMBOL docs in .epcb2 so missing .epcb2 symbols still resolve cleanly.
        symbols_by_uuid, symbols_by_title, des_to_sym_uuid, dev_to_sym_uuid = _collect_schematic_symbol_maps(proj_dir)

    devices: dict[str, dict[str, Any]] = {}
    footprints: dict[str, dict[str, Any]] = {}
    pcb_candidates: list[dict[str, Any]] = []

    for doc in docs:
        dt = doc["head"].get("docType")
        uuid = doc["head"].get("uuid", "")
        if dt == "DEVICE":
            for head, payload in doc["records"]:
                if head.get("type") == "META":
                    devices[uuid] = payload
                    break
        elif dt == "SYMBOL":
            sym_uuid, title, pin_map = _extract_symbol_pin_map(doc)
            if sym_uuid and pin_map:
                symbols_by_uuid.setdefault(sym_uuid, {}).update(pin_map)
            if title and pin_map:
                symbols_by_title.setdefault(title, {}).update(pin_map)
        elif dt in ("SCH_PAGE", "SCH", "SHEET"):
            comp_attrs_sch: dict[str, dict[str, str]] = {}
            for head, payload in doc["records"]:
                if head.get("type") == "ATTR":
                    parent_id = str(payload.get("parentId", ""))
                    key = str(payload.get("key", ""))
                    val = payload.get("value")
                    if parent_id and key and val is not None:
                        comp_attrs_sch.setdefault(parent_id, {})[key] = str(val)
            for attrs_s in comp_attrs_sch.values():
                sym_uuid = attrs_s.get("Symbol", "").strip()
                des = attrs_s.get("Designator", "").strip()
                dev_uuid = attrs_s.get("Device", "").strip()
                if sym_uuid:
                    if des:
                        lst = des_to_sym_uuid.setdefault(des, [])
                        if sym_uuid not in lst:
                            lst.append(sym_uuid)
                        base_d = _base_designator(des)
                        if base_d != des:
                            lst_b = des_to_sym_uuid.setdefault(base_d, [])
                            if sym_uuid not in lst_b:
                                lst_b.append(sym_uuid)
                    if dev_uuid:
                        lst_d = dev_to_sym_uuid.setdefault(dev_uuid, [])
                        if sym_uuid not in lst_d:
                            lst_d.append(sym_uuid)
        elif dt == "FOOTPRINT":
            title = ""
            origin_x = 0.0
            origin_y = 0.0
            raw_fp_pads: list[tuple[str, float, float, int]] = []
            for head, payload in doc["records"]:
                t = head.get("type")
                if t == "CANVAS":
                    origin_x = float(payload.get("originX", 0.0) or 0.0)
                    origin_y = float(payload.get("originY", 0.0) or 0.0)
                elif t == "META":
                    title = str(payload.get("title", ""))
                elif t == "PAD":
                    pnum = str(payload.get("num", ""))
                    if pnum:
                        raw_fp_pads.append((
                            pnum,
                            float(payload.get("centerX", 0.0)),
                            float(payload.get("centerY", 0.0)),
                            int(payload.get("layerId", 1) or 1),
                        ))
            pads: dict[str, tuple[float, float, int]] = {
                pnum: (px - origin_x, py - origin_y, play)
                for pnum, px, py, play in raw_fp_pads
            }
            footprints[uuid] = {"title": title, "pads": pads}
        elif dt == "PCB":
            pcb_candidates.append(doc)

    if not pcb_candidates:
        snapshot.warnings.append(f"No main PCB document found inside {source_label}")
        return snapshot

    # Rank multiple PCB documents cleanly by (component_count, routing_primitive_count) instead of last-one-wins
    def _pcb_score(d: dict[str, Any]) -> tuple[int, int]:
        c_cnt = sum(1 for h, _ in d["records"] if h.get("type") == "COMPONENT")
        r_cnt = sum(1 for h, _ in d["records"] if h.get("type") in ("LINE", "VIA", "POUR", "REGION"))
        return (c_cnt, r_cnt)

    pcb_main = max(pcb_candidates, key=_pcb_score)
    if len(pcb_candidates) > 1:
        main_title = next((p.get("title") for h, p in pcb_main["records"] if h.get("type") == "META"), "")
        snapshot.warnings.append(
            f"Multiple PCB documents ({len(pcb_candidates)}) found inside {source_label}; selected '{main_title or pcb_main['head'].get('uuid')}'."
        )

    raw_comps: dict[str, dict[str, Any]] = {}
    comp_attrs: dict[str, dict[str, str]] = {}
    pad_nets: dict[str, dict[str, str]] = {}

    for head, payload in pcb_main["records"]:
        t = head.get("type")
        rid = str(head.get("id", ""))
        if t == "COMPONENT":
            raw_comps[rid] = payload
        elif t == "ATTR":
            parent_id = str(payload.get("parentId", ""))
            key = str(payload.get("key", ""))
            val = payload.get("value")
            if parent_id and key and val is not None:
                comp_attrs.setdefault(parent_id, {})[key] = str(val)
        elif t == "PAD_NET":
            if rid.startswith("["):
                try:
                    arr = json.loads(rid)
                    if len(arr) >= 3:
                        pad_nets.setdefault(str(arr[1]), {})[str(arr[2])] = str(payload.get("padNet", ""))
                except json.JSONDecodeError:
                    pass
        elif t == "LINE":
            snapshot.traces.append(
                TraceSegment(
                    trace_id=rid,
                    net=str(payload.get("netName", "")),
                    layer=int(payload.get("layerId", 1) or 1),
                    start_x_mil=float(payload.get("startX", 0.0)),
                    start_y_mil=float(payload.get("startY", 0.0)),
                    end_x_mil=float(payload.get("endX", 0.0)),
                    end_y_mil=float(payload.get("endY", 0.0)),
                    width_mil=float(payload.get("width", 0.0) or 0.0),
                )
            )
        elif t == "VIA":
            snapshot.vias.append(
                ViaInfo(
                    via_id=rid,
                    net=str(payload.get("netName", "")),
                    center_x_mil=float(payload.get("centerX", 0.0)),
                    center_y_mil=float(payload.get("centerY", 0.0)),
                    via_diameter_mil=float(payload.get("viaDiameter", 20.0) or 20.0),
                    hole_diameter_mil=float(payload.get("holeDiameter", 12.0) or 12.0),
                )
            )
        elif t == "POUR":
            bb = _bbox_from_path(payload.get("path"))
            if bb:
                snapshot.pours.append(
                    PourInfo(
                        pour_id=rid,
                        net=str(payload.get("netName", "")),
                        layer=int(payload.get("layerId", 1) or 1),
                        x1_mil=bb[0],
                        y1_mil=bb[1],
                        x2_mil=bb[2],
                        y2_mil=bb[3],
                    )
                )
        elif t == "REGION":
            prohibit = payload.get("prohibitType") or []
            if prohibit:
                bb = _bbox_from_path(payload.get("path"))
                if bb:
                    raw_zname = str(payload.get("name") or "").strip()
                    if (not raw_zname or raw_zname.upper() == "PROHIBIT") and rid:
                        zone_id = f"PROHIBIT_{rid[:8]}"
                    else:
                        zone_id = raw_zname or rid
                    # Preserve exact circular geometry for single-CIRCLE keepouts (avoids 45-deg AABB corner false positives)
                    circ_center: tuple[float, float] | None = None
                    circ_radius: float | None = None
                    raw_path = payload.get("path")
                    if (
                        isinstance(raw_path, list)
                        and len(raw_path) == 1
                        and isinstance(raw_path[0], list)
                        and len(raw_path[0]) >= 4
                        and raw_path[0][0] == "CIRCLE"
                        and all(isinstance(v, (int, float)) for v in raw_path[0][1:4])
                    ):
                        circ_center = (float(raw_path[0][1]), float(raw_path[0][2]))
                        circ_radius = abs(float(raw_path[0][3]))
                    poly_pts = None if circ_center is not None else _polygon_from_path(raw_path)
                    snapshot.keepout_zones.append(
                        KeepoutZone(
                            zone_id=zone_id,
                            layer=int(payload.get("layerId", 1) or 1),
                            x1_mil=bb[0],
                            y1_mil=bb[1],
                            x2_mil=bb[2],
                            y2_mil=bb[3],
                            description=f"PCB prohibit region ({','.join(map(str, prohibit))})",
                            prohibit_types=[str(x) for x in prohibit],
                            circle_center_mil=circ_center,
                            circle_radius_mil=circ_radius,
                            polygon_mil=poly_pts,
                        )
                    )

    for cid, cp in raw_comps.items():
        # Merge inline cp["attrs"] (used by some converted/multi-sheet .epcb2 boards) with top-level ATTR records
        inline_attrs = cp.get("attrs") if isinstance(cp.get("attrs"), dict) else {}
        attrs = {str(k): str(v) for k, v in inline_attrs.items() if v is not None}
        attrs.update(comp_attrs.get(cid, {}))

        des = attrs.get("Designator", cid)
        dev_meta = devices.get(attrs.get("Device", ""), {})
        dev_attrs = dev_meta.get("attributes", {}) if isinstance(dev_meta, dict) else {}
        # Footprint UUID can live on COMPONENT ATTR *or* on DEVICE.attributes.Footprint (verified on H610-eprj3!)
        fp_uuid = attrs.get("Footprint") or dev_attrs.get("Footprint") or ""
        fp_info = footprints.get(fp_uuid, {})

        # Resolve merged symbol pin map from schematic (.esch2, including multi-unit U1.1/U1.2/U1A/U1B) + PCB (.epcb2)
        sym_pin_map: dict[str, str] = {}
        dev_uuid = attrs.get("Device", "")
        cand_uuids: list[str] = []
        for single in (attrs.get("Symbol", ""), dev_attrs.get("Symbol", "")):
            if single and single not in cand_uuids:
                cand_uuids.append(single)
        for seq in (
            des_to_sym_uuid.get(des, []),
            des_to_sym_uuid.get(_base_designator(des), []),
            dev_to_sym_uuid.get(dev_uuid, []),
        ):
            for u in seq:
                if u and u not in cand_uuids:
                    cand_uuids.append(u)
        for cand_uuid in cand_uuids:
            if cand_uuid in symbols_by_uuid:
                for pnum_k, pname_v in symbols_by_uuid[cand_uuid].items():
                    sym_pin_map.setdefault(pnum_k, pname_v)
        if not sym_pin_map:
            dev_title = str(dev_meta.get("title", ""))
            mfr_part = str(dev_attrs.get("Manufacturer Part", ""))
            for stitle, smap in symbols_by_title.items():
                if (dev_title and dev_title in stitle) or (mfr_part and mfr_part in stitle):
                    sym_pin_map = smap
                    break

        cx, ok_x = _safe_float(cp.get("x"), 0.0)
        cy, ok_y = _safe_float(cp.get("y"), 0.0)
        raw_angle = cp.get("angle") if cp.get("angle") is not None else cp.get("rotation")
        angle, ok_a = _safe_float(raw_angle, 0.0)
        layer_id, ok_l = _safe_int(cp.get("layerId"), 1)
        if not (ok_x and ok_y and ok_a and ok_l):
            snapshot.warnings.append(f"Malformed transform fields on component {des} ({cid}); defaulted invalid values.")

        c_pads: dict[str, PadInfo] = {}
        fp_pads: dict[str, tuple[float, float, int]] = fp_info.get("pads", {})
        net_map = pad_nets.get(cid, {})

        all_pad_nums = set(fp_pads.keys()) | set(net_map.keys())
        for pnum in sorted(all_pad_nums, key=lambda x: (not x.isdigit(), int(x) if x.isdigit() else 0, x)):
            net_name = net_map.get(pnum, "")
            sname = sym_pin_map.get(pnum)
            if pnum in fp_pads:
                lx, ly, pad_layer = fp_pads[pnum]
                ax, ay = _transform_local_pad(cx, cy, angle, layer_id, lx, ly)
                eff_layer = 2 if (layer_id == 2 and pad_layer == 1) else (1 if (layer_id == 2 and pad_layer == 2) else pad_layer)
                c_pads[pnum] = PadInfo(
                    pad_number=pnum,
                    net=net_name,
                    symbol_name=sname,
                    x_mil=round(ax, 3),
                    y_mil=round(ay, 3),
                    layer=eff_layer,
                    coord_source="offline_rotated",
                )
            else:
                c_pads[pnum] = PadInfo(pad_number=pnum, net=net_name, symbol_name=sname, coord_source="none")

        lcsc_c = dev_attrs.get("Supplier Part") or attrs.get("Supplier Part") or None
        mfr = dev_attrs.get("Manufacturer Part") or attrs.get("Manufacturer Part") or dev_meta.get("title") or attrs.get("Name") or None
        fp_title = fp_info.get("title") or dev_attrs.get("Supplier Footprint") or attrs.get("PCB Footprint") or None
        merged_dev_attrs = {**attrs, **dev_attrs}
        kind = _infer_component_kind(
            des, len(c_pads), merged_dev_attrs, mfr_part=str(mfr or ""), footprint_name=str(fp_title or "")
        )
        pdf_id = re.sub(r"[^A-Za-z0-9_.-]+", "_", mfr or lcsc_c or des) if kind == "IC" else None

        val_raw = _extract_value_raw(dev_attrs, attrs)
        is_dnp = _detect_dnp_flag(attrs, dev_attrs, val_raw)
        snapshot.components.append(
            ComponentInfo(
                primitive_id=cid,
                designator=des,
                kind=kind,
                lcsc_part=lcsc_c,
                manufacturer_part=mfr,
                footprint_name=fp_title,
                value_raw=val_raw,
                datasheet_url=dev_attrs.get("Datasheet") or None,
                pdf_id=pdf_id,
                x_mil=cx,
                y_mil=cy,
                rotation_deg=angle,
                layer=layer_id,
                pads=c_pads,
                dnp=is_dnp,
            )
        )

    return snapshot
