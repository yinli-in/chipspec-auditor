from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from .auditor import audit_snapshot
from .cli_bridge import detect_cli_executable, enrich_snapshot_with_live_cli
from .eprj3_parser import parse_eprj3_offline
from .mcp_server import serve_stdio
from .models import Status
from .schema_validator import load_chipspecs
from .tool_registry import dispatch_tool, list_mcp_tools


def _default_spec_dir() -> Path:
    # Prefer repo-root chipspecs/ during editable/dev runs; fall back to wheel-bundled data/chipspecs/
    repo_specs = Path(__file__).resolve().parents[2] / "chipspecs"
    if repo_specs.is_dir():
        return repo_specs
    bundled_specs = Path(__file__).resolve().parent / "data" / "chipspecs"
    if bundled_specs.is_dir():
        return bundled_specs
    return repo_specs


def _emit_json(payload: Any) -> int:
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    if isinstance(payload, dict):
        if payload.get("ok") is False or payload.get("validation_passed") is False:
            return 1
        summary = payload.get("summary")
        if isinstance(summary, dict) and (summary.get("ok") is False or summary.get("validation_passed") is False):
            return 1
    return 0


def _print_human_report(report_dict: dict) -> None:
    s = report_dict["summary"]
    print("=== ChipSpec-Auditor 体检报告 ===")
    print(f"工程: {report_dict['project_name']}  |  模式: {report_dict['mode']}")
    print(f"命中芯片: {len(report_dict['matched_ics'])} 颗  |  PASS={s['PASS']}  FAIL={s['FAIL']}  UNKNOWN={s['UNKNOWN']}")
    if report_dict["warnings"]:
        print("\n[提醒]")
        for w in report_dict["warnings"]:
            print(f"  - {w}")
    if not report_dict["matched_ics"]:
        print("\n未在工程中匹配到已内置的 ChipSpec 芯片。")
        return
    print("\n[命中芯片]")
    for ic in report_dict["matched_ics"]:
        print(f"  - {ic['designator']} ({ic['lcsc_part'] or ic['manufacturer_part']}) -> {ic['spec_id']}")
    print("\n[逐项体检结果]")
    for f in report_dict["findings"]:
        print(f"  [{f['status']:7s}] {f['component']} | {f['rule_id']} | {f['message']}")
        print(f"            依据: {f['datasheet_ref']}")


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(
        prog="chipspec-auditor",
        description="Datasheet-driven JLCEDA Pro / EasyEDA Pro deterministic toolbox, CLI, and MCP server",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    # --- New Evidence-Chain Toolbox Commands (wired to shared tool_registry.py) ---
    p_disc = sub.add_parser("discover", help="Zero-hardcoding whole-board IC & keepout discovery")
    p_disc.add_argument("--project", required=True, help="Path to .eprj3 project or .json board snapshot")
    p_disc.add_argument("--live-cli", action="store_true", help="Merge live lceda-pro CLI rotated pad coordinates")
    p_disc.add_argument("--local-max-mm", type=float, default=5.0)
    p_disc.add_argument("--bulk-max-mm", type=float, default=10.0)
    p_disc.add_argument("--reset-max-mm", type=float, default=5.0)

    p_ic = sub.add_parser("inspect-ic", help="Batched multi-IC topology, cap baseline & deduplicated PDF TOC")
    p_ic.add_argument("--project", required=True)
    p_ic.add_argument("--designators", required=True, help="Comma-separated IC designators, e.g. U1,U6,U7,U9")
    p_ic.add_argument("--pdf-dir", default=None)
    p_ic.add_argument("--live-cli", action="store_true")
    p_ic.add_argument("--local-max-mm", type=float, default=5.0)
    p_ic.add_argument("--bulk-max-mm", type=float, default=10.0)
    p_ic.add_argument("--reset-max-mm", type=float, default=5.0)

    p_ko = sub.add_parser("keepout", help="Scan a rectangular PCB keepout region (mil) for physical intrusions")
    p_ko.add_argument("--project", required=True)
    p_ko.add_argument("--x1", type=float, required=True)
    p_ko.add_argument("--y1", type=float, required=True)
    p_ko.add_argument("--x2", type=float, required=True)
    p_ko.add_argument("--y2", type=float, required=True)
    p_ko.add_argument("--layers", required=True, help="Comma-separated copper layer IDs, e.g. 1,2")
    p_ko.add_argument("--zone-id", default="custom_region")
    p_ko.add_argument("--description", default="")

    p_fetch = sub.add_parser("fetch-pdf", help="Download and cache datasheet PDF (supports direct PDF & LCSC HTML)")
    p_fetch.add_argument("--url", required=True)
    p_fetch.add_argument("--pdf-dir", required=True)
    p_fetch.add_argument("--pdf-id", required=True)
    p_fetch.add_argument("--timeout", type=int, default=20)

    p_spdf = sub.add_parser("search-pdf", help="Full-text regex search in a cached datasheet PDF")
    p_spdf.add_argument("--pdf-dir", required=True)
    p_spdf.add_argument("--pdf-id", required=True)
    p_spdf.add_argument("--query", required=True)
    p_spdf.add_argument("--max-hits", type=int, default=10)

    p_rpdf = sub.add_parser("read-pdf", help="Read one or multiple pages from a cached datasheet PDF")
    p_rpdf.add_argument("--pdf-dir", required=True)
    p_rpdf.add_argument("--pdf-id", required=True)
    p_rpdf.add_argument("--pages", required=True, help="Comma-separated 1-based page numbers, e.g. 17,19,20")
    p_rpdf.add_argument("--max-chars", type=int, default=4500)

    p_hyd = sub.add_parser("hydrate", help="Validate 3-column audit report & deterministically backfill verbatim PDF quotes")
    p_hyd.add_argument("--draft", required=True, help="Path to draft audit report JSON")
    p_hyd.add_argument("--pdf-dir", required=True, help="Directory of cached <pdf_id>.pdf files")
    p_hyd.add_argument("--out", default=None, help="Optional output file path for hydrated report JSON")

    p_hl = sub.add_parser("highlight", help="Highlight net and pan viewport to (x_mil, y_mil) in live JLCEDA Pro")
    p_hl.add_argument("--project", required=True)
    p_hl.add_argument("--net", default=None)
    p_hl.add_argument("--x-mil", type=float, default=None)
    p_hl.add_argument("--y-mil", type=float, default=None)
    p_hl.add_argument("--no-clear", action="store_true", help="Do not clear previous net highlights")
    p_hl.add_argument("--close-session", action="store_true", help="Close newly opened CLI session afterwards")

    p_ds = sub.add_parser("diff-snapshots", help="Millimeter-level before/after diff between two board snapshots")
    p_ds.add_argument("--before", required=True, help="Pre-fix .eprj3 or .json snapshot")
    p_ds.add_argument("--after", required=True, help="Post-fix .eprj3 or .json snapshot")
    p_ds.add_argument("--local-max-mm", type=float, default=5.0)
    p_ds.add_argument("--bulk-max-mm", type=float, default=10.0)
    p_ds.add_argument("--reset-max-mm", type=float, default=5.0)

    p_dr = sub.add_parser("diff-reports", help="Compare before/after hydrated audit reports")
    p_dr.add_argument("--before", required=True)
    p_dr.add_argument("--after", required=True)

    p_rr = sub.add_parser("render-report", help="Render a hydrated 3-column audit report into offline HTML or Markdown")
    p_rr.add_argument("--report", required=True, help="Path to hydrated audit report JSON")
    p_rr.add_argument("--out", required=True, help="Output file path (.html or .md)")
    p_rr.add_argument("--format", choices=["html", "markdown", "md"], default=None, help="Output format (auto-detected from --out extension if omitted)")
    p_rr.add_argument("--diff", default=None, help="Optional path to diff-snapshots JSON to embed a before/after verification block")

    sub.add_parser("list-tools", help="Print unified JSON Schemas shared by MCP Server, CLI, and eval_runner")
    sub.add_parser("mcp-serve", help="Start zero-dependency JSON-RPC 2.0 MCP Server over stdio")

    # --- Backward-Compatible Legacy ChipSpec Commands ---
    p_val = sub.add_parser("validate-specs", help="Validate built-in legacy ChipSpec packs in chipspecs/")
    p_val.add_argument("--spec-dir", type=Path, default=_default_spec_dir())

    sub.add_parser("detect", help="Detect local lceda-pro / easyeda-pro CLI installation")

    p_aud = sub.add_parser("audit", help="Run legacy built-in ChipSpec pre-check on an .eprj3 project")
    p_aud.add_argument("--project", required=True, help="Path to .eprj3 project file or folder")
    p_aud.add_argument("--spec-dir", type=Path, default=_default_spec_dir())
    p_aud.add_argument("--offline", action="store_true", help="Run offline .eprj3 parsing only without invoking CLI")
    p_aud.add_argument("--highlight", action="store_true", help="Highlight first FAIL net and navigate in JLCEDA Pro")
    p_aud.add_argument("--keep-open", action="store_true", help="Keep CLI-opened editor window open after audit")
    p_aud.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON report")

    args = parser.parse_args(argv)

    if args.cmd == "mcp-serve":
        return serve_stdio()

    if args.cmd == "list-tools":
        return _emit_json({"tools": list_mcp_tools()})

    if args.cmd == "discover":
        return _emit_json(dispatch_tool("discover_board", {
            "project": args.project,
            "use_live_cli": args.live_cli,
            "local_decoupling_max_mm": args.local_max_mm,
            "bulk_cap_max_mm": args.bulk_max_mm,
            "reset_cap_max_mm": args.reset_max_mm,
        }))

    if args.cmd == "inspect-ic":
        designators = [x.strip() for x in args.designators.split(",") if x.strip()]
        return _emit_json(dispatch_tool("inspect_ic_context", {
            "project": args.project,
            "designators": designators,
            "pdf_dir": args.pdf_dir,
            "use_live_cli": args.live_cli,
            "local_decoupling_max_mm": args.local_max_mm,
            "bulk_cap_max_mm": args.bulk_max_mm,
            "reset_cap_max_mm": args.reset_max_mm,
        }))

    if args.cmd == "keepout":
        layers = [int(x.strip()) for x in args.layers.split(",") if x.strip()]
        return _emit_json(dispatch_tool("inspect_region_keepout", {
            "project": args.project,
            "x1_mil": args.x1,
            "y1_mil": args.y1,
            "x2_mil": args.x2,
            "y2_mil": args.y2,
            "layers": layers,
            "zone_id": args.zone_id,
            "description": args.description,
        }))

    if args.cmd == "fetch-pdf":
        return _emit_json(dispatch_tool("fetch_and_cache_datasheet", {
            "url": args.url,
            "pdf_dir": args.pdf_dir,
            "pdf_id": args.pdf_id,
            "timeout": args.timeout,
        }))

    if args.cmd == "search-pdf":
        return _emit_json(dispatch_tool("search_pdf_pages", {
            "pdf_dir": args.pdf_dir,
            "pdf_id": args.pdf_id,
            "query": args.query,
            "max_hits": args.max_hits,
        }))

    if args.cmd == "read-pdf":
        pages = [int(x.strip()) for x in args.pages.split(",") if x.strip()]
        return _emit_json(dispatch_tool("read_pdf_pages", {
            "pdf_dir": args.pdf_dir,
            "pdf_id": args.pdf_id,
            "pages": pages,
            "max_chars_per_page": args.max_chars,
        }))

    if args.cmd == "hydrate":
        return _emit_json(dispatch_tool("hydrate_audit_report", {
            "draft_path": args.draft,
            "pdf_dir": args.pdf_dir,
            "out_path": args.out,
        }))

    if args.cmd == "highlight":
        focus = [args.x_mil, args.y_mil] if (args.x_mil is not None and args.y_mil is not None) else None
        return _emit_json(dispatch_tool("highlight_and_focus_finding", {
            "project": args.project,
            "highlight_net": args.net,
            "focus_mil": focus,
            "clear_previous": not args.no_clear,
            "keep_session_open": not args.close_session,
        }))

    if args.cmd == "diff-snapshots":
        return _emit_json(dispatch_tool("diff_audit_snapshots", {
            "before_project": args.before,
            "after_project": args.after,
            "local_decoupling_max_mm": args.local_max_mm,
            "bulk_cap_max_mm": args.bulk_max_mm,
            "reset_cap_max_mm": args.reset_max_mm,
        }))

    if args.cmd == "diff-reports":
        return _emit_json(dispatch_tool("diff_audit_reports", {
            "before_path": args.before,
            "after_path": args.after,
        }))

    if args.cmd == "render-report":
        fmt = args.format
        if not fmt:
            ext = Path(args.out).suffix.lower()
            fmt = "markdown" if ext in (".md", ".markdown") else "html"
        elif fmt == "md":
            fmt = "markdown"
        return _emit_json(dispatch_tool("render_audit_report", {
            "report_path": args.report,
            "out_path": args.out,
            "format": fmt,
            "diff_path": args.diff,
        }))

    if args.cmd == "validate-specs":
        specs, errors = load_chipspecs(args.spec_dir)
        payload = {"ok": len(errors) == 0, "valid_count": len(specs), "specs": [s["spec_id"] for s in specs], "errors": errors}
        return _emit_json(payload)

    if args.cmd == "detect":
        print(json.dumps(detect_cli_executable(), ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "audit":
        specs, errors = load_chipspecs(args.spec_dir)
        if errors:
            print(json.dumps({"ok": False, "errors": errors}, ensure_ascii=False, indent=2))
            return 2

        try:
            snapshot = parse_eprj3_offline(args.project)
        except Exception as exc:
            print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False, indent=2))
            return 1
        cli_meta: dict[str, Any] = {"cli_used": False}

        if not args.offline:
            hl_net, focus = None, None
            if args.highlight:
                pre_report = audit_snapshot(snapshot, specs)
                for f in pre_report.findings:
                    if f.status == Status.FAIL and (f.highlight_net or f.focus_mil):
                        hl_net, focus = f.highlight_net, f.focus_mil
                        break
            snapshot, cli_meta = enrich_snapshot_with_live_cli(
                snapshot,
                highlight_net=hl_net,
                focus_mil=focus,
                keep_session_open=args.keep_open,
            )

        report = audit_snapshot(snapshot, specs)
        out = report.to_dict()
        out["cli"] = cli_meta

        if args.as_json:
            print(json.dumps(out, ensure_ascii=False, indent=2))
        else:
            _print_human_report(out)
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
