from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

from .models import ComponentInfo, PadInfo, ProjectSnapshot


def _validate_live_cli_project_path(project_path: str | Path) -> tuple[bool, str, str]:
    """
    Validate that a project path is a .eprj3 project compatible with live `lceda-pro open`.
    Single-file .epro2/.epro archives and offline .json snapshots degrade gracefully instead of stalling CLI.
    """
    p = Path(project_path)
    resolved = p.resolve()
    suf = resolved.suffix.lower()
    if suf in (".epro2", ".epro"):
        return (
            False,
            "",
            f"UNSUPPORTED_LIVE_CLI_FORMAT: live lceda-pro CLI requires an unpacked .eprj3 project, not '{suf}' archive. "
            "Offline parsing works directly on .epro2; open/save as .eprj3 in JLCEDA Pro v4.1+ for live canvas highlighting.",
        )
    if suf == ".json":
        return (
            False,
            "",
            "UNSUPPORTED_LIVE_CLI_FORMAT: portable .json snapshots are offline-only and cannot be opened in live lceda-pro CLI.",
        )
    if resolved.exists() and resolved.is_dir():
        eprj_files = list(resolved.glob("*.eprj3"))
        if not eprj_files:
            return False, "", f"UNSUPPORTED_LIVE_CLI_FORMAT: directory '{resolved.name}' does not contain a .eprj3 file."
        resolved = eprj_files[0]
    elif suf != ".eprj3":
        return False, "", f"UNSUPPORTED_LIVE_CLI_FORMAT: expected .eprj3 project, got '{resolved.name}'."
    return True, str(resolved).replace("\\", "/"), ""


def detect_cli_executable() -> dict[str, Any]:
    """Detect installed lceda-pro / easyeda-pro desktop CLI executable."""
    candidates: list[tuple[str, str]] = []
    for name in ("lceda-pro", "easyeda-pro"):
        found = shutil.which(name)
        if found:
            candidates.append((name, found))

    # Fallback common Windows install paths
    for edition, p in (
        ("lceda-pro", r"E:\Program Files\lceda-pro\lceda-pro.exe"),
        ("lceda-pro", r"C:\Program Files\lceda-pro\lceda-pro.exe"),
        ("easyeda-pro", r"C:\Program Files\easyeda-pro\easyeda-pro.exe"),
    ):
        if Path(p).exists() and not any(c[1].lower() == p.lower() for c in candidates):
            candidates.append((edition, p))

    if not candidates:
        return {"ok": False, "error": "Neither lceda-pro nor easyeda-pro executable was found."}

    edition, exe = candidates[0]
    doctor = _run_cli(exe, ["doctor"], timeout=15)
    mode = _run_cli(exe, ["mode", "query"], timeout=15)
    return {
        "ok": True,
        "edition": edition,
        "executable": exe.replace("\\", "/"),
        "doctor": doctor.get("value") if doctor.get("ok") else doctor,
        "mode": mode.get("value") if mode.get("ok") else mode,
    }


