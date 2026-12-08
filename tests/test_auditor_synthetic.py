import unittest
from pathlib import Path

from chipspec_auditor.auditor import audit_snapshot
from chipspec_auditor.models import ComponentInfo, PadInfo, ProjectSnapshot, Status
from chipspec_auditor.schema_validator import load_chipspecs

REPO_ROOT = Path(__file__).resolve().parents[1]


def _make_cap(des: str, val: str | None, net_pwr: str, net_gnd: str, x_mil: float, y_mil: float) -> ComponentInfo:
    return ComponentInfo(
        primitive_id=f"id_{des}",
        designator=des,
        value_raw=val,
        x_mil=x_mil,
        y_mil=y_mil,
        layer=1,
        pads={
            "1": PadInfo("1", net_pwr, x_mil, y_mil, 1, "cli_rotated"),
            "2": PadInfo("2", net_gnd, x_mil + 40, y_mil, 1, "cli_rotated"),
        },
    )


class TestAuditorSynthetic(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.specs, errs = load_chipspecs(REPO_ROOT / "chipspecs")
        assert not errs, errs

    def test_healthy_ldo_and_ch340n_all_pass(self) -> None:
        u1 = ComponentInfo(
            primitive_id="u1", designator="U1", lcsc_part="C485517",
            pads={
                "1": PadInfo("1", "+5V", 0.0, 0.0, 1, "cli_rotated"),
                "2": PadInfo("2", "GND", 0.0, 40.0, 1, "cli_rotated"),
                "3": PadInfo("3", "+5V", 0.0, 80.0, 1, "cli_rotated"),
                "4": PadInfo("4", "", 100.0, 80.0, 1, "cli_rotated"),
                "5": PadInfo("5", "+3V3", 100.0, 0.0, 1, "cli_rotated"),
            },
        )
        c_in = _make_cap("C1", "1uF", "+5V", "GND", 50.0, 0.0)      # 1.27 mm
        c_out = _make_cap("C2", "1uF", "+3V3", "GND", 150.0, 0.0)   # 1.27 mm

        u2 = ComponentInfo(
            primitive_id="u2", designator="U2", lcsc_part="C2977777",
            pads={
                "1": PadInfo("1", "USB_DP", 500.0, 0.0, 1, "cli_rotated"),
                "2": PadInfo("2", "USB_DM", 500.0, 50.0, 1, "cli_rotated"),
                "3": PadInfo("3", "GND", 500.0, 100.0, 1, "cli_rotated"),
                "4": PadInfo("4", "", 500.0, 150.0, 1, "cli_rotated"),
                "5": PadInfo("5", "+3V3", 700.0, 150.0, 1, "cli_rotated"),
                "6": PadInfo("6", "UART_TX", 700.0, 100.0, 1, "cli_rotated"),
                "7": PadInfo("7", "UART_RX", 700.0, 50.0, 1, "cli_rotated"),
                "8": PadInfo("8", "+3V3", 700.0, 0.0, 1, "cli_rotated"),
            },
        )
        c_vcc = _make_cap("C3", "100nF", "+3V3", "GND", 750.0, 75.0)  # ~2.29 mm from pins 5 and 8

        snap = ProjectSnapshot("healthy_board", "/tmp/healthy.eprj3", "online_merged", [u1, c_in, c_out, u2, c_vcc])
        report = audit_snapshot(snap, self.specs)
        self.assertEqual(report.summary["FAIL"], 0)
        self.assertEqual(report.summary["UNKNOWN"], 0)
        self.assertEqual(report.summary["PASS"], 7)

    def test_fault_injection_caught_as_fail(self) -> None:
        # U1 EN floating + C_OUT placed 8 mm away
        u1 = ComponentInfo(
            primitive_id="u1", designator="U1", lcsc_part="C485517",
            pads={
                "1": PadInfo("1", "+5V", 0.0, 0.0, 1, "cli_rotated"),
                "2": PadInfo("2", "GND", 0.0, 40.0, 1, "cli_rotated"),
                "3": PadInfo("3", "", 0.0, 80.0, 1, "cli_rotated"),  # floating EN!
                "4": PadInfo("4", "", 100.0, 80.0, 1, "cli_rotated"),
                "5": PadInfo("5", "+3V3", 100.0, 0.0, 1, "cli_rotated"),
            },
        )
        c_in = _make_cap("C1", "1uF", "+5V", "GND", 50.0, 0.0)
        c_out_far = _make_cap("C2", "1uF", "+3V3", "GND", 420.0, 0.0)  # ~8.13 mm > 4mm!

        # U2 CH340N at 5V with V3 illegally tied to +5V
        u2 = ComponentInfo(
            primitive_id="u2", designator="U2", lcsc_part="C2977777",
            pads={
                "3": PadInfo("3", "GND", 0.0, 0.0, 1, "cli_rotated"),
                "5": PadInfo("5", "+5V", 100.0, 0.0, 1, "cli_rotated"),
                "8": PadInfo("8", "+5V", 100.0, 50.0, 1, "cli_rotated"),  # illegal tie at 5V!
            },
        )

        snap = ProjectSnapshot("fault_board", "/tmp/fault.eprj3", "online_merged", [u1, c_in, c_out_far, u2])
        report = audit_snapshot(snap, self.specs)
        by_rule = {f.rule_id: f.status for f in report.findings}
        self.assertEqual(by_rule["TLV757_EN_NOT_FLOAT"], Status.FAIL)
        self.assertEqual(by_rule["TLV757_COUT_DECOUPLING"], Status.FAIL)
        self.assertEqual(by_rule["CH340N_V3_MODE_RULE"], Status.FAIL)

    def test_ambiguous_or_missing_values_yield_unknown_not_fail(self) -> None:
        # Cap has unparseable value near IN; CH340N has non-standard rail name VDD_SYS
        u1 = ComponentInfo(
            primitive_id="u1", designator="U1", lcsc_part="C485517",
            pads={
                "1": PadInfo("1", "+5V", 0.0, 0.0, 1, "cli_rotated"),
                "2": PadInfo("2", "GND", 0.0, 40.0, 1, "cli_rotated"),
                "3": PadInfo("3", "+5V", 0.0, 80.0, 1, "cli_rotated"),
                "5": PadInfo("5", "+3V3", 100.0, 0.0, 1, "cli_rotated"),
            },
        )
        c_unknown = _make_cap("C1", None, "+5V", "GND", 40.0, 0.0)
        u2 = ComponentInfo(
            primitive_id="u2", designator="U2", lcsc_part="C2977777",
            pads={
                "3": PadInfo("3", "GND", 0.0, 0.0, 1, "cli_rotated"),
                "5": PadInfo("5", "VDD_SYS", 100.0, 0.0, 1, "cli_rotated"),
                "8": PadInfo("8", "V3_NET", 100.0, 50.0, 1, "cli_rotated"),
            },
        )
        snap = ProjectSnapshot("unknown_board", "/tmp/unknown.eprj3", "online_merged", [u1, c_unknown, u2])
        report = audit_snapshot(snap, self.specs)
        by_rule = {f.rule_id: f.status for f in report.findings}
        self.assertEqual(by_rule["TLV757_CIN_DECOUPLING"], Status.UNKNOWN)
        self.assertEqual(by_rule["CH340N_V3_MODE_RULE"], Status.UNKNOWN)


if __name__ == "__main__":
    unittest.main()
