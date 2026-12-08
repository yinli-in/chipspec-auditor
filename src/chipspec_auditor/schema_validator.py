from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

VALID_CATEGORIES = {"ldo", "dcdc", "charger", "usb_uart", "mcu_module", "other"}
VALID_PIN_ROLES = {
    "power_in", "power_out", "gnd", "enable", "feedback", "switch",
    "boot", "usb_dp", "usb_dm", "uart_tx", "uart_rx", "vref_ldo", "nc", "io", "other",
}
VALID_DOMAINS = {"schematic", "pcb_layout", "both"}
VALID_RULE_KINDS = {
    "pin_not_floating",
    "pin_must_connect_gnd",
    "decoupling_cap",
    "v3_mode_decoupling",
    "feedback_divider",
}


def validate_chipspec_dict(spec: dict[str, Any], source: str = "<memory>") -> list[str]:
    """Zero-dependency strict validator aligned with schemas/chipspec.schema.json."""
    errors: list[str] = []
    if not isinstance(spec, dict):
        return [f"{source}: root must be a JSON object"]

    for req in (
        "schema_version", "spec_id", "part_name", "manufacturer",
        "package", "match", "datasheet", "pins", "rules",
    ):
        if req not in spec:
            errors.append(f"{source}: missing required field '{req}'")
    if errors:
        return errors

    if spec["schema_version"] != "1.0":
        errors.append(f"{source}: schema_version must be '1.0'")
    if not isinstance(spec["spec_id"], str) or not re.fullmatch(r"[a-z0-9_]+", spec["spec_id"]):
        errors.append(f"{source}: spec_id must match ^[a-z0-9_]+$")

    cat = spec.get("category")
    if cat is not None and cat not in VALID_CATEGORIES:
        errors.append(f"{source}: invalid category '{cat}'")

    match = spec["match"]
    if not isinstance(match, dict):
        errors.append(f"{source}: match must be object")
    else:
        for k in ("lcsc_parts", "manufacturer_parts"):
            if not isinstance(match.get(k), list):
                errors.append(f"{source}: match.{k} must be list")
        for cnum in match.get("lcsc_parts", []):
            if not isinstance(cnum, str) or not re.fullmatch(r"C\d+", cnum):
                errors.append(f"{source}: invalid LCSC part '{cnum}'")
        if not match.get("lcsc_parts") and not match.get("manufacturer_parts"):
            errors.append(f"{source}: match must provide at least one lcsc_parts or manufacturer_parts entry")

    ds = spec["datasheet"]
    if not isinstance(ds, dict):
        errors.append(f"{source}: datasheet must be object")
    else:
        for k in ("document", "revision"):
            if not isinstance(ds.get(k), str) or not ds.get(k).strip():
                errors.append(f"{source}: datasheet.{k} must be non-empty string")
        if not isinstance(ds.get("verified_by_human"), bool):
            errors.append(f"{source}: datasheet.verified_by_human must be boolean")

    pins = spec["pins"]
    if not isinstance(pins, dict) or len(pins) < 2:
        errors.append(f"{source}: pins must be object with at least 2 entries")
    else:
        for pnum, pmeta in pins.items():
            if not isinstance(pmeta, dict):
                errors.append(f"{source}: pins[{pnum}] must be object")
                continue
            if not isinstance(pmeta.get("name"), str) or not pmeta["name"].strip():
                errors.append(f"{source}: pins[{pnum}].name must be non-empty string")
            if pmeta.get("role") not in VALID_PIN_ROLES:
                errors.append(f"{source}: pins[{pnum}].role '{pmeta.get('role')}' invalid")

    rules = spec["rules"]
    if not isinstance(rules, list) or not rules:
        errors.append(f"{source}: rules must be non-empty list")
    else:
        seen_ids: set[str] = set()
        for idx, rule in enumerate(rules):
            if not isinstance(rule, dict):
                errors.append(f"{source}: rules[{idx}] must be object")
                continue
            rid = rule.get("id")
            if not isinstance(rid, str) or not re.fullmatch(r"[A-Z0-9_]+", rid):
                errors.append(f"{source}: rules[{idx}].id invalid: {rid!r}")
            elif rid in seen_ids:
                errors.append(f"{source}: duplicate rule id '{rid}'")
            else:
                seen_ids.add(rid)
            if rule.get("domain") not in VALID_DOMAINS:
                errors.append(f"{source}: rules[{idx}].domain invalid")
            if rule.get("kind") not in VALID_RULE_KINDS:
                errors.append(f"{source}: rules[{idx}].kind invalid: {rule.get('kind')!r}")
            for req_str in ("title", "datasheet_ref"):
                if not isinstance(rule.get(req_str), str) or not rule[req_str].strip():
                    errors.append(f"{source}: rules[{idx}].{req_str} must be non-empty string")
            if not isinstance(rule.get("params"), dict):
                errors.append(f"{source}: rules[{idx}].params must be object")
            else:
                # Verify any referenced pad numbers exist in pins
                for pk in ("pin", "gnd_pin", "vcc_pin", "v3_pin", "fb_pin", "vout_pin"):
                    pv = rule["params"].get(pk)
                    if pv is not None and str(pv) not in pins:
                        errors.append(f"{source}: rules[{idx}] references unknown pin '{pv}' in '{pk}'")

    return errors


def load_chipspecs(spec_dir: Path) -> tuple[list[dict[str, Any]], list[str]]:
    specs: list[dict[str, Any]] = []
    errors: list[str] = []
    if not spec_dir.exists():
        return [], [f"ChipSpec directory not found: {spec_dir}"]
    for path in sorted(spec_dir.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            errors.append(f"{path.name}: invalid JSON: {exc}")
            continue
        errs = validate_chipspec_dict(data, source=path.name)
        if errs:
            errors.extend(errs)
        else:
            specs.append(data)
    return specs, errors
