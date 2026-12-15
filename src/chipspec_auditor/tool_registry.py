from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable

from .cli_bridge import enrich_snapshot_with_live_cli, highlight_and_focus_finding
from .discovery import (
    EngineeringBaselines,
    diff_audit_snapshots,
    discover_board,
    inspect_ic_context,
)
from .eprj3_parser import parse_eprj3_offline
from .keepout import diff_audit_reports, inspect_region_keepout
from .pdf_tools import fetch_datasheet_pdf, read_pdf_pages, resolve_safe_pdf_path, search_pdf_pages
from .report_hydrator import hydrate_audit_report, hydrate_report_file
from .report_renderer import render_audit_report_file, render_html_report, render_markdown_report


def _baselines_from_args(args: dict[str, Any]) -> EngineeringBaselines:
    b = EngineeringBaselines()
    if args.get("local_decoupling_max_mm") is not None:
        b.local_decoupling_max_mm = float(args["local_decoupling_max_mm"])
    if args.get("bulk_cap_max_mm") is not None:
        b.bulk_cap_max_mm = float(args["bulk_cap_max_mm"])
    if args.get("reset_cap_max_mm") is not None:
        b.reset_cap_max_mm = float(args["reset_cap_max_mm"])
    return b


def _load_snapshot(project: str, use_live_cli: bool = False):
    snap = parse_eprj3_offline(project)
    if use_live_cli and snap.mode != "json_snapshot":
        snap, _ = enrich_snapshot_with_live_cli(snap)
    return snap


# ---------------------------------------------------------------------------
# Single Source of Truth: Tool JSON Schemas shared by MCP, CLI, and eval_runner
# ---------------------------------------------------------------------------

