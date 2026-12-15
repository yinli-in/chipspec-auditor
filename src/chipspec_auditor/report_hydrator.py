from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from .models import Status
from .pdf_tools import extract_verbatim_from_page, resolve_safe_pdf_path

VALID_STATUSES: frozenset[str] = frozenset(s.value for s in Status)
MIN_ASCII_ANCHOR_ALNUM = 8
MIN_CJK_ANCHOR_CHARS = 4

# Official 3-column separation schema required on every finding:
# 1. datasheet_requirement : Manufacturer datasheet qualitative/quantitative rule (or "NOT_IN_DATASHEET" / "N/A")
# 2. engineering_baseline  : Configurable tool PCB baseline (e.g. 5.0mm / 10.0mm) or None / "N/A" when not applicable
# 3. tool_evidence         : Deterministic EDA/PDF measurement payload from CLI/MCP tools
REQUIRED_THREE_COLUMNS: tuple[str, str, str] = (
    "datasheet_requirement",
    "engineering_baseline",
    "tool_evidence",
)

_FALSE_BASELINE_ATTRIBUTION_RE = re.compile(
    r"(?:datasheet|手册|原厂(?:要求|规定|建议|规范)).{0,32}"
    r"(?:(?:[<≤]=?\s*)?(?:5(?:\.0+)?\s*(?:mm|毫米)|10(?:\.0+)?\s*(?:mm|毫米)|"
    r"0\.5\s*cm|1(?:\.0+)?\s*cm|200\s*mil|400\s*mil)|1k\s*[-–~]\s*20k\s*(?:ohm|Ω)?)",
    re.IGNORECASE,
)

_BASELINE_NUM_RE = re.compile(
    r"(?:[<≤]=?\s*)?(?:\b(?:5(?:\.0+)?|10(?:\.0+)?)\s*(?:mm|毫米)|"
    r"\b(?:0\.5|1(?:\.0+)?)\s*cm\b|"
    r"\b(?:200|400)\s*mil\b|"
    r"\b1k\s*[-–~]\s*20k\s*(?:ohm|Ω)?\b)",
    re.IGNORECASE,
)

def _is_trivial_quote_anchor(anchor: str) -> bool:
    """Reject trivial ultra-short anchors (e.g. 'a', 'the', '1', 'mm') that can trivially match any PDF page."""
    s = (anchor or "").strip()
    if not s:
        return True
    cjk_cnt = len(re.findall(r"[\u4e00-\u9fff]", s))
    alnum_cnt = len(re.findall(r"[A-Za-z0-9]", s))
    return (cjk_cnt < MIN_CJK_ANCHOR_CHARS) and (alnum_cnt < MIN_ASCII_ANCHOR_ALNUM)

_EXPLICIT_SEPARATION_MARKERS = (
    "not datasheet",
    "not in datasheet",
    "tool baseline",
    "engineering baseline",
    "工程基线",
    "工具基线",
    "非手册",
    "不是手册",
)


def _stringify_field(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, str):
        return val
    return json.dumps(val, ensure_ascii=False)


def _is_non_empty_value(val: Any) -> bool:
    if val is None:
        return False
    if isinstance(val, str):
        return bool(val.strip())
    if isinstance(val, (dict, list)):
        return len(val) > 0
    return True


