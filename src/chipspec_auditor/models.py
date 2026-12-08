from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class Status(str, Enum):
    PASS = "PASS"
    FAIL = "FAIL"
    UNKNOWN = "UNKNOWN"


@dataclass
class PadInfo:
    pad_number: str
    net: str = ""
    x_mil: float | None = None
    y_mil: float | None = None
    layer: int | None = None
    coord_source: str = "offline_unrotated"  # "cli_rotated" | "offline_approx" | "none"


@dataclass
class ComponentInfo:
    primitive_id: str
    designator: str
    lcsc_part: str | None = None
    manufacturer_part: str | None = None
    footprint_name: str | None = None
    value_raw: str | None = None
    datasheet_url: str | None = None
    x_mil: float | None = None
    y_mil: float | None = None
    rotation_deg: float | None = None
    layer: int | None = None
    pads: dict[str, PadInfo] = field(default_factory=dict)

    @property
    def is_capacitor(self) -> bool:
        if self.designator.upper().startswith("C") and not self.designator.upper().startswith("CN"):
            return True
        if self.value_raw and any(u in self.value_raw.lower() for u in ("pf", "nf", "uf", "µf", "mf")):
            return True
        return False

    @property
    def is_resistor(self) -> bool:
        if self.designator.upper().startswith("R"):
            return True
        if self.value_raw and ("ω" in self.value_raw.lower() or "ohm" in self.value_raw.lower()):
            return True
        return False


@dataclass
class ProjectSnapshot:
    project_name: str
    project_path: str
    mode: str  # "online_merged" | "offline_only"
    components: list[ComponentInfo] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    drc_summary: dict[str, Any] | None = None


@dataclass
class Finding:
    rule_id: str
    spec_id: str
    component: str
    lcsc_part: str | None
    domain: str
    status: Status
    title: str
    message: str
    datasheet_ref: str
    evidence: dict[str, Any] = field(default_factory=dict)
    highlight_net: str | None = None
    focus_mil: tuple[float, float] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "rule_id": self.rule_id,
            "spec_id": self.spec_id,
            "component": self.component,
            "lcsc_part": self.lcsc_part,
            "domain": self.domain,
            "status": self.status.value,
            "title": self.title,
            "message": self.message,
            "datasheet_ref": self.datasheet_ref,
            "evidence": self.evidence,
            "highlight_net": self.highlight_net,
            "focus_mil": list(self.focus_mil) if self.focus_mil else None,
        }


@dataclass
class AuditReport:
    project_name: str
    project_path: str
    mode: str
    matched_ics: list[dict[str, Any]] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def summary(self) -> dict[str, int]:
        counts = {Status.PASS.value: 0, Status.FAIL.value: 0, Status.UNKNOWN.value: 0}
        for f in self.findings:
            counts[f.status.value] += 1
        return counts

    def to_dict(self) -> dict[str, Any]:
        return {
            "project_name": self.project_name,
            "project_path": self.project_path,
            "mode": self.mode,
            "summary": self.summary,
            "matched_ics": self.matched_ics,
            "warnings": self.warnings,
            "findings": [f.to_dict() for f in self.findings],
        }