TOOL_SPECS: list[dict[str, Any]] = [
    {
        "name": "discover_board",
        "description": (
            "Zero-hardcoding whole-board discovery for an .eprj3 folder, .epro2 archive, or .json board snapshot. "
            "Returns every IC with auto-discovered audit task IDs (power decoupling with DNP exclusion & ferrite-bead "
            "analog supply tracing, charge-pump flying/storage caps, internal regulator caps, reset/enable/boot, "
            "SPI Flash /WP /HOLD /CS, USB D+/D-, CAN/RS485 multi-hop termination, passive crystal load-cap balance), "
            "board-level USB-C CC1/CC2, I2C pull-up, and UART TX/RX cross-link checks, exact circular/polygon/rectangular "
            "keepout zone audits, and engineering layout baselines."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string", "description": "Path to .eprj3 file/folder, .epro2 archive, or .json board snapshot."},
                "use_live_cli": {"type": "boolean", "default": False, "description": "Merge live lceda-pro CLI rotated pad coords if available."},
                "local_decoupling_max_mm": {"type": "number", "default": 5.0, "description": "Tool engineering baseline for local decoupling cap distance (mm)."},
                "bulk_cap_max_mm": {"type": "number", "default": 10.0, "description": "Tool engineering baseline for bulk cap distance when paired with HF cap (mm)."},
                "reset_cap_max_mm": {"type": "number", "default": 5.0, "description": "Tool engineering baseline for reset pin capacitor distance (mm)."},
            },
            "required": ["project"],
        },
    },
    {
        "name": "inspect_ic_context",
        "description": (
            "Batched multi-IC inspection returning pin symbol/net maps, 2-hop topology subgraphs, "
            "capacitor distances with parallel-decoupling-safe engineering baseline flags, floating regulator EN "
            "downstream load tracking, and a deduplicated compact PDF TOC index (by pdf_id)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string", "description": "Path to .eprj3 file/folder or .json board snapshot."},
                "designators": {
                    "type": "array",
                    "items": {"type": "string"},
                    "minItems": 1,
                    "description": "List of IC designators to inspect in one batched call (e.g. ['U1','U6','U7','U9']).",
                },
                "pdf_dir": {"type": "string", "description": "Optional directory containing cached <pdf_id>.pdf datasheets."},
                "use_live_cli": {"type": "boolean", "default": False},
                "local_decoupling_max_mm": {"type": "number", "default": 5.0},
                "bulk_cap_max_mm": {"type": "number", "default": 10.0},
                "reset_cap_max_mm": {"type": "number", "default": 5.0},
            },
            "required": ["project", "designators"],
        },
    },
    {
        "name": "inspect_region_keepout",
        "description": (
            "Zero-hallucination physical scan of PCB traces, vias, copper pours, and component pads "
            "intruding into a rectangular keepout zone (mil coordinates) on specified copper layers."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string", "description": "Path to .eprj3 file/folder or .json board snapshot."},
                "x1_mil": {"type": "number"},
                "y1_mil": {"type": "number"},
                "x2_mil": {"type": "number"},
                "y2_mil": {"type": "number"},
                "layers": {"type": "array", "items": {"type": "integer"}, "minItems": 1},
                "zone_id": {"type": "string", "default": "custom_region"},
                "description": {"type": "string", "default": ""},
                "prohibit_types": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional keepout prohibit types (e.g. ['TRACK', 'COPPER', 'VIA']).",
                },
            },
            "required": ["project", "x1_mil", "y1_mil", "x2_mil", "y2_mil", "layers"],
        },
    },
    {
        "name": "fetch_and_cache_datasheet",
        "description": (
            "Download and cache a manufacturer datasheet PDF (supporting direct PDF URLs and LCSC HTML pages "
            "with embedded atta.szlcsc.com links) and verify extractable text quality."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "Datasheet PDF URL or LCSC datasheet HTML URL."},
                "pdf_dir": {"type": "string", "description": "Target cache directory for PDFs."},
                "pdf_id": {"type": "string", "description": "Output file stem (<pdf_id>.pdf)."},
                "timeout": {"type": "integer", "default": 20},
            },
            "required": ["url", "pdf_dir", "pdf_id"],
        },
    },
    {
        "name": "search_pdf_pages",
        "description": "Full-text regex search across all pages of a cached datasheet PDF with PUA glyph sanitization.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "pdf_dir": {"type": "string"},
                "pdf_id": {"type": "string"},
                "query": {"type": "string", "description": "Case-insensitive regex query."},
                "max_hits": {"type": "integer", "default": 10},
            },
            "required": ["pdf_dir", "pdf_id", "query"],
        },
    },
    {
        "name": "read_pdf_pages",
        "description": "Read one or multiple pages from a cached datasheet PDF in a single batched call with PUA glyph sanitization.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "pdf_dir": {"type": "string"},
                "pdf_id": {"type": "string"},
                "pages": {"type": "array", "items": {"type": "integer"}, "minItems": 1},
                "max_chars_per_page": {"type": "integer", "default": 4500},
            },
            "required": ["pdf_dir", "pdf_id", "pages"],
        },
    },
    {
        "name": "hydrate_audit_report",
        "description": (
            "Validate strict 3-column finding schema (datasheet_requirement / engineering_baseline / tool_evidence) "
            "and status enums, backfill exact verbatim PDF quotes by (pdf_id, datasheet_page, quote_anchor), "
            "and block false attribution of tool baselines to manufacturer datasheets."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "pdf_dir": {"type": "string", "description": "Directory containing <pdf_id>.pdf files."},
                "draft_path": {"type": "string", "description": "Path to draft report JSON file (mutually exclusive with draft_report)."},
                "draft_report": {"type": "object", "description": "Inline draft report JSON object (mutually exclusive with draft_path)."},
                "out_path": {"type": "string", "description": "Optional output file path to save the hydrated JSON report."},
            },
            "required": ["pdf_dir"],
        },
    },
    {
        "name": "highlight_and_focus_finding",
        "description": (
            "Highlight a net and pan the live JLCEDA Pro / EasyEDA Pro canvas directly to (x_mil, y_mil) "
            "for instant visual inspection of a finding."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string", "description": "Path to local .eprj3 project."},
                "highlight_net": {"type": "string", "description": "Net name to highlight on the PCB."},
                "focus_mil": {
                    "type": "array",
                    "items": {"type": "number"},
                    "minItems": 2,
                    "maxItems": 2,
                    "description": "Target [x_mil, y_mil] coordinates to pan the PCB viewport to.",
                },
                "clear_previous": {"type": "boolean", "default": True},
                "keep_session_open": {"type": "boolean", "default": True},
            },
            "required": ["project"],
        },
    },
    {
        "name": "diff_audit_snapshots",
        "description": (
            "Compute a millimeter-level deterministic before/after verification diff between two board snapshots "
            "(.eprj3 or .json), reporting capacitor distance deltas (mm), resolved/regressed baseline flags, "
            "floating EN fixes, output topology changes, and keepout intrusion reductions."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "before_project": {"type": "string", "description": "Path to pre-fix .eprj3 or .json snapshot."},
                "after_project": {"type": "string", "description": "Path to post-fix .eprj3 or .json snapshot."},
                "local_decoupling_max_mm": {"type": "number", "default": 5.0},
                "bulk_cap_max_mm": {"type": "number", "default": 10.0},
                "reset_cap_max_mm": {"type": "number", "default": 5.0},
            },
            "required": ["before_project", "after_project"],
        },
    },
    {
        "name": "diff_audit_reports",
        "description": "Compare before/after hydrated audit report JSONs to report resolved FAILs, regressions, and status transitions.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "before_path": {"type": "string", "description": "Path to pre-fix report JSON."},
                "after_path": {"type": "string", "description": "Path to post-fix report JSON."},
                "before_report": {"type": "object", "description": "Inline pre-fix report JSON object."},
                "after_report": {"type": "object", "description": "Inline post-fix report JSON object."},
            },
            "required": [],
        },
    },
    {
        "name": "render_audit_report",
        "description": (
            "Zero-dependency offline renderer that converts a hydrated 3-column audit report JSON "
            "(and optional before/after millimeter diff JSON) into a single-file interactive HTML "
            "or GitHub-Flavored Markdown report with color-coded status badges."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "report_path": {"type": "string", "description": "Path to hydrated audit report JSON (mutually exclusive with report_payload)."},
                "report_payload": {"type": "object", "description": "Inline hydrated audit report JSON object (mutually exclusive with report_path)."},
                "out_path": {"type": "string", "description": "Optional output file path (.html or .md); when omitted, returns rendered content inline."},
                "format": {"type": "string", "enum": ["html", "markdown"], "default": "html", "description": "Output format: 'html' or 'markdown'."},
                "diff_path": {"type": "string", "description": "Optional path to diff_audit_snapshots JSON to embed a before/after verification block."},
                "diff_summary": {"type": "object", "description": "Optional inline diff_audit_snapshots JSON object."},
            },
            "required": [],
        },
    },
]