def _run_cli(exe: str, args: list[str], timeout: int = 45) -> dict[str, Any]:
    try:
        proc = subprocess.run(
            [exe, *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": {"code": "TIMEOUT", "message": f"CLI timed out after {timeout}s"}}
    except Exception as exc:
        return {"ok": False, "error": {"code": "SPAWN_ERROR", "message": str(exc)}}

    out = (proc.stdout or "").strip()
    if not out:
        return {
            "ok": False,
            "error": {"code": "EMPTY_OUTPUT", "message": (proc.stderr or f"exit={proc.returncode}").strip()},
        }
    try:
        return json.loads(out)
    except json.JSONDecodeError:
        return {"ok": proc.returncode == 0, "raw": out}


def enrich_snapshot_with_live_cli(
    snapshot: ProjectSnapshot,
    highlight_net: str | None = None,
    focus_mil: tuple[float, float] | None = None,
    keep_session_open: bool = False,
) -> tuple[ProjectSnapshot, dict[str, Any]]:
    """
    Merge live lceda-pro CLI rotated pad coordinates & DRC into an offline snapshot,
    and optionally highlight a net / focus coordinates in the open editor window.
    Gracefully preserves offline snapshot if CLI is unavailable or project cannot load.
    """
    ok_path, proj_path, path_err = _validate_live_cli_project_path(snapshot.project_path)
    if not ok_path:
        snapshot.warnings.append(f"Live CLI skipped; staying in offline_only mode: {path_err}")
        return snapshot, {"cli_used": False, "reason": path_err}

    det = detect_cli_executable()
    if not det.get("ok"):
        snapshot.warnings.append(f"CLI unavailable; staying in offline_only mode: {det.get('error')}")
        return snapshot, {"cli_used": False, "reason": det.get("error")}

    exe = det["executable"]

    # Check if project is already open in an existing session; otherwise open a visible window
    sessions_resp = _run_cli(exe, ["session", "list"], timeout=15)
    existing_sid = None
    session_origin = None
    created_session = False
    if sessions_resp.get("ok") and isinstance(sessions_resp.get("value"), list):
        for s in sessions_resp["value"]:
            sp = (s.get("path") or "").replace("\\", "/").lower()
            if sp and sp == proj_path.lower() and s.get("status") == "alive":
                existing_sid = s["sessionId"]
                session_origin = s.get("origin")
                break

    sid = existing_sid
    if not sid:
        open_resp = _run_cli(exe, ["open", "--path", proj_path], timeout=30)
        if not open_resp.get("ok"):
            msg = open_resp.get("error", {}).get("message", str(open_resp))
            snapshot.warnings.append(f"CLI open failed; staying in offline_only mode: {msg}")
            return snapshot, {"cli_used": False, "reason": msg}
        sid = open_resp["value"]["sessionId"]
        session_origin = "cli"
        created_session = True

    try:
        # Poll getReadyState until ready (verified necessary on v4.1.126 after open)
        ready = False
        for _ in range(15):
            st = _run_cli(exe, ["invoke", "--session", sid, "--code", "return await eda.dmt_Project.getReadyState();"], timeout=15)
            if st.get("ok") and st.get("value") == "ready":
                ready = True
                break
            time.sleep(1.0)

        if not ready:
            snapshot.warnings.append(
                "CLI project did not reach readyState=='ready' (check whether project is inside APP_PROJECT_DIR); staying in offline_only mode."
            )
            return snapshot, {"cli_used": False, "reason": "PROJECT_NOT_READY"}

        js_code = r"""
const args = __CLI__.args || {};
const pcbs = await eda.dmt_Pcb.getAllPcbsInfo();
if (!Array.isArray(pcbs) || pcbs.length === 0) {
  return { ok: false, reason: 'NO_PCB_DOCUMENT' };
}
const pcbUuid = pcbs[0].uuid;
await eda.dmt_EditorControl.openDocument(pcbUuid);
await eda.dmt_EditorControl.waitForDocumentReady(pcbUuid, 15000);

const allComps = await eda.pcb_PrimitiveComponent.getAll();
const compOut = [];
for (const c of allComps) {
  const cid = c.getState_PrimitiveId();
  const pins = await eda.pcb_PrimitiveComponent.getAllPinsByPrimitiveId(cid);
  compOut.push({
    id: cid,
    des: c.getState_Designator(),
    x: c.getState_X(),
    y: c.getState_Y(),
    rot: c.getState_Rotation(),
    layer: c.getState_Layer(),
    sup: c.getState_SupplierId ? c.getState_SupplierId() : null,
    mfr: c.getState_ManufacturerId ? c.getState_ManufacturerId() : null,
    pins: pins.map(p => ({
      pad: String(p.getState_PadNumber()),
      net: p.getState_Net() || '',
      x: p.getState_X(),
      y: p.getState_Y(),
      layer: p.getState_Layer()
    }))
  });
}

let highlighted = false;
let navigated = false;
if (args.highlight_net) {
  try { highlighted = Boolean(await eda.pcb_Net.highlightNet(args.highlight_net)); } catch {}
}
if (Array.isArray(args.focus_mil) && args.focus_mil.length === 2) {
  try { navigated = Boolean(await eda.pcb_Document.navigateToCoordinates(args.focus_mil[0], args.focus_mil[1])); } catch {}
}

let drcCount = null;
try {
  const drc = await eda.pcb_Drc.check(false, false, true);
  if (Array.isArray(drc)) {
    drcCount = drc.reduce((acc, g) => acc + (g.count || 0), 0);
  }
} catch {}

return { ok: true, components: compOut, highlighted, navigated, drcCount };
"""
        inv_args = json.dumps({
            "highlight_net": highlight_net,
            "focus_mil": list(focus_mil) if focus_mil else None,
        })
        inv = _run_cli(exe, ["invoke", "--session", sid, "--code", js_code, "--args", inv_args], timeout=60)
        if not inv.get("ok") or not isinstance(inv.get("value"), dict) or not inv["value"].get("ok"):
            snapshot.warnings.append(f"CLI PCB read failed; staying in offline_only mode: {inv}")
            return snapshot, {"cli_used": False, "reason": str(inv)}

        val = inv["value"]
        by_des: dict[str, ComponentInfo] = {c.designator: c for c in snapshot.components}
        for rc in val["components"]:
            comp = by_des.get(rc["des"])
            if comp is None:
                comp = ComponentInfo(primitive_id=rc["id"], designator=rc["des"])
                snapshot.components.append(comp)
                by_des[rc["des"]] = comp
            comp.x_mil = rc["x"]
            comp.y_mil = rc["y"]
            comp.rotation_deg = rc["rot"]
            comp.layer = rc["layer"]
            if rc.get("sup") and not comp.lcsc_part:
                comp.lcsc_part = rc["sup"]
            if rc.get("mfr") and not comp.manufacturer_part:
                comp.manufacturer_part = rc["mfr"]
            for rp in rc["pins"]:
                existing_sym = comp.pads[rp["pad"]].symbol_name if rp["pad"] in comp.pads else None
                comp.pads[rp["pad"]] = PadInfo(
                    pad_number=rp["pad"],
                    net=rp["net"],
                    x_mil=rp["x"],
                    y_mil=rp["y"],
                    layer=rp["layer"],
                    coord_source="cli_rotated",
                    symbol_name=existing_sym,
                )

        snapshot.mode = "online_merged"
        snapshot.drc_summary = {"total_violations": val.get("drcCount")}
        return snapshot, {
            "cli_used": True,
            "highlighted": val.get("highlighted", False),
            "navigated": val.get("navigated", False),
            "drc_violations": val.get("drcCount"),
        }
    finally:
        if not keep_session_open and (created_session or session_origin == "cli"):
            _run_cli(exe, ["session", "close", "--session", sid, "--destroy"], timeout=15)


def highlight_and_focus_finding(
    project_path: str | Path,
    highlight_net: str | None = None,
    focus_mil: tuple[float, float] | list[float] | None = None,
    clear_previous: bool = True,
    keep_session_open: bool = True,
) -> dict[str, Any]:
    """
    Highlight a suspect/failing net and pan the live JLCEDA Pro / EasyEDA Pro canvas directly
    to the finding's (x_mil, y_mil) coordinates so the engineer can inspect and fix it immediately.
    """
    if not highlight_net and not focus_mil:
        return {"ok": False, "error": "Provide at least one of highlight_net or focus_mil."}

    if focus_mil is not None:
        if len(focus_mil) != 2 or not all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v)) for v in focus_mil):
            return {"ok": False, "cli_used": False, "error": f"INVALID_COORDINATES: focus_mil must be two finite numbers, got {focus_mil!r}."}

    ok_path, proj_str, path_err = _validate_live_cli_project_path(project_path)
    if not ok_path:
        return {"ok": False, "cli_used": False, "error": path_err}

    det = detect_cli_executable()
    if not det.get("ok"):
        return {"ok": False, "cli_used": False, "error": det.get("error")}

    exe = det["executable"]

    sessions_resp = _run_cli(exe, ["session", "list"], timeout=15)
    sid = None
    session_origin = None
    created_session = False
    if sessions_resp.get("ok") and isinstance(sessions_resp.get("value"), list):
        for s in sessions_resp["value"]:
            sp = (s.get("path") or "").replace("\\", "/").lower()
            if sp and sp == proj_str.lower() and s.get("status") == "alive":
                sid = s["sessionId"]
                session_origin = s.get("origin")
                break

    if not sid:
        open_resp = _run_cli(exe, ["open", "--path", proj_str], timeout=30)
        if not open_resp.get("ok"):
            return {
                "ok": False,
                "cli_used": False,
                "error": open_resp.get("error", {}).get("message", str(open_resp)),
            }
        sid = open_resp["value"]["sessionId"]
        session_origin = "cli"
        created_session = True

    succeeded = False
    try:
        ready = False
        for _ in range(15):
            st = _run_cli(exe, ["invoke", "--session", sid, "--code", "return await eda.dmt_Project.getReadyState();"], timeout=15)
            if st.get("ok") and st.get("value") == "ready":
                ready = True
                break
            time.sleep(1.0)
        if not ready:
            return {"ok": False, "cli_used": False, "error": "PROJECT_NOT_READY"}

        js_code = r"""
const args = __CLI__.args || {};
const pcbs = await eda.dmt_Pcb.getAllPcbsInfo();
if (!Array.isArray(pcbs) || pcbs.length === 0) {
  return { ok: false, error: 'NO_PCB_DOCUMENT' };
}
const pcbUuid = pcbs[0].uuid;
await eda.dmt_EditorControl.openDocument(pcbUuid);
await eda.dmt_EditorControl.waitForDocumentReady(pcbUuid, 15000);

let cleared = false;
if (args.clear_previous && eda.pcb_Net && typeof eda.pcb_Net.unhighlightAllNets === 'function') {
  try { cleared = Boolean(await eda.pcb_Net.unhighlightAllNets()); } catch {}
}
let netExists = null;
if (args.highlight_net && eda.pcb_Net && typeof eda.pcb_Net.getAllNetsName === 'function') {
  try {
    const allNets = await eda.pcb_Net.getAllNetsName();
    if (Array.isArray(allNets)) {
      netExists = allNets.includes(args.highlight_net);
    }
  } catch {}
}
let highlighted = false;
if (args.highlight_net) {
  if (netExists === false) {
    highlighted = false;
  } else {
    try { highlighted = Boolean(await eda.pcb_Net.highlightNet(args.highlight_net)); } catch {}
  }
}
let navigated = false;
if (Array.isArray(args.focus_mil) && args.focus_mil.length === 2) {
  try { navigated = Boolean(await eda.pcb_Document.navigateToCoordinates(args.focus_mil[0], args.focus_mil[1])); } catch {}
}
return { ok: true, pcbUuid, cleared, netExists, highlighted, navigated };
"""
        inv_args = json.dumps({
            "highlight_net": highlight_net,
            "focus_mil": list(focus_mil) if focus_mil is not None else None,
            "clear_previous": bool(clear_previous),
        })
        inv = _run_cli(exe, ["invoke", "--session", sid, "--code", js_code, "--args", inv_args], timeout=45)
        if not inv.get("ok") or not isinstance(inv.get("value"), dict) or not inv["value"].get("ok"):
            return {"ok": False, "cli_used": True, "error": str(inv)}
        val = inv["value"]
        succeeded = True
        out_res: dict[str, Any] = {
            "ok": True,
            "cli_used": True,
            "session_id": sid,
            "pcb_uuid": val.get("pcbUuid"),
            "cleared_previous": val.get("cleared", False),
            "net_exists_on_pcb": val.get("netExists"),
            "highlighted": val.get("highlighted", False),
            "navigated": val.get("navigated", False),
            "highlight_net": highlight_net,
            "focus_mil": list(focus_mil) if focus_mil is not None else None,
        }
        if val.get("netExists") is False:
            out_res["warning"] = f"NET_NOT_FOUND_ON_PCB: net '{highlight_net}' does not exist in PCB netlist."
        return out_res
    finally:
        # Always destroy newly opened CLI sessions on failure/timeout (or when keep_session_open=False) to prevent zombie windows
        if (created_session or session_origin == "cli") and (not keep_session_open or not succeeded):
            _run_cli(exe, ["session", "close", "--session", sid, "--destroy"], timeout=15)
