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
) -> dict[str, Any]:
    url = base_url.rstrip("/") + "/chat/completions"
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {api_key}",
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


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
) -> dict[str, Any]:
    """Run one independent, stateless blind audit turn loop via OpenAI-compatible tool calling."""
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
        )
        usage = resp.get("usage") or {}
        prompt_tokens += int(usage.get("prompt_tokens") or 0)
        completion_tokens += int(usage.get("completion_tokens") or 0)

        msg = resp["choices"][0]["message"]
        messages.append(msg)
        tcalls = msg.get("tool_calls") or []
        if not tcalls:
            final_content = msg.get("content") or ""
            break

        for tc in tcalls:
            tool_calls_count += 1
            fn_name = tc["function"]["name"]
            raw_args = tc["function"].get("arguments") or "{}"
            args = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
            result = dispatch_tool(fn_name, args)
            messages.append({
                "role": "tool",
                "tool_call_id": tc["id"],
                "name": fn_name,
                "content": json.dumps(result, ensure_ascii=False),
            })

    elapsed_s = round(time.perf_counter() - t0, 2)
    draft = _extract_json_object(final_content)
    hydrated, validation = hydrate_audit_report(draft, Path(pdf_dir))
    fail_ids = sorted(
        str(f["task_id"])
        for f in hydrated.get("findings", [])
        if isinstance(f, dict) and f.get("status") == "FAIL" and f.get("task_id")
    )
    return {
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