TOOL_SPECS_BY_NAME: dict[str, dict[str, Any]] = {spec["name"]: spec for spec in TOOL_SPECS}


def _handle_discover_board(args: dict[str, Any]) -> dict[str, Any]:
    snap = _load_snapshot(args["project"], use_live_cli=bool(args.get("use_live_cli", False)))
    return discover_board(snap, _baselines_from_args(args))


def _handle_inspect_ic_context(args: dict[str, Any]) -> dict[str, Any]:
    snap = _load_snapshot(args["project"], use_live_cli=bool(args.get("use_live_cli", False)))
    pdf_dir = Path(args["pdf_dir"]) if args.get("pdf_dir") else None
    return inspect_ic_context(snap, list(args["designators"]), pdf_dir=pdf_dir, baselines=_baselines_from_args(args))


def _handle_inspect_region_keepout(args: dict[str, Any]) -> dict[str, Any]:
    snap = _load_snapshot(args["project"])
    return inspect_region_keepout(
        snap,
        float(args["x1_mil"]),
        float(args["y1_mil"]),
        float(args["x2_mil"]),
        float(args["y2_mil"]),
        [int(x) for x in args["layers"]],
        zone_id=str(args.get("zone_id") or "custom_region"),
        description=str(args.get("description") or ""),
        prohibit_types=list(args["prohibit_types"]) if args.get("prohibit_types") else None,
    )


