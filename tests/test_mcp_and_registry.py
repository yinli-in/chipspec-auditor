import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import pymupdf

from chipspec_auditor import cli
from chipspec_auditor.mcp_server import handle_jsonrpc_message, serve_stdio
from chipspec_auditor.tool_registry import TOOL_SPECS, dispatch_tool, list_mcp_tools, list_openai_tools

REPO_ROOT = Path(__file__).resolve().parents[1]


def _write_sample_board(path: Path, *, fixed: bool = False) -> None:
    """Write a compact portable board JSON snapshot with before/after faults for end-to-end diff testing."""
    c_out_x = 170.0 if fixed else 422.8  # fixed: 1.78mm <= 5mm; faulty: 8.20mm > 5mm
    en_net = "+5V" if fixed else ""
    u6_extra = (
        [
            {
                "designator": "R_PU",
                "kind": "RES",
                "value": "10k",
                "pads": {
                    "1": {"net": "CMP_OUT", "x_mil": 1240.0, "y_mil": 100.0, "layer": 1},
                    "2": {"net": "+3V3", "x_mil": 1280.0, "y_mil": 100.0, "layer": 1},
                },
            }
        ]
        if fixed
        else []
    )
    lines = (
        []
        if fixed
        else [{"id": "t_spi", "net": "SPI_CLK", "layer": 1, "startX": 80.0, "startY": 150.0, "endX": 220.0, "endY": 150.0, "width": 6.0}]
    )
    vias = [] if fixed else [{"id": "v_spi", "net": "SPI_CLK", "centerX": 150.0, "centerY": 150.0, "viaDiameter": 20.0}]
    board = {
        "board_name": "fixed_board" if fixed else "faulty_board",
        "components": [
            {
                "designator": "U1",
                "kind": "IC",
                "lcsc_part": "C485517",
                "manufacturer_part": "TLV75733PDBVR",
                "pdf_id": "SAMPLE_LDO",
                "pads": {
                    "1": {"symbol_name": "IN", "net": "+5V", "x_mil": 0.0, "y_mil": 0.0, "layer": 1},
                    "2": {"symbol_name": "GND", "net": "GND", "x_mil": 0.0, "y_mil": 40.0, "layer": 1},
                    "3": {"symbol_name": "EN", "net": en_net, "x_mil": 0.0, "y_mil": 80.0, "layer": 1},
                    "5": {"symbol_name": "OUT", "net": "+3V3", "x_mil": 100.0, "y_mil": 0.0, "layer": 1},
                },
            },
            {
                "designator": "U6",
                "kind": "IC",
                "manufacturer_part": "LM393BIDR",
                "pdf_id": "SAMPLE_CMP",
                "pads": {
                    "1": {"symbol_name": "1OUT", "net": "CMP_OUT", "x_mil": 1200.0, "y_mil": 100.0, "layer": 1},
                    "8": {"symbol_name": "VCC", "net": "+3V3", "x_mil": 1200.0, "y_mil": 0.0, "layer": 1},
                },
            },
            {
                "designator": "C1",
                "kind": "CAP",
                "value": "1uF",
                "pads": {
                    "1": {"net": "+5V", "x_mil": 50.0, "y_mil": 0.0, "layer": 1},
                    "2": {"net": "GND", "x_mil": 50.0, "y_mil": 40.0, "layer": 1},
                },
            },
            {
                "designator": "C2",
                "kind": "CAP",
                "value": "1uF",
                "pads": {
                    "1": {"net": "+3V3", "x_mil": c_out_x, "y_mil": 0.0, "layer": 1},
                    "2": {"net": "GND", "x_mil": c_out_x, "y_mil": 40.0, "layer": 1},
                },
            },
            {
                "designator": "C3",
                "kind": "CAP",
                "value": "100nF",
                "pads": {
                    "1": {"net": "+3V3", "x_mil": 1220.0, "y_mil": 0.0, "layer": 1},
                    "2": {"net": "GND", "x_mil": 1220.0, "y_mil": 40.0, "layer": 1},
                },
            },
            *u6_extra,
        ],
        "lines": lines,
        "vias": vias,
        "pours": [],
        "keepout_zones": [
            {
                "zone_id": "X1_XTAL_KEEPOUT",
                "layer": 1,
                "x1_mil": 100.0,
                "y1_mil": 100.0,
                "x2_mil": 200.0,
                "y2_mil": 200.0,
                "description": "Crystal keepout",
            }
        ],
    }
    path.write_text(json.dumps(board, indent=2), encoding="utf-8")


def _write_sample_pdf(pdf_path: Path) -> None:
    with pymupdf.open() as doc:
        p = doc.new_page()
        p.insert_text(
            (72, 72),
            "Layout Guidelines\n"
            "Place output capacitors as close as possible to the OUT and GND pins.\n"
            "Leaving EN floating disables the regulator via internal pulldown.",
        )
        doc.set_toc([[1, "Layout Guidelines", 1]])
        doc.save(pdf_path)


