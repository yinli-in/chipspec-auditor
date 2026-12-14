import unittest
from pathlib import Path

from chipspec_auditor.schema_validator import load_chipspecs, validate_chipspec_dict
from chipspec_auditor.value_parser import (
    is_dnp_text,
    is_gnd_net,
    parse_capacitance_uf,
    parse_resistance_ohm,
    parse_voltage_v,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


class TestSchemaAndValues(unittest.TestCase):
    def test_builtin_chipspecs_are_valid(self) -> None:
        specs, errors = load_chipspecs(REPO_ROOT / "chipspecs")
        self.assertEqual(errors, [])
        self.assertGreaterEqual(len(specs), 2)
        ids = {s["spec_id"] for s in specs}
        self.assertIn("tlv75733pdbvr_sot23_5", ids)
        self.assertIn("ch340n_sop8", ids)

    def test_invalid_spec_is_rejected(self) -> None:
        errs = validate_chipspec_dict({"schema_version": "1.0", "spec_id": "BAD ID"})
        self.assertTrue(len(errs) > 0)

    def test_value_parsers(self) -> None:
        self.assertAlmostEqual(parse_capacitance_uf("100nF"), 0.1)
        self.assertAlmostEqual(parse_capacitance_uf("4.7µF/25V"), 4.7)
        self.assertAlmostEqual(parse_capacitance_uf("4700pF"), 0.0047)
        self.assertIsNone(parse_capacitance_uf("unknown"))

        self.assertAlmostEqual(parse_resistance_ohm("5.1kΩ"), 5100.0)
        self.assertAlmostEqual(parse_resistance_ohm("4K7"), 4700.0)
        self.assertAlmostEqual(parse_resistance_ohm("22MΩ"), 22e6)
        self.assertIsNone(parse_resistance_ohm("100"))  # bare number without unit must not guess

        self.assertAlmostEqual(parse_voltage_v("+3V3"), 3.3)
        self.assertAlmostEqual(parse_voltage_v("+5V"), 5.0)
        self.assertAlmostEqual(parse_voltage_v("1V8_IO"), 1.8)
        self.assertIsNone(parse_voltage_v("VDD_AUX"))

        self.assertTrue(is_gnd_net("GND"))
        self.assertTrue(is_gnd_net("PGND"))
        self.assertFalse(is_gnd_net("+3V3"))

    def test_round7_european_suffix_milliohm_eia_and_dnp_parsers(self) -> None:
        """Round 7: European notation, no-F/suffix caps, milliohm vs Megaohm, EIA cap codes, and DNP markers."""
        # Capacitors: European, no-F, rich JLCEDA suffix, EIA 3-digit
        self.assertAlmostEqual(parse_capacitance_uf("2u2"), 2.2)
        self.assertAlmostEqual(parse_capacitance_uf("4n7"), 0.0047)
        self.assertAlmostEqual(parse_capacitance_uf("2p2"), 2.2e-6)
        self.assertAlmostEqual(parse_capacitance_uf("100n"), 0.1)
        self.assertAlmostEqual(parse_capacitance_uf("10μF/16V/X7R/0603"), 10.0)
        self.assertAlmostEqual(parse_capacitance_uf("104"), 0.1)
        self.assertAlmostEqual(parse_capacitance_uf("105"), 1.0)
        self.assertAlmostEqual(parse_capacitance_uf("472"), 0.0047)
        self.assertIsNone(parse_capacitance_uf("100"))  # ambiguous bare number

        # Resistors: 0R, European w/ tolerance, shunt milliohm vs Megaohm
        self.assertAlmostEqual(parse_resistance_ohm("0R"), 0.0)
        self.assertAlmostEqual(parse_resistance_ohm("0Ω"), 0.0)
        self.assertAlmostEqual(parse_resistance_ohm("4K7/1%"), 4700.0)
        self.assertAlmostEqual(parse_resistance_ohm("5R1"), 5.1)
        self.assertAlmostEqual(parse_resistance_ohm("0.10R 1%"), 0.1)
        self.assertAlmostEqual(parse_resistance_ohm("10mΩ"), 0.01)
        self.assertAlmostEqual(parse_resistance_ohm("10MΩ"), 10e6)
        self.assertAlmostEqual(parse_resistance_ohm("10kΩ ±1%"), 10000.0)
        self.assertIsNone(parse_resistance_ohm("120"))  # bare number without unit must not guess

        # DNP markers (English + Chinese)
        for txt in ("100nF DNP", "120R(NC)", "10k_NM", "Do Not Populate", "空贴 100nF", "120Ω 不焊", "10uF 预留不焊"):
            self.assertTrue(is_dnp_text(txt), msg=f"Should detect DNP: {txt}")
        for txt in ("100nF", "120R 1%", "STM32F103C8T6", "ENC28J60", "CON1"):
            self.assertFalse(is_dnp_text(txt), msg=f"False positive DNP: {txt}")

    def test_round8_fullwidth_nfkc_values(self) -> None:
        """Round 8: Fullwidth Chinese-IME digits/units normalize cleanly via NFKC."""
        self.assertAlmostEqual(parse_resistance_ohm("５.１ｋΩ"), 5100.0)
        self.assertAlmostEqual(parse_capacitance_uf("１００ｎＦ"), 0.1)
        self.assertAlmostEqual(parse_resistance_ohm("４Ｋ７"), 4700.0)
        self.assertAlmostEqual(parse_resistance_ohm("１０ｍΩ"), 0.01)
        self.assertAlmostEqual(parse_resistance_ohm("１０ＭΩ"), 10e6)
        self.assertAlmostEqual(parse_voltage_v("＋３Ｖ３"), 3.3)
        self.assertTrue(is_dnp_text("１００ｎＦ（ＤＮＰ）"))


if __name__ == "__main__":
    unittest.main()
