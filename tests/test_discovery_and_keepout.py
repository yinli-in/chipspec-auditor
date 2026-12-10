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


if __name__ == "__main__":
    unittest.main()