def _validate_finding_schema(item: Any, index: int) -> list[dict[str, Any]]:
    errors: list[dict[str, Any]] = []
    if not isinstance(item, dict):
        return [{"index": index, "task_id": None, "error": "Finding entry must be a JSON object."}]

    tid = item.get("task_id")
    if not isinstance(tid, str) or not tid.strip():
        errors.append({"index": index, "task_id": tid, "error": "Missing or empty 'task_id'."})

    status = item.get("status")
    if not isinstance(status, str) or status not in VALID_STATUSES:
        errors.append({
            "index": index,
            "task_id": tid,
            "error": f"Invalid status {status!r}; must be one of {sorted(VALID_STATUSES)}.",
        })

    # Enforce mandatory 3-column separation fields
    for col in REQUIRED_THREE_COLUMNS:
        if col not in item:
            errors.append({
                "index": index,
                "task_id": tid,
                "error": f"Missing required 3-column field '{col}'.",
            })
            continue
        val = item[col]
        if col == "engineering_baseline":
            # engineering_baseline MUST exist as a key; None is allowed when not applicable,
            # but an empty string "" or empty dict {} is rejected as sloppy omission.
            if val is not None and not _is_non_empty_value(val):
                errors.append({
                    "index": index,
                    "task_id": tid,
                    "error": "Field 'engineering_baseline' must be None (when N/A) or a non-empty string/object.",
                })
        else:
            if not _is_non_empty_value(val):
                errors.append({
                    "index": index,
                    "task_id": tid,
                    "error": f"Required 3-column field '{col}' must be non-empty.",
                })

    # Enforce strict positive integer datasheet_page when provided (explicitly reject bool True/False, float 2.5, <=0, str)
    page = item.get("datasheet_page")
    if page is not None:
        if isinstance(page, bool) or not isinstance(page, int) or page < 1:
            errors.append({
                "index": index,
                "task_id": tid,
                "error": f"Invalid 'datasheet_page' {page!r}; must be a positive integer >= 1 (booleans/floats/strings rejected).",
            })

    return errors


def _check_evidence_honesty(item: dict[str, Any], verbatim_quote: str | None) -> list[dict[str, Any]]:
    errors: list[dict[str, Any]] = []
    tid = item.get("task_id")
    ds_text = _stringify_field(item.get("datasheet_requirement"))
    reasoning = _stringify_field(item.get("reasoning"))
    quote_lower = (verbatim_quote or "").lower()

    # Rule A: datasheet_requirement column itself must NEVER smuggle tool's 5.0mm/10.0mm engineering baseline
    # unless that exact measurement literally appears in the verified datasheet verbatim quote.
    if ds_text:
        for m in _BASELINE_NUM_RE.finditer(ds_text):
            token = m.group(0).lower().replace(" ", "")
            quote_compact = re.sub(r"\s+", "", quote_lower)
            if token not in quote_compact:
                ds_low = ds_text.lower()
                if not any(marker in ds_low for marker in _EXPLICIT_SEPARATION_MARKERS):
                    errors.append({
                        "task_id": tid,
                        "field": "datasheet_requirement",
                        "error": (
                            f"False baseline attribution in 'datasheet_requirement': mentions {m.group(0)!r}, "
                            "which is not present in the verified PDF quote. Move engineering thresholds to 'engineering_baseline'."
                        ),
                    })
                    break

    # Rule B: reasoning / datasheet_requirement must not say "datasheet requires 5mm" without explicit separation
    for field_name, txt in (("datasheet_requirement", ds_text), ("reasoning", reasoning)):
        if txt and _FALSE_BASELINE_ATTRIBUTION_RE.search(txt):
            low = txt.lower()
            if not any(marker in low for marker in _EXPLICIT_SEPARATION_MARKERS):
                errors.append({
                    "task_id": tid,
                    "field": field_name,
                    "error": (
                        f"Evidence-honesty violation in '{field_name}': conflates tool engineering baseline (mm) "
                        "with manufacturer datasheet text."
                    ),
                })

    return errors