def _handle_fetch_and_cache_datasheet(args: dict[str, Any]) -> dict[str, Any]:
    dest = resolve_safe_pdf_path(Path(args["pdf_dir"]), str(args["pdf_id"]))
    return fetch_datasheet_pdf(str(args["url"]), dest, timeout=int(args.get("timeout", 20)))


def _handle_search_pdf_pages(args: dict[str, Any]) -> dict[str, Any]:
    pdf_path = resolve_safe_pdf_path(Path(args["pdf_dir"]), str(args["pdf_id"]))
    if not pdf_path.exists():
        return {"ok": False, "error": f"PDF not found: {pdf_path}"}
    return search_pdf_pages(pdf_path, str(args["pdf_id"]), str(args["query"]), max_hits=int(args.get("max_hits", 10)))


def _handle_read_pdf_pages(args: dict[str, Any]) -> dict[str, Any]:
    pdf_path = resolve_safe_pdf_path(Path(args["pdf_dir"]), str(args["pdf_id"]))
    if not pdf_path.exists():
        return {"ok": False, "error": f"PDF not found: {pdf_path}"}
    pages = [int(p) for p in args["pages"]]
    return read_pdf_pages(pdf_path, str(args["pdf_id"]), pages, max_chars_per_page=int(args.get("max_chars_per_page", 4500)))


def _handle_hydrate_audit_report(args: dict[str, Any]) -> dict[str, Any]:
    pdf_dir = Path(args["pdf_dir"])
    out_path = Path(args["out_path"]) if args.get("out_path") else None
    if args.get("draft_path"):
        draft_path = Path(args["draft_path"])
        if out_path is not None:
            return hydrate_report_file(draft_path, out_path, pdf_dir)
        data = json.loads(draft_path.read_text(encoding="utf-8-sig"))
        hydrated, summary = hydrate_audit_report(data, pdf_dir)
        return {"summary": summary, "report": hydrated}
    if isinstance(args.get("draft_report"), dict):
        hydrated, summary = hydrate_audit_report(args["draft_report"], pdf_dir)
        if out_path is not None:
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(json.dumps(hydrated, ensure_ascii=False, indent=2), encoding="utf-8")
            summary["output"] = str(out_path)
            return summary
        return {"summary": summary, "report": hydrated}
    return {"ok": False, "error": "Provide either 'draft_path' or 'draft_report'."}


def _handle_highlight_and_focus_finding(args: dict[str, Any]) -> dict[str, Any]:
    focus = args.get("focus_mil")
    focus_pair = (float(focus[0]), float(focus[1])) if isinstance(focus, (list, tuple)) and len(focus) == 2 else None
    return highlight_and_focus_finding(
        args["project"],
        highlight_net=args.get("highlight_net"),
        focus_mil=focus_pair,
        clear_previous=bool(args.get("clear_previous", True)),
        keep_session_open=bool(args.get("keep_session_open", True)),
    )


def _handle_diff_audit_snapshots(args: dict[str, Any]) -> dict[str, Any]:
    before_snap = _load_snapshot(args["before_project"])
    after_snap = _load_snapshot(args["after_project"])
    return diff_audit_snapshots(before_snap, after_snap, _baselines_from_args(args))


def _handle_diff_audit_reports(args: dict[str, Any]) -> dict[str, Any]:
    before = args.get("before_report")
    after = args.get("after_report")
    if before is None and args.get("before_path"):
        before = json.loads(Path(args["before_path"]).read_text(encoding="utf-8-sig"))
    if after is None and args.get("after_path"):
        after = json.loads(Path(args["after_path"]).read_text(encoding="utf-8-sig"))
    if not isinstance(before, dict) or not isinstance(after, dict):
        return {"ok": False, "error": "Provide both before/after report objects or paths."}
    return diff_audit_reports(before, after)


