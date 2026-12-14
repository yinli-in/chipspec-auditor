from __future__ import annotations

import html
import json
from pathlib import Path
from typing import Any


def _unwrap_report_payload(payload: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Accept either a raw hydrated report dict or the {'summary': ..., 'report': ...} wrapper from hydrate_audit_report."""
    if isinstance(payload.get("report"), dict) and isinstance(payload.get("summary"), dict):
        return payload["report"], payload["summary"]
    summary = payload.get("hydration_summary") or payload.get("summary") or {}
    return payload, summary if isinstance(summary, dict) else {}


def _format_baseline(val: Any) -> str:
    if val is None or val == "" or str(val).strip().upper() == "N/A":
        return "N/A（不适用工程基线）"
    if isinstance(val, dict):
        parts = []
        for k, v in val.items():
            parts.append(f"{k}: {v}")
        return "; ".join(parts)
    return str(val)


def _format_evidence_compact(val: Any, max_len: int = 360) -> str:
    if val is None:
        return "—"
    if isinstance(val, str):
        s = val
    else:
        s = json.dumps(val, ensure_ascii=False)
    return s if len(s) <= max_len else s[:max_len] + "…"


def _md_escape(val: Any, *, max_len: int | None = None) -> str:
    """Sanitize arbitrary text for safe GFM Markdown tables (zero pipe/newline/code-fence/HTML injection)."""
    s = "" if val is None else str(val)
    if max_len is not None and len(s) > max_len:
        s = s[:max_len] + "…"
    s = s.replace("\r\n", " ").replace("\r", " ").replace("\n", " ")
    s = s.replace("```", "'''").replace("`", "'")
    s = s.replace("|", "\\|").replace("<", "&lt;").replace(">", "&gt;")
    return s.strip()


def _status_counts(findings: list[dict[str, Any]]) -> dict[str, int]:
    counts = {"PASS": 0, "FAIL": 0, "NOT_IN_DATASHEET": 0, "UNKNOWN": 0}
    for f in findings:
        st = str(f.get("status", "UNKNOWN")).upper()
        counts[st] = counts.get(st, 0) + 1
    return counts


def render_markdown_report(
    report_payload: dict[str, Any],
    diff_summary: dict[str, Any] | None = None,
) -> str:
    """Render a hydrated 3-column audit report (and optional before/after diff) into clean GitHub-Flavored Markdown."""
    report, summary = _unwrap_report_payload(report_payload)
    board = report.get("board_name") or report.get("project_name") or "PCB Audit Report"
    findings: list[dict[str, Any]] = list(report.get("findings") or [])
    counts = _status_counts(findings)
    verified_cnt = summary.get("verified")
    if verified_cnt is None:
        verified_cnt = sum(1 for f in findings if f.get("quote_verified") is True)
    val_ok = summary.get("validation_passed")
    val_label = "PASSED" if val_ok is True else ("FAILED" if val_ok is False else "HYDRATED")

    lines = [
        f"# ChipSpec-Auditor 三栏证据链体检报告 — {_md_escape(board)}",
        "",
        f"> **校验状态**：`{_md_escape(val_label)}` ｜ **总计**：`{len(findings)}` 项 ｜ "
        f"**PASS**：`{counts['PASS']}` ｜ **FAIL**：`{counts['FAIL']}` ｜ "
        f"**NOT_IN_DATASHEET**：`{counts['NOT_IN_DATASHEET']}` ｜ **UNKNOWN**：`{counts['UNKNOWN']}` ｜ "
        f"**PDF 逐字回填**：`{_md_escape(verified_cnt)}` 条",
        "",
        "| 任务 ID | 状态 | 原厂手册要求与逐字原话（Datasheet） | 工具工程基线（Baseline） | 确定性工具实测数据（Tool Evidence） |",
        "| :--- | :---: | :--- | :--- | :--- |",
    ]
    for f in findings:
        tid = _md_escape(f.get("task_id", ""))
        st = _md_escape(str(f.get("status", "UNKNOWN")).upper())
        ds_req = _md_escape(f.get("datasheet_requirement") or "—")
        pid = f.get("pdf_id")
        pg = f.get("datasheet_page")
        quote = _md_escape(f.get("datasheet_verbatim_quote") or f.get("quote_anchor") or "", max_len=180)
        ds_cell = ds_req
        if pid and pg:
            badge = "✓ 已逐字回填" if f.get("quote_verified") else "未回填"
            ds_cell += f"<br><sub>`{_md_escape(pid)}` p.{_md_escape(pg)} ({badge})</sub>"
        if quote:
            ds_cell += f"<br><sub>“{quote}”</sub>"
        bl_cell = _md_escape(_format_baseline(f.get("engineering_baseline")))
        ev_cell = _md_escape(_format_evidence_compact(f.get("tool_evidence"), max_len=240))
        lines.append(f"| `{tid}` | **{st}** | {ds_cell} | {bl_cell} | `{ev_cell}` |")

    if diff_summary:
        lines.extend([
            "",
            "## 改版前后毫米级复检对比（Before → After Diff）",
            "",
            f"- **已清零问题**：`{_md_escape(diff_summary.get('resolved_count', 0))}` ｜ "
            f"**新增回归**：`{_md_escape(diff_summary.get('regressed_count', 0))}` ｜ "
            f"**剩余未解决**：`{_md_escape(diff_summary.get('remaining_issue_count', 0))}` ｜ "
            f"**基线全清零**：`{_md_escape(diff_summary.get('all_baseline_issues_cleared', False))}`",
            "",
        ])
        deltas = diff_summary.get("distance_deltas_mm") or []
        if deltas:
            lines.extend([
                "| 任务 ID | 改前距离 (mm) | 改后距离 (mm) | 变化 Δmm | 状态变化 |",
                "| :--- | :---: | :---: | :---: | :--- |",
            ])
            for d in deltas:
                lines.append(
                    f"| `{_md_escape(d.get('task_id'))}` | {_md_escape(d.get('before_nearest_mm'))} | {_md_escape(d.get('after_nearest_mm'))} | "
                    f"`{_md_escape(d.get('delta_mm'))}` | `{_md_escape(d.get('before_flag'))}` → `{_md_escape(d.get('after_flag'))}` |"
                )
        regs = diff_summary.get("regressed_flags") or []
        if regs:
            lines.append("")
            lines.append("**⚠ 检测到的改板回归项**：")
            for r in regs:
                lines.append(f"- `{_md_escape(r.get('task_id'))}`: `{_md_escape(r.get('before_flag'))}` → **`{_md_escape(r.get('after_flag'))}`**")

    return "\n".join(lines) + "\n"


def render_html_report(
    report_payload: dict[str, Any],
    diff_summary: dict[str, Any] | None = None,
) -> str:
    """Render a self-contained single-file offline HTML 3-column audit dashboard (zero external CDN dependencies)."""
    report, summary = _unwrap_report_payload(report_payload)
    board = str(report.get("board_name") or report.get("project_name") or "PCB Audit Report")
    findings: list[dict[str, Any]] = list(report.get("findings") or [])
    counts = _status_counts(findings)
    verified_cnt = summary.get("verified")
    if verified_cnt is None:
        verified_cnt = sum(1 for f in findings if f.get("quote_verified") is True)
    val_ok = summary.get("validation_passed")
    val_cls = "badge-pass" if val_ok is not False else "badge-fail"
    val_txt = "三栏校验 & PDF 逐字回填通过" if val_ok is not False else "校验未通过（存在失败项）"

    rows_html: list[str] = []
    for f in findings:
        tid = html.escape(str(f.get("task_id", "")))
        st = str(f.get("status", "UNKNOWN")).upper()
        st_cls = {
            "PASS": "badge-pass",
            "FAIL": "badge-fail",
            "NOT_IN_DATASHEET": "badge-warn",
            "UNKNOWN": "badge-unk",
        }.get(st, "badge-unk")

        ds_req = html.escape(str(f.get("datasheet_requirement") or "—"))
        pid = f.get("pdf_id")
        pg = f.get("datasheet_page")
        quote = str(f.get("datasheet_verbatim_quote") or f.get("quote_anchor") or "")
        quote_block = ""
        if pid and pg:
            q_ok = bool(f.get("quote_verified"))
            q_tag = '<span class="q-ok">✓ 代码逐字回填</span>' if q_ok else '<span class="q-warn">未验证</span>'
            q_snip = html.escape(quote[:320] + ("…" if len(quote) > 320 else "")) if quote else ""
            quote_block = (
                f'<div class="quote-box"><div class="quote-meta"><code>{html.escape(str(pid))}</code> '
                f'p.{html.escape(str(pg))} {q_tag}</div>'
                f'{f"<div class=\"quote-txt\">“{q_snip}”</div>" if q_snip else ""}</div>'
            )

        bl_txt = html.escape(_format_baseline(f.get("engineering_baseline")))
        ev_txt = html.escape(_format_evidence_compact(f.get("tool_evidence"), max_len=380))
        reason = str(f.get("reasoning") or "").strip()
        reason_html = f'<div class="reason">{html.escape(reason)}</div>' if reason else ""

        rows_html.append(
            f'<tr data-status="{html.escape(st)}">'
            f'<td class="col-id"><div class="tid">{tid}</div><span class="badge {st_cls}">{html.escape(st)}</span></td>'
            f'<td class="col-ds"><div class="ds-req">{ds_req}</div>{quote_block}</td>'
            f'<td class="col-bl"><div class="bl-box">{bl_txt}</div></td>'
            f'<td class="col-ev"><pre class="ev-pre">{ev_txt}</pre>{reason_html}</td>'
            f"</tr>"
        )

    diff_html = ""
    if diff_summary:
        cleared = bool(diff_summary.get("all_baseline_issues_cleared"))
        d_rows = []
        for d in diff_summary.get("distance_deltas_mm") or []:
            d_rows.append(
                f"<tr><td><code>{html.escape(str(d.get('task_id')))}</code></td>"
                f"<td>{html.escape(str(d.get('before_nearest_mm')))} mm</td>"
                f"<td>{html.escape(str(d.get('after_nearest_mm')))} mm</td>"
                f"<td><strong>{html.escape(str(d.get('delta_mm')))} mm</strong></td>"
                f"<td><code>{html.escape(str(d.get('before_flag')))}</code> &rarr; <code>{html.escape(str(d.get('after_flag')))}</code></td></tr>"
            )
        reg_items = "".join(
            f"<li><code>{html.escape(str(r.get('task_id')))}</code>: "
            f"<code>{html.escape(str(r.get('before_flag')))}</code> &rarr; "
            f"<strong class='txt-fail'>{html.escape(str(r.get('after_flag')))}</strong></li>"
            for r in (diff_summary.get("regressed_flags") or [])
        )
        diff_html = f"""
        <section class="diff-card">
          <div class="diff-head">
            <h2>改版前后毫米级复检对比（Before &rarr; After Diff）</h2>
            <span class="badge {'badge-pass' if cleared else 'badge-fail'}">
              {'ALL BASELINE ISSUES CLEARED' if cleared else html.escape(f"REGRESSED: {diff_summary.get('regressed_count', 0)} / REMAINING: {diff_summary.get('remaining_issue_count', 0)}")}
            </span>
          </div>
          <div class="diff-kpis">
            <span>已清零：<strong>{html.escape(str(diff_summary.get('resolved_count', 0)))}</strong></span>
            <span>新增回归：<strong class="txt-fail">{html.escape(str(diff_summary.get('regressed_count', 0)))}</strong></span>
            <span>剩余未解决：<strong>{html.escape(str(diff_summary.get('remaining_issue_count', 0)))}</strong></span>
          </div>
          {f'<table class="diff-tbl"><thead><tr><th>任务 ID</th><th>改前距离</th><th>改后距离</th><th>变化 Δ</th><th>基线状态</th></tr></thead><tbody>{"".join(d_rows)}</tbody></table>' if d_rows else ''}
          {f'<div class="reg-box"><strong>⚠ 改板回归警报：</strong><ul>{reg_items}</ul></div>' if reg_items else ''}
        </section>
        """

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>ChipSpec-Auditor Report — {html.escape(board)}</title>
<style>
  :root {{ --bg:#0f172a; --card:#1e293b; --line:#334155; --txt:#e2e8f0; --muted:#94a3b8;
           --pass:#10b981; --fail:#ef4444; --warn:#f59e0b; --unk:#64748b; --accent:#38bdf8; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; padding:24px; background:var(--bg); color:var(--txt); font-family:system-ui,-apple-system,"Segoe UI",Roboto,"PingFang SC","Microsoft YaHei",sans-serif; line-height:1.5; }}
  .wrap {{ max-width:1400px; margin:0 auto; }}
  header {{ display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:12px; padding:20px 24px; background:var(--card); border:1px solid var(--line); border-radius:14px; margin-bottom:18px; }}
  h1 {{ margin:0; font-size:20px; font-weight:700; color:#f8fafc; }}
  .sub {{ color:var(--muted); font-size:13px; margin-top:4px; }}
  .kpis {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(160px,1fr)); gap:12px; margin-bottom:18px; }}
  .kpi {{ background:var(--card); border:1px solid var(--line); border-radius:12px; padding:14px 16px; }}
  .kpi-num {{ font-size:26px; font-weight:800; line-height:1.1; }}
  .kpi-lbl {{ font-size:12px; color:var(--muted); margin-top:4px; }}
  .c-pass {{ color:var(--pass); }} .c-fail {{ color:var(--fail); }} .c-warn {{ color:var(--warn); }} .c-accent {{ color:var(--accent); }}
  .filters {{ display:flex; gap:8px; flex-wrap:wrap; margin-bottom:14px; }}
  .fbtn {{ background:var(--card); color:var(--txt); border:1px solid var(--line); border-radius:999px; padding:6px 14px; font-size:12px; cursor:pointer; font-weight:600; }}
  .fbtn.active {{ background:var(--accent); color:#0f172a; border-color:var(--accent); }}
  table {{ width:100%; border-collapse:collapse; background:var(--card); border:1px solid var(--line); border-radius:12px; overflow:hidden; }}
  th {{ text-align:left; font-size:12px; text-transform:uppercase; letter-spacing:0.03em; color:var(--muted); background:#0b1220; padding:12px 14px; border-bottom:1px solid var(--line); }}
  td {{ padding:14px; border-bottom:1px solid var(--line); vertical-align:top; font-size:13px; }}
  tr:last-child td {{ border-bottom:none; }}
  .col-id {{ width:18%; }} .col-ds {{ width:34%; }} .col-bl {{ width:16%; }} .col-ev {{ width:32%; }}
  .tid {{ font-family:ui-monospace,SFMono-Regular,Consolas,monospace; font-weight:700; color:#f8fafc; margin-bottom:6px; word-break:break-all; }}
  .badge {{ display:inline-block; padding:3px 10px; border-radius:999px; font-size:11px; font-weight:700; letter-spacing:0.02em; }}
  .badge-pass {{ background:rgba(16,185,129,.18); color:#34d399; border:1px solid rgba(16,185,129,.4); }}
  .badge-fail {{ background:rgba(239,68,68,.18); color:#f87171; border:1px solid rgba(239,68,68,.4); }}
  .badge-warn {{ background:rgba(245,158,11,.18); color:#fbbf24; border:1px solid rgba(245,158,11,.4); }}
  .badge-unk {{ background:rgba(100,116,139,.25); color:#cbd5e1; border:1px solid rgba(100,116,139,.5); }}
  .quote-box {{ margin-top:8px; padding:8px 10px; background:#0b1220; border-left:3px solid var(--accent); border-radius:6px; font-size:12px; }}
  .quote-meta {{ color:var(--muted); margin-bottom:4px; }}
  .q-ok {{ color:#34d399; font-weight:600; margin-left:6px; }} .q-warn {{ color:#fbbf24; margin-left:6px; }}
  .quote-txt {{ color:#cbd5e1; font-style:italic; }}
  .bl-box {{ background:#0b1220; border:1px dashed var(--line); border-radius:8px; padding:8px 10px; font-size:12px; color:#cbd5e1; }}
  .ev-pre {{ margin:0; padding:8px 10px; background:#0b1220; border-radius:8px; font-size:11.5px; font-family:ui-monospace,SFMono-Regular,Consolas,monospace; white-space:pre-wrap; word-break:break-word; color:#bae6fd; }}
  .reason {{ margin-top:8px; font-size:12px; color:var(--muted); }}
  .diff-card {{ margin-top:20px; padding:18px 20px; background:var(--card); border:1px solid var(--line); border-radius:14px; }}
  .diff-head {{ display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:10px; margin-bottom:12px; }}
  .diff-head h2 {{ margin:0; font-size:16px; }}
  .diff-kpis {{ display:flex; gap:18px; font-size:13px; margin-bottom:12px; color:var(--muted); }}
  .diff-tbl {{ margin-top:8px; }}
  .reg-box {{ margin-top:12px; padding:10px 14px; background:rgba(239,68,68,.12); border:1px solid rgba(239,68,68,.35); border-radius:8px; font-size:13px; }}
  .txt-fail {{ color:#f87171; }}
  footer {{ margin-top:18px; text-align:center; font-size:12px; color:var(--muted); }}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div>
      <h1>ChipSpec-Auditor 三栏证据链体检报告 — {html.escape(board)}</h1>
      <div class="sub">原厂手册逐字原话 / 工具工程基线 / 确定性 EDA 实测三栏严格分立 · 离线单文件报告</div>
    </div>
    <span class="badge {val_cls}">{html.escape(val_txt)}</span>
  </header>
  <div class="kpis">
    <div class="kpi"><div class="kpi-num c-pass">{counts['PASS']}</div><div class="kpi-lbl">PASS（通过）</div></div>
    <div class="kpi"><div class="kpi-num c-fail">{counts['FAIL']}</div><div class="kpi-lbl">FAIL（违规/超基线）</div></div>
    <div class="kpi"><div class="kpi-num c-warn">{counts['NOT_IN_DATASHEET']}</div><div class="kpi-lbl">NOT_IN_DATASHEET（手册未规定）</div></div>
    <div class="kpi"><div class="kpi-num">{counts['UNKNOWN']}</div><div class="kpi-lbl">UNKNOWN（缺手册/待人工）</div></div>
    <div class="kpi"><div class="kpi-num c-accent">{html.escape(str(verified_cnt))}</div><div class="kpi-lbl">PDF 逐字回填通过条数</div></div>
  </div>
  <div class="filters">
    <button class="fbtn active" onclick="filterRows('ALL', this)">全部 ({len(findings)})</button>
    <button class="fbtn" onclick="filterRows('FAIL', this)">仅看 FAIL ({counts['FAIL']})</button>
    <button class="fbtn" onclick="filterRows('PASS', this)">PASS ({counts['PASS']})</button>
    <button class="fbtn" onclick="filterRows('NOT_IN_DATASHEET', this)">NOT_IN_DATASHEET ({counts['NOT_IN_DATASHEET']})</button>
    <button class="fbtn" onclick="filterRows('UNKNOWN', this)">UNKNOWN ({counts['UNKNOWN']})</button>
  </div>
  <table>
    <thead>
      <tr>
        <th>任务 ID / 状态</th>
        <th>原厂手册要求与逐字原话（Datasheet）</th>
        <th>工具工程基线（Baseline）</th>
        <th>确定性工具实测数据（Tool Evidence）</th>
      </tr>
    </thead>
    <tbody>
      {"".join(rows_html)}
    </tbody>
  </table>
  {diff_html}
  <footer>Generated by ChipSpec-Auditor (Zero-Dependency Offline Renderer)</footer>
</div>
<script>
function filterRows(st, btn) {{
  document.querySelectorAll('.fbtn').forEach(b => b.classList.remove('active'));
  btn.classList.add('active');
  document.querySelectorAll('tbody tr[data-status]').forEach(tr => {{
    tr.style.display = (st === 'ALL' || tr.dataset.status === st) ? '' : 'none';
  }});
}}
</script>
</body>
</html>
"""


def render_audit_report_file(
    report_path: str | Path,
    out_path: str | Path,
    *,
    fmt: str = "html",
    diff_path: str | Path | None = None,
) -> dict[str, Any]:
    """Read a hydrated audit report JSON (and optional diff JSON) and write an offline HTML or Markdown report."""
    rp = Path(report_path)
    if not rp.exists():
        return {"ok": False, "error": f"Report file not found: {rp}"}
    data = json.loads(rp.read_text(encoding="utf-8-sig"))
    diff_data = None
    if diff_path:
        dp = Path(diff_path)
        if not dp.exists():
            return {"ok": False, "error": f"Diff file not found: {dp}"}
        diff_data = json.loads(dp.read_text(encoding="utf-8-sig"))
    norm_fmt = (fmt or "html").strip().lower()
    if norm_fmt in ("md", "markdown"):
        rendered = render_markdown_report(data, diff_data)
        norm_fmt = "markdown"
    elif norm_fmt == "html":
        rendered = render_html_report(data, diff_data)
    else:
        return {"ok": False, "error": f"Unsupported format '{fmt}'; expected 'html' or 'markdown'."}
    op = Path(out_path)
    op.parent.mkdir(parents=True, exist_ok=True)
    op.write_text(rendered, encoding="utf-8")
    report, _ = _unwrap_report_payload(data)
    return {
        "ok": True,
        "format": norm_fmt,
        "output_path": str(op.resolve()).replace("\\", "/"),
        "bytes_written": len(rendered.encode("utf-8")),
        "finding_count": len(report.get("findings") or []),
        "has_diff_section": diff_data is not None,
    }
