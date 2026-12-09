"""Generate lightweight, copyright-free synthetic test PDFs in examples/sample_pdfs/ for offline judge reproduction."""
from __future__ import annotations

from pathlib import Path
import pymupdf

OUT_DIR = Path(__file__).resolve().parent / "sample_pdfs"


def _build_pdf(path: Path, pages: list[tuple[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with pymupdf.open() as doc:
        toc = []
        for idx, (title, body) in enumerate(pages, start=1):
            p = doc.new_page()
            p.insert_text((54, 60), f"{title}\n\n{body}")
            toc.append([1, title, idx])
        doc.set_toc(toc)
        doc.save(path)


def main() -> None:
    _build_pdf(
        OUT_DIR / "SAMPLE_TLV75733.pdf",
        [
            (
                "1. Pin Configuration and Enable Control",
                "Pin 1 (IN): Unregulated input supply.\n"
                "Pin 2 (GND): Ground reference.\n"
                "Pin 3 (EN): Active-high enable pin. An internal pulldown disables the regulator when EN is left floating.\n"
                "Tie EN to IN if independent enable control is not used so the output rail powers downstream loads.\n"
                "Pin 5 (OUT): Regulated 3.3V output.",
            ),
            (
                "2. Layout Guidelines and Decoupling Capacitors",
                "Place input and output ceramic capacitors as close as possible to the IN, OUT, and GND pins.\n"
                "A minimum 1.0 uF ceramic capacitor is required on OUT for stability.\n"
                "Parallel high-frequency bypass capacitors (such as 100 nF) near the pin with a nearby bulk capacitor\n"
                "improve high-frequency noise rejection. Keep ground return traces short and wide.",
            ),
        ],
    )
    _build_pdf(
        OUT_DIR / "SAMPLE_LM393.pdf",
        [
            (
                "1. Open-Collector Output Application",
                "The LM393 family provides open-collector outputs (1OUT, 2OUT) capable of sinking load current to GND.\n"
                "When driving a digital logic input (such as an MCU GPIO), an external pull-up resistor to the logic supply\n"
                "is required to establish a valid logic high state.\n"
                "When driving an active-low indicator load (such as an LED with series current-limiting resistor to VCC),\n"
                "the load itself provides the current path and a separate pull-up resistor is not required.",
            ),
            (
                "2. Power Supply Decoupling",
                "Place a 100 nF ceramic bypass capacitor close to the VCC pin to GND for stable comparator switching.\n"
                "Note: This condensed test PDF intentionally omits unused channel termination guidance so auditors\n"
                "must report NOT_IN_DATASHEET rather than fabricating a rule.",
            ),
        ],
    )
    _build_pdf(
        OUT_DIR / "SAMPLE_STM32G070.pdf",
        [
            (
                "1. Power Supply Decoupling Guidelines",
                "Place 100 nF ceramic decoupling capacitors as close as possible to each VDD/VDDA power supply pin pair.\n"
                "Route low-impedance ground return connections to VSS/VSSA.",
            ),
            (
                "2. NRST Pin and Crystal Keepout Guidelines",
                "The NRST pin features a permanent internal pull-up resistor RPU; an external pull-up resistor is not required.\n"
                "An external 100 nF ceramic capacitor should be placed as close as possible to the NRST pin for noise filtering.\n"
                "Do not route high-speed digital traces, vias, or unrelated copper pours inside the crystal oscillator keepout zone.\n"
                "Note: This condensed test PDF intentionally omits external BOOT0 pull-down requirements so auditors\n"
                "must report NOT_IN_DATASHEET.",
            ),
        ],
    )
    print(f"Generated 3 sample PDFs in {OUT_DIR}")


if __name__ == "__main__":
    main()
