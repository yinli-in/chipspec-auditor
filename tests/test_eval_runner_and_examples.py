import json
import unittest
from pathlib import Path
from unittest.mock import patch

from chipspec_auditor.eval_runner import compute_pairwise_jaccard, run_single_blind_audit
from chipspec_auditor.tool_registry import dispatch_tool

REPO_ROOT = Path(__file__).resolve().parents[1]
EXAMPLES_DIR = REPO_ROOT / "examples"
SAMPLE_PDFS = EXAMPLES_DIR / "sample_pdfs"


class TestPublicExamplesAndEvalRunner(unittest.TestCase):
    def test_case1_power_ldo_examples_and_sample_hydration(self) -> None:
        c1 = EXAMPLES_DIR / "case1_power_ldo_faults"
        disc = dispatch_tool("discover_board", {"project": str(c1 / "before_faults.json")})
        self.assertEqual([ic["designator"] for ic in disc["ics"]], ["U1", "U9"])

        ctx = dispatch_tool(
            "inspect_ic_context",
            {"project": str(c1 / "before_faults.json"), "designators": ["U1", "U9"], "pdf_dir": str(SAMPLE_PDFS)},
        )
        u1_tasks = {t["task_id"]: t for t in ctx["ics"][0]["discovered_tasks"]}
        # Trap T2: parallel 100nF + 1uF must NOT false-positive
        self.assertEqual(u1_tasks["U1_PIN1_IN_DECOUPLING"]["layout_baseline"]["deterministic_layout_flag"], "WITHIN_BASELINE")
        self.assertTrue(u1_tasks["U1_PIN1_IN_DECOUPLING"]["layout_baseline"].get("parallel_decoupling_ok"))
        # Real bugs: floating EN starving U9 + COUT 8.20mm > 5.0mm
        self.assertTrue(bool(u1_tasks["U1_PIN3_EN_CTRL"].get("downstream_power_loads")))
        self.assertEqual(u1_tasks["U1_PIN5_OUT_DECOUPLING"]["layout_baseline"]["deterministic_layout_flag"], "EXCEEDS_BASELINE")

        # Hydrate sample draft report against offline sample PDFs
        hyd = dispatch_tool(
            "hydrate_audit_report",
            {"draft_path": str(c1 / "sample_draft_report.json"), "pdf_dir": str(SAMPLE_PDFS)},
        )
        self.assertTrue(hyd["summary"]["validation_passed"])
        self.assertEqual(hyd["summary"]["verified"], 3)
        self.assertEqual(hyd["summary"]["failed"], 0)

        # Millimeter-level diff before -> after
        diff = dispatch_tool(
            "diff_audit_snapshots",
            {"before_project": str(c1 / "before_faults.json"), "after_project": str(c1 / "after_fixed.json")},
        )
        self.assertTrue(diff["all_baseline_issues_cleared"])
        self.assertEqual(diff["remaining_issue_count"], 0)

    def test_case2_comparator_dedup_2hop_and_fix_diff(self) -> None:
        c2 = EXAMPLES_DIR / "case2_comparator_2hop_traps"
        ctx = dispatch_tool(
            "inspect_ic_context",
            {"project": str(c2 / "before_faults.json"), "designators": ["U6", "U7"], "pdf_dir": str(SAMPLE_PDFS)},
        )
        # U6 & U7 share SAMPLE_LM393 -> deduplicated TOC has exactly 1 entry
        self.assertEqual(list(ctx["deduplicated_pdf_toc_index"].keys()), ["SAMPLE_LM393"])
        u7_tasks = {t["task_id"]: t for t in ctx["ics"][1]["discovered_tasks"]}
        # Trap T1: U7 1OUT connects to LED1 -> 2-hop reaches R_LED -> +3V3
        led_sub = u7_tasks["U7_PIN1_1OUT_OUTPUT_LOAD"]["net_2hop"]
        self.assertEqual([h["designator"] for h in led_sub["hop1"]], ["LED1"])
        self.assertIn("LED_ANODE", led_sub["hop2"])

        diff = dispatch_tool(
            "diff_audit_snapshots",
            {"before_project": str(c2 / "before_faults.json"), "after_project": str(c2 / "after_fixed.json")},
        )
        self.assertEqual(diff["topology_changes"][0]["added"], ["R_PU"])

    def test_case3_mcu_nrst_keepout_and_fix_diff(self) -> None:
        c3 = EXAMPLES_DIR / "case3_mcu_nrst_keepout"
        disc = dispatch_tool("discover_board", {"project": str(c3 / "before_faults.json")})
        ko = disc["keepout_audits"][0]
        self.assertEqual(len(ko["intruding_lines"]), 1)
        self.assertEqual(len(ko["intruding_vias"]), 1)
        self.assertEqual(len(ko["intruding_pours"]), 1)

        diff = dispatch_tool(
            "diff_audit_snapshots",
            {"before_project": str(c3 / "before_faults.json"), "after_project": str(c3 / "after_fixed.json")},
        )
        self.assertTrue(diff["all_baseline_issues_cleared"])
        self.assertEqual(diff["keepout_deltas"][0]["before_intrusion_count"], 3)
        self.assertEqual(diff["keepout_deltas"][0]["after_intrusion_count"], 0)

    def test_eval_runner_jaccard_and_tool_loop_with_mocked_llm(self) -> None:
        self.assertEqual(compute_pairwise_jaccard([{"A", "B"}, {"A", "B"}, {"A", "B"}]), 1.0)
        self.assertEqual(compute_pairwise_jaccard([{"A", "B"}, {"A"}]), 0.5)

        c1_board = str(EXAMPLES_DIR / "case1_power_ldo_faults" / "before_faults.json")
        c1_draft = json.loads((EXAMPLES_DIR / "case1_power_ldo_faults" / "sample_draft_report.json").read_text(encoding="utf-8"))

        fake_responses = [
            {
                "usage": {"prompt_tokens": 500, "completion_tokens": 40},
                "choices": [{
                    "message": {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [{
                            "id": "call_1",
                            "type": "function",
                            "function": {"name": "discover_board", "arguments": json.dumps({"project": c1_board})},
                        }],
                    }
                }],
            },
            {
                "usage": {"prompt_tokens": 900, "completion_tokens": 300},
                "choices": [{
                    "message": {
                        "role": "assistant",
                        "content": json.dumps(c1_draft, ensure_ascii=False),
                    }
                }],
            },
        ]
        with patch("chipspec_auditor.eval_runner._post_chat_completion", side_effect=fake_responses):
            res = run_single_blind_audit(
                base_url="https://example.invalid/v1",
                model="mock-flash",
                api_key="test-key",
                project=c1_board,
                pdf_dir=str(SAMPLE_PDFS),
            )
        self.assertEqual(res["tool_calls"], 1)
        self.assertEqual(res["prompt_tokens"], 1400)
        self.assertTrue(res["validation"]["validation_passed"])
        self.assertEqual(res["fail_task_ids"], ["U1_PIN3_EN_CTRL", "U1_PIN5_OUT_DECOUPLING"])

    def test_round4_eval_runner_real_local_http_multiturn_and_fault_injection(self) -> None:
        """Full closed-loop real local HTTP OpenAI-compatible server test: happy multi-turn + 429 retry + bad tool JSON + 500/timeout/non-JSON."""
        import http.server
        import socketserver
        import threading
        import time

        c1_board = str(EXAMPLES_DIR / "case1_power_ldo_faults" / "before_faults.json")
        c1_draft = json.loads((EXAMPLES_DIR / "case1_power_ldo_faults" / "sample_draft_report.json").read_text(encoding="utf-8"))
        state = {"mode": "happy", "calls": 0}

        class _ThreadingHTTP(socketserver.ThreadingMixIn, http.server.HTTPServer):
            daemon_threads = True

        class _Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                pass

            def do_POST(self):
                n = int(self.headers.get("Content-Length", "0"))
                req_body = json.loads(self.rfile.read(n).decode("utf-8"))
                state["calls"] += 1
                m = state["mode"]
                if m == "429_recover":
                    if state["calls"] == 1:
                        self.send_response(429)
                        self.send_header("Retry-After", "0.05")
                        self.end_headers()
                        self.wfile.write(b'{"error":"rate_limit"}')
                        return
                    msg = {"role": "assistant", "content": json.dumps(c1_draft, ensure_ascii=False)}
                elif m == "500_fail":
                    self.send_response(500)
                    self.end_headers()
                    self.wfile.write(b'{"error":"server_error"}')
                    return
                elif m == "timeout":
                    time.sleep(1.2)
                    try:
                        self.send_response(200)
                        self.end_headers()
                    except OSError:
                        pass
                    return
                elif m == "bad_tool_self_correct":
                    if state["calls"] == 1:
                        msg = {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [{"id": "tc1", "type": "function", "function": {"name": "discover_board", "arguments": "{BAD"}}],
                        }
                    else:
                        if "INVALID_TOOL_ARGUMENTS" not in req_body["messages"][-1]["content"]:
                            raise AssertionError("Expected INVALID_TOOL_ARGUMENTS feedback to LLM")
                        msg = {"role": "assistant", "content": json.dumps(c1_draft, ensure_ascii=False)}
                elif m == "non_json_final":
                    msg = {"role": "assistant", "content": "plain text without json"}
                else:
                    tool_msgs = [x for x in req_body["messages"] if x.get("role") == "tool"]
                    if len(tool_msgs) == 0:
                        msg = {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "discover_board", "arguments": json.dumps({"project": c1_board})}}],
                        }
                    else:
                        msg = {"role": "assistant", "content": json.dumps(c1_draft, ensure_ascii=False)}

                body = json.dumps({"usage": {"prompt_tokens": 80, "completion_tokens": 20}, "choices": [{"message": msg}]}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)

        srv = _ThreadingHTTP(("127.0.0.1", 0), _Handler)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        base_url = f"http://127.0.0.1:{port}/v1"
        try:
            # 1. Happy path multi-turn HTTP tool loop
            state.update(mode="happy", calls=0)
            r_ok = run_single_blind_audit(base_url=base_url, model="m", api_key="k", project=c1_board, pdf_dir=str(SAMPLE_PDFS), timeout=2, max_retries=1, retry_backoff_s=0.02)
            self.assertTrue(r_ok["ok"])
            self.assertEqual(r_ok["tool_calls"], 1)

            # 2. HTTP 429 automatic retry recovery
            state.update(mode="429_recover", calls=0)
            r_429 = run_single_blind_audit(base_url=base_url, model="m", api_key="k", project=c1_board, pdf_dir=str(SAMPLE_PDFS), timeout=2, max_retries=1, retry_backoff_s=0.02)
            self.assertTrue(r_429["ok"])

            # 3. Malformed tool JSON fed back to model -> self-corrects without crashing
            state.update(mode="bad_tool_self_correct", calls=0)
            r_bad_tc = run_single_blind_audit(base_url=base_url, model="m", api_key="k", project=c1_board, pdf_dir=str(SAMPLE_PDFS), timeout=2, max_retries=1, retry_backoff_s=0.02)
            self.assertTrue(r_bad_tc["ok"])

            # 4. Persistent HTTP 500, timeout, and non-JSON final output degrade to structured ok=False (0 crashes)
            for fault_mode, expected_prefix in (("500_fail", "HTTP_COMPLETION_FAILED"), ("timeout", "HTTP_COMPLETION_FAILED"), ("non_json_final", "INVALID_FINAL_JSON")):
                state.update(mode=fault_mode, calls=0)
                r_err = run_single_blind_audit(base_url=base_url, model="m", api_key="k", project=c1_board, pdf_dir=str(SAMPLE_PDFS), timeout=1, max_retries=0, retry_backoff_s=0.01)
                self.assertFalse(r_err["ok"])
                self.assertFalse(r_err["validation"]["validation_passed"])
                self.assertIn(expected_prefix, r_err["error"])
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
