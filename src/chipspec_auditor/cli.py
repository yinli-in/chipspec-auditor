from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .auditor import audit_snapshot
from .cli_bridge import detect_cli_executable, enrich_snapshot_with_live_cli
from .eprj3_parser import parse_eprj3_offline
from .models import Status
from .schema_validator import load_chipspecs


def _default_spec_dir() -> Path:
    # Repo root / chipspecs
    return Path(__file__).resolve().parents[2] / "chipspecs"


def _print_human_report(report_dict: dict) -> None:
    s = report_dict["summary"]
    print(f"=== ChipSpec-Auditor 体检报告 ===")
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

    parser = argparse.ArgumentParser(prog="chipspec-auditor", description="Datasheet-driven JLCEDA Pro auditor")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_val = sub.add_parser("validate-specs", help="Validate all ChipSpec packs in chipspecs/")
    p_val.add_argument("--spec-dir", type=Path, default=_default_spec_dir())

    sub.add_parser("detect", help="Detect local lceda-pro / easyeda-pro CLI installation")

    p_aud = sub.add_parser("audit", help="Audit an .eprj3 project against ChipSpec packs")
    p_aud.add_argument("--project", required=True, help="Path to .eprj3 project file or folder")
    p_aud.add_argument("--spec-dir", type=Path, default=_default_spec_dir())
    p_aud.add_argument("--offline", action="store_true", help="Run offline .eprj3 parsing only without invoking CLI")
    p_aud.add_argument("--highlight", action="store_true", help="Highlight first FAIL net and navigate in JLCEDA Pro")
    p_aud.add_argument("--keep-open", action="store_true", help="Keep CLI-opened editor window open after audit")
    p_aud.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON report")

    args = parser.parse_args(argv)

    if args.cmd == "validate-specs":
        specs, errors = load_chipspecs(args.spec_dir)
        payload = {"ok": len(errors) == 0, "valid_count": len(specs), "specs": [s["spec_id"] for s in specs], "errors": errors}
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0 if not errors else 1

    if args.cmd == "detect":
        print(json.dumps(detect_cli_executable(), ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "audit":
        specs, errors = load_chipspecs(args.spec_dir)
        if errors:
            print(json.dumps({"ok": False, "errors": errors}, ensure_ascii=False, indent=2))
            return 2

        snapshot = parse_eprj3_offline(args.project)
        cli_meta: dict = {"cli_used": False}

        if not args.offline:
            # First run a fast offline pass to find any first FAIL target to highlight if requested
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