def hydrate_audit_report(
    draft_data: dict[str, Any],
    pdf_dir: Path,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """
    Validate strict 3-column report schema & status enums, deterministically backfill exact verbatim
    PDF quotes from (pdf_id, datasheet_page, quote_anchor) directly from the real PDF files, and
    enforce hard evidence-honesty checks (never misattributing tool baselines to manufacturer datasheets).
    """
    verified = 0
    failed = 0
    skipped = 0
    schema_errors: list[dict[str, Any]] = []
    honesty_errors: list[dict[str, Any]] = []
    failed_items: list[dict[str, Any]] = []

    findings = draft_data.get("findings")
    if not isinstance(findings, list):
        schema_errors.append({"index": None, "task_id": None, "error": "Top-level 'findings' must be a list."})
        findings = []

    seen_task_ids: set[str] = set()
    for idx, item in enumerate(findings):
        item_schema_errs = _validate_finding_schema(item, idx)
        schema_errors.extend(item_schema_errs)
        if not isinstance(item, dict):
            continue

        raw_tid = item.get("task_id")
        if isinstance(raw_tid, str) and raw_tid.strip():
            norm_tid = raw_tid.strip()
            if norm_tid in seen_task_ids:
                schema_errors.append({
                    "index": idx,
                    "task_id": norm_tid,
                    "error": f"Duplicate task_id {norm_tid!r} found in findings; each task_id must be unique.",
                })
            else:
                seen_task_ids.add(norm_tid)

        pdf_id = item.get("pdf_id")
        page = item.get("datasheet_page")
        anchor = item.get("quote_anchor")

        exact_quote: str | None = None
        if not pdf_id or page is None:
            item["quote_verified"] = None
            item["datasheet_verbatim_quote"] = None
            skipped += 1
        elif isinstance(page, bool) or not isinstance(page, int) or page < 1:
            item["quote_verified"] = False
            item["datasheet_verbatim_quote"] = None
            failed += 1
            failed_items.append({
                "task_id": item.get("task_id"),
                "pdf_id": pdf_id,
                "page": page,
                "anchor": anchor,
                "reason": f"Invalid datasheet_page {page!r} (must be integer >= 1)",
            })
        elif _is_trivial_quote_anchor(str(anchor or "")):
            item["quote_verified"] = False
            item["datasheet_verbatim_quote"] = None
            failed += 1
            failed_items.append({
                "task_id": item.get("task_id"),
                "pdf_id": pdf_id,
                "page": page,
                "anchor": anchor,
                "reason": (
                    f"Trivial/too-short quote_anchor {anchor!r}; require >= {MIN_ASCII_ANCHOR_ALNUM} "
                    f"ASCII alnum chars or >= {MIN_CJK_ANCHOR_CHARS} CJK chars."
                ),
            })
        else:
            try:
                pdf_file = resolve_safe_pdf_path(pdf_dir, str(pdf_id))
            except ValueError as exc:
                item["quote_verified"] = False
                item["datasheet_verbatim_quote"] = None
                failed += 1
                failed_items.append({"task_id": item.get("task_id"), "pdf_id": pdf_id, "reason": str(exc)})
                pdf_file = None
            if pdf_file is not None and not pdf_file.exists():
                item["quote_verified"] = False
                item["datasheet_verbatim_quote"] = None
                failed += 1
                failed_items.append({"task_id": item.get("task_id"), "reason": f"PDF not found: {pdf_file.name}"})
            elif pdf_file is not None:
                ok_q, exact_quote = extract_verbatim_from_page(pdf_file, page, str(anchor or ""))
                item["quote_verified"] = ok_q
                item["datasheet_verbatim_quote"] = exact_quote
                if ok_q:
                    verified += 1
                else:
                    failed += 1
                    failed_items.append({
                        "task_id": item.get("task_id"),
                        "pdf_id": pdf_id,
                        "page": page,
                        "anchor": anchor,
                        "reason": "Anchor not found on cited PDF page",
                    })

        honesty_errors.extend(_check_evidence_honesty(item, exact_quote))

    validation_passed = (failed == 0) and (len(schema_errors) == 0) and (len(honesty_errors) == 0)
    summary = {
        "ok": validation_passed,
        "validation_passed": validation_passed,
        "total_findings": len(findings),
        "verified": verified,
        "failed": failed,
        "skipped_no_pdf": skipped,
        "schema_errors": schema_errors,
        "honesty_errors": honesty_errors,
        "honesty_warnings": honesty_errors,
        "failed_items": failed_items,
    }
    return draft_data, summary


def hydrate_report_file(draft_path: Path, out_path: Path, pdf_dir: Path) -> dict[str, Any]:
    data = json.loads(draft_path.read_text(encoding="utf-8-sig"))
    hydrated, summary = hydrate_audit_report(data, pdf_dir)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(hydrated, ensure_ascii=False, indent=2), encoding="utf-8")
    summary["output"] = str(out_path)
    return summary
