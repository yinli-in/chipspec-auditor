import json
import tempfile
import unittest
from pathlib import Path

import pymupdf

from chipspec_auditor.discovery import (
    EngineeringBaselines,
    discover_board,
    evaluate_power_cap_baseline,
    inspect_ic_context,
)
from chipspec_auditor.eprj3_parser import parse_eprj3_offline
from chipspec_auditor.keepout import diff_audit_reports, inspect_region_keepout
from chipspec_auditor.models import (
    ComponentInfo,
    KeepoutZone,
    PadInfo,
    PourInfo,
    ProjectSnapshot,
    TraceSegment,
    ViaInfo,
)


def _cap(des: str, val: str, net_pwr: str, net_gnd: str, x_mil: float, y_mil: float) -> ComponentInfo:
    return ComponentInfo(
        primitive_id=f"id_{des}",
        designator=des,
        value_raw=val,
        x_mil=x_mil,
        y_mil=y_mil,
        layer=1,
        kind="CAP",
        pads={
            "1": PadInfo("1", net_pwr, x_mil, y_mil, 1, "cli_rotated"),
            "2": PadInfo("2", net_gnd, x_mil + 40.0, y_mil, 1, "cli_rotated"),
        },
    )


def _build_synthetic_eprj3_with_esch2_only_symbols(root: Path, sch_subdir: str = "sheet") -> Path:
    """Create a minimal real-format .eprj3 folder where SYMBOL docs live ONLY in .esch2 (not in .epcb2)."""
    proj_dir = root / "demo_proj"
    (proj_dir / "pcb").mkdir(parents=True)
    (proj_dir / sch_subdir).mkdir(parents=True)
    eprj = proj_dir / "demo_proj.eprj3"
    eprj.write_text("{}", encoding="utf-8")

    sym_uuid = "sym-uuid-1111"
    dev_uuid = "dev-uuid-2222"
    fp_uuid = "fp-uuid-3333"

    # Schematic sheet holds SYMBOL + SCH_PAGE Designator/Device -> Symbol mapping
    esch_lines = [
        f'{{"type":"DOCHEAD","ticket":1}}||{{"docType":"SYMBOL","uuid":"{sym_uuid}"}}|',
        '{"type":"META","ticket":2}||{ "title":"GENERIC_REG_XYZ" }|',
        '{"type":"PIN","ticket":3,"id":"p1"}||{}|',
        '{"type":"ATTR","ticket":4,"id":"a1"}||{"parentId":"p1","key":"Pin Number","value":"1"}|',
        '{"type":"ATTR","ticket":5,"id":"a2"}||{"parentId":"p1","key":"Pin Name","value":"IN"}|',
        '{"type":"PIN","ticket":6,"id":"p2"}||{}|',
        '{"type":"ATTR","ticket":7,"id":"a3"}||{"parentId":"p2","key":"Pin Number","value":"2"}|',
        '{"type":"ATTR","ticket":8,"id":"a4"}||{"parentId":"p2","key":"Pin Name","value":"GND"}|',
        '{"type":"PIN","ticket":9,"id":"p3"}||{}|',
        '{"type":"ATTR","ticket":10,"id":"a5"}||{"parentId":"p3","key":"Pin Number","value":"3"}|',
        '{"type":"ATTR","ticket":11,"id":"a6"}||{"parentId":"p3","key":"Pin Name","value":"EN"}|',
        '{"type":"PIN","ticket":12,"id":"p4"}||{}|',
        '{"type":"ATTR","ticket":13,"id":"a7"}||{"parentId":"p4","key":"Pin Number","value":"4"}|',
        '{"type":"ATTR","ticket":14,"id":"a8"}||{"parentId":"p4","key":"Pin Name","value":"OUT"}|',
        '{"type":"DOCHEAD","ticket":20}||{"docType":"SCH_PAGE","uuid":"page-1"}|',
        '{"type":"COMPONENT","ticket":21,"id":"sch_u1"}||{}|',
        '{"type":"ATTR","ticket":22,"id":"sa1"}||{"parentId":"sch_u1","key":"Designator","value":"U1"}|',
        f'{{"type":"ATTR","ticket":23,"id":"sa2"}}||{{"parentId":"sch_u1","key":"Symbol","value":"{sym_uuid}"}}|',
        f'{{"type":"ATTR","ticket":24,"id":"sa3"}}||{{"parentId":"sch_u1","key":"Device","value":"{dev_uuid}"}}|',
    ]
    (proj_dir / sch_subdir / "p1.esch2").write_text("\n".join(esch_lines) + "\n", encoding="utf-8")

    # PCB file intentionally omits SYMBOL docs and Symbol attr on COMPONENT!
    epcb_lines = [
        f'{{"type":"DOCHEAD","ticket":1}}||{{"docType":"DEVICE","uuid":"{dev_uuid}"}}|',
        '{"type":"META","ticket":2}||{"title":"REG_NO_SYM_IN_PCB","attributes":{"Supplier Part":"C999999","Manufacturer Part":"REG_NO_SYM_IN_PCB"}}|',
        f'{{"type":"DOCHEAD","ticket":3}}||{{"docType":"FOOTPRINT","uuid":"{fp_uuid}"}}|',
        '{"type":"META","ticket":4}||{"title":"SOT-23-5"}|',
        '{"type":"PAD","ticket":5,"id":"fp1"}||{"num":"1","centerX":0,"centerY":0,"layerId":1}|',
        '{"type":"PAD","ticket":6,"id":"fp2"}||{"num":"2","centerX":0,"centerY":40,"layerId":1}|',
        '{"type":"PAD","ticket":7,"id":"fp3"}||{"num":"3","centerX":0,"centerY":80,"layerId":1}|',
        '{"type":"PAD","ticket":8,"id":"fp4"}||{"num":"4","centerX":100,"centerY":0,"layerId":1}|',
        '{"type":"DOCHEAD","ticket":10}||{"docType":"PCB","uuid":"pcb-1"}|',
        '{"type":"COMPONENT","ticket":11,"id":"c_u1"}||{"x":100,"y":100,"angle":0,"layerId":1}|',
        '{"type":"ATTR","ticket":12,"id":"ca1"}||{"parentId":"c_u1","key":"Designator","value":"U1"}|',
        f'{{"type":"ATTR","ticket":13,"id":"ca2"}}||{{"parentId":"c_u1","key":"Device","value":"{dev_uuid}"}}|',
        f'{{"type":"ATTR","ticket":14,"id":"ca3"}}||{{"parentId":"c_u1","key":"Footprint","value":"{fp_uuid}"}}|',
        '{"type":"PAD_NET","ticket":15,"id":"[\\"PAD_NET\\",\\"c_u1\\",\\"1\\"]"}||{"padNet":"+5V"}|',
        '{"type":"PAD_NET","ticket":16,"id":"[\\"PAD_NET\\",\\"c_u1\\",\\"2\\"]"}||{"padNet":"GND"}|',
        '{"type":"PAD_NET","ticket":17,"id":"[\\"PAD_NET\\",\\"c_u1\\",\\"3\\"]"}||{"padNet":""}|',
        '{"type":"PAD_NET","ticket":18,"id":"[\\"PAD_NET\\",\\"c_u1\\",\\"4\\"]"}||{"padNet":"+3V3"}|',
    ]
    (proj_dir / "pcb" / "pcb1.epcb2").write_text("\n".join(epcb_lines) + "\n", encoding="utf-8")
    return eprj


