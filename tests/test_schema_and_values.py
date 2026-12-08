import unittest
from pathlib import Path

from chipspec_auditor.schema_validator import load_chipspecs, validate_chipspec_dict
from chipspec_auditor.value_parser import (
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


if __name__ == "__main__":
    unittest.main()
