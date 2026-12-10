"""
Minimal zero-dependency OpenAI-compatible headless evaluation runner for ChipSpec-Auditor.

Reuses the exact same tool JSON Schemas and dispatchers from `tool_registry.py` as the MCP Server
and CLI (zero drift), allowing judges or users to benchmark any OpenAI-compatible endpoint
(Gemini, OpenAI, Anthropic-compatible proxy, DeepSeek, Qwen, local vLLM/Ollama) across N runs
and compute multi-run FAIL-set Jaccard consistency, latency, token usage, and 3-column validation.
"""
from __future__ import annotations

import argparse
import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from .report_hydrator import hydrate_audit_report
from .tool_registry import dispatch_tool, list_openai_tools

SYSTEM_PROMPT = """You are an independent hardware & PCB datasheet evidence-chain auditor.
Use the provided deterministic tools ONLY (never guess pin connections, distances, or datasheet text).
Workflow:
1. Call discover_board(project) first.
2. Call inspect_ic_context(project, designators=<all discovered ICs>, pdf_dir=<pdf_dir>) in ONE batched call.
3. Call search_pdf_pages / read_pdf_pages only for pages needed to verify each discovered task.
4. Return a final JSON object with top-level key "findings": a list of objects, each containing:
   - task_id (string)
   - status ("PASS" | "FAIL" | "NOT_IN_DATASHEET" | "UNKNOWN")
   - pdf_id (string or null), datasheet_page (int or null), quote_anchor (exact short phrase from PDF or null)
   - datasheet_requirement (what the datasheet actually states, or "NOT_IN_DATASHEET"; NEVER attribute 5.0mm tool baseline to the datasheet)
   - engineering_baseline (tool threshold object/string or null)
   - tool_evidence (deterministic evidence from tools)
   - reasoning (concise explanation keeping datasheet text and tool engineering baseline strictly separate)
"""

_RETRYABLE_HTTP_CODES = frozenset({429, 500, 502, 503, 504})


def compute_pairwise_jaccard(fail_sets: list[set[str]]) -> float:
    """Compute average pairwise Jaccard similarity across N independent runs' FAIL task_id sets."""
    if len(fail_sets) < 2:
        return 1.0
    scores: list[float] = []
    for i in range(len(fail_sets)):
        for j in range(i + 1, len(fail_sets)):
            a, b = fail_sets[i], fail_sets[j]
            union = a | b
            scores.append(1.0 if not union else len(a & b) / len(union))
    return round(sum(scores) / len(scores), 4)


def _extract_json_object(text: str) -> dict[str, Any]:
    s = (text or "").strip()
    if s.startswith("```"):
        lines = s.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        s = "\n".join(lines).strip()
    start = s.find("{")
    end = s.rfind("}")
    if start != -1 and end != -1 and end > start:
        return json.loads(s[start : end + 1])
    return json.loads(s)