def _handle_render_audit_report(args: dict[str, Any]) -> dict[str, Any]:
    fmt = str(args.get("format") or "html").strip().lower()
    if fmt == "md":
        fmt = "markdown"
    if fmt not in ("html", "markdown"):
        return {"ok": False, "error": f"Unsupported format '{fmt}'; expected 'html' or 'markdown'."}

    if args.get("report_path") and args.get("out_path") and not isinstance(args.get("diff_summary"), dict):
        return render_audit_report_file(
            args["report_path"],
            args["out_path"],
            fmt=fmt,
            diff_path=args.get("diff_path"),
        )

    payload = args.get("report_payload")
    if payload is None and args.get("report_path"):
        rp = Path(args["report_path"])
        if not rp.exists():
            return {"ok": False, "error": f"Report file not found: {rp}"}
        payload = json.loads(rp.read_text(encoding="utf-8-sig"))
    if not isinstance(payload, dict):
        return {"ok": False, "error": "Provide either 'report_path' or 'report_payload'."}

    diff_data = args.get("diff_summary")
    if diff_data is None and args.get("diff_path"):
        dp = Path(args["diff_path"])
        if not dp.exists():
            return {"ok": False, "error": f"Diff file not found: {dp}"}
        diff_data = json.loads(dp.read_text(encoding="utf-8-sig"))

    rendered = render_markdown_report(payload, diff_data) if fmt == "markdown" else render_html_report(payload, diff_data)
    findings = payload.get("findings") or (payload.get("report") or {}).get("findings") or []
    if args.get("out_path"):
        op = Path(args["out_path"])
        op.parent.mkdir(parents=True, exist_ok=True)
        op.write_text(rendered, encoding="utf-8")
        return {
            "ok": True,
            "format": fmt,
            "output_path": str(op.resolve()).replace("\\", "/"),
            "bytes_written": len(rendered.encode("utf-8")),
            "finding_count": len(findings),
            "has_diff_section": diff_data is not None,
        }
    return {
        "ok": True,
        "format": fmt,
        "bytes_rendered": len(rendered.encode("utf-8")),
        "finding_count": len(findings),
        "has_diff_section": diff_data is not None,
        "content": rendered,
    }


TOOL_HANDLERS: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
    "discover_board": _handle_discover_board,
    "inspect_ic_context": _handle_inspect_ic_context,
    "inspect_region_keepout": _handle_inspect_region_keepout,
    "fetch_and_cache_datasheet": _handle_fetch_and_cache_datasheet,
    "search_pdf_pages": _handle_search_pdf_pages,
    "read_pdf_pages": _handle_read_pdf_pages,
    "hydrate_audit_report": _handle_hydrate_audit_report,
    "highlight_and_focus_finding": _handle_highlight_and_focus_finding,
    "diff_audit_snapshots": _handle_diff_audit_snapshots,
    "diff_audit_reports": _handle_diff_audit_reports,
    "render_audit_report": _handle_render_audit_report,
}


def list_mcp_tools() -> list[dict[str, Any]]:
    """Return MCP `tools/list` definitions directly from the single-source-of-truth registry."""
    return [
        {
            "name": s["name"],
            "description": s["description"],
            "inputSchema": s["inputSchema"],
        }
        for s in TOOL_SPECS
    ]


def list_openai_tools() -> list[dict[str, Any]]:
    """Return OpenAI-compatible tool definitions directly from the exact same registry (zero drift)."""
    return [
        {
            "type": "function",
            "function": {
                "name": s["name"],
                "description": s["description"],
                "parameters": s["inputSchema"],
            },
        }
        for s in TOOL_SPECS
    ]


def dispatch_tool(name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
    """Validate required fields against the registered JSON Schema and invoke the unified handler."""
    if name not in TOOL_HANDLERS:
        return {"ok": False, "error": f"Unknown tool: {name}"}
    args = arguments if isinstance(arguments, dict) else {}
    spec = TOOL_SPECS_BY_NAME[name]
    required = spec["inputSchema"].get("required", [])
    missing = [k for k in required if k not in args or args[k] is None]
    if missing:
        return {"ok": False, "error": f"Missing required arguments for '{name}': {missing}"}
    try:
        return TOOL_HANDLERS[name](args)
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