class TestDiscoveryAndKeepout(unittest.TestCase):
    def test_parallel_decoupling_protection_prevents_false_positive(self) -> None:
        baselines = EngineeringBaselines()
        # Case A: 100nF close (2.0mm) + 1uF nearby (4.6mm)
        caps_a = [
            {"designator": "C10", "value": "100nF", "cap_uf": 0.1, "distance_mm": 2.0},
            {"designator": "C11", "value": "1uF", "cap_uf": 1.0, "distance_mm": 4.6},
        ]
        res_a = evaluate_power_cap_baseline(caps_a, baselines)
        self.assertEqual(res_a["deterministic_layout_flag"], "WITHIN_BASELINE")
        self.assertTrue(res_a.get("parallel_decoupling_ok"))

        # Case B: 100nF close (3.8mm <= 5.0mm) + 10uF bulk (8.5mm <= 10.0mm) -> STILL WITHIN_BASELINE!
        caps_b = [
            {"designator": "C12", "value": "100nF", "cap_uf": 0.1, "distance_mm": 3.8},
            {"designator": "C13", "value": "10uF", "cap_uf": 10.0, "distance_mm": 8.5},
        ]
        res_b = evaluate_power_cap_baseline(caps_b, baselines)
        self.assertEqual(res_b["deterministic_layout_flag"], "WITHIN_BASELINE")
        self.assertTrue(res_b.get("parallel_decoupling_ok"))

    def test_distant_caps_and_floating_en_downstream_tracking(self) -> None:
        # Generic unknown part numbers to prove zero chip-model hardcoding
        u_reg = ComponentInfo(
            primitive_id="u1",
            designator="U1",
            manufacturer_part="UNKNOWN_REG_9000",
            kind="IC",
            pdf_id="UNKNOWN_REG_9000",
            pads={
                "1": PadInfo("1", "+5V", 0.0, 0.0, 1, "cli_rotated", symbol_name="IN"),
                "2": PadInfo("2", "GND", 0.0, 40.0, 1, "cli_rotated", symbol_name="GND"),
                "3": PadInfo("3", "", 0.0, 80.0, 1, "cli_rotated", symbol_name="EN"),
                "5": PadInfo("5", "+3V3", 100.0, 0.0, 1, "cli_rotated", symbol_name="OUT"),
            },
        )
        u_mcu = ComponentInfo(
            primitive_id="u9",
            designator="U9",
            manufacturer_part="UNKNOWN_MCU_48",
            kind="IC",
            pdf_id="UNKNOWN_MCU_48",
            pads={
                "6": PadInfo("6", "+3V3", 500.0, 0.0, 1, "cli_rotated", symbol_name="VDD/VDDA"),
                "7": PadInfo("7", "GND", 500.0, 40.0, 1, "cli_rotated", symbol_name="VSS/VSSA"),
                "10": PadInfo("10", "NRST_NET", 500.0, 100.0, 1, "cli_rotated", symbol_name="NRST"),
                "36": PadInfo("36", "SWCLK", 500.0, 200.0, 1, "cli_rotated", symbol_name="PA14-BOOT0"),
            },
        )
        # C_IN @ 1.5mm (OK), C_OUT @ 8.2mm (EXCEEDS), C_NRST @ 11.5mm (EXCEEDS)
        c_in = _cap("C1", "1uF", "+5V", "GND", 59.0, 0.0)
        c_out = _cap("C2", "1uF", "+3V3", "GND", 422.8, 0.0)  # 322.8 mil = 8.20 mm from U1.5 (100,0)
        c_nrst = _cap("C3", "100nF", "NRST_NET", "GND", 952.8, 100.0)  # 452.8 mil = 11.50 mm from U9.10

        snap = ProjectSnapshot("generic_board", "/tmp/g.json", "json_snapshot", [u_reg, u_mcu, c_in, c_out, c_nrst])
        disc = discover_board(snap)
        self.assertEqual(len(disc["ics"]), 2)

        ctx = inspect_ic_context(snap, ["U1", "U9"])
        u1_tasks = {t["task_id"]: t for t in ctx["ics"][0]["discovered_tasks"]}
        u9_tasks = {t["task_id"]: t for t in ctx["ics"][1]["discovered_tasks"]}

        # U1 IN within baseline, OUT exceeds 5.0mm baseline (and explicitly notes NOT datasheet)
        self.assertEqual(u1_tasks["U1_PIN1_IN_DECOUPLING"]["layout_baseline"]["deterministic_layout_flag"], "WITHIN_BASELINE")
        out_bl = u1_tasks["U1_PIN5_OUT_DECOUPLING"]["layout_baseline"]
        self.assertEqual(out_bl["deterministic_layout_flag"], "EXCEEDS_BASELINE")
        self.assertIn("NOT a datasheet number", out_bl["baseline_note"])

        # Floating EN tracks downstream active load IC (U9 on +3V3)
        en_task = u1_tasks["U1_PIN3_EN_CTRL"]
        self.assertIn("downstream_power_loads", en_task)
        self.assertEqual(en_task["downstream_power_loads"][0]["rail"], "+3V3")
        self.assertTrue(any("U9" in x for x in en_task["downstream_power_loads"][0]["downstream_ics"]))

        # U9 compound VDD/VDDA discovered, NRST exceeds baseline, PA14-BOOT0 discovered
        self.assertIn("U9_PIN6_VDD/VDDA_DECOUPLING", u9_tasks)
        self.assertEqual(u9_tasks["U9_PIN10_NRST_CTRL"]["layout_baseline"]["deterministic_layout_flag"], "EXCEEDS_BASELINE")
        self.assertIn("U9_PIN36_PA14-BOOT0_CTRL", u9_tasks)

    def test_inspect_ic_context_deduplicates_shared_pdf_toc(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pdf_dir = Path(td)
            pdf_path = pdf_dir / "SHARED_CMP.pdf"
            with pymupdf.open() as doc:
                p = doc.new_page()
                p.insert_text((72, 72), "Layout Guidelines for open-collector output comparator.")
                doc.set_toc([[1, "Layout Guidelines", 1], [1, "Revision History", 1]])
                doc.save(pdf_path)

            u6 = ComponentInfo("u6", "U6", kind="IC", pdf_id="SHARED_CMP", pads={"1": PadInfo("1", "OUTA", 0, 0, 1, "cli_rotated", symbol_name="1OUT")})
            u7 = ComponentInfo("u7", "U7", kind="IC", pdf_id="SHARED_CMP", pads={"1": PadInfo("1", "OUTB", 0, 0, 1, "cli_rotated", symbol_name="1OUT")})
            snap = ProjectSnapshot("dup_pdf", "/tmp/d.json", "json_snapshot", [u6, u7])

            ctx = inspect_ic_context(snap, ["U6", "U7"], pdf_dir=pdf_dir)
            self.assertEqual(len(ctx["ics"]), 2)
            self.assertEqual(list(ctx["deduplicated_pdf_toc_index"].keys()), ["SHARED_CMP"])
            self.assertEqual(ctx["deduplicated_pdf_toc_index"]["SHARED_CMP"]["toc_matches"][0]["title"], "Layout Guidelines")

    def test_keepout_scanner_and_diff_audit_reports(self) -> None:
        snap = ProjectSnapshot(
            project_name="keepout_board",
            project_path="/tmp/k.json",
            mode="json_snapshot",
            components=[
                ComponentInfo(
                    "x1", "X1", kind="XTAL",
                    pads={"1": PadInfo("1", "OSC_IN", 150.0, 150.0, 1, "cli_rotated")},
                )
            ],
            traces=[
                TraceSegment("t_in", "SPI_CLK", 1, 50.0, 120.0, 250.0, 120.0, 6.0),
                TraceSegment("t_other_layer", "SPI_MOSI", 2, 50.0, 120.0, 250.0, 120.0, 6.0),
                TraceSegment("t_outside", "UART_TX", 1, 500.0, 500.0, 600.0, 500.0, 6.0),
            ],
            vias=[
                ViaInfo("v_in", "SPI_CLK", 140.0, 140.0, 20.0, 10.0),
                ViaInfo("v_out", "GND", 400.0, 400.0, 20.0, 10.0),
            ],
            pours=[
                PourInfo("p_in", "GND", 1, 0.0, 0.0, 300.0, 300.0),
                PourInfo("p_other_layer", "GND", 2, 0.0, 0.0, 300.0, 300.0),
            ],
            keepout_zones=[KeepoutZone("X1_KEEPOUT", 1, 100.0, 100.0, 200.0, 200.0, "Crystal keepout")],
        )
        res = inspect_region_keepout(snap, 100.0, 100.0, 200.0, 200.0, [1], zone_id="X1_KEEPOUT")
        self.assertEqual([t["id"] for t in res["intruding_lines"]], ["t_in"])
        self.assertEqual([v["id"] for v in res["intruding_vias"]], ["v_in"])
        self.assertEqual([p["id"] for p in res["intruding_pours"]], ["p_in"])
        self.assertEqual(len(res["pads_in_region"]), 1)

        before = {"findings": [
            {"task_id": "T1", "status": "FAIL", "tool_evidence": {"dist_mm": 8.2}},
            {"task_id": "T2", "status": "PASS", "tool_evidence": {"dist_mm": 1.5}},
        ]}
        after = {"findings": [
            {"task_id": "T1", "status": "PASS", "tool_evidence": {"dist_mm": 2.1}},
            {"task_id": "T2", "status": "PASS", "tool_evidence": {"dist_mm": 1.5}},
        ]}
        diff = diff_audit_reports(before, after)
        self.assertTrue(diff["all_fails_cleared"])
        self.assertEqual(diff["delta_fails"], -1)
        self.assertEqual([r["task_id"] for r in diff["resolved"]], ["T1"])
        self.assertEqual(diff["regressed"], [])

    def test_eprj3_parser_merges_esch2_symbol_pin_names_for_both_sheet_and_sch_dirs(self) -> None:
        for subdir in ("sheet", "sch/Schematic1"):
            with tempfile.TemporaryDirectory() as td:
                eprj = _build_synthetic_eprj3_with_esch2_only_symbols(Path(td), sch_subdir=subdir)
                snap = parse_eprj3_offline(eprj)
                u1 = next(c for c in snap.components if c.designator == "U1")
                self.assertEqual(u1.pads["1"].symbol_name, "IN")
                self.assertEqual(u1.pads["2"].symbol_name, "GND")
                self.assertEqual(u1.pads["3"].symbol_name, "EN")
                self.assertEqual(u1.pads["4"].symbol_name, "OUT")

                disc = discover_board(snap)
                self.assertEqual(len(disc["ics"]), 1)
                self.assertEqual(
                    disc["ics"][0]["discovered_task_ids"],
                    ["U1_PIN1_IN_DECOUPLING", "U1_PIN3_EN_CTRL", "U1_PIN4_OUT_DECOUPLING"],
                )

    def test_stress_regressions_device_footprint_dcdc_nonstandard_pins_and_kind_filters(self) -> None:
        # 1. Regression: Footprint UUID stored on DEVICE.attributes.Footprint (missing from COMPONENT ATTR, e.g. H610 U15/U45)
        with tempfile.TemporaryDirectory() as td:
            proj_dir = Path(td) / "dev_fp_proj"
            (proj_dir / "pcb").mkdir(parents=True)
            eprj = proj_dir / "dev_fp_proj.eprj3"
            eprj.write_text("{}", encoding="utf-8")
            epcb_lines = [
                '{"type":"DOCHEAD","ticket":1}||{"docType":"DEVICE","uuid":"dev1"}|',
                '{"type":"META","ticket":2}||{"title":"CH340N","attributes":{"Manufacturer Part":"CH340N","LCSC Part Name":"USB转串口芯片","Footprint":"fp1"}}|',
                '{"type":"DOCHEAD","ticket":3}||{"docType":"FOOTPRINT","uuid":"fp1"}|',
                '{"type":"META","ticket":4}||{"title":"SOP-8"}|',
                '{"type":"PAD","ticket":5,"id":"p1"}||{"num":"5","centerX":10,"centerY":20,"layerId":1}|',
                '{"type":"DOCHEAD","ticket":6}||{"docType":"SYMBOL","uuid":"sym1"}|',
                '{"type":"META","ticket":7}||{"title":"CH340N"}|',
                '{"type":"PIN","ticket":8,"id":"sp1"}||{}|',
                '{"type":"ATTR","ticket":9,"id":"sa1"}||{"parentId":"sp1","key":"Pin Number","value":"5"}|',
                '{"type":"ATTR","ticket":10,"id":"sa2"}||{"parentId":"sp1","key":"Pin Name","value":"VCC"}|',
                '{"type":"DOCHEAD","ticket":11}||{"docType":"PCB","uuid":"pcb1"}|',
                '{"type":"COMPONENT","ticket":12,"id":"c_u4"}||{"x":100,"y":200,"angle":0,"layerId":1}|',
                '{"type":"ATTR","ticket":13,"id":"ca1"}||{"parentId":"c_u4","key":"Designator","value":"U4"}|',
                '{"type":"ATTR","ticket":14,"id":"ca2"}||{"parentId":"c_u4","key":"Device","value":"dev1"}|',
                '{"type":"PAD_NET","ticket":15,"id":"[\\"PAD_NET\\",\\"c_u4\\",\\"5\\"]"}||{"padNet":"+3.3VA"}|',
                # Add a 10-pin header DEBUG1 and 6-pin ESD array Q14 -> must NOT be classified as IC
                '{"type":"COMPONENT","ticket":16,"id":"c_dbg"}||{"x":0,"y":0,"angle":0,"layerId":1}|',
                '{"type":"ATTR","ticket":17,"id":"ca3"}||{"parentId":"c_dbg","key":"Designator","value":"DEBUG1"}|',
                '{"type":"COMPONENT","ticket":18,"id":"c_q14"}||{"x":0,"y":0,"angle":0,"layerId":1}|',
                '{"type":"ATTR","ticket":19,"id":"ca4"}||{"parentId":"c_q14","key":"Designator","value":"Q14"}|',
            ]
            (proj_dir / "pcb" / "pcb1.epcb2").write_text("\n".join(epcb_lines) + "\n", encoding="utf-8")
            snap = parse_eprj3_offline(eprj)
            u4 = next(c for c in snap.components if c.designator == "U4")
            self.assertEqual(u4.kind, "IC")  # "USB转串口" in LCSC Part Name must NOT turn U4 into CONN
            self.assertEqual(u4.footprint_name, "SOP-8")
            self.assertEqual(u4.pads["5"].x_mil, 110.0)
            self.assertEqual(next(c for c in snap.components if c.designator == "DEBUG1").kind, "CONN")
            self.assertEqual(next(c for c in snap.components if c.designator == "Q14").kind, "OTHER")

            # Actionable error on packaged .epro / .epro2 archives
            fake_epro = Path(td) / "demo.epro"
            fake_epro.write_text("zip", encoding="utf-8")
            with self.assertRaises(ValueError):
                parse_eprj3_offline(fake_epro)

        # 2. Regression: DC-DC Buck (FB, PHASE, BOOT, VCC on auto-net) + ESP32 3V3 + SHT30 nRESET + +3.3VA / SYS nets
        u_buck = ComponentInfo(
            "u15", "U15", manufacturer_part="RT8237EZQW", kind="IC",
            pads={
                "3": PadInfo("3", "EN_SIG", 0, 0, 1, "cli_rotated", symbol_name="EN"),
                "4": PadInfo("4", "FB_NET", 0, 20, 1, "cli_rotated", symbol_name="FB"),
                "7": PadInfo("7", "$29N1352", 0, 40, 1, "cli_rotated", symbol_name="VCC"),
                "8": PadInfo("8", "SW_NODE", 0, 60, 1, "cli_rotated", symbol_name="PHASE"),
                "10": PadInfo("10", "BST_NET", 0, 80, 1, "cli_rotated", symbol_name="BOOT"),
            },
        )
        c_vcc = _cap("C_VCC", "1uF", "$29N1352", "GND", 30.0, 40.0)
        u_esp = ComponentInfo(
            "u1", "U1", manufacturer_part="ESP32-WROOM-32E", kind="IC",
            pads={
                "2": PadInfo("2", "3V3", 300, 0, 1, "cli_rotated", symbol_name="3V3"),
                "3": PadInfo("3", "SYS", 300, 20, 1, "cli_rotated", symbol_name="VIN"),
                "6": PadInfo("6", "+3.3VA", 300, 40, 1, "cli_rotated", symbol_name="nRESET"),
                "7": PadInfo("7", "+3.3VA", 300, 60, 1, "cli_rotated", symbol_name="AVDD10"),
            },
        )
        snap2 = ProjectSnapshot("stress_reg", "/tmp/s.json", "json_snapshot", [u_buck, c_vcc, u_esp])
        disc2 = discover_board(snap2)
        u15_tids = set(next(x["discovered_task_ids"] for x in disc2["ics"] if x["designator"] == "U15"))
        self.assertIn("U15_PIN4_FB_DCDC_FEEDBACK", u15_tids)
        self.assertIn("U15_PIN8_PHASE_DCDC_SWITCH", u15_tids)
        self.assertIn("U15_PIN10_BOOT_DCDC_BOOTSTRAP", u15_tids)
        self.assertIn("U15_PIN7_VCC_DECOUPLING", u15_tids)

        u1_tids = set(next(x["discovered_task_ids"] for x in disc2["ics"] if x["designator"] == "U1"))
        self.assertIn("U1_PIN2_3V3_DECOUPLING", u1_tids)
        self.assertIn("U1_PIN3_VIN_DECOUPLING", u1_tids)
        self.assertIn("U1_PIN6_nRESET_CTRL", u1_tids)
        self.assertIn("U1_PIN7_AVDD10_DECOUPLING", u1_tids)

        # Regression: nRESET tied directly to power rail (+3.3VA) must NOT falsely apply reset_cap_max_mm to distant rail caps
        ctx2 = inspect_ic_context(snap2, ["U1"])
        u1_nreset = next(t for t in ctx2["ics"][0]["discovered_tasks"] if t["task_id"] == "U1_PIN6_nRESET_CTRL")
        self.assertNotIn("layout_baseline", u1_nreset)
        self.assertEqual(u1_nreset["caps_to_gnd"], [])
        self.assertEqual(u1_nreset["tied_to_power_rail"], "+3.3VA")

    def test_bottom_layer_y_mirror_canvas_origin_imported_symbols_and_cbb_ranking(self) -> None:
        """Regression for live lceda-pro Bottom Layer (0/90/180/270 deg), CANVAS origin, NAME/NUMBER pins, and CBB vs PCB ranking."""
        from chipspec_auditor.eprj3_parser import _transform_local_pad

        # 1. Exact Bottom Layer (layer=2) Y-mirror then +angle rotation verified against live lceda-pro 4.1.126:
        # LDO1: cx=4599.6245, cy=-2800, angle=90, layer=2, local=(-37.4, -45.42) -> live (4554.2, -2837.4)
        ax, ay = _transform_local_pad(4599.6245, -2800.0, 90.0, 2, -37.4, -45.42)
        self.assertAlmostEqual(ax, 4554.2045, places=3)
        self.assertAlmostEqual(ay, -2837.4, places=3)
        # H3 (angle=0, layer=2): local=(+1950, 0) -> live (+1950, 0), NOT -1950!
        hx, hy = _transform_local_pad(2952.7559, 100.0, 0.0, 2, 1950.0, 0.0)
        self.assertAlmostEqual(hx, 4902.7559, places=3)
        self.assertAlmostEqual(hy, 100.0, places=3)
        # R8 (angle=180, layer=2): local=(-17.04, 0) -> live (+17.04, 0)
        rx, ry = _transform_local_pad(4604.6245, -2680.0, 180.0, 2, -17.04, 0.0)
        self.assertAlmostEqual(rx, 4621.6645, places=3)
        self.assertAlmostEqual(ry, -2680.0, places=3)

        # 2. CANVAS origin subtraction + Altium/OrCAD NAME/NUMBER symbol keys + CBB1.epcb2 vs PCB1.epcb2 ranking
        with tempfile.TemporaryDirectory() as td:
            proj = Path(td) / "deep_proj"
            (proj / "pcb").mkdir(parents=True)
            eprj = proj / "deep_proj.eprj3"
            eprj.write_text("{}", encoding="utf-8")
            # Tiny CBB1.epcb2 must be ranked AFTER larger PCB1.epcb2
            (proj / "pcb" / "CBB1.epcb2").write_text('{"type":"DOCHEAD"}||{"docType":"PCB"}|\n', encoding="utf-8")
            epcb_lines = [
                '{"type":"DOCHEAD","ticket":1}||{"docType":"DEVICE","uuid":"d1"}|',
                '{"type":"META","ticket":2}||{"title":"ALC662","attributes":{"Manufacturer Part":"ALC662","Footprint":"fp1"}}|',
                '{"type":"DOCHEAD","ticket":3}||{"docType":"FOOTPRINT","uuid":"fp1"}|',
                '{"type":"CANVAS","ticket":4}||{"originX":16.7323,"originY":0}|',
                '{"type":"META","ticket":5}||{"title":"C0402"}|',
                '{"type":"PAD","ticket":6,"id":"p1"}||{"num":"1","centerX":0.0,"centerY":0.0,"layerId":1}|',
                '{"type":"PAD","ticket":7,"id":"p2"}||{"num":"2","centerX":33.4646,"centerY":0.0,"layerId":1}|',
                '{"type":"DOCHEAD","ticket":8}||{"docType":"SYMBOL","uuid":"s1"}|',
                '{"type":"META","ticket":9}||{"title":"ALC662"}|',
                '{"type":"PIN","ticket":10,"id":"sp1"}||{}|',
                '{"type":"ATTR","ticket":11,"id":"sa1"}||{"parentId":"sp1","key":"NUMBER","value":"1"}|',
                '{"type":"ATTR","ticket":12,"id":"sa2"}||{"parentId":"sp1","key":"NAME","value":"DVDD"}|',
                '{"type":"DOCHEAD","ticket":13}||{"docType":"PCB","uuid":"pcb1"}|',
                '{"type":"COMPONENT","ticket":14,"id":"c1"}||{"x":100.0,"y":200.0,"angle":90,"layerId":1}|',
                '{"type":"ATTR","ticket":15,"id":"ca1"}||{"parentId":"c1","key":"Designator","value":"AU1"}|',
                '{"type":"ATTR","ticket":16,"id":"ca2"}||{"parentId":"c1","key":"Device","value":"d1"}|',
                '{"type":"ATTR","ticket":17,"id":"ca3"}||{"parentId":"c1","key":"Symbol","value":"s1"}|',
                '{"type":"PAD_NET","ticket":18,"id":"[\\"PAD_NET\\",\\"c1\\",\\"1\\"]"}||{"padNet":"+3.3VD"}|',
                '{"type":"PAD_NET","ticket":19,"id":"[\\"PAD_NET\\",\\"c1\\",\\"2\\"]"}||{"padNet":"GND"}|',
            ]
            (proj / "pcb" / "PCB1.epcb2").write_text("\n".join(epcb_lines) + "\n", encoding="utf-8")
            snap = parse_eprj3_offline(eprj)
            au1 = next(c for c in snap.components if c.designator == "AU1")
            # NAME/NUMBER symbol keys resolved cleanly
            self.assertEqual(au1.pads["1"].symbol_name, "DVDD")
            # CANVAS originX=16.7323 subtracted -> local pad 2 = (+16.7323, 0), rotated 90 deg -> (100.0, 216.732)
            self.assertAlmostEqual(au1.pads["2"].x_mil, 100.0, places=2)
            self.assertAlmostEqual(au1.pads["2"].y_mil, 216.732, places=2)

    def test_en_rc_cap_emits_layout_baseline_and_keepout_has_hard_intrusion_flag(self) -> None:
        # ESP32 EN pin with dedicated RC delay cap C3 @ 21.34mm emits EXCEEDS_BASELINE
        u1 = ComponentInfo(
            "u1", "U1", kind="IC",
            pads={"3": PadInfo("3", "EN_RC", 0.0, 0.0, 1, "cli_rotated", symbol_name="EN")},
        )
        c3 = _cap("C3", "1uF", "EN_RC", "GND", 840.0, 0.0)  # 21.34mm
        snap = ProjectSnapshot(
            "rc_en", "/tmp/rc.eprj3", "offline_only",
            components=[u1, c3],
            pours=[PourInfo("board_gnd", "GND", 1, 0.0, 0.0, 2500.0, 2500.0)],
        )
        ctx = inspect_ic_context(snap, ["U1"])
        en_task = ctx["ics"][0]["discovered_tasks"][0]
        self.assertEqual(en_task["layout_baseline"]["deterministic_layout_flag"], "EXCEEDS_BASELINE")

        # Keepout with ONLY board-wide outer pour boundary has has_hard_intrusion == False
        ko = inspect_region_keepout(snap, 100.0, 100.0, 200.0, 200.0, [12], zone_id="ANT", prohibit_types=["TRACK", "COPPER"])
        self.assertFalse(ko["has_hard_intrusion"])
        self.assertTrue(ko["intruding_pours"][0]["is_outer_pour_boundary_only"])

    def test_round4_usbc_cc_industrial_can_rs485_motor_ce_isolated_gnd_and_qr_filter(self) -> None:
        from chipspec_auditor.eprj3_parser import _infer_component_kind

        # 1. 0-pad silkscreen QR graphic (like 'U6 嘉立创二维码5x5') must NEVER be classified as IC
        self.assertEqual(_infer_component_kind("U6", 0, {}, mfr_part="嘉立创二维码5x5"), "OTHER")

        # 2. USB-C CC1/CC2 5.1k valid sink vs shorted CC1==CC2 violation
        j_ok = ComponentInfo(
            "j1", "J1", kind="CONN", manufacturer_part="TYPE-C-16P",
            pads={
                "A5": PadInfo("A5", "CC1", 0, 0, 1, "cli_rotated", symbol_name="CC1"),
                "B5": PadInfo("B5", "CC2", 0, 20, 1, "cli_rotated", symbol_name="CC2"),
            },
        )
        r1 = ComponentInfo("r1", "R1", value_raw="5.1kΩ", kind="RES", pads={"1": PadInfo("1", "CC1", 20, 0, 1), "2": PadInfo("2", "GND", 40, 0, 1)})
        r2 = ComponentInfo("r2", "R2", value_raw="5.1kΩ", kind="RES", pads={"1": PadInfo("1", "CC2", 20, 20, 1), "2": PadInfo("2", "GND", 40, 20, 1)})
        j_short = ComponentInfo(
            "j2", "J2", kind="CONN", manufacturer_part="TYPE-C-16P",
            pads={
                "A5": PadInfo("A5", "CC_SHARED", 100, 0, 1, "cli_rotated", symbol_name="CC1"),
                "B5": PadInfo("B5", "CC_SHARED", 100, 20, 1, "cli_rotated", symbol_name="CC2"),
            },
        )

        # 3. Industrial CAN transceiver (CANH/CANL + 120-ohm termination) + RS485 transceiver (A/B + RO/DI/DE/RE)
        u_can = ComponentInfo(
            "u_can", "U10", kind="IC", manufacturer_part="TJA1050",
            pads={
                "3": PadInfo("3", "+5V", 200, 0, 1, "cli_rotated", symbol_name="VCC"),
                "6": PadInfo("6", "CAN_L_NET", 200, 20, 1, "cli_rotated", symbol_name="CANL"),
                "7": PadInfo("7", "CAN_H_NET", 200, 40, 1, "cli_rotated", symbol_name="CANH"),
            },
        )
        r_can = ComponentInfo("r_can", "R10", value_raw="120Ω", kind="RES", pads={"1": PadInfo("1", "CAN_H_NET", 220, 40, 1), "2": PadInfo("2", "CAN_L_NET", 220, 20, 1)})
        u_485 = ComponentInfo(
            "u_485", "U11", kind="IC", manufacturer_part="MAX485",
            pads={
                "1": PadInfo("1", "UART_RX", 300, 0, 1, "cli_rotated", symbol_name="RO"),
                "3": PadInfo("3", "RS485_DE", 300, 20, 1, "cli_rotated", symbol_name="DE"),
                "6": PadInfo("6", "BUS_A", 300, 40, 1, "cli_rotated", symbol_name="A"),
                "7": PadInfo("7", "BUS_B", 300, 60, 1, "cli_rotated", symbol_name="B"),
            },
        )

        # 4. Motor driver (VM, NSLEEP) + Battery protection IC with isolated GND net (BAT_N) + LDO CE pin
        u_drv = ComponentInfo(
            "u_drv", "U12", kind="IC", manufacturer_part="DRV8833",
            pads={
                "1": PadInfo("1", "+12V", 400, 0, 1, "cli_rotated", symbol_name="VM"),
                "2": PadInfo("2", "SLEEP_CTRL", 400, 20, 1, "cli_rotated", symbol_name="nSLEEP"),
            },
        )
        u_dw01 = ComponentInfo(
            "u_dw", "U2", kind="IC", manufacturer_part="DW01+G",
            pads={
                "5": PadInfo("5", "DW_VDD", 500, 0, 1, "cli_rotated", symbol_name="VCC"),
                "6": PadInfo("6", "BAT_N", 500, 20, 1, "cli_rotated", symbol_name="GND"),
            },
        )
        c_dw = _cap("C3", "100nF", "DW_VDD", "BAT_N", 550.0, 0.0)
        u_me = ComponentInfo(
            "u_me", "U4", kind="IC", manufacturer_part="ME6211",
            pads={
                "1": PadInfo("1", "+5V", 600, 0, 1, "cli_rotated", symbol_name="VIN"),
                "3": PadInfo("3", "+5V", 600, 20, 1, "cli_rotated", symbol_name="CE"),
                "5": PadInfo("5", "+3V3", 600, 40, 1, "cli_rotated", symbol_name="VOUT"),
            },
        )

        snap = ProjectSnapshot("r4_domains", "/tmp/r4.json", "json_snapshot", [j_ok, r1, r2, j_short, u_can, r_can, u_485, u_drv, u_dw01, c_dw, u_me])
        disc = discover_board(snap)
        cc_by_id = {u["task_id"]: u["deterministic_cc_flag"] for u in disc["usb_typec_checks"]}
        self.assertEqual(cc_by_id["J1_USB_TYPEC_CC"], "VALID_DUAL_5K1_SINK")
        self.assertEqual(cc_by_id["J2_USB_TYPEC_CC"], "CC1_CC2_SHORTED_TOGETHER")

        ctx = inspect_ic_context(snap, ["U10", "U11", "U12", "U2", "U4"])
        by_ic = {ic["designator"]: {t["task_id"]: t for t in ic["discovered_tasks"]} for ic in ctx["ics"]}
        self.assertEqual(by_ic["U10"]["U10_CAN_DIFF_BUS"]["termination_resistors_between_pair"][0]["resistance_ohm"], 120.0)
        self.assertIn("U11_RS485_DIFF_BUS", by_ic["U11"])
        self.assertIn("U12_PIN1_VM_DECOUPLING", by_ic["U12"])
        self.assertIn("U12_PIN2_nSLEEP_CTRL", by_ic["U12"])
        self.assertEqual(by_ic["U2"]["U2_PIN5_VCC_DECOUPLING"]["layout_baseline"]["deterministic_layout_flag"], "WITHIN_BASELINE")
        self.assertIn("U4_PIN3_CE_CTRL", by_ic["U4"])

        # Explicit MISSING_PDF warning in inspect_ic_context when pdf_dir lacks an IC's PDF
        u_nopdf = ComponentInfo(
            "id_unopdf", "U99", "HT16K33A", "HT16K33A", "C0000", 0.0, 0.0, 1, "IC",
            pads={"1": PadInfo("1", "+5V", 0.0, 0.0, 1, "cli_rotated", "VDD")},
            pdf_id="HT16K33A",
        )
        with tempfile.TemporaryDirectory() as td:
            ctx_miss = inspect_ic_context(
                ProjectSnapshot("miss", "/tmp/m.json", "json_snapshot", [u_nopdf]),
                ["U99"],
                pdf_dir=Path(td),
            )
            self.assertEqual(ctx_miss["deduplicated_pdf_toc_index"]["HT16K33A"]["warning"], "MISSING_PDF")

        # Circular PROHIBIT keepout (["CIRCLE", cx, cy, r]) uses exact circle distance:
        # catches true intrusion inside circle, and does NOT falsely flag a 45-deg trace clipping only the AABB corner
        with tempfile.TemporaryDirectory() as td:
            proj_dir = Path(td) / "circ_ko"
            (proj_dir / "pcb").mkdir(parents=True)
            eprj = proj_dir / "circ_ko.eprj3"
            eprj.write_text("{}", encoding="utf-8")
            epcb = proj_dir / "pcb" / "PCB1.epcb2"
            epcb.write_text(
                "\n".join([
                    '{"type":"DOCHEAD","ticket":1}||{"docType":"PCB","uuid":"p1"}|',
                    '{"type":"REGION","ticket":2,"id":"aaaa1111bbbb"}||{"layerId":1,"prohibitType":["TRACK"],"path":[["CIRCLE",1000,500,28]],"name":"PROHIBIT","regionType":"PROHIBIT"}|',
                    '{"type":"REGION","ticket":3,"id":"cccc2222dddd"}||{"layerId":2,"prohibitType":["TRACK"],"path":[["CIRCLE",1000,500,28]],"name":"PROHIBIT","regionType":"PROHIBIT"}|',
                    '{"type":"LINE","ticket":4,"id":"l_in"}||{"netName":"SIG_A","layerId":1,"startX":990,"startY":490,"endX":1010,"endY":510,"width":6}|',
                    '{"type":"LINE","ticket":5,"id":"l_corner"}||{"netName":"SIG_CORNER","layerId":2,"startX":950,"startY":500,"endX":1000,"endY":550,"width":6}|',
                ]),
                encoding="utf-8",
            )
            snap_circ = parse_eprj3_offline(eprj)
            self.assertEqual(len(snap_circ.keepout_zones), 2)
            z0 = snap_circ.keepout_zones[0]
            self.assertEqual(z0.zone_id, "PROHIBIT_aaaa1111")
            self.assertEqual((z0.x1_mil, z0.y1_mil, z0.x2_mil, z0.y2_mil), (972.0, 472.0, 1028.0, 528.0))
            self.assertEqual(z0.circle_center_mil, (1000.0, 500.0))
            self.assertEqual(z0.circle_radius_mil, 28.0)
            disc_circ = discover_board(snap_circ)
            ko_by_id = {k["zone_id"]: k for k in disc_circ["keepout_audits"]}
            self.assertTrue(ko_by_id["PROHIBIT_aaaa1111"]["has_hard_intrusion"])
            # 45-deg trace (950,500)->(1000,550) clips the square AABB corner at (975,525) but stays 35.35mil > (28+3)mil outside the circle
            self.assertFalse(ko_by_id["PROHIBIT_cccc2222"]["has_hard_intrusion"])

    def test_keepout_multilayer_12_expansion_and_prohibit_type_filtering(self) -> None:
        snap = ProjectSnapshot(
            project_name="ml_keepout",
            project_path="/tmp/ml.json",
            mode="json_snapshot",
            traces=[
                TraceSegment("t_top", "SPI_CLK", 1, 50.0, 150.0, 250.0, 150.0, 6.0),
                TraceSegment("t_bot", "UART_TX", 2, 50.0, 160.0, 250.0, 160.0, 6.0),
            ],
            vias=[ViaInfo("v1", "SPI_CLK", 150.0, 150.0, 20.0, 10.0)],
            pours=[PourInfo("p1", "GND", 1, 100.0, 100.0, 200.0, 200.0)],
        )
        # Multi-layer (12) antenna keepout prohibiting TRACK & COPPER catches BOTH top and bottom traces + pour
        res_ml = inspect_region_keepout(
            snap, 100.0, 100.0, 200.0, 200.0, [12],
            zone_id="ANT_KO", prohibit_types=["TRACK", "COPPER"],
        )
        self.assertTrue(res_ml["multi_layer_expanded"])
        self.assertEqual(sorted(t["id"] for t in res_ml["intruding_lines"]), ["t_bot", "t_top"])
        self.assertEqual(len(res_ml["intruding_pours"]), 1)

        # COPPER-only keepout must NOT falsely flag traces or vias
        res_copper_only = inspect_region_keepout(
            snap, 100.0, 100.0, 200.0, 200.0, [1],
            zone_id="COPPER_ONLY_KO", prohibit_types=["COPPER"],
        )
        self.assertEqual(res_copper_only["intruding_lines"], [])
        self.assertEqual(res_copper_only["intruding_vias"], [])
        self.assertEqual(len(res_copper_only["intruding_pours"]), 1)

    def test_round5_epro2_attr_before_pin_multihop_choke_term_industrial_pins_and_rail_ties(self) -> None:
        """Anonymous regression for Round 5: .epro2 offline stream, ATTR-before-PIN symbols, choke-penetrating 120Ohm, and industrial pin roles."""
        import zipfile

        # 1. Native .epro2 ZIP containing .epru with ATTR preceding PIN + 2 PCB docs (richest selected) + terminal/GDT filter
        epru_lines = [
            '{"type":"DOCHEAD","ticket":1}||{"docType":"SYMBOL","uuid":"sym_485"}|',
            '{"type":"ATTR","ticket":2,"id":"a1"}||{"parentId":"p1","key":"Pin Name","value":"RO"}|',
            '{"type":"ATTR","ticket":3,"id":"a2"}||{"parentId":"p1","key":"Pin Number","value":"1"}|',
            '{"type":"PIN","ticket":4,"id":"p1"}||{}|',
            '{"type":"ATTR","ticket":5,"id":"a3"}||{"parentId":"p2","key":"Pin Name","value":"~RE~"}|',
            '{"type":"ATTR","ticket":6,"id":"a4"}||{"parentId":"p2","key":"Pin Number","value":"2"}|',
            '{"type":"PIN","ticket":7,"id":"p2"}||{}|',
            '{"type":"ATTR","ticket":8,"id":"a5"}||{"parentId":"p3","key":"Pin Name","value":"A"}|',
            '{"type":"ATTR","ticket":9,"id":"a6"}||{"parentId":"p3","key":"Pin Number","value":"6"}|',
            '{"type":"PIN","ticket":10,"id":"p3"}||{}|',
            '{"type":"ATTR","ticket":11,"id":"a7"}||{"parentId":"p4","key":"Pin Name","value":"B"}|',
            '{"type":"ATTR","ticket":12,"id":"a8"}||{"parentId":"p4","key":"Pin Number","value":"7"}|',
            '{"type":"PIN","ticket":13,"id":"p4"}||{}|',
            '{"type":"META","ticket":14}||{"title":"GENERIC_485"}|',
            '{"type":"DOCHEAD","ticket":15}||{"docType":"FOOTPRINT","uuid":"fp_sop8"}|',
            '{"type":"PAD","ticket":16}||{"num":"1","centerX":0,"centerY":0,"layerId":1}|',
            '{"type":"PAD","ticket":17}||{"num":"2","centerX":0,"centerY":50,"layerId":1}|',
            '{"type":"PAD","ticket":18}||{"num":"6","centerX":200,"centerY":50,"layerId":1}|',
            '{"type":"PAD","ticket":19}||{"num":"7","centerX":200,"centerY":0,"layerId":1}|',
            '{"type":"DOCHEAD","ticket":20}||{"docType":"FOOTPRINT","uuid":"fp_3p"}|',
            '{"type":"PAD","ticket":21}||{"num":"1","centerX":0,"centerY":0,"layerId":1}|',
            '{"type":"PAD","ticket":22}||{"num":"2","centerX":50,"centerY":0,"layerId":1}|',
            '{"type":"PAD","ticket":23}||{"num":"3","centerX":100,"centerY":0,"layerId":1}|',
            # Primary richer PCB (3 components)
            '{"type":"DOCHEAD","ticket":24}||{"docType":"PCB","uuid":"pcb_main"}|',
            '{"type":"META","ticket":25}||{"title":"PCB_MAIN"}|',
            '{"type":"COMPONENT","ticket":26,"id":"c1"}||{"x":100,"y":100,"layerId":1,"rotation":0}|',
            '{"type":"ATTR","ticket":27}||{"parentId":"c1","key":"Designator","value":"U10"}|',
            '{"type":"ATTR","ticket":28}||{"parentId":"c1","key":"Symbol","value":"sym_485"}|',
            '{"type":"ATTR","ticket":29}||{"parentId":"c1","key":"Footprint","value":"fp_sop8"}|',
            '{"type":"PAD_NET","ticket":30}||{"componentId":"c1","padNum":"6","netName":"BUS_A_IC"}|',
            '{"type":"PAD_NET","ticket":31}||{"componentId":"c1","padNum":"7","netName":"BUS_B_IC"}|',
            '{"type":"COMPONENT","ticket":32,"id":"c2"}||{"x":300,"y":100,"layerId":1,"rotation":0}|',
            '{"type":"ATTR","ticket":33}||{"parentId":"c2","key":"Designator","value":"U25"}|',
            '{"type":"ATTR","ticket":34}||{"parentId":"c2","key":"Manufacturer Part","value":"DB2EVM-3.81-8P-GN"}|',
            '{"type":"ATTR","ticket":35}||{"parentId":"c2","key":"Footprint","value":"fp_3p"}|',
            '{"type":"COMPONENT","ticket":36,"id":"c3"}||{"x":400,"y":100,"layerId":1,"rotation":0}|',
            '{"type":"ATTR","ticket":37}||{"parentId":"c3","key":"Designator","value":"U5"}|',
            '{"type":"ATTR","ticket":38}||{"parentId":"c3","key":"Manufacturer Part","value":"3R090A-5S"}|',
            '{"type":"ATTR","ticket":39}||{"parentId":"c3","key":"Footprint","value":"fp_3p"}|',
            # Secondary empty stub PCB placed AFTER main PCB (must NOT overwrite pcb_main!)
            '{"type":"DOCHEAD","ticket":40}||{"docType":"PCB","uuid":"pcb_stub"}|',
            '{"type":"META","ticket":41}||{"title":"PCB_STUB"}|',
        ]
        with tempfile.TemporaryDirectory() as td:
            epro2_path = Path(td) / "synthetic_comm.epro2"
            with zipfile.ZipFile(epro2_path, "w") as zf:
                zf.writestr("synthetic_comm.epru", "\n".join(epru_lines))
            snap_ep = parse_eprj3_offline(epro2_path)
            by_d = {c.designator: c for c in snap_ep.components}
            self.assertEqual(by_d["U10"].kind, "IC")
            self.assertEqual(by_d["U10"].pads["1"].symbol_name, "RO")
            self.assertEqual(by_d["U10"].pads["2"].symbol_name, "~RE~")
            self.assertEqual(by_d["U10"].pads["6"].symbol_name, "A")
            self.assertEqual(by_d["U25"].kind, "CONN")
            self.assertEqual(by_d["U5"].kind, "OTHER")

        # 2. Multi-hop choke penetration + industrial pins (VCAP, EXRES1, VOUT(TAB), ON/OFF->GL_GND, EN->GL_5V, floating VBAT, XTAL_OSC)
        u_can = ComponentInfo(
            primitive_id="id_ucan", designator="U2", manufacturer_part="GENERIC_CAN", lcsc_part="C1",
            x_mil=0.0, y_mil=0.0, layer=1, kind="IC",
            pads={
                "3": PadInfo("3", "GL_3V", 0.0, 0.0, 1, "cli_rotated", "VCC"),
                "6": PadInfo("6", "CAN_L_IC", 40.0, 0.0, 1, "cli_rotated", "CANL"),
                "7": PadInfo("7", "CAN_H_IC", 40.0, 40.0, 1, "cli_rotated", "CANH"),
            },
        )
        # 4-pin common-mode choke bridging (CAN_L_IC, CAN_H_IC) -> (CAN_L_PROT, CAN_H_PROT)
        l_cmc = ComponentInfo(
            primitive_id="id_lcmc", designator="L2", value_raw="CMC", manufacturer_part="B82793", lcsc_part="C2",
            x_mil=100.0, y_mil=20.0, layer=1, kind="IND",
            pads={
                "1": PadInfo("1", "CAN_L_IC", 80.0, 0.0, 1, "cli_rotated"),
                "2": PadInfo("2", "CAN_H_IC", 80.0, 40.0, 1, "cli_rotated"),
                "3": PadInfo("3", "CAN_L_PROT", 120.0, 0.0, 1, "cli_rotated"),
                "4": PadInfo("4", "CAN_H_PROT", 120.0, 40.0, 1, "cli_rotated"),
            },
        )
        r_120 = ComponentInfo(
            primitive_id="id_r120", designator="R7", value_raw="120Ω", manufacturer_part="RES", lcsc_part="C3",
            x_mil=160.0, y_mil=20.0, layer=1, kind="RES",
            pads={
                "1": PadInfo("1", "CAN_L_PROT", 160.0, 0.0, 1, "cli_rotated"),
                "2": PadInfo("2", "CAN_H_PROT", 160.0, 40.0, 1, "cli_rotated"),
            },
        )
        # 2.2Ohm series resistor + 2-pin external connector must NOT be falsely listed as switchable termination
        r_ser = ComponentInfo(
            primitive_id="id_rser", designator="R4", value_raw="2.2Ω", manufacturer_part="RES", lcsc_part="C4",
            x_mil=200.0, y_mil=0.0, layer=1, kind="RES",
            pads={
                "1": PadInfo("1", "CAN_L_PROT", 200.0, 0.0, 1, "cli_rotated"),
                "2": PadInfo("2", "CAN_L_EXT", 240.0, 0.0, 1, "cli_rotated"),
            },
        )
        h_ext = ComponentInfo(
            primitive_id="id_hext", designator="H1", value_raw="CONN2", manufacturer_part="CONN", lcsc_part="C5",
            x_mil=280.0, y_mil=20.0, layer=1, kind="CONN",
            pads={
                "1": PadInfo("1", "CAN_L_EXT", 280.0, 0.0, 1, "cli_rotated"),
                "2": PadInfo("2", "CAN_H_PROT", 280.0, 40.0, 1, "cli_rotated"),
            },
        )
        # Switchable 120Ohm termination via jumper JP1 on an RS485 transceiver
        u_485 = ComponentInfo(
            primitive_id="id_u485", designator="U10", manufacturer_part="GENERIC_485", lcsc_part="C6",
            x_mil=500.0, y_mil=0.0, layer=1, kind="IC",
            pads={
                "1": PadInfo("1", "RX", 500.0, 0.0, 1, "cli_rotated", "RO"),
                "2": PadInfo("2", "EN485", 500.0, 20.0, 1, "cli_rotated", "~RE~"),
                "6": PadInfo("6", "RS485_A", 540.0, 0.0, 1, "cli_rotated", "A"),
                "7": PadInfo("7", "RS485_B", 540.0, 20.0, 1, "cli_rotated", "B"),
            },
        )
        r_sw120 = ComponentInfo(
            primitive_id="id_rsw", designator="R77", value_raw="120R", manufacturer_part="RES", lcsc_part="C7",
            x_mil=580.0, y_mil=0.0, layer=1, kind="RES",
            pads={
                "1": PadInfo("1", "RS485_A", 580.0, 0.0, 1, "cli_rotated"),
                "2": PadInfo("2", "RS485_TERM_MID", 580.0, 20.0, 1, "cli_rotated"),
            },
        )
        jp_term = ComponentInfo(
            primitive_id="id_jp", designator="JP1", value_raw="HDR2", manufacturer_part="HDR", lcsc_part="C8",
            x_mil=610.0, y_mil=0.0, layer=1, kind="CONN",
            pads={
                "1": PadInfo("1", "RS485_TERM_MID", 610.0, 0.0, 1, "cli_rotated"),
                "2": PadInfo("2", "RS485_B", 610.0, 20.0, 1, "cli_rotated"),
            },
        )
        # Industrial MCU + ETH + Buck + LDO pins
        u_mcu = ComponentInfo(
            primitive_id="id_mcu", designator="U1", manufacturer_part="GENERIC_MCU", lcsc_part="C9",
            x_mil=800.0, y_mil=0.0, layer=1, kind="IC",
            pads={
                "6": PadInfo("6", "", 800.0, 0.0, 1, "cli_rotated", "VBAT"),
                "12": PadInfo("12", "OSC_IN_N", 800.0, 20.0, 1, "cli_rotated", "PH0-OSC_IN(PH0)"),
                "13": PadInfo("13", "OSC_OUT_N", 800.0, 40.0, 1, "cli_rotated", "PH1-OSC_OUT(PH1)"),
                "37": PadInfo("37", "BOOT1_N", 800.0, 60.0, 1, "cli_rotated", "PB2-BOOT1(PB2)"),
                "49": PadInfo("49", "VCAP1_N", 800.0, 80.0, 1, "cli_rotated", "VCAP_1"),
                "10": PadInfo("10", "EXRES_N", 800.0, 100.0, 1, "cli_rotated", "EXRES1"),
            },
        )
        x1 = ComponentInfo(
            primitive_id="id_x1", designator="X1", value_raw="25MHz", manufacturer_part="XTAL", lcsc_part="C10",
            x_mil=850.0, y_mil=30.0, layer=1, kind="XTAL",
            pads={
                "1": PadInfo("1", "OSC_IN_N", 850.0, 20.0, 1, "cli_rotated"),
                "3": PadInfo("3", "OSC_OUT_N", 850.0, 40.0, 1, "cli_rotated"),
            },
        )
        c_vcap = _cap("C30", "2.2uF", "VCAP1_N", "GL_GND", 840.0, 80.0)
        c_x1 = _cap("C23", "18pF", "OSC_IN_N", "GL_GND", 840.0, 20.0)
        c_x2 = _cap("C24", "18pF", "OSC_OUT_N", "GL_GND", 840.0, 40.0)
        r_exres = ComponentInfo(
            primitive_id="id_rex", designator="R32", value_raw="12.4kΩ", manufacturer_part="RES", lcsc_part="C11",
            x_mil=840.0, y_mil=100.0, layer=1, kind="RES",
            pads={
                "1": PadInfo("1", "EXRES_N", 840.0, 100.0, 1, "cli_rotated"),
                "2": PadInfo("2", "GL_GND", 880.0, 100.0, 1, "cli_rotated"),
            },
        )
        u_buck = ComponentInfo(
            primitive_id="id_buck", designator="U26", manufacturer_part="GENERIC_BUCK", lcsc_part="C12",
            x_mil=1000.0, y_mil=0.0, layer=1, kind="IC",
            pads={
                "1": PadInfo("1", "GL_5V", 1000.0, 0.0, 1, "cli_rotated", "VIN"),
                "2": PadInfo("2", "BUCK_SW", 1000.0, 20.0, 1, "cli_rotated", "OUTPUT"),
                "3": PadInfo("3", "BUCK_FB", 1000.0, 40.0, 1, "cli_rotated", "FEEDBACK"),
                "4": PadInfo("4", "GL_GND", 1000.0, 60.0, 1, "cli_rotated", "ON/OFF"),
                "5": PadInfo("5", "GL_5V", 1000.0, 80.0, 1, "cli_rotated", "EN"),
            },
        )
        u_ldo = ComponentInfo(
            primitive_id="id_ldo", designator="U24", manufacturer_part="GENERIC_LDO", lcsc_part="C13",
            x_mil=1200.0, y_mil=0.0, layer=1, kind="IC",
            pads={"2": PadInfo("2", "GL2_3V", 1200.0, 0.0, 1, "cli_rotated", "VOUT(TAB)")},
        )
        c_far_gnd = _cap("C66", "100nF", "GL_5V", "GL_GND", 2000.0, 2000.0)

        snap = ProjectSnapshot(
            "r5_ind_synth", "/tmp/r5.json", "json_snapshot",
            [u_can, l_cmc, r_120, r_ser, h_ext, u_485, r_sw120, jp_term, u_mcu, x1, c_vcap, c_x1, c_x2, r_exres, u_buck, u_ldo, c_far_gnd],
        )
        ctx = inspect_ic_context(snap, ["U2", "U10", "U1", "U26", "U24"])
        by_ic = {ic["designator"]: {t["task_id"]: t for t in ic["discovered_tasks"]} for ic in ctx["ics"]}

        # Choke-penetrated 120Ohm found cleanly, 2.2Ohm NOT falsely included
        can_terms = by_ic["U2"]["U2_CAN_DIFF_BUS"]["termination_resistors_between_pair"]
        self.assertEqual([r["designator"] for r in can_terms], ["R7"])
        self.assertEqual(can_terms[0]["via_path"], ["L2(IND)"])
        self.assertEqual(can_terms[0]["hop_depth"], 2)

        # Switchable 120R via JP1 found cleanly
        rs485_terms = by_ic["U10"]["U10_RS485_DIFF_BUS"]["termination_resistors_between_pair"]
        self.assertEqual([r["designator"] for r in rs485_terms], ["R77"])
        self.assertTrue(rs485_terms[0].get("switchable_termination"))

        # Industrial MCU/ETH/Buck/LDO pins & no false EXCEEDS_BASELINE on GL_GND / GL_5V ties
        self.assertEqual(by_ic["U1"]["U1_PIN6_VBAT_POWER_FLOATING"]["layout_baseline"]["deterministic_layout_flag"], "FLOATING_POWER_PIN")
        self.assertIn("U1_PIN37_PB2-BOOT1(PB2)_CTRL", by_ic["U1"])
        self.assertEqual(by_ic["U1"]["U1_PIN49_VCAP_1_INTERNAL_CAP"]["layout_baseline"]["deterministic_layout_flag"], "WITHIN_BASELINE")
        self.assertEqual(by_ic["U1"]["U1_PIN10_EXRES1_REF_RESISTOR"]["resistors_to_gnd"][0]["resistance_ohm"], 12400.0)
        self.assertEqual(by_ic["U1"]["U1_HSE_OSC_XTAL_OSC"]["crystals_detected"][0]["designator"], "X1")
        self.assertIn("U26_PIN2_OUTPUT_DCDC_SWITCH", by_ic["U26"])
        self.assertIn("U26_PIN3_FEEDBACK_DCDC_FEEDBACK", by_ic["U26"])
        self.assertEqual(by_ic["U26"]["U26_PIN4_ON/OFF_CTRL"].get("tied_to_power_rail"), "GL_GND")
        self.assertNotIn("layout_baseline", by_ic["U26"]["U26_PIN4_ON/OFF_CTRL"])
        self.assertEqual(by_ic["U26"]["U26_PIN5_EN_CTRL"].get("tied_to_power_rail"), "GL_5V")
        self.assertNotIn("layout_baseline", by_ic["U26"]["U26_PIN5_EN_CTRL"])
        self.assertIn("U24_PIN2_VOUT(TAB)_DECOUPLING", by_ic["U24"])

    def test_round6_i2c_pullup_parallel_req_spi_flash_usb_diff_analog_and_diff_regressions(self) -> None:
        """Round 6: I2C parallel R_eq/pulldown, SPI Flash /WP /HOLD /CS, USB D+/D-, analog VREF, .epro2==.eprj3 parity, and 5 diff_audit_snapshots regressions."""
        import zipfile
        from chipspec_auditor.discovery import diff_audit_snapshots

        # 1. I2C parallel pull-ups (10k || 10k = 5000Ohm on V33), missing pull-up, wrong pulldown, out-of-range 100k
        u_i2c_ok = ComponentInfo(
            primitive_id="i1", designator="U1", manufacturer_part="GENERIC_SENS", kind="IC",
            pads={
                "1": PadInfo("1", "V33", 0.0, 0.0, 1, "cli_rotated", "VIO"),
                "2": PadInfo("2", "I2C1_SDA", 0.0, 20.0, 1, "cli_rotated", "SDA"),
                "3": PadInfo("3", "I2C1_SCL", 0.0, 40.0, 1, "cli_rotated", "SCL"),
                "4": PadInfo("4", "GND", 0.0, 60.0, 1, "cli_rotated", "GND"),
            },
        )
        u_i2c_bad = ComponentInfo(
            primitive_id="i2", designator="U2", manufacturer_part="GENERIC_ADC", kind="IC",
            pads={
                "1": PadInfo("1", "V33", 200.0, 0.0, 1, "cli_rotated", "DACVREF"),
                "2": PadInfo("2", "I2C2_SDA", 200.0, 20.0, 1, "cli_rotated", "SDA"),
                "3": PadInfo("3", "I2C2_SCL", 200.0, 40.0, 1, "cli_rotated", "SCL"),
                "4": PadInfo("4", "I2C3_SDA", 200.0, 60.0, 1, "cli_rotated", "I2C2_SDA"),
                "5": PadInfo("5", "I2C3_SCL", 200.0, 80.0, 1, "cli_rotated", "I2C2_SCL"),
            },
        )
        r_pu1 = ComponentInfo(primitive_id="rp1", designator="R1", value_raw="10k", kind="RES", pads={"1": PadInfo("1", "I2C1_SDA", 20.0, 20.0, 1, "cli_rotated"), "2": PadInfo("2", "V33", 40.0, 20.0, 1, "cli_rotated")})
        r_pu2 = ComponentInfo(primitive_id="rp2", designator="R2", value_raw="10k", kind="RES", pads={"1": PadInfo("1", "I2C1_SDA", 20.0, 30.0, 1, "cli_rotated"), "2": PadInfo("2", "V33", 40.0, 30.0, 1, "cli_rotated")})
        r_pu_scl = ComponentInfo(primitive_id="rp3", designator="R3", value_raw="4.7k", kind="RES", pads={"1": PadInfo("1", "I2C1_SCL", 20.0, 40.0, 1, "cli_rotated"), "2": PadInfo("2", "V33", 40.0, 40.0, 1, "cli_rotated")})
        r_pd_bad = ComponentInfo(primitive_id="rpd", designator="R4", value_raw="4.7k", kind="RES", pads={"1": PadInfo("1", "I2C2_SDA", 220.0, 20.0, 1, "cli_rotated"), "2": PadInfo("2", "GND", 240.0, 20.0, 1, "cli_rotated")})
        r_weak = ComponentInfo(primitive_id="rwk", designator="R5", value_raw="100k", kind="RES", pads={"1": PadInfo("1", "I2C3_SDA", 220.0, 60.0, 1, "cli_rotated"), "2": PadInfo("2", "V33", 240.0, 60.0, 1, "cli_rotated")})

        # 2. SPI Flash (/WP floating, /HOLD pulled up, /CS driven) + USB 2.0 D+/D- (22Ohm series + ESD) + USB shorted
        u_flash = ComponentInfo(
            primitive_id="uf", designator="U5", manufacturer_part="GENERIC_FLASH", kind="IC",
            pads={
                "1": PadInfo("1", "FLASH_CS", 400.0, 0.0, 1, "cli_rotated", "CS#"),
                "3": PadInfo("3", "", 400.0, 20.0, 1, "cli_rotated", "WP#(IO2)"),
                "7": PadInfo("7", "V33", 400.0, 40.0, 1, "cli_rotated", "HOLD#(IO3)"),
                "8": PadInfo("8", "V33", 400.0, 60.0, 1, "cli_rotated", "VCC"),
            },
        )
        u_usb_ok = ComponentInfo(
            primitive_id="uusb", designator="U6", manufacturer_part="GENERIC_USB", kind="IC",
            pads={
                "1": PadInfo("1", "USB_DP_IC", 600.0, 0.0, 1, "cli_rotated", "USB_DP"),
                "2": PadInfo("2", "USB_DM_IC", 600.0, 20.0, 1, "cli_rotated", "USB_DM"),
            },
        )
        r_dp = ComponentInfo(primitive_id="rdp", designator="R10", value_raw="22R", kind="RES", pads={"1": PadInfo("1", "USB_DP_IC", 620.0, 0.0, 1, "cli_rotated"), "2": PadInfo("2", "USB_DP_CON", 640.0, 0.0, 1, "cli_rotated")})
        r_dm = ComponentInfo(primitive_id="rdm", designator="R11", value_raw="22R", kind="RES", pads={"1": PadInfo("1", "USB_DM_IC", 620.0, 20.0, 1, "cli_rotated"), "2": PadInfo("2", "USB_DM_CON", 640.0, 20.0, 1, "cli_rotated")})
        d_esd = ComponentInfo(primitive_id="esd1", designator="D1", manufacturer_part="USBLC6-2SC6", kind="OTHER", pads={"1": PadInfo("1", "USB_DP_IC", 650.0, 0.0, 1, "cli_rotated"), "3": PadInfo("3", "USB_DM_IC", 650.0, 20.0, 1, "cli_rotated")})
        u_usb_short = ComponentInfo(
            primitive_id="uusb2", designator="U7", manufacturer_part="GENERIC_USB2", kind="IC",
            pads={
                "1": PadInfo("1", "USB_SHORT", 700.0, 0.0, 1, "cli_rotated", "UD+"),
                "2": PadInfo("2", "USB_SHORT", 700.0, 20.0, 1, "cli_rotated", "UD-"),
            },
        )

        snap = ProjectSnapshot(
            "r6_interfaces", "/tmp/r6.json", "json_snapshot",
            [u_i2c_ok, u_i2c_bad, r_pu1, r_pu2, r_pu_scl, r_pd_bad, r_weak, u_flash, u_usb_ok, r_dp, r_dm, d_esd, u_usb_short],
        )
        disc = discover_board(snap)
        i2c_by_id = {c["task_id"]: c for c in disc["i2c_bus_checks"]}
        self.assertEqual(i2c_by_id["I2C_I2C1_SDA_PULLUP"]["deterministic_i2c_flag"], "VALID_PULLUP")
        self.assertEqual(i2c_by_id["I2C_I2C1_SDA_PULLUP"]["parallel_equiv_pullup_ohm"], 5000.0)
        self.assertEqual(i2c_by_id["I2C_I2C1_SCL_PULLUP"]["parallel_equiv_pullup_ohm"], 4700.0)
        self.assertEqual(i2c_by_id["I2C_I2C2_SDA_PULLUP"]["deterministic_i2c_flag"], "WRONG_PULLDOWN_TO_GND")
        self.assertEqual(i2c_by_id["I2C_I2C2_SCL_PULLUP"]["deterministic_i2c_flag"], "MISSING_PULLUP")
        self.assertEqual(i2c_by_id["I2C_I2C3_SDA_PULLUP"]["deterministic_i2c_flag"], "PULLUP_OUT_OF_TYPICAL_RANGE")

        ctx = inspect_ic_context(snap, ["U1", "U2", "U5", "U6", "U7"])
        by_ic = {ic["designator"]: {t["task_id"]: t for t in ic["discovered_tasks"]} for ic in ctx["ics"]}
        self.assertIn("U1_PIN1_VIO_DECOUPLING", by_ic["U1"])
        self.assertIn("U2_PIN1_DACVREF_DECOUPLING", by_ic["U2"])
        self.assertEqual(by_ic["U5"]["U5_PIN3_WP#(IO2)_SPI_FLASH_CTRL"]["deterministic_ctrl_flag"], "FLOATING_CTRL_PIN")
        self.assertEqual(by_ic["U5"]["U5_PIN7_HOLD#(IO3)_SPI_FLASH_CTRL"]["deterministic_ctrl_flag"], "TIED_OR_PULLED_UP")
        self.assertEqual(by_ic["U5"]["U5_PIN1_CS#_SPI_FLASH_CTRL"]["deterministic_ctrl_flag"], "DRIVEN_NO_EXTERNAL_PULLUP")
        self.assertEqual(by_ic["U6"]["U6_USB_DIFF_PAIR"]["deterministic_usb_flag"], "USB_DIFF_CONNECTED")
        self.assertEqual(by_ic["U6"]["U6_USB_DIFF_PAIR"]["series_resistors_dp"][0]["resistance_ohm"], 22.0)
        self.assertTrue(by_ic["U6"]["U6_USB_DIFF_PAIR"]["esd_protection_detected"])
        self.assertEqual(by_ic["U7"]["U7_USB_DIFF_PAIR"]["deterministic_usb_flag"], "USB_DP_DM_SHORTED")

        # 3. diff_audit_snapshots ALL 5 complex regression traps
        def _make_rev(broken: bool) -> ProjectSnapshot:
            u_reg = ComponentInfo(
                primitive_id="u1", designator="U1", manufacturer_part="GENERIC_REG", kind="IC",
                pads={
                    "1": PadInfo("1", "V5", 0.0, 0.0, 1, "cli_rotated", "VIN"),
                    "2": PadInfo("2", "GND", 0.0, 40.0, 1, "cli_rotated", "GND"),
                    "3": PadInfo("3", "" if broken else "V5", 0.0, 80.0, 1, "cli_rotated", "EN"),
                    "5": PadInfo("5", "V33", 100.0, 0.0, 1, "cli_rotated", "VOUT"),
                },
            )
            # Same-distance cap value shrink on VIN (1uF -> 10pF at 2.0mm)
            c_in = _cap("C1", "10pF" if broken else "1uF", "V5", "GND", 80.0, 0.0)
            # Parallel HF cap removed on VOUT while bulk 10uF remains at 3.0mm
            c_bulk = _cap("C2", "10uF", "V33", "GND", 218.0, 0.0)
            comps = [u_reg, c_in, c_bulk]
            if not broken:
                comps.append(_cap("C3", "100nF", "V33", "GND", 150.0, 0.0))
            else:
                comps.append(ComponentInfo(primitive_id="r_new", designator="R99", value_raw="0R", kind="RES", pads={"1": PadInfo("1", "NC1", 900.0, 0.0, 1, "cli_rotated"), "2": PadInfo("2", "NC2", 920.0, 0.0, 1, "cli_rotated")}))
            # USB-C CC broken on rev B (R_CC1 removed -> FLOATING_CC_PIN)
            j_c = ComponentInfo(
                primitive_id="j1", designator="J1", manufacturer_part="TYPE-C", kind="CONN",
                pads={
                    "A5": PadInfo("A5", "" if broken else "CC1", 500.0, 0.0, 1, "cli_rotated", "CC1"),
                    "B5": PadInfo("B5", "CC2", 500.0, 20.0, 1, "cli_rotated", "CC2"),
                },
            )
            r_cc1 = ComponentInfo(primitive_id="rcc1", designator="R20", value_raw="5.1k", kind="RES", pads={"1": PadInfo("1", "CC1", 520.0, 0.0, 1, "cli_rotated"), "2": PadInfo("2", "GND", 540.0, 0.0, 1, "cli_rotated")})
            r_cc2 = ComponentInfo(primitive_id="rcc2", designator="R21", value_raw="5.1k", kind="RES", pads={"1": PadInfo("1", "CC2", 520.0, 20.0, 1, "cli_rotated"), "2": PadInfo("2", "GND", 540.0, 20.0, 1, "cli_rotated")})
            comps.extend([j_c, r_cc2] if broken else [j_c, r_cc1, r_cc2])
            # New keepout intrusion on rev B
            traces = [TraceSegment("t_bad", "CLK", 1, 320.0, 320.0, 380.0, 380.0, 6.0)] if broken else []
            kz = [KeepoutZone("KO1", 1, 300.0, 300.0, 400.0, 400.0, "XTAL KO", ["TRACK"])]
            return ProjectSnapshot("rev_b" if broken else "rev_a", "/tmp/rev.json", "json_snapshot", comps, traces=traces, keepout_zones=kz)

        diff = diff_audit_snapshots(_make_rev(False), _make_rev(True))
        self.assertFalse(diff["all_baseline_issues_cleared"])
        reg_pairs = {(r["task_id"], r["after_flag"]) for r in diff["regressed_flags"]}
        self.assertIn(("U1_PIN1_VIN_DECOUPLING", "CAP_VALUE_REDUCED_10pF"), reg_pairs)
        self.assertIn(("U1_PIN5_VOUT_DECOUPLING", "PARALLEL_HF_CAP_REMOVED"), reg_pairs)
        self.assertIn(("U1_PIN3_EN_CTRL", "EN_PULLED_FLOATING"), reg_pairs)
        self.assertIn(("J1_USB_TYPEC_CC", "FLOATING_CC_PIN"), reg_pairs)
        self.assertIn(("KEEPOUT_KO1", "INTRUSIONS_1"), reg_pairs)
        self.assertEqual(diff["component_changes"]["added"], ["R99"])
        self.assertEqual(diff["component_changes"]["removed"], ["C3", "R20"])
        self.assertEqual(diff["component_changes"]["value_changed"], [{"designator": "C1", "before_value": "1uF", "after_value": "10pF"}])

        # 4. Synthetic .epro2 vs .eprj3 exact pad-by-pad parity + corrupt .epro2 rejection
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            stream = "\n".join([
                '{"type":"DOCHEAD","ticket":1}||{"docType":"SYMBOL","uuid":"s1"}|',
                '{"type":"PIN","ticket":2,"id":"p1"}||{}|',
                '{"type":"ATTR","ticket":3}||{"parentId":"p1","key":"Pin Number","value":"1"}|',
                '{"type":"ATTR","ticket":4}||{"parentId":"p1","key":"Pin Name","value":"VCC"}|',
                '{"type":"DOCHEAD","ticket":5}||{"docType":"FOOTPRINT","uuid":"f1"}|',
                '{"type":"PAD","ticket":6}||{"num":"1","centerX":10,"centerY":20,"layerId":1}|',
                '{"type":"DOCHEAD","ticket":7}||{"docType":"PCB","uuid":"pcb1"}|',
                '{"type":"COMPONENT","ticket":8,"id":"c1"}||{"x":100,"y":200,"layerId":2,"rotation":90}|',
                '{"type":"ATTR","ticket":9}||{"parentId":"c1","key":"Designator","value":"U1"}|',
                '{"type":"ATTR","ticket":10}||{"parentId":"c1","key":"Symbol","value":"s1"}|',
                '{"type":"ATTR","ticket":11}||{"parentId":"c1","key":"Footprint","value":"f1"}|',
                '{"type":"PAD_NET","ticket":12}||{"componentId":"c1","padNum":"1","netName":"V33"}|',
            ])
            eprj_dir = tdp / "board_eprj3"
            (eprj_dir / "pcb").mkdir(parents=True)
            eprj_p = eprj_dir / "board.eprj3"
            eprj_p.write_text("{}", encoding="utf-8")
            (eprj_dir / "pcb" / "PCB1.epcb2").write_text(stream, encoding="utf-8")
            epro2_p = tdp / "board.epro2"
            with zipfile.ZipFile(epro2_p, "w") as zf:
                zf.writestr("board.epru", stream)
            s_eprj3 = parse_eprj3_offline(eprj_p)
            s_epro2 = parse_eprj3_offline(epro2_p)
            p_a = s_eprj3.components[0].pads["1"]
            p_b = s_epro2.components[0].pads["1"]
            self.assertEqual((p_a.x_mil, p_a.y_mil, p_a.net, p_a.symbol_name, p_a.layer), (p_b.x_mil, p_b.y_mil, p_b.net, p_b.symbol_name, p_b.layer))
            # Corrupt non-zip .epro2 raises clean ValueError
            bad_ep = tdp / "bad.epro2"
            bad_ep.write_text("not a zip", encoding="utf-8")
            with self.assertRaises(ValueError):
                parse_eprj3_offline(bad_ep)

    def test_round7_dnp_exclusion_concave_polygon_keepout_ferrite_bead_and_vs_power(self) -> None:
        """Round 7: DNP exclusion (decoupling/CAN/I2C/USB-C/BOM=No), concave L-polygon keepout, ferrite-bead AVDD, and VS supply pin."""
        # 1. DNP placeholders MUST NOT falsely pass decoupling, CAN 120Ohm, I2C pull-up, or USB-C CC!
        u_mcu = ComponentInfo(
            primitive_id="u1", designator="U1", manufacturer_part="GENERIC_MCU", kind="IC",
            pads={
                "1": PadInfo("1", "V33", 0.0, 0.0, 1, "cli_rotated", "VDD"),
                "2": PadInfo("2", "$1N_AVDD", 0.0, 40.0, 1, "cli_rotated", "AVDD"),  # anonymous net via ferrite bead!
                "3": PadInfo("3", "I2C_SDA", 0.0, 80.0, 1, "cli_rotated", "SDA"),
                "4": PadInfo("4", "I2C_SCL", 0.0, 100.0, 1, "cli_rotated", "SCL"),
                "5": PadInfo("5", "GND", 0.0, 120.0, 1, "cli_rotated", "GND"),
            },
        )
        # 1mm DNP 100nF on V33 (must be excluded!), real 100nF far away at 12mm (472mil) -> EXCEEDS_BASELINE!
        c_dnp = _cap("C1", "100nF DNP", "V33", "GND", 40.0, 0.0)
        c_dnp.dnp = True
        c_real_far = _cap("C2", "100n", "V33", "GND", 472.0, 0.0)
        # Ferrite bead FB1 isolating $1N_AVDD from V33 + close 2u2 cap on $1N_AVDD
        fb1 = ComponentInfo(
            primitive_id="fb1", designator="FB1", value_raw="600R@100MHz", kind="IND",
            pads={"1": PadInfo("1", "V33", 40.0, 40.0, 1, "cli_rotated"), "2": PadInfo("2", "$1N_AVDD", 80.0, 40.0, 1, "cli_rotated")},
        )
        c_avdd = _cap("C3", "2u2", "$1N_AVDD", "GND", 60.0, 40.0)
        # Analog sensor using VS power pin (like INA219 / TMP75)
        u_ana = ComponentInfo(
            primitive_id="u2", designator="U2", manufacturer_part="GENERIC_INA", kind="IC",
            pads={
                "1": PadInfo("1", "V33", 200.0, 0.0, 1, "cli_rotated", "VS"),
                "2": PadInfo("2", "GND", 200.0, 20.0, 1, "cli_rotated", "GND"),
            },
        )
        c_ana = _cap("C4", "104", "V33", "GND", 240.0, 0.0)  # EIA 104 = 100nF at 1.02mm -> WITHIN_BASELINE!
        # CAN transceiver whose ONLY 120R terminator is DNP!
        u_can = ComponentInfo(
            primitive_id="u3", designator="U3", manufacturer_part="GENERIC_CAN", kind="IC",
            pads={
                "1": PadInfo("1", "CANH", 300.0, 0.0, 1, "cli_rotated", "CANH"),
                "2": PadInfo("2", "CANL", 300.0, 20.0, 1, "cli_rotated", "CANL"),
            },
        )
        r_can_dnp = ComponentInfo(
            primitive_id="rc1", designator="R10", value_raw="120R 空贴", kind="RES", dnp=True,
            pads={"1": PadInfo("1", "CANH", 320.0, 0.0, 1, "cli_rotated"), "2": PadInfo("2", "CANL", 320.0, 20.0, 1, "cli_rotated")},
        )
        # I2C SDA has ONLY a DNP 4K7 pull-up; SCL has a real 4K7/1% pull-up
        r_sda_dnp = ComponentInfo(
            primitive_id="ri1", designator="R11", value_raw="4K7(DNP)", kind="RES", dnp=True,
            pads={"1": PadInfo("1", "I2C_SDA", 30.0, 80.0, 1, "cli_rotated"), "2": PadInfo("2", "V33", 50.0, 80.0, 1, "cli_rotated")},
        )
        r_scl_ok = ComponentInfo(
            primitive_id="ri2", designator="R12", value_raw="4K7/1%", kind="RES",
            pads={"1": PadInfo("1", "I2C_SCL", 30.0, 100.0, 1, "cli_rotated"), "2": PadInfo("2", "V33", 50.0, 100.0, 1, "cli_rotated")},
        )
        # USB-C connector where CC1 has DNP 5.1k and CC2 has real 5.1k
        j_usbc = ComponentInfo(
            primitive_id="j1", designator="J1", manufacturer_part="TYPE-C", kind="CONN",
            pads={
                "A5": PadInfo("A5", "CC1", 400.0, 0.0, 1, "cli_rotated", "CC1"),
                "B5": PadInfo("B5", "CC2", 400.0, 20.0, 1, "cli_rotated", "CC2"),
            },
        )
        r_cc1_dnp = ComponentInfo(
            primitive_id="rcc1", designator="R20", value_raw="5.1k NC", kind="RES", dnp=True,
            pads={"1": PadInfo("1", "CC1", 420.0, 0.0, 1, "cli_rotated"), "2": PadInfo("2", "GND", 440.0, 0.0, 1, "cli_rotated")},
        )
        r_cc2_ok = ComponentInfo(
            primitive_id="rcc2", designator="R21", value_raw="5.1k", kind="RES",
            pads={"1": PadInfo("1", "CC2", 420.0, 20.0, 1, "cli_rotated"), "2": PadInfo("2", "GND", 440.0, 20.0, 1, "cli_rotated")},
        )

        # 2. Concave L-shaped keepout polygon:
        #    (0,0)-(100,0)-(100,20)-(20,20)-(20,100)-(0,100)
        #    AABB is [0,100]x[0,100], empty notch is (20,20)-(100,100)!
        l_poly = [(0.0, 0.0), (100.0, 0.0), (100.0, 20.0), (20.0, 20.0), (20.0, 100.0), (0.0, 100.0)]
        kz_l_clean = KeepoutZone(
            "KO_L_NOTCH", 1, 0.0, 0.0, 100.0, 100.0, "L-shaped antenna keepout", ["TRACK", "VIA"], polygon_mil=l_poly
        )
        # Trace & via strictly inside the empty outer notch (40,40)-(90,90) MUST NOT false-positive!
        t_notch = TraceSegment("t_notch", "SIG_OK", 1, 40.0, 40.0, 90.0, 90.0, 6.0)
        v_notch = ViaInfo("v_notch", "SIG_OK", 60.0, 60.0, 12.0, 24.0)
        # Second L-shaped keepout shifted by +500 on X with a real trace crossing the vertical L-arm!
        l_poly_hit = [(x + 500.0, y) for x, y in l_poly]
        kz_l_hit = KeepoutZone(
            "KO_L_HIT", 1, 500.0, 0.0, 600.0, 100.0, "L-shaped hit keepout", ["TRACK"], polygon_mil=l_poly_hit
        )
        t_hit = TraceSegment("t_hit", "BAD_CLK", 1, 490.0, 50.0, 530.0, 50.0, 6.0)

        snap = ProjectSnapshot(
            "r7_deadspots", "/tmp/r7.json", "json_snapshot",
            [u_mcu, c_dnp, c_real_far, fb1, c_avdd, u_ana, c_ana, u_can, r_can_dnp, r_sda_dnp, r_scl_ok, j_usbc, r_cc1_dnp, r_cc2_ok],
            traces=[t_notch, t_hit],
            vias=[v_notch],
            keepout_zones=[kz_l_clean, kz_l_hit],
        )
        disc = discover_board(snap)
        ctx = inspect_ic_context(snap, ["U1", "U2", "U3"])
        by_ic = {ic["designator"]: {t["task_id"]: t for t in ic["discovered_tasks"]} for ic in ctx["ics"]}

        # DNP cap C1 excluded -> U1 VDD must EXCEEDS_BASELINE (only populated C4@6.1mm & C2@12.0mm remain), and C1 listed in excluded_dnp_caps
        vdd_task = by_ic["U1"]["U1_PIN1_VDD_DECOUPLING"]
        self.assertEqual(vdd_task["layout_baseline"]["deterministic_layout_flag"], "EXCEEDS_BASELINE")
        self.assertEqual(len(vdd_task["excluded_dnp_caps"]), 1)
        self.assertTrue(vdd_task["excluded_dnp_caps"][0].startswith("C1("))
        self.assertEqual([c["designator"] for c in vdd_task["caps_to_gnd"]], ["C4", "C2"])

        # Ferrite-bead isolated AVDD ($1N_AVDD -> FB1 -> V33) resolved & C3 (2u2) passes baseline
        avdd_task = by_ic["U1"]["U1_PIN2_AVDD_DECOUPLING"]
        self.assertEqual(avdd_task["layout_baseline"]["deterministic_layout_flag"], "WITHIN_BASELINE")
        self.assertEqual(avdd_task["isolated_supply_bead"]["designator"], "FB1")
        self.assertEqual(avdd_task["isolated_supply_bead"]["source_rail"], "V33")

        # Analog VS power pin discovered with EIA 104 (100nF) passing baseline
        vs_task = by_ic["U2"]["U2_PIN1_VS_DECOUPLING"]
        self.assertEqual(vs_task["layout_baseline"]["deterministic_layout_flag"], "WITHIN_BASELINE")
        self.assertAlmostEqual(vs_task["caps_to_gnd"][0]["cap_uf"], 0.1)

        # CAN DNP 120R excluded -> termination list empty, R10 in excluded_dnp_resistors
        can_task = by_ic["U3"]["U3_CAN_DIFF_BUS"]
        self.assertEqual(can_task["termination_resistors_between_pair"], [])
        self.assertEqual(len(can_task["excluded_dnp_resistors"]), 1)
        self.assertTrue(can_task["excluded_dnp_resistors"][0].startswith("R10("))

        # I2C SDA DNP 4K7 excluded -> MISSING_PULLUP + excluded_dnp_resistors=["R11(...)"]; SCL 4K7/1% -> VALID_PULLUP
        i2c_by_id = {c["task_id"]: c for c in disc["i2c_bus_checks"]}
        self.assertEqual(i2c_by_id["I2C_I2C_SDA_PULLUP"]["deterministic_i2c_flag"], "MISSING_PULLUP")
        self.assertTrue(i2c_by_id["I2C_I2C_SDA_PULLUP"]["excluded_dnp_resistors"][0].startswith("R11("))
        self.assertEqual(i2c_by_id["I2C_I2C_SCL_PULLUP"]["deterministic_i2c_flag"], "VALID_PULLUP")
        self.assertAlmostEqual(i2c_by_id["I2C_I2C_SCL_PULLUP"]["parallel_equiv_pullup_ohm"], 4700.0)

        # USB-C CC1 DNP 5.1k excluded -> NON_5K1_OR_ACTIVE_PD_CC + excluded_dnp_resistors=["R20(...)"]
        usbc = disc["usb_typec_checks"][0]
        self.assertEqual(usbc["deterministic_cc_flag"], "NON_5K1_OR_ACTIVE_PD_CC")
        self.assertEqual(usbc["cc1"]["gnd_resistors"], [])
        self.assertTrue(usbc["excluded_dnp_resistors"][0].startswith("R20("))

        # Concave L-polygon keepout: empty notch has 0 intrusions, arm crossing has 1 hard intrusion
        ko_by_id = {k["zone_id"]: k for k in disc["keepout_audits"]}
        self.assertEqual(ko_by_id["KO_L_NOTCH"]["geometry"], "polygon")
        self.assertFalse(ko_by_id["KO_L_NOTCH"]["has_hard_intrusion"])
        self.assertEqual(len(ko_by_id["KO_L_NOTCH"]["intruding_lines"]), 0)
        self.assertEqual(len(ko_by_id["KO_L_NOTCH"]["intruding_vias"]), 0)
        self.assertEqual(ko_by_id["KO_L_HIT"]["geometry"], "polygon")
        self.assertTrue(ko_by_id["KO_L_HIT"]["has_hard_intrusion"])
        self.assertEqual(len(ko_by_id["KO_L_HIT"]["intruding_lines"]), 1)

        # 3. Verify .eprj3 parser detects Add into BOM=No and polygon REGION vertices
        with tempfile.TemporaryDirectory() as td:
            eprj_dir = Path(td) / "r7_bom_poly"
            (eprj_dir / "pcb").mkdir(parents=True)
            eprj_p = eprj_dir / "board.eprj3"
            eprj_p.write_text("{}", encoding="utf-8")
            stream = "\n".join([
                '{"type":"DOCHEAD","ticket":1}||{"docType":"PCB","uuid":"p1"}|',
                '{"type":"COMPONENT","ticket":2,"id":"c1"}||{"x":0,"y":0,"layerId":1,"rotation":0}|',
                '{"type":"ATTR","ticket":3}||{"parentId":"c1","key":"Designator","value":"C99"}|',
                '{"type":"ATTR","ticket":4}||{"parentId":"c1","key":"Value","value":"100nF"}|',
                '{"type":"ATTR","ticket":5}||{"parentId":"c1","key":"Add into BOM","value":"No"}|',
                '{"type":"REGION","ticket":6,"id":"rg1"}||{"layerId":1,"ruleType":"KEEPOUT","prohibitType":["TRACK"],"path":[0,0,"L",100,0,100,20,20,20,20,100,0,100]}|',
            ])
            (eprj_dir / "pcb" / "PCB1.epcb2").write_text(stream, encoding="utf-8")
            parsed = parse_eprj3_offline(eprj_p)
            self.assertTrue(parsed.components[0].dnp)
            self.assertEqual(len(parsed.keepout_zones), 1)
            self.assertEqual(len(parsed.keepout_zones[0].polygon_mil or []), 6)

    def test_round8_multiunit_bga_37deg_cycles_vcc_gnd_short_and_spatial_keepout(self) -> None:
        """Round 8: Multi-unit U1.1/U1.2/U1A merging, 37.5 deg @ -50000mil, cyclic 0R/FB topology, VCC=GND short, pathological polygons, and spatial grid parity."""
        # 1. Multi-unit schematic symbols (U1.1 + U1.2 + U2A + U2B) + BGA pad names + 37.5 deg + negative coords
        with tempfile.TemporaryDirectory() as td:
            ep = Path(td) / "multiunit_bga"
            (ep / "sheet").mkdir(parents=True)
            (ep / "pcb").mkdir(parents=True)
            proj = ep / "board.eprj3"
            proj.write_text("{}", encoding="utf-8")
            sch = "\n".join([
                '{"type":"DOCHEAD","ticket":1}||{"docType":"SYMBOL","uuid":"sa"}|',
                '{"type":"PIN","ticket":2,"id":"p1"}||{}|',
                '{"type":"ATTR","ticket":3}||{"parentId":"p1","key":"Pin Number","value":"A1"}|',
                '{"type":"ATTR","ticket":4}||{"parentId":"p1","key":"Pin Name","value":"VDD"}|',
                '{"type":"DOCHEAD","ticket":5}||{"docType":"SYMBOL","uuid":"sb"}|',
                '{"type":"PIN","ticket":6,"id":"p2"}||{}|',
                '{"type":"ATTR","ticket":7}||{"parentId":"p2","key":"Pin Number","value":"AA1"}|',
                '{"type":"ATTR","ticket":8}||{"parentId":"p2","key":"Pin Name","value":"NRST"}|',
                '{"type":"DOCHEAD","ticket":9}||{"docType":"SHEET","uuid":"sh1"}|',
                '{"type":"COMPONENT","ticket":10,"id":"sc1"}||{}|',
                '{"type":"ATTR","ticket":11}||{"parentId":"sc1","key":"Designator","value":"U1.1"}|',
                '{"type":"ATTR","ticket":12}||{"parentId":"sc1","key":"Symbol","value":"sa"}|',
                '{"type":"COMPONENT","ticket":13,"id":"sc2"}||{}|',
                '{"type":"ATTR","ticket":14}||{"parentId":"sc2","key":"Designator","value":"U1.2"}|',
                '{"type":"ATTR","ticket":15}||{"parentId":"sc2","key":"Symbol","value":"sb"}|',
            ])
            (ep / "sheet" / "s1.esch2").write_text(sch, encoding="utf-8")
            pcb = "\n".join([
                '{"type":"DOCHEAD","ticket":1}||{"docType":"FOOTPRINT","uuid":"fp1"}|',
                '{"type":"PAD","ticket":2}||{"num":"A1","centerX":10,"centerY":20,"layerId":1}|',
                '{"type":"PAD","ticket":3}||{"num":"AA1","centerX":30,"centerY":40,"layerId":1}|',
                '{"type":"DOCHEAD","ticket":4}||{"docType":"PCB","uuid":"pcb1"}|',
                '{"type":"COMPONENT","ticket":5,"id":"pc1"}||{"x":-50000,"y":-50000,"layerId":1,"rotation":37.5}|',
                '{"type":"ATTR","ticket":6}||{"parentId":"pc1","key":"Designator","value":"U1"}|',
                '{"type":"ATTR","ticket":7}||{"parentId":"pc1","key":"Footprint","value":"fp1"}|',
                '{"type":"PAD_NET","ticket":8,"id":"[\\"PAD_NET\\",\\"pc1\\",\\"A1\\"]"}||{"padNet":"V33"}|',
                '{"type":"PAD_NET","ticket":9,"id":"[\\"PAD_NET\\",\\"pc1\\",\\"AA1\\"]"}||{"padNet":"NRST"}|',
            ])
            (ep / "pcb" / "p1.epcb2").write_text(pcb, encoding="utf-8")
            snap_mu = parse_eprj3_offline(proj)
            u1 = snap_mu.components[0]
            self.assertEqual(u1.pads["A1"].symbol_name, "VDD")
            self.assertEqual(u1.pads["AA1"].symbol_name, "NRST")
            # 37.5 deg trig check at (-50000, -50000) for local (10, 20)
            self.assertAlmostEqual(u1.pads["A1"].x_mil, -50004.242, places=2)
            self.assertAlmostEqual(u1.pads["A1"].y_mil, -49978.045, places=2)

        # 2. Cyclic 0R + FB loop (0 infinite recursion) + VCC shorted to GND detection
        u_cyc = ComponentInfo(
            primitive_id="uc1", designator="U1", manufacturer_part="GENERIC_CAN", kind="IC",
            pads={
                "1": PadInfo("1", "GND", 0.0, 0.0, 1, "cli_rotated", "VCC"),
                "2": PadInfo("2", "NET_A", 0.0, 20.0, 1, "cli_rotated", "CANH"),
                "3": PadInfo("3", "NET_C", 0.0, 40.0, 1, "cli_rotated", "CANL"),
                "4": PadInfo("4", "NET_A", 0.0, 60.0, 1, "cli_rotated", "AVDD"),
            },
        )
        r_loop = ComponentInfo(primitive_id="rl1", designator="R1", value_raw="0R", kind="RES", pads={"1": PadInfo("1", "NET_A", 10, 20, 1), "2": PadInfo("2", "NET_B", 20, 20, 1)})
        fb_loop = ComponentInfo(primitive_id="fb1", designator="FB1", value_raw="600R", kind="IND", pads={"1": PadInfo("1", "NET_B", 20, 30, 1), "2": PadInfo("2", "NET_A", 10, 30, 1)})
        snap_cyc = ProjectSnapshot("cyc_short", "/tmp/cs.json", "json_snapshot", [u_cyc, r_loop, fb_loop])
        ctx_cyc = inspect_ic_context(snap_cyc, ["U1"])
        tasks_cyc = {t["task_id"]: t for t in ctx_cyc["ics"][0]["discovered_tasks"]}
        self.assertIn("U1_PIN1_VCC_POWER_SHORT", tasks_cyc)
        self.assertEqual(tasks_cyc["U1_PIN1_VCC_POWER_SHORT"]["layout_baseline"]["deterministic_layout_flag"], "POWER_PIN_SHORTED_TO_GND")

        # 3. Pathological polygons + 2D spatial index exact parity (>500 traces triggers spatial grid)
        from chipspec_auditor.keepout import inspect_all_keepout_zones, inspect_region_keepout
        fig8 = [(0.0, 0.0), (100.0, 100.0), (100.0, 0.0), (0.0, 100.0)]
        kz_list = [
            KeepoutZone("KO_FIG8", 1, 0.0, 0.0, 100.0, 100.0, "fig8", ["TRACK"], polygon_mil=fig8),
            KeepoutZone("KO_DEGEN2", 1, 0.0, 0.0, 100.0, 0.0, "2pt", ["TRACK"], polygon_mil=[(0.0, 0.0), (100.0, 0.0)]),
            KeepoutZone("KO_FAR", 1, 2000.0, 2000.0, 2100.0, 2100.0, "far", ["TRACK"]),
        ]
        traces = [
            TraceSegment("t_zero", "N1", 1, 50.0, 50.0, 50.0, 50.0, 6.0),
            TraceSegment("t_vtx", "N2", 1, -20.0, 0.0, 0.0, 0.0, 6.0),
        ] + [TraceSegment(f"t_bg_{i}", "BG", 1, 500.0 + i * 2.0, 500.0, 505.0 + i * 2.0, 505.0, 6.0) for i in range(600)]
        sp_grid = ProjectSnapshot("grid_parity", "/tmp/gp.json", "json_snapshot", [], traces=traces, keepout_zones=kz_list)
        all_indexed = inspect_all_keepout_zones(sp_grid)
        for z, res in zip(kz_list, all_indexed):
            direct = inspect_region_keepout(
                sp_grid, z.x1_mil, z.y1_mil, z.x2_mil, z.y2_mil, [z.layer],
                zone_id=z.zone_id, description=z.description, prohibit_types=z.prohibit_types, polygon_mil=z.polygon_mil,
            )
            self.assertEqual(res["intruding_lines"], direct["intruding_lines"])
            self.assertEqual(res["has_hard_intrusion"], direct["has_hard_intrusion"])

    def test_round9_zipbomb_recursion_stack_and_charge_pump_caps(self) -> None:
        """Round 9: .epro2 Zip-Bomb 128 MiB streaming cap, 2,000-nested path stack safety, and charge-pump C1P/C1N/VP/VN discovery."""
        import zipfile
        from chipspec_auditor.eprj3_parser import _bbox_from_path

        # 1. Zip Bomb blocked cleanly without OOM
        with tempfile.TemporaryDirectory() as td:
            bomb_p = Path(td) / "bomb.epro2"
            with zipfile.ZipFile(bomb_p, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("huge.epru", " " * (135 * 1024 * 1024))
            with self.assertRaises(ValueError) as ctx_err:
                parse_eprj3_offline(bomb_p)
            self.assertIn("ZIP_BOMB_REJECTED", str(ctx_err.exception))

        # 2. 2,000-level deeply nested path array must NOT raise RecursionError
        nested: object = [10, 20, "L", 30, 40]
        for _ in range(2000):
            nested = [nested]
        bb = _bbox_from_path(nested)
        self.assertEqual(bb, (10.0, 20.0, 30.0, 40.0))

        # 3. Universal charge-pump flying caps (C1P/C1N, C2P/C2N) + VP/VN storage caps + DNP exclusion
        u_cp = ComponentInfo(
            primitive_id="u3", designator="U3", manufacturer_part="GENERIC_RS232", kind="IC",
            pads={
                "1": PadInfo("1", "C1P", 0.0, 0.0, 1, "cli_rotated", "C1P"),
                "2": PadInfo("2", "VPLUS", 0.0, 20.0, 1, "cli_rotated", "VP"),
                "3": PadInfo("3", "C1N", 0.0, 40.0, 1, "cli_rotated", "C1N"),
                "4": PadInfo("4", "C2P", 0.0, 60.0, 1, "cli_rotated", "C2P"),
                "5": PadInfo("5", "C2N", 0.0, 80.0, 1, "cli_rotated", "C2N"),
                "6": PadInfo("6", "VMINUS", 0.0, 100.0, 1, "cli_rotated", "VN"),
                "15": PadInfo("15", "GND", 100.0, 0.0, 1, "cli_rotated", "GND"),
                "16": PadInfo("16", "V33", 100.0, 20.0, 1, "cli_rotated", "VCC"),
            },
        )
        c10 = _cap("C10", "100nF", "C1P", "C1N", 20.0, 20.0)
        c11_dnp = _cap("C11", "100nF DNP", "C2P", "C2N", 20.0, 70.0)
        c11_dnp.dnp = True
        c12 = _cap("C12", "100nF", "VPLUS", "GND", 30.0, 20.0)
        c13 = _cap("C13", "100nF", "VMINUS", "GND", 30.0, 100.0)
        snap = ProjectSnapshot("cp_test", "/tmp/cp.json", "json_snapshot", [u_cp, c10, c11_dnp, c12, c13])
        ctx = inspect_ic_context(snap, ["U3"])
        by_t = {t["task_id"]: t for t in ctx["ics"][0]["discovered_tasks"]}
        self.assertEqual(by_t["U3_CP1_CHARGE_PUMP_CAP"]["deterministic_cp_flag"], "FLYING_CAP_PRESENT")
        self.assertEqual(by_t["U3_CP2_CHARGE_PUMP_CAP"]["deterministic_cp_flag"], "MISSING_FLYING_CAP")
        self.assertTrue(by_t["U3_CP2_CHARGE_PUMP_CAP"]["excluded_dnp_caps"][0].startswith("C11("))
        self.assertEqual(by_t["U3_PIN2_VP_DECOUPLING"]["layout_baseline"]["deterministic_layout_flag"], "WITHIN_BASELINE")
        self.assertEqual(by_t["U3_PIN6_VN_DECOUPLING"]["layout_baseline"]["deterministic_layout_flag"], "WITHIN_BASELINE")

    def test_round10_uart_tx_tx_conflict_xtal_load_cap_anomalies_and_shared_rail_isolation(self) -> None:
        """Round 10: UART TX-TX/RX-RX/series-R cross-link, crystal load-cap missing/asymmetric/mismatch/oversized/DNP, and shared-rail multi-IC decoupling isolation."""
        from chipspec_auditor.discovery import diff_audit_snapshots

        # 1. UART TX-TX conflict (via 22R series resistor!), RX-RX conflict, normal cross-link, and CAN_TX non-false-positive
        def _make_uart_board(fixed: bool) -> ProjectSnapshot:
            u_mcu = ComponentInfo(
                primitive_id="u1", designator="U1", manufacturer_part="GENERIC_MCU", kind="IC",
                pads={
                    "1": PadInfo("1", "V33", 0.0, 0.0, 1, "cli_rotated", "VDD"),
                    "2": PadInfo("2", "GND", 0.0, 20.0, 1, "cli_rotated", "GND"),
                    "9": PadInfo("9", "UART_A", 0.0, 40.0, 1, "cli_rotated", "PA9/USART1_TX"),
                    "10": PadInfo("10", "UART_B", 0.0, 60.0, 1, "cli_rotated", "PA10/USART1_RX"),
                    "11": PadInfo("11", "CAN_TX_NET", 0.0, 80.0, 1, "cli_rotated", "CAN_TX"),
                },
            )
            u_usb = ComponentInfo(
                primitive_id="u2", designator="U2", manufacturer_part="GENERIC_USB_UART", kind="IC",
                pads={
                    "1": PadInfo("1", "V33", 315.0, 0.0, 1, "cli_rotated", "VCC"),  # 315mil = 8.0mm from U1!
                    "2": PadInfo("2", "GND", 315.0, 20.0, 1, "cli_rotated", "GND"),
                    "3": PadInfo("3", "UART_B" if fixed else "UART_A_R", 315.0, 40.0, 1, "cli_rotated", "TXD"),
                    "4": PadInfo("4", "UART_A_R" if fixed else "UART_B", 315.0, 60.0, 1, "cli_rotated", "RXD"),
                    "5": PadInfo("5", "CAN_TX_NET", 315.0, 80.0, 1, "cli_rotated", "CANTX"),
                },
            )
            r_ser = ComponentInfo(
                primitive_id="rs1", designator="R1", value_raw="22R", kind="RES",
                pads={"1": PadInfo("1", "UART_A", 100.0, 40.0, 1), "2": PadInfo("2", "UART_A_R", 140.0, 40.0, 1)},
            )
            # Shared-rail isolation test: C1 is 1.0mm (40mil) from U1.VDD, but 7.0mm (275mil) from U2.VCC!
            c_u1 = _cap("C1", "100nF", "V33", "GND", 40.0, 0.0)
            return ProjectSnapshot("uart_board", "/tmp/ub.json", "json_snapshot", [u_mcu, u_usb, r_ser, c_u1])

        snap_bad = _make_uart_board(False)
        snap_ok = _make_uart_board(True)
        disc_bad = discover_board(snap_bad)
        u_by_id = {u["task_id"]: u for u in disc_bad["uart_link_checks"]}
        # CAN_TX must NOT appear in uart_link_checks
        self.assertFalse(any("CAN" in tid for tid in u_by_id))
        self.assertEqual(u_by_id["UART_UART_A_LINK"]["deterministic_uart_flag"], "SUSPECT_TX_TO_TX_CONFLICT")
        self.assertEqual(u_by_id["UART_UART_A_LINK"]["series_resistors"], ["R1(22R)"])
        self.assertEqual(u_by_id["UART_UART_B_LINK"]["deterministic_uart_flag"], "SUSPECT_RX_TO_RX_CONFLICT")

        # Shared-rail multi-IC decoupling isolation: U1 passes (1.02mm), U2 MUST EXCEEDS_BASELINE (6.99mm)
        ctx_sh = inspect_ic_context(snap_bad, ["U1", "U2"])
        by_ic = {ic["designator"]: {t["task_id"]: t for t in ic["discovered_tasks"]} for ic in ctx_sh["ics"]}
        self.assertEqual(by_ic["U1"]["U1_PIN1_VDD_DECOUPLING"]["layout_baseline"]["deterministic_layout_flag"], "WITHIN_BASELINE")
        self.assertEqual(by_ic["U2"]["U2_PIN1_VCC_DECOUPLING"]["layout_baseline"]["deterministic_layout_flag"], "EXCEEDS_BASELINE")

        # diff_audit_snapshots resolves both UART conflicts when fixed
        diff_u = diff_audit_snapshots(snap_bad, snap_ok)
        resolved_ids = {r["task_id"] for r in diff_u["resolved_flags"]}
        self.assertIn("UART_UART_A_LINK", resolved_ids)
        self.assertIn("UART_UART_B_LINK", resolved_ids)

        # 2. Passive crystal load-cap anomalies: balanced, asymmetric-missing, value-mismatch, oversized (>=1nF), missing-both w/ DNP
        def _xtal_flag(cap_in_val: str | None, cap_out_val: str | None, *, dnp_in: bool = False) -> dict:
            u = ComponentInfo(
                primitive_id="ux", designator="U1", manufacturer_part="GENERIC_MCU", kind="IC",
                pads={
                    "5": PadInfo("5", "XI", 0.0, 0.0, 1, "cli_rotated", "OSC_IN"),
                    "6": PadInfo("6", "XO", 0.0, 20.0, 1, "cli_rotated", "OSC_OUT"),
                    "7": PadInfo("7", "GND", 0.0, 40.0, 1, "cli_rotated", "GND"),
                },
            )
            x1 = ComponentInfo(
                primitive_id="x1", designator="Y1", value_raw="8MHz", kind="XTAL",
                pads={"1": PadInfo("1", "XI", 40.0, 0.0, 1), "2": PadInfo("2", "XO", 40.0, 20.0, 1)},
            )
            comps = [u, x1]
            if cap_in_val:
                c = _cap("C_IN", cap_in_val, "XI", "GND", 60.0, 0.0)
                c.dnp = dnp_in
                comps.append(c)
            if cap_out_val:
                comps.append(_cap("C_OUT", cap_out_val, "XO", "GND", 60.0, 20.0))
            sp = ProjectSnapshot("xt", "/tmp/xt.json", "json_snapshot", comps)
            ctx = inspect_ic_context(sp, ["U1"])
            return {t["task_id"]: t for t in ctx["ics"][0]["discovered_tasks"]}["U1_HSE_OSC_XTAL_OSC"]

        self.assertEqual(_xtal_flag("20pF", "20pF")["deterministic_xtal_flag"], "XTAL_LOAD_CAPS_BALANCED")
        self.assertEqual(_xtal_flag("20pF", None)["deterministic_xtal_flag"], "XTAL_LOAD_CAP_ASYMMETRIC_MISSING_ONE_SIDE")
        self.assertEqual(_xtal_flag("18pF", "47pF")["deterministic_xtal_flag"], "XTAL_LOAD_CAP_VALUE_MISMATCH")
        self.assertEqual(_xtal_flag("100nF", "20pF")["deterministic_xtal_flag"], "XTAL_LOAD_CAP_OVERSIZED")
        res_dnp_xtal = _xtal_flag("20pF DNP", None, dnp_in=True)
        self.assertEqual(res_dnp_xtal["deterministic_xtal_flag"], "XTAL_LOAD_CAP_MISSING_BOTH")
        self.assertTrue(res_dnp_xtal["excluded_dnp_caps"][0].startswith("C_IN("))


if __name__ == "__main__":
    unittest.main()