class TestMcpAndUnifiedRegistry(unittest.TestCase):
    def test_single_source_of_truth_schemas_match_across_mcp_and_openai(self) -> None:
        mcp_tools = list_mcp_tools()
        openai_tools = list_openai_tools()
        self.assertEqual(len(mcp_tools), len(TOOL_SPECS))
        self.assertEqual(len(openai_tools), len(TOOL_SPECS))
        self.assertEqual(
            [t["name"] for t in mcp_tools],
            [t["function"]["name"] for t in openai_tools],
        )
        for mt, ot in zip(mcp_tools, openai_tools):
            self.assertEqual(mt["inputSchema"], ot["function"]["parameters"])
            self.assertEqual(mt["description"], ot["function"]["description"])

    def test_dispatch_tool_validates_required_arguments(self) -> None:
        res_unknown = dispatch_tool("no_such_tool", {})
        self.assertFalse(res_unknown["ok"])
        res_missing = dispatch_tool("inspect_ic_context", {"project": "x.json"})
        self.assertFalse(res_missing["ok"])
        self.assertIn("designators", res_missing["error"])

    def test_mcp_stdio_subprocess_ndjson_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            before_p = td_path / "before.json"
            after_p = td_path / "after.json"
            _write_sample_board(before_p, fixed=False)
            _write_sample_board(after_p, fixed=True)
            _write_sample_pdf(td_path / "SAMPLE_LDO.pdf")

            requests = [
                {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "discover_board", "arguments": {"project": str(before_p)}}},
                {
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "tools/call",
                    "params": {
                        "name": "inspect_ic_context",
                        "arguments": {"project": str(before_p), "designators": ["U1", "U6"], "pdf_dir": str(td_path)},
                    },
                },
                {
                    "jsonrpc": "2.0",
                    "id": 5,
                    "method": "tools/call",
                    "params": {
                        "name": "diff_audit_snapshots",
                        "arguments": {"before_project": str(before_p), "after_project": str(after_p)},
                    },
                },
            ]
            stdin_payload = "\n".join(json.dumps(r) for r in requests) + "\n"
            env = dict(os.environ)
            env["PYTHONPATH"] = str(REPO_ROOT / "src")
            proc = subprocess.run(
                [sys.executable, "-m", "chipspec_auditor", "mcp-serve"],
                input=stdin_payload,
                capture_output=True,
                text=True,
                encoding="utf-8",
                env=env,
                timeout=20,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            lines = [ln for ln in proc.stdout.splitlines() if ln.strip()]
            # 5 responses (notifications/initialized produces no response!)
            self.assertEqual(len(lines), 5)
            resps = [json.loads(ln) for ln in lines]

            # 1. initialize
            self.assertEqual(resps[0]["id"], 1)
            self.assertEqual(resps[0]["result"]["serverInfo"]["name"], "chipspec-auditor")

            # 2. tools/list matches single source of truth
            tool_names = [t["name"] for t in resps[1]["result"]["tools"]]
            self.assertEqual(len(tool_names), len(TOOL_SPECS))
            self.assertIn("highlight_and_focus_finding", tool_names)
            self.assertIn("diff_audit_snapshots", tool_names)

            # 3. discover_board
            disc = json.loads(resps[2]["result"]["content"][0]["text"])
            self.assertEqual(len(disc["ics"]), 2)
            self.assertEqual(len(disc["keepout_audits"][0]["intruding_lines"]), 1)

            # 4. inspect_ic_context
            ctx = json.loads(resps[3]["result"]["content"][0]["text"])
            self.assertIn("SAMPLE_LDO", ctx["deduplicated_pdf_toc_index"])

            # 5. diff_audit_snapshots millimeter-level verification
            diff = json.loads(resps[4]["result"]["content"][0]["text"])
            self.assertTrue(diff["all_baseline_issues_cleared"])
            self.assertEqual(diff["remaining_issue_count"], 0)
            self.assertGreaterEqual(diff["resolved_count"], 3)  # COUT distance + floating EN + keepout
            cout_delta = next(d for d in diff["distance_deltas_mm"] if d["task_id"] == "U1_PIN5_OUT_DECOUPLING")
            self.assertEqual(cout_delta["before_flag"], "EXCEEDS_BASELINE")
            self.assertEqual(cout_delta["after_flag"], "WITHIN_BASELINE")
            self.assertLess(cout_delta["delta_mm"], -5.0)
            self.assertEqual(diff["topology_changes"][0]["added"], ["R_PU"])

    def test_mcp_content_length_framing_supported(self) -> None:
        req = json.dumps({"jsonrpc": "2.0", "id": 7, "method": "ping"}).encode("utf-8")
        framed = f"Content-Length: {len(req)}\r\n\r\n".encode("ascii") + req
        out_buf = io.BytesIO()
        rc = serve_stdio(io.BytesIO(framed), out_buf)
        self.assertEqual(rc, 0)
        raw_out = out_buf.getvalue().decode("utf-8")
        self.assertTrue(raw_out.startswith("Content-Length:"))
        _, body = raw_out.split("\r\n\r\n", 1)
        parsed = json.loads(body)
        self.assertEqual(parsed, {"jsonrpc": "2.0", "id": 7, "result": {}})

    def test_cli_subcommands_use_shared_registry(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            before_p = td_path / "before.json"
            after_p = td_path / "after.json"
            _write_sample_board(before_p, fixed=False)
            _write_sample_board(after_p, fixed=True)

            buf = io.StringIO()
            with patch("sys.stdout", buf):
                rc = cli.main(["list-tools"])
            self.assertEqual(rc, 0)
            self.assertEqual(len(json.loads(buf.getvalue())["tools"]), len(TOOL_SPECS))

            buf2 = io.StringIO()
            with patch("sys.stdout", buf2):
                rc2 = cli.main(["diff-snapshots", "--before", str(before_p), "--after", str(after_p)])
            self.assertEqual(rc2, 0)
            diff_out = json.loads(buf2.getvalue())
            self.assertTrue(diff_out["all_baseline_issues_cleared"])

    def test_highlight_tool_graceful_fallback_when_cli_missing(self) -> None:
        with patch("chipspec_auditor.cli_bridge.detect_cli_executable", return_value={"ok": False, "error": "CLI_NOT_INSTALLED"}):
            resp = handle_jsonrpc_message({
                "jsonrpc": "2.0",
                "id": 9,
                "method": "tools/call",
                "params": {
                    "name": "highlight_and_focus_finding",
                    "arguments": {"project": "C:/nonexistent/board.eprj3", "highlight_net": "+3V3", "focus_mil": [100, 200]},
                },
            })
            self.assertIsNotNone(resp)
            self.assertTrue(resp["result"]["isError"])
            payload = json.loads(resp["result"]["content"][0]["text"])
            self.assertFalse(payload["ok"])
            self.assertEqual(payload["error"], "CLI_NOT_INSTALLED")

    def test_round3_adversarial_chaos_zero_traceback_nested_hydrate_and_inner_layers(self) -> None:
        from chipspec_auditor.cli_bridge import highlight_and_focus_finding
        from chipspec_auditor.keepout import inspect_region_keepout
        from chipspec_auditor.models import PourInfo, ProjectSnapshot, TraceSegment

        # 1. Inner copper layers (15, 16, 17, 18) caught by BOTH exact inner layer & Multi-Layer 12 keepout
        snap_6l = ProjectSnapshot(
            "board_6l", "/tmp/6l.eprj3", "offline_only",
            traces=[
                TraceSegment("t_in1", "DDR_CLK", 15, 100.0, 150.0, 200.0, 150.0, 4.0),
                TraceSegment("t_in4", "PCIE_TX", 18, 100.0, 160.0, 200.0, 160.0, 4.0),
            ],
            pours=[PourInfo("p_in2", "GND", 16, 110.0, 110.0, 190.0, 190.0)],
        )
        ko_in15 = inspect_region_keepout(snap_6l, 100.0, 100.0, 200.0, 200.0, [15], zone_id="IN15")
        self.assertEqual([t["id"] for t in ko_in15["intruding_lines"]], ["t_in1"])
        ko_ml12 = inspect_region_keepout(snap_6l, 100.0, 100.0, 200.0, 200.0, [12], zone_id="ML12")
        self.assertEqual(sorted(t["id"] for t in ko_ml12["intruding_lines"]), ["t_in1", "t_in4"])
        self.assertEqual([p["id"] for p in ko_ml12["intruding_pours"]], ["p_in2"])
        self.assertTrue(ko_ml12["has_hard_intrusion"])

        # 2. Adversarial inputs: corrupt .epcb2, non-UTF-8 JSON, fake HTML .pdf -> 0 tracebacks, rc=1 & isError=True on failed hydrate
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            corrupt_dir = tdp / "corrupt"
            (corrupt_dir / "pcb").mkdir(parents=True)
            corrupt_eprj = corrupt_dir / "corrupt.eprj3"
            corrupt_eprj.write_text("{", encoding="utf-8")
            (corrupt_dir / "pcb" / "PCB1.epcb2").write_bytes(
                b'{"type":"DOCHEAD"}||{"docType":"PCB"}|\n{"type":"COMPONENT","id":"c1"}||{"x":"BAD_NUM","y":null}\n\xff\xfe'
            )
            bad_pdf_dir = tdp / "pdfs"
            bad_pdf_dir.mkdir()
            (bad_pdf_dir / "FAKE.pdf").write_bytes(b"<html>fake</html>")
            bad_draft = tdp / "draft.json"
            bad_draft.write_text(json.dumps({
                "findings": [{
                    "task_id": "T1", "status": "PASS", "pdf_id": "FAKE", "datasheet_page": 1,
                    "quote_anchor": "abc", "datasheet_requirement": "r", "engineering_baseline": None,
                    "tool_evidence": {"ok": True},
                }]
            }), encoding="utf-8")

            # CLI hydrate without --out returns exit code 1 on validation failure
            buf = io.StringIO()
            with patch("sys.stdout", buf):
                rc_hyd = cli.main(["hydrate", "--draft", str(bad_draft), "--pdf-dir", str(bad_pdf_dir)])
            self.assertEqual(rc_hyd, 1)
            self.assertFalse(json.loads(buf.getvalue())["summary"]["validation_passed"])

            # MCP hydrate without out_path returns isError=True on validation failure
            mcp_resp = handle_jsonrpc_message({
                "jsonrpc": "2.0", "id": 10, "method": "tools/call",
                "params": {"name": "hydrate_audit_report", "arguments": {"draft_path": str(bad_draft), "pdf_dir": str(bad_pdf_dir)}},
            })
            self.assertIsNotNone(mcp_resp)
            self.assertTrue(mcp_resp["result"]["isError"])

            # CLI legacy audit on corrupt .epcb2 does not raise uncaught exception
            buf2 = io.StringIO()
            with patch("sys.stdout", buf2):
                rc_aud = cli.main(["audit", "--project", str(corrupt_eprj), "--offline", "--json"])
            self.assertEqual(rc_aud, 0)
            self.assertTrue(any("Malformed transform" in w for w in json.loads(buf2.getvalue())["warnings"]))

        # 3. Reused CLI-origin session closes cleanly when keep_session_open=False, while user-origin GUI session is preserved
        for origin, expect_close in (("cli", True), ("user", False)):
            calls: list[list[str]] = []
            proj_p = str(Path("C:/tmp/demo.eprj3").resolve()).replace("\\", "/")

            def fake_run_cli(exe, args, timeout=45):
                calls.append(args)
                if args[:2] == ["session", "list"]:
                    return {"ok": True, "value": [{"sessionId": "sid-1", "status": "alive", "origin": origin, "path": proj_p}]}
                if args[:1] == ["invoke"] and "getReadyState" in " ".join(args):
                    return {"ok": True, "value": "ready"}
                if args[:1] == ["invoke"]:
                    return {"ok": True, "value": {"ok": True, "pcbUuid": "pcb1", "cleared": True, "highlighted": True, "navigated": True}}
                return {"ok": True}

            with patch("chipspec_auditor.cli_bridge.detect_cli_executable", return_value={"ok": True, "executable": "lceda-pro"}), \
                 patch("chipspec_auditor.cli_bridge._run_cli", side_effect=fake_run_cli):
                res = highlight_and_focus_finding(proj_p, highlight_net="3V3", focus_mil=(10, 20), keep_session_open=False)
            self.assertTrue(res["ok"])
            closed = any(a[:2] == ["session", "close"] for a in calls)
            self.assertEqual(closed, expect_close)

    def test_round4_mcp_utf8_over_120kb_chunked_sticky_content_length_and_ndjson(self) -> None:
        """Verify Content-Length uses exact UTF-8 byte count (not str len) across >120KB Chinese+emoji chunked sticky packets."""
        import threading

        huge_zh = "嘉立创EDA芯片手册审查🔥🚀：全角标点（）、；：“”《》多字节UTF-8边界测试！" * 1200
        self.assertGreater(len(huge_zh.encode("utf-8")), 120_000)
        self.assertGreater(len(huge_zh.encode("utf-8")), len(huge_zh) * 2)

        with tempfile.TemporaryDirectory() as td:
            pdf_dir = Path(td)
            _write_sample_pdf(pdf_dir / "SAMPLE_LDO.pdf")
            msgs = [
                {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {
                        "name": "hydrate_audit_report",
                        "arguments": {
                            "pdf_dir": str(pdf_dir),
                            "draft_report": {
                                "board_name": "中文测试板🔥",
                                "findings": [{
                                    "task_id": "T_ZH_HUGE",
                                    "status": "PASS",
                                    "pdf_id": "SAMPLE_LDO",
                                    "datasheet_page": 1,
                                    "quote_anchor": "as close as possible",
                                    "datasheet_requirement": "手册要求靠近放置：" + huge_zh,
                                    "engineering_baseline": None,
                                    "tool_evidence": {"note": "中文全角标点（测试）🚀"},
                                }],
                            },
                        },
                    },
                },
                {"jsonrpc": "2.0", "id": 3, "method": "ping"},
            ]

            def frame_cl(obj):
                b = json.dumps(obj, ensure_ascii=False).encode("utf-8")
                return f"Content-Length: {len(b)}\r\n\r\n".encode("ascii") + b

            sticky_cl = b"".join(frame_cl(m) for m in msgs)
            env = dict(os.environ)
            env["PYTHONPATH"] = str(REPO_ROOT / "src")
            with subprocess.Popen(
                [sys.executable, "-m", "chipspec_auditor", "mcp-serve"],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
            ) as proc:
                def _writer():
                    assert proc.stdin is not None
                    for i in range(0, len(sticky_cl), 137):
                        proc.stdin.write(sticky_cl[i:i + 137])
                        proc.stdin.flush()
                    proc.stdin.close()

                t = threading.Thread(target=_writer)
                t.start()
                assert proc.stdout is not None and proc.stderr is not None
                raw_out = proc.stdout.read()
                raw_err = proc.stderr.read()
                proc.wait(timeout=30)
                t.join()
                self.assertEqual(proc.returncode, 0, msg=raw_err)
                self.assertEqual(raw_err, b"")

            # Strictly decode Content-Length responses by UTF-8 byte lengths
            resps = []
            pos = 0
            while pos < len(raw_out):
                sep = raw_out.find(b"\r\n\r\n", pos)
                self.assertNotEqual(sep, -1)
                cl = int(raw_out[pos:sep].decode("ascii").split(":", 1)[1].strip())
                body = raw_out[sep + 4 : sep + 4 + cl]
                self.assertEqual(len(body), cl)
                resps.append(json.loads(body.decode("utf-8")))
                pos = sep + 4 + cl
            self.assertEqual(len(resps), 3)
            hyd = json.loads(resps[1]["result"]["content"][0]["text"])
            self.assertTrue(hyd["summary"]["validation_passed"])
            self.assertEqual(hyd["report"]["findings"][0]["datasheet_requirement"], "手册要求靠近放置：" + huge_zh)

            # Also verify NDJSON sticky back-to-back >120KB UTF-8
            nd_in = ("\n".join(json.dumps(m, ensure_ascii=False) for m in msgs) + "\n").encode("utf-8")
            p_nd = subprocess.run([sys.executable, "-m", "chipspec_auditor", "mcp-serve"], input=nd_in, capture_output=True, env=env, timeout=30)
            self.assertEqual(p_nd.returncode, 0, msg=p_nd.stderr)
            nd_resps = [json.loads(l.decode("utf-8")) for l in p_nd.stdout.splitlines() if l.strip()]
            self.assertEqual(len(nd_resps), 3)

    def test_round5_bundled_default_spec_dir_works_without_repo_root(self) -> None:
        """Verify non-editable wheel installs bundle built-in chipspecs and resolve them without repo-root chipspecs/."""
        from chipspec_auditor.schema_validator import load_chipspecs

        bundled = Path(cli.__file__).resolve().parent / "data" / "chipspecs"
        self.assertTrue(bundled.is_dir(), f"Missing bundled specs dir: {bundled}")
        specs, errors = load_chipspecs(bundled)
        self.assertEqual(errors, [])
        self.assertGreaterEqual(len(specs), 2)

        # Simulate wheel location where parents[2]/chipspecs does not exist
        with patch.object(Path, "is_dir", side_effect=[False, True]):
            resolved = cli._default_spec_dir()
        self.assertEqual(resolved, bundled)

    def test_round6_mcp_all_10_tools_schema_alignment_and_full_pipeline_subprocess(self) -> None:
        """Strictly validate all 11 unified tool schemas/defaults and run full discover->inspect->search->read->hydrate->diff->render over live mcp-serve."""
        self.assertEqual(len(TOOL_SPECS), 11)
        by_name = {s["name"]: s for s in TOOL_SPECS}
        for name, spec in by_name.items():
            schema = spec["inputSchema"]
            self.assertEqual(schema.get("type"), "object", msg=name)
            self.assertIsInstance(schema.get("properties"), dict, msg=name)
            self.assertIsInstance(schema.get("required"), list, msg=name)
            for req in schema["required"]:
                self.assertIn(req, schema["properties"], msg=f"{name} missing req {req}")
        # Verify critical default/field alignment between tool_registry.py and CLI/handlers
        self.assertEqual(by_name["search_pdf_pages"]["inputSchema"]["properties"]["max_hits"]["default"], 10)
        self.assertEqual(by_name["read_pdf_pages"]["inputSchema"]["properties"]["max_chars_per_page"]["default"], 4500)
        self.assertIn("prohibit_types", by_name["inspect_region_keepout"]["inputSchema"]["properties"])
        self.assertIn("render_audit_report", by_name)
        self.assertEqual(by_name["render_audit_report"]["inputSchema"]["properties"]["format"]["default"], "html")

        # Live mcp-serve subprocess full pipeline over NDJSON
        ex_c1 = REPO_ROOT / "examples" / "case1_power_ldo_faults"
        sample_pdfs = REPO_ROOT / "examples" / "sample_pdfs"
        calls = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "discover_board", "arguments": {"project": str(ex_c1 / "before_faults.json")}}},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "inspect_ic_context", "arguments": {"project": str(ex_c1 / "before_faults.json"), "designators": ["U1", "U9"], "pdf_dir": str(sample_pdfs)}}},
            {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "search_pdf_pages", "arguments": {"pdf_dir": str(sample_pdfs), "pdf_id": "SAMPLE_TLV75733", "query": "capacitor"}}},
            {"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "read_pdf_pages", "arguments": {"pdf_dir": str(sample_pdfs), "pdf_id": "SAMPLE_TLV75733", "pages": [1]}}},
            {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "hydrate_audit_report", "arguments": {"draft_path": str(ex_c1 / "sample_draft_report.json"), "pdf_dir": str(sample_pdfs)}}},
            {"jsonrpc": "2.0", "id": 8, "method": "tools/call", "params": {"name": "diff_audit_snapshots", "arguments": {"before_project": str(ex_c1 / "before_faults.json"), "after_project": str(ex_c1 / "after_fixed.json")}}},
            {"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": {"name": "render_audit_report", "arguments": {"report_path": str(ex_c1 / "sample_draft_report.json"), "format": "markdown"}}},
        ]
        env = dict(os.environ)
        env["PYTHONPATH"] = str(REPO_ROOT / "src")
        payload = ("\n".join(json.dumps(m, ensure_ascii=False) for m in calls) + "\n").encode("utf-8")
        proc = subprocess.run([sys.executable, "-m", "chipspec_auditor", "mcp-serve"], input=payload, capture_output=True, env=env, timeout=30)
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        resps = [json.loads(line.decode("utf-8")) for line in proc.stdout.splitlines() if line.strip()]
        self.assertEqual(len(resps), 9)
        self.assertEqual(len(resps[1]["result"]["tools"]), 11)
        disc_out = json.loads(resps[2]["result"]["content"][0]["text"])
        self.assertIn("i2c_bus_checks", disc_out)
        self.assertIn("usb_typec_checks", disc_out)
        search_out = json.loads(resps[4]["result"]["content"][0]["text"])
        self.assertGreaterEqual(search_out["hit_count"], 1)
        read_out = json.loads(resps[5]["result"]["content"][0]["text"])
        self.assertEqual(len(read_out["pages"]), 1)
        hyd_out = json.loads(resps[6]["result"]["content"][0]["text"])
        self.assertTrue(hyd_out["summary"]["validation_passed"])
        diff_out = json.loads(resps[7]["result"]["content"][0]["text"])
        self.assertTrue(diff_out["all_baseline_issues_cleared"])
        self.assertIn("component_changes", diff_out)
        render_out = json.loads(resps[8]["result"]["content"][0]["text"])
        self.assertTrue(render_out["ok"])
        self.assertEqual(render_out["format"], "markdown")
        self.assertIn("ChipSpec-Auditor", render_out["content"])

    def test_round7_render_report_cli_and_mcp_html_markdown_with_diff(self) -> None:
        """Round 7: Zero-dependency HTML + Markdown 3-column report rendering with embedded before/after diff."""
        ex_c1 = REPO_ROOT / "examples" / "case1_power_ldo_faults"
        sample_pdfs = REPO_ROOT / "examples" / "sample_pdfs"
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            hyd_p = tdp / "hydrated.json"
            diff_p = tdp / "diff.json"
            html_p = tdp / "report.html"
            md_p = tdp / "report.md"

            h_res = dispatch_tool("hydrate_audit_report", {
                "draft_path": str(ex_c1 / "sample_draft_report.json"),
                "pdf_dir": str(sample_pdfs),
                "out_path": str(hyd_p),
            })
            self.assertTrue(h_res["validation_passed"])

            d_res = dispatch_tool("diff_audit_snapshots", {
                "before_project": str(ex_c1 / "before_faults.json"),
                "after_project": str(ex_c1 / "after_fixed.json"),
            })
            diff_p.write_text(json.dumps(d_res, ensure_ascii=False, indent=2), encoding="utf-8")

            # Test CLI render-report -> HTML + Markdown (auto format by extension)
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc1 = cli.main(["render-report", "--report", str(hyd_p), "--out", str(html_p), "--diff", str(diff_p)])
            self.assertEqual(rc1, 0)
            res_html = json.loads(buf.getvalue())
            self.assertTrue(res_html["ok"])
            self.assertEqual(res_html["format"], "html")
            self.assertTrue(res_html["has_diff_section"])
            html_txt = html_p.read_text(encoding="utf-8")
            self.assertIn("<!DOCTYPE html>", html_txt)
            self.assertIn("badge-fail", html_txt)
            self.assertIn("badge-pass", html_txt)
            self.assertIn("ALL BASELINE ISSUES CLEARED", html_txt)
            self.assertIn("filterRows(", html_txt)

            buf2 = io.StringIO()
            with redirect_stdout(buf2):
                rc2 = cli.main(["render-report", "--report", str(hyd_p), "--out", str(md_p), "--diff", str(diff_p)])
            self.assertEqual(rc2, 0)
            res_md = json.loads(buf2.getvalue())
            self.assertTrue(res_md["ok"])
            self.assertEqual(res_md["format"], "markdown")
            md_txt = md_p.read_text(encoding="utf-8")
            self.assertIn("| 任务 ID | 状态 | 原厂手册要求与逐字原话（Datasheet） | 工具工程基线（Baseline） | 确定性工具实测数据（Tool Evidence） |", md_txt)
            self.assertIn("改版前后毫米级复检对比", md_txt)

            # Error path: missing report file returns clean ok=False
            bad = dispatch_tool("render_audit_report", {"report_path": str(tdp / "nope.json"), "out_path": str(tdp / "x.html")})
            self.assertFalse(bad["ok"])

    def test_round8_xss_md_injection_devil_path_and_mcp_malicious_frames(self) -> None:
        """Round 8: HTML/Markdown XSS & table injection immunity, special Windows paths, and MCP anti-OOM malicious frames."""
        from chipspec_auditor.report_renderer import render_html_report, render_markdown_report

        # 1. HTML XSS + Markdown table/code-fence injection immunity
        evil_report = {
            "board_name": '<script>alert(1)</script> | `title`',
            "summary": {"verified": '<script>kpi()</script>'},
            "findings": [
                {
                    "task_id": 'U1_"><img src=x onerror=alert(1)>',
                    "status": "FAIL",
                    "pdf_id": "</script><script>evil()</script>",
                    "datasheet_page": 1,
                    "datasheet_requirement": "Must tie | pin\n```js\nalert(1)\n``` <script>x()</script>",
                    "engineering_baseline": '5.0mm "><svg onload=1> | \nbreak',
                    "tool_evidence": {"net": "<script>z()</script>", "k": "a|b\nc"},
                    "datasheet_verbatim_quote": "</script><img src=x onerror=1>",
                    "quote_verified": True,
                    "reasoning": '<b>bold</b> | line2\nline3',
                }
            ],
        }
        evil_diff = {
            "all_baseline_issues_cleared": False,
            "resolved_count": 0,
            "regressed_count": '<img src=x onerror=1>',
            "remaining_issue_count": '<script>d()</script>',
            "distance_deltas_mm": [{"task_id": "T1|<script>", "before_nearest_mm": 8.0, "after_nearest_mm": 9.0, "delta_mm": 1.0, "before_flag": "A", "after_flag": "<b>B</b>"}],
            "regressed_flags": [{"task_id": "T1", "before_flag": "PASS", "after_flag": "<svg onload=1>"}],
        }
        html_out = render_html_report(evil_report, evil_diff)
        body_part = html_out.split("<script>\nfunction filterRows")[0]
        for bad_tok in ("<script", "</script", "<img ", "<svg ", "<b>"):
            self.assertNotIn(bad_tok, body_part)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", body_part)

        md_out = render_markdown_report(evil_report, evil_diff)
        self.assertNotIn("<script", md_out)
        self.assertNotIn("```", md_out)
        main_tbl_rows = [ln for ln in md_out.split("## 改版前后")[0].splitlines() if ln.startswith("|")]
        self.assertEqual(len(main_tbl_rows), 3)  # header + separator + 1 intact row

        # 2. Special Windows devil path with Chinese + spaces + # & % () '
        env = dict(os.environ)
        env["PYTHONPATH"] = str(REPO_ROOT / "src")
        with tempfile.TemporaryDirectory() as td:
            devil_dir = Path(td) / "测试板 #1 (Rev&2) 'final'"
            devil_dir.mkdir(parents=True)
            snap_p = devil_dir / "board #1 (Rev&2) 'final'.json"
            snap_p.write_text(json.dumps({"board_name": "devil", "components": []}), encoding="utf-8")
            rep_p = devil_dir / "rep #1.json"
            rep_p.write_text(json.dumps(evil_report, ensure_ascii=False), encoding="utf-8")
            out_h = devil_dir / "out #1.html"
            r1 = subprocess.run([sys.executable, "-m", "chipspec_auditor", "discover", "--project", str(snap_p)], capture_output=True, text=True, encoding="utf-8", env=env, timeout=15)
            self.assertEqual(r1.returncode, 0, msg=r1.stderr)
            r2 = subprocess.run([sys.executable, "-m", "chipspec_auditor", "render-report", "--report", str(rep_p), "--out", str(out_h)], capture_output=True, text=True, encoding="utf-8", env=env, timeout=15)
            self.assertEqual(r2.returncode, 0, msg=r2.stderr)
            self.assertTrue(out_h.exists())

        # 3. MCP malicious frames: negative CL (-5), huge CL (999999999 anti-OOM), truncated EOF
        for raw, expect_err in [
            (b"Content-Length: -5\r\n\r\n", True),
            (b"Content-Length: 999999999\r\n\r\n{\"jsonrpc\":\"2.0\"}", True),
            (b"Content-Length: 200\r\n\r\n{\"jsonrpc\":\"2.0\",\"id\":1", False),
        ]:
            proc = subprocess.run([sys.executable, "-m", "chipspec_auditor", "mcp-serve"], input=raw, capture_output=True, env=env, timeout=10)
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            if expect_err:
                resp = json.loads(proc.stdout.decode("utf-8").strip())
                self.assertEqual(resp["error"]["code"], -32700)

    def test_round9_tool_registry_traversal_and_cli_bridge_edge_cases(self) -> None:
        """Round 9: Tool registry blocks PDF path traversal & SSRF, and cli_bridge degrades .epro2/NaN/timeout cleanly with session cleanup."""
        from chipspec_auditor.cli_bridge import enrich_snapshot_with_live_cli, highlight_and_focus_finding
        from chipspec_auditor.models import ProjectSnapshot

        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            pdf_dir = tdp / "pdfs"
            pdf_dir.mkdir()
            (tdp / "OUTSIDE.pdf").write_bytes((REPO_ROOT / "examples" / "sample_pdfs" / "SAMPLE_TLV75733.pdf").read_bytes())

            # Path traversal blocked across search, read, fetch
            r_s = dispatch_tool("search_pdf_pages", {"pdf_dir": str(pdf_dir), "pdf_id": "../OUTSIDE", "query": "capacitor"})
            self.assertFalse(r_s.get("ok"))
            self.assertIn("INVALID_PDF_ID", r_s.get("error", ""))
            r_r = dispatch_tool("read_pdf_pages", {"pdf_dir": str(pdf_dir), "pdf_id": "..\\OUTSIDE", "pages": [1]})
            self.assertFalse(r_r.get("ok"))
            self.assertIn("INVALID_PDF_ID", r_r.get("error", ""))
            r_f = dispatch_tool("fetch_and_cache_datasheet", {"url": "file:///C:/Windows/win.ini", "pdf_dir": str(pdf_dir), "pdf_id": "WIN"})
            self.assertFalse(r_f.get("ok"))
            self.assertIn("SSRF_BLOCKED", r_f.get("error", ""))

            # cli_bridge graceful degradation on .epro2, .json, and NaN coordinates
            ep2 = tdp / "board.epro2"
            ep2.write_bytes(b"PK\x03\x04dummy")
            r_ep2 = highlight_and_focus_finding(ep2, highlight_net="GND", focus_mil=(0.0, 0.0))
            self.assertFalse(r_ep2["ok"])
            self.assertIn("UNSUPPORTED_LIVE_CLI_FORMAT", r_ep2["error"])

            snap_ep2 = ProjectSnapshot("b", str(ep2), "offline_only")
            _, meta = enrich_snapshot_with_live_cli(snap_ep2)
            self.assertFalse(meta["cli_used"])
            self.assertIn("UNSUPPORTED_LIVE_CLI_FORMAT", meta["reason"])

            eprj = tdp / "board.eprj3"
            eprj.write_text("{}", encoding="utf-8")
            r_nan = highlight_and_focus_finding(eprj, focus_mil=(float("nan"), 0.0))
            self.assertFalse(r_nan["ok"])
            self.assertIn("INVALID_COORDINATES", r_nan["error"])

            # Simulated CLI invoke timeout MUST still destroy newly created session in finally block!
            cli_calls: list[list[str]] = []

            def _fake_run(exe: str, args: list[str], timeout: int = 45):
                cli_calls.append(args)
                if args[:2] == ["session", "list"]:
                    return {"ok": True, "value": []}
                if args[:1] == ["open"]:
                    return {"ok": True, "value": {"sessionId": "sid_timeout_test"}}
                if args[:1] == ["invoke"] and "getReadyState" in " ".join(args):
                    return {"ok": True, "value": "ready"}
                if args[:1] == ["invoke"]:
                    return {"ok": False, "error": {"code": "TIMEOUT", "message": "CLI timed out after 45s"}}
                return {"ok": True}

            with patch("chipspec_auditor.cli_bridge.detect_cli_executable", return_value={"ok": True, "executable": "lceda-pro"}):
                with patch("chipspec_auditor.cli_bridge._run_cli", side_effect=_fake_run):
                    r_to = highlight_and_focus_finding(eprj, highlight_net="V33", keep_session_open=True)
            self.assertFalse(r_to["ok"])
            self.assertTrue(
                any(c[:4] == ["session", "close", "--session", "sid_timeout_test"] and "--destroy" in c for c in cli_calls),
                msg=f"Expected session close --destroy on timeout! Calls: {cli_calls}",
            )


if __name__ == "__main__":
    unittest.main()