def _post_chat_completion(
    base_url: str,
    api_key: str,
    payload: dict[str, Any],
    timeout: int = 120,
    max_retries: int = 2,
    retry_backoff_s: float = 0.4,
) -> dict[str, Any]:
    url = base_url.rstrip("/") + "/chat/completions"
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {api_key}",
    }
    body_bytes = json.dumps(payload).encode("utf-8")
    last_exc: Exception | None = None

    for attempt in range(max_retries + 1):
        req = urllib.request.Request(url, data=body_bytes, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            last_exc = exc
            retry_after = exc.headers.get("Retry-After") if exc.headers else None
            code = exc.code
            if code in _RETRYABLE_HTTP_CODES and attempt < max_retries:
                exc.close()
                try:
                    delay = min(float(retry_after), 5.0) if retry_after else retry_backoff_s * (2 ** attempt)
                except ValueError:
                    delay = retry_backoff_s * (2 ** attempt)
                time.sleep(delay)
                continue
            exc.close()
            raise RuntimeError(f"HTTP {code}: {exc.reason}") from None
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            last_exc = exc
            if attempt < max_retries:
                time.sleep(retry_backoff_s * (2 ** attempt))
                continue
            raise
    assert last_exc is not None
    raise last_exc


def _error_run_result(
    model: str,
    elapsed_s: float,
    tool_calls: int,
    prompt_tokens: int,
    completion_tokens: int,
    error_msg: str,
) -> dict[str, Any]:
    return {
        "ok": False,
        "error": error_msg,
        "model": model,
        "elapsed_s": elapsed_s,
        "tool_calls": tool_calls,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "fail_task_ids": [],
        "validation": {
            "ok": False,
            "validation_passed": False,
            "total_findings": 0,
            "verified": 0,
            "failed": 0,
            "skipped_no_pdf": 0,
            "schema_errors": [{"index": None, "task_id": None, "error": error_msg}],
            "honesty_errors": [],
            "honesty_warnings": [],
            "failed_items": [],
        },
        "report": None,
    }


def run_single_blind_audit(
    *,
    base_url: str,
    model: str,
    api_key: str,
    project: str,
    pdf_dir: str,
    max_steps: int = 16,
    temperature: float = 0.0,
    timeout: int = 120,
    max_retries: int = 2,
    retry_backoff_s: float = 0.4,
) -> dict[str, Any]:
    """
    Run one independent, stateless blind audit turn loop via OpenAI-compatible tool calling.
    Gracefully handles HTTP 429/5xx retries, timeouts, malformed tool JSON arguments (fed back
    to the model for self-correction), and non-JSON final output without uncaught crashes.
    """
    tools = list_openai_tools()
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {
            "role": "user",
            "content": (
                f"Perform a complete blind audit of project={project!r} using pdf_dir={pdf_dir!r}. "
                "Output ONLY the final JSON object with key 'findings'."
            ),
        },
    ]
    t0 = time.perf_counter()
    tool_calls_count = 0
    prompt_tokens = 0
    completion_tokens = 0
    final_content = ""

    for _ in range(max_steps):
        try:
            resp = _post_chat_completion(
                base_url,
                api_key,
                {
                    "model": model,
                    "messages": messages,
                    "tools": tools,
                    "tool_choice": "auto",
                    "temperature": temperature,
                },
                timeout=timeout,
                max_retries=max_retries,
                retry_backoff_s=retry_backoff_s,
            )
        except Exception as exc:
            return _error_run_result(
                model, round(time.perf_counter() - t0, 2), tool_calls_count, prompt_tokens, completion_tokens,
                f"HTTP_COMPLETION_FAILED: {type(exc).__name__}: {exc}",
            )

        usage = resp.get("usage") or {}
        prompt_tokens += int(usage.get("prompt_tokens") or 0)
        completion_tokens += int(usage.get("completion_tokens") or 0)

        choices = resp.get("choices") or []
        if not choices or not isinstance(choices[0], dict) or not isinstance(choices[0].get("message"), dict):
            return _error_run_result(
                model, round(time.perf_counter() - t0, 2), tool_calls_count, prompt_tokens, completion_tokens,
                "MALFORMED_API_RESPONSE: missing choices[0].message",
            )

        msg = choices[0]["message"]
        messages.append(msg)
        tcalls = msg.get("tool_calls") or []
        if not tcalls:
            final_content = msg.get("content") or ""
            break

        for tc in tcalls:
            tool_calls_count += 1
            fn_obj = tc.get("function") if isinstance(tc, dict) else {}
            fn_name = fn_obj.get("name", "")
            raw_args = fn_obj.get("arguments") or "{}"
            try:
                args = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
                if not isinstance(args, dict):
                    raise ValueError("Tool arguments must decode to a JSON object.")
                result = dispatch_tool(fn_name, args)
            except Exception as exc:
                result = {"ok": False, "error": f"INVALID_TOOL_ARGUMENTS: {type(exc).__name__}: {exc}"}

            messages.append({
                "role": "tool",
                "tool_call_id": tc.get("id", f"call_{tool_calls_count}"),
                "name": fn_name,
                "content": json.dumps(result, ensure_ascii=False),
            })

    elapsed_s = round(time.perf_counter() - t0, 2)
    try:
        draft = _extract_json_object(final_content)
        if not isinstance(draft, dict):
            raise ValueError("Final model output must be a JSON object.")
    except Exception as exc:
        return _error_run_result(
            model, elapsed_s, tool_calls_count, prompt_tokens, completion_tokens,
            f"INVALID_FINAL_JSON: {type(exc).__name__}: {exc}",
        )

    hydrated, validation = hydrate_audit_report(draft, Path(pdf_dir))
    fail_ids = sorted(
        str(f["task_id"])
        for f in hydrated.get("findings", [])
        if isinstance(f, dict) and f.get("status") == "FAIL" and f.get("task_id")
    )
    return {
        "ok": validation["validation_passed"],
        "model": model,
        "elapsed_s": elapsed_s,
        "tool_calls": tool_calls_count,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "fail_task_ids": fail_ids,
        "validation": validation,
        "report": hydrated,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Headless multi-model evaluation runner for ChipSpec-Auditor")
    parser.add_argument("--base-url", required=True, help="OpenAI-compatible base URL, e.g. https://api.openai.com/v1")
    parser.add_argument("--model", required=True, help="Model name")
    parser.add_argument("--api-key-env", default="OPENAI_API_KEY", help="Environment variable holding the API key")
    parser.add_argument("--project", required=True, help="Path to .eprj3 project or .json board snapshot")
    parser.add_argument("--pdf-dir", required=True, help="Path to cached datasheet PDFs directory")
    parser.add_argument("--runs", type=int, default=3, help="Number of independent stateless runs")
    parser.add_argument("--max-steps", type=int, default=16)
    parser.add_argument("--timeout", type=int, default=120)
    parser.add_argument("--max-retries", type=int, default=2)
    parser.add_argument("--out-dir", type=Path, default=None, help="Optional directory to save per-run reports & summary")
    args = parser.parse_args(argv)

    api_key = os.environ.get(args.api_key_env, "").strip()
    if not api_key:
        print(json.dumps({"ok": False, "error": f"Environment variable {args.api_key_env} is not set."}))
        return 2

    runs_out: list[dict[str, Any]] = []
    fail_sets: list[set[str]] = []
    for idx in range(1, args.runs + 1):
        res = run_single_blind_audit(
            base_url=args.base_url,
            model=args.model,
            api_key=api_key,
            project=args.project,
            pdf_dir=args.pdf_dir,
            max_steps=args.max_steps,
            timeout=args.timeout,
            max_retries=args.max_retries,
        )
        runs_out.append(res)
        fail_sets.append(set(res["fail_task_ids"]))
        if args.out_dir:
            args.out_dir.mkdir(parents=True, exist_ok=True)
            (args.out_dir / f"run_{idx}.json").write_text(
                json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8"
            )

    summary = {
        "model": args.model,
        "project": args.project,
        "runs": args.runs,
        "pairwise_fail_jaccard": compute_pairwise_jaccard(fail_sets),
        "avg_tool_calls": round(sum(r["tool_calls"] for r in runs_out) / max(len(runs_out), 1), 2),
        "avg_elapsed_s": round(sum(r["elapsed_s"] for r in runs_out) / max(len(runs_out), 1), 2),
        "all_validations_passed": all(r["validation"]["validation_passed"] for r in runs_out),
        "per_run": [
            {
                "run": i + 1,
                "ok": r.get("ok", False),
                "error": r.get("error"),
                "tool_calls": r["tool_calls"],
                "elapsed_s": r["elapsed_s"],
                "prompt_tokens": r["prompt_tokens"],
                "fail_task_ids": r["fail_task_ids"],
                "validation_passed": r["validation"]["validation_passed"],
            }
            for i, r in enumerate(runs_out)
        ],
    }
    if args.out_dir:
        (args.out_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if summary["all_validations_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
