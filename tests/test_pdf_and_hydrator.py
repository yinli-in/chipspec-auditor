import tempfile
import unittest
from pathlib import Path

from unittest.mock import patch

import pymupdf

from chipspec_auditor.pdf_tools import (
    check_pdf_text_quality,
    compact_pdf_toc_index,
    extract_verbatim_from_page,
    read_pdf_pages,
    sanitize_pdf_text,
    search_pdf_pages,
)
from chipspec_auditor.report_hydrator import hydrate_audit_report


def _make_sample_pdf(path: Path) -> None:
    with pymupdf.open() as doc:
        p1 = doc.new_page()
        p1.insert_text(
            (72, 72),
            "1. Layout Guidelines\n"
            "Place input and output capacitors as close as possible to the device pins.\n"
            "Ensure a low-impedance ground return path for stability and transient performance.\n"
            "Additional text to ensure extractable text quality threshold passes cleanly.\n"
            "The device requires an external 1.0 uF ceramic capacitor on IN and OUT rails.",
        )
        p2 = doc.new_page()
        p2.insert_text(
            (72, 72),
            "2. NRST Pin Details\n"
            "The NRST pin has a permanent pull-up\n"
            "resistor RPU internally.\n"
            "An external 100 nF capacitor is recommended close to the NRST pin for noise filtering.",
        )
        doc.set_toc([[1, "Layout Guidelines", 1], [1, "NRST Pin Details", 2]])
        doc.save(path)


class _FakePage:
    def __init__(self, text: str) -> None:
        self._text = text

    def get_text(self) -> str:
        return self._text


class _FakeDoc:
    def __init__(self, pages: list[str]) -> None:
        self._pages = [_FakePage(t) for t in pages]
        self.closed = False

    def __enter__(self) -> "_FakeDoc":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.closed = True

    def __len__(self) -> int:
        return len(self._pages)

    def __getitem__(self, idx: int) -> _FakePage:
        return self._pages[idx]


class TestPdfToolsAndHydrator(unittest.TestCase):
    def test_sanitize_pdf_text_strips_pua_and_normalizes_whitespace(self) -> None:
        raw = "permanent \uf020 pull-up\r\nresistor\u200b  (RPU)\uf8ff"
        self.assertEqual(sanitize_pdf_text(raw), "permanent pull-up resistor (RPU)")

    def test_extract_verbatim_strips_pua_inside_pdf_page_and_closes_doc(self) -> None:
        fake_doc = _FakeDoc([
            "Page 1 intro.",
            "The NRST pin features a permanent \uf020 pull-up\nresistor (RPU) internally.",
        ])
        with patch("chipspec_auditor.pdf_tools._open_verified_pdf", return_value=fake_doc):
            ok, quote = extract_verbatim_from_page(Path("dummy.pdf"), 2, "permanent pull-up resistor (RPU)")
        self.assertTrue(fake_doc.closed)
        self.assertTrue(ok)
        self.assertIsNotNone(quote)
        self.assertIn("permanent pull-up resistor (RPU)", quote or "")

    def test_pdf_tools_end_to_end_and_no_windows_file_lock(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pdf_path = Path(td) / "TEST_CHIP.pdf"
            _make_sample_pdf(pdf_path)

            q = check_pdf_text_quality(pdf_path)
            self.assertTrue(q["is_usable_text_pdf"])
            self.assertEqual(q["total_pages"], 2)

            toc = compact_pdf_toc_index(pdf_path, "TEST_CHIP")
            self.assertEqual(len(toc["toc_matches"]), 2)

            srch = search_pdf_pages(pdf_path, "TEST_CHIP", r"permanent pull-up")
            self.assertEqual(srch["hit_count"], 1)
            self.assertEqual(srch["hits"][0]["page"], 2)

            pages = read_pdf_pages(pdf_path, "TEST_CHIP", [1, 2, 99])
            self.assertEqual(len(pages["pages"]), 3)
            self.assertIn("as close as possible", pages["pages"][0]["text"])
            self.assertIn("permanent pull-up resistor", pages["pages"][1]["text"])
            self.assertIn("error", pages["pages"][2])

            ok, quote = extract_verbatim_from_page(pdf_path, 2, "permanent pull-up resistor")
            self.assertTrue(ok)
            self.assertIsNotNone(quote)
            self.assertIn("permanent pull-up resistor", quote or "")

            # Proves all pymupdf handles were properly closed via `with` context managers on Windows
            pdf_path.unlink()
            self.assertFalse(pdf_path.exists())

    def test_hydrate_valid_three_column_report_passes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pdf_dir = Path(td)
            _make_sample_pdf(pdf_dir / "TEST_CHIP.pdf")

            draft = {
                "findings": [
                    {
                        "task_id": "U1_PIN5_OUT_DECOUPLING",
                        "status": "FAIL",
                        "pdf_id": "TEST_CHIP",
                        "datasheet_page": 1,
                        "quote_anchor": "as close as possible to the device pins",
                        "datasheet_requirement": "Datasheet qualitatively requires placing the output capacitor as close as possible to the device pins.",
                        "engineering_baseline": {"metric": "local_decoupling_max_mm", "limit_mm": 5.0, "source": "tool_engineering_baseline"},
                        "tool_evidence": {"nearest_cap": "C2", "distance_mm": 8.2, "flag": "EXCEEDS_BASELINE"},
                        "reasoning": "Datasheet qualitatively states as close as possible; tool engineering baseline is 5.0mm and measured distance is 8.2mm.",
                    },
                    {
                        "task_id": "U9_PIN36_BOOT0_CTRL",
                        "status": "NOT_IN_DATASHEET",
                        "pdf_id": None,
                        "datasheet_page": None,
                        "quote_anchor": None,
                        "datasheet_requirement": "NOT_IN_DATASHEET: external BOOT0 termination rule is not defined in the provided PDF.",
                        "engineering_baseline": None,
                        "tool_evidence": {"pin": "36", "net": "SWCLK"},
                    },
                ]
            }
            hydrated, summary = hydrate_audit_report(draft, pdf_dir)
            self.assertTrue(summary["validation_passed"])
            self.assertTrue(summary["ok"])
            self.assertEqual(summary["verified"], 1)
            self.assertEqual(summary["failed"], 0)
            self.assertEqual(summary["skipped_no_pdf"], 1)
            self.assertEqual(summary["schema_errors"], [])
            self.assertEqual(summary["honesty_errors"], [])
            self.assertTrue(hydrated["findings"][0]["quote_verified"])
            self.assertIn("as close as possible to the device pins", hydrated["findings"][0]["datasheet_verbatim_quote"])

    def test_hydrate_rejects_invalid_status_and_missing_three_columns(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            draft = {
                "findings": [
                    {
                        "task_id": "T_BAD_STATUS",
                        "status": "WARNING",  # invalid enum!
                        "datasheet_requirement": "Rule text",
                        "engineering_baseline": None,
                        "tool_evidence": {"pin": "1"},
                    },
                    {
                        "task_id": "T_MISSING_COLS",
                        "status": "PASS",
                        # missing datasheet_requirement, engineering_baseline, and empty tool_evidence!
                        "tool_evidence": {},
                    },
                ]
            }
            _, summary = hydrate_audit_report(draft, Path(td))
            self.assertFalse(summary["validation_passed"])
            self.assertFalse(summary["ok"])
            err_texts = " | ".join(e["error"] for e in summary["schema_errors"])
            self.assertIn("Invalid status 'WARNING'", err_texts)
            self.assertIn("datasheet_requirement", err_texts)
            self.assertIn("engineering_baseline", err_texts)
            self.assertIn("tool_evidence", err_texts)

    def test_hydrate_blocks_false_baseline_attribution_to_datasheet(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pdf_dir = Path(td)
            _make_sample_pdf(pdf_dir / "TEST_CHIP.pdf")

            draft = {
                "findings": [
                    {
                        "task_id": "U1_FALSE_CLAIM",
                        "status": "FAIL",
                        "pdf_id": "TEST_CHIP",
                        "datasheet_page": 1,
                        "quote_anchor": "as close as possible",
                        # Dishonestly claims datasheet specifies 5.0mm!
                        "datasheet_requirement": "原厂手册规定输出电容距离必须在 5.0mm 以内。",
                        "engineering_baseline": {"limit_mm": 5.0},
                        "tool_evidence": {"distance_mm": 8.2},
                        "reasoning": "The datasheet requires 5.0mm max distance, but measured 8.2mm.",
                    }
                ]
            }
            _, summary = hydrate_audit_report(draft, pdf_dir)
            self.assertFalse(summary["validation_passed"])
            self.assertFalse(summary["ok"])
            self.assertGreaterEqual(len(summary["honesty_errors"]), 2)

    def test_hydrate_fails_when_anchor_not_in_pdf(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pdf_dir = Path(td)
            _make_sample_pdf(pdf_dir / "TEST_CHIP.pdf")

            draft = {
                "findings": [
                    {
                        "task_id": "U1_FAKE_QUOTE",
                        "status": "FAIL",
                        "pdf_id": "TEST_CHIP",
                        "datasheet_page": 1,
                        "quote_anchor": "hallucinated sentence that does not exist",
                        "datasheet_requirement": "Place capacitor close.",
                        "engineering_baseline": None,
                        "tool_evidence": {"distance_mm": 8.2},
                    }
                ]
            }
            hydrated, summary = hydrate_audit_report(draft, pdf_dir)
            self.assertFalse(summary["validation_passed"])
            self.assertEqual(summary["failed"], 1)
            self.assertFalse(hydrated["findings"][0]["quote_verified"])

    def test_bookmarkless_and_scanned_pdf_degradation_index(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            # 1. Bookmark-less text PDF (like real SHT30 / TP4056 / RT8237 PDFs) -> fallback keyword page index
            no_toc_pdf = Path(td) / "NO_TOC.pdf"
            with pymupdf.open() as doc:
                p1 = doc.new_page()
                p1.insert_text((54, 60), "Cover page summary only.")
                p2 = doc.new_page()
                p2.insert_text((54, 60), "Pin Configuration and Layout Guidelines: place bypass capacitor close to power supply.")
                doc.save(no_toc_pdf)
            idx = compact_pdf_toc_index(no_toc_pdf, "NO_TOC")
            self.assertEqual(idx["toc_matches"], [])
            self.assertIn("toc_fallback_keyword_pages", idx)
            self.assertEqual(idx["toc_fallback_keyword_pages"][0]["page"], 2)

            # 2. Scanned / empty-text PDF -> explicit warning + check_pdf_text_quality returns False
            scanned_pdf = Path(td) / "SCANNED.pdf"
            with pymupdf.open() as doc:
                doc.new_page()
                doc.save(scanned_pdf)
            q = check_pdf_text_quality(scanned_pdf)
            self.assertFalse(q["is_usable_text_pdf"])
            idx2 = compact_pdf_toc_index(scanned_pdf, "SCANNED")
            self.assertEqual(idx2.get("warning"), "SCANNED_OR_NO_EXTRACTABLE_TEXT_PDF")

    def test_search_pdf_multiword_all_terms_fallback_and_chinese_keywords(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pdf_path = Path(td) / "MULTI_TERM.pdf"
            with pymupdf.open() as doc:
                p1 = doc.new_page()
                p1.insert_text((54, 60), "Cover page only.")
                p2 = doc.new_page()
                p2.insert_text((54, 60), "Power supply bypass ceramic capacitor must be placed close to VDD33 pin.")
                doc.set_toc([[1, "外围设计原理图", 2]])
                doc.save(pdf_path)

            # Chinese schematic TOC title now matches AUTO_KEYWORDS
            toc = compact_pdf_toc_index(pdf_path, "MULTI_TERM")
            self.assertEqual(len(toc["toc_matches"]), 1)
            self.assertEqual(toc["toc_matches"][0]["page"], 2)

            # Multi-word non-adjacent query falls back to same-page ALL-terms match instead of returning 0 hits
            srch = search_pdf_pages(pdf_path, "MULTI_TERM", "bypass capacitor")
            self.assertEqual(srch["hit_count"], 1)
            self.assertEqual(srch["match_mode"], "all_terms_fallback")
            self.assertEqual(srch["hits"][0]["page"], 2)

    def test_round3_pdf_hardening_magic_toc_leaders_priority_regex_and_nbsp(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            # 1. Corrupt HTML file disguised as .pdf must be rejected by %PDF- magic check
            fake_pdf = Path(td) / "FAKE.pdf"
            fake_pdf.write_bytes(b"<html><body>404 Not Found</body></html>")
            with self.assertRaises(ValueError):
                check_pdf_text_quality(fake_pdf)
            with self.assertRaises(ValueError):
                search_pdf_pages(fake_pdf, "FAKE", "404")
            ok_fake, q_fake = extract_verbatim_from_page(fake_pdf, 1, "404")
            self.assertFalse(ok_fake)
            self.assertIsNone(q_fake)

            # 2. Dotted TOC leader lines (like 1380-page RP2350A manual) must NOT trigger false SCANNED_OR_GARBLED_PDF
            long_toc_pdf = Path(td) / "LONG_MANUAL.pdf"
            with pymupdf.open() as doc:
                p1 = doc.new_page()
                lines = [f"Section {i} Power and Pinout " + ". " * 45 + f"{i * 10}" for i in range(1, 25)]
                p1.insert_text((36, 40), "\n".join(lines), fontsize=8)
                p2 = doc.new_page()
                p2.insert_text((36, 40), "VDD[3:0] rail uses a 100\u00a0nF capacitor placed near the pin.")
                toc = [[1, "3. Software registers", 1]] + [[2, f"3.{i}. Software register output {i}", 1] for i in range(1, 35)]
                toc.append([1, "6.3. Core voltage regulator power supply", 2])
                doc.set_toc(toc)
                doc.save(long_toc_pdf)

            q = check_pdf_text_quality(long_toc_pdf)
            self.assertTrue(q["is_usable_text_pdf"])
            self.assertGreater(q["readable_ratio"], 0.85)

            # Hardware-priority TOC ranking surfaces Chapter 6.3 despite 34 earlier software-register entries
            idx = compact_pdf_toc_index(long_toc_pdf, "LONG_MANUAL")
            titles = [m["title"] for m in idx["toc_matches"]]
            self.assertIn("6.3. Core voltage regulator power supply", titles)

            # Invalid regex brackets (e.g. 'VDD[3:0' or '[unclosed') fall back to literal search without crashing
            srch = search_pdf_pages(long_toc_pdf, "LONG_MANUAL", "VDD[3:0")
            self.assertEqual(srch["match_mode"], "literal_escaped_fallback")
            self.assertEqual(srch["hit_count"], 1)

            # NBSP (\u00a0) matches plain ASCII anchor on real PDF, and curly apostrophe (\u2019) matches via _FakeDoc
            ok_q, quote = extract_verbatim_from_page(long_toc_pdf, 2, "100 nF capacitor placed near")
            self.assertTrue(ok_q)
            self.assertIn("100 nF capacitor", quote or "")
            fake_curly = _FakeDoc(["100\u00a0nF capacitor; it\u2019s placed near the pin."])
            with patch("chipspec_auditor.pdf_tools._open_verified_pdf", return_value=fake_curly):
                ok_c, q_c = extract_verbatim_from_page(Path("dummy.pdf"), 1, "100 nF capacitor; it's placed")
            self.assertTrue(ok_c)
            self.assertIn("100 nF capacitor", q_c or "")

    def test_round8_encrypted_hyphen_redos_pdf_and_atomic_write(self) -> None:
        """Round 8: Password-locked PDF graceful degradation, owner-only unlock, hyphen rejoin, ReDoS guard, and atomic PDF write."""
        import time
        from chipspec_auditor.pdf_tools import _atomic_write_bytes

        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            # 1. User-password-locked PDF must degrade cleanly with warning (0 uncaught crashes)
            p_locked = tdp / "LOCKED.pdf"
            with pymupdf.open() as doc:
                doc.new_page().insert_text((54, 60), "Secret 100nF capacitor.")
                doc.save(str(p_locked), encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="pw123", owner_pw="own123")

            toc_l = compact_pdf_toc_index(p_locked, "LOCKED")
            self.assertEqual(toc_l.get("warning"), "ENCRYPTED_PASSWORD_REQUIRED_PDF")
            srch_l = search_pdf_pages(p_locked, "LOCKED", "capacitor")
            self.assertFalse(srch_l.get("ok"))
            self.assertEqual(srch_l.get("warning"), "ENCRYPTED_PASSWORD_REQUIRED_PDF")
            rd_l = read_pdf_pages(p_locked, "LOCKED", [1])
            self.assertFalse(rd_l.get("ok"))
            self.assertEqual(rd_l.get("warning"), "ENCRYPTED_PASSWORD_REQUIRED_PDF")
            self.assertEqual(extract_verbatim_from_page(p_locked, 1, "capacitor"), (False, None))

            # 2. Owner-only permission-locked PDF + hyphenated line break ('decou-\npling') + ReDoS '(a+)+$' guard
            p_perm = tdp / "PERM.pdf"
            with pymupdf.open() as doc:
                doc.new_page().insert_text((54, 60), "Place local decou-\npling capacitor on VDD.\n" + "a" * 30 + "!")
                doc.save(str(p_perm), encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="", owner_pw="own123")

            srch_h = search_pdf_pages(p_perm, "PERM", "decoupling")
            self.assertEqual(srch_h["hit_count"], 1)
            ok_h, q_h = extract_verbatim_from_page(p_perm, 1, "decoupling capacitor")
            self.assertTrue(ok_h)
            self.assertIn("decoupling capacitor", q_h or "")

            t0 = time.perf_counter()
            srch_redos = search_pdf_pages(p_perm, "PERM", "(a+)+$")
            self.assertLess(time.perf_counter() - t0, 0.5)
            self.assertEqual(srch_redos["match_mode"], "literal_redos_guard_fallback")

            # 3. Atomic write leaves no stray .tmp files
            target = tdp / "ATOMIC.pdf"
            _atomic_write_bytes(target, b"%PDF-1.7\nhello")
            self.assertEqual(target.read_bytes(), b"%PDF-1.7\nhello")
            self.assertEqual(list(tdp.glob("*.tmp")), [])

    def test_round9_ssrf_path_traversal_and_hydrator_anti_cheat(self) -> None:
        """Round 9: SSRF blocking, path traversal rejection, and hydrator anti-cheat (short anchor, variant units, duplicate task_id, bad page types)."""
        from chipspec_auditor.pdf_tools import fetch_datasheet_pdf, resolve_safe_pdf_path

        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            pdf_dir = tdp / "pdfs"
            pdf_dir.mkdir()
            _make_sample_pdf(pdf_dir / "TEST_CHIP.pdf")
            # Put a secret PDF outside pdf_dir
            _make_sample_pdf(tdp / "SECRET.pdf")

            # 1. SSRF: file://, loopback, link-local cloud metadata, ftp:// MUST be blocked before network/file I/O
            for bad_url in (
                "file:///C:/Windows/win.ini",
                "http://127.0.0.1:80/a.pdf",
                "http://[::1]/a.pdf",
                "http://169.254.169.254/latest/meta-data/",
                "http://10.0.0.1/internal.pdf",
                "ftp://example.com/a.pdf",
            ):
                r = fetch_datasheet_pdf(bad_url, pdf_dir / "out.pdf", timeout=2)
                self.assertFalse(r["ok"], msg=bad_url)
                self.assertIn("SSRF_BLOCKED", r.get("error", ""), msg=bad_url)

            # 2. Path traversal on pdf_id rejected
            for bad_id in ("../SECRET", "..\\SECRET", "C:/Windows/win", "a/b", "", "."):
                with self.assertRaises(ValueError, msg=bad_id):
                    resolve_safe_pdf_path(pdf_dir, bad_id)

            # 3. Hydrator anti-cheat: short anchor, 0.5cm/200mil variant attribution, duplicate task_id, bool/float/0/-1/str pages, traversal pdf_id
            cheat_draft = {
                "findings": [
                    {
                        "task_id": "C_SHORT",
                        "status": "PASS",
                        "pdf_id": "TEST_CHIP",
                        "datasheet_page": 1,
                        "quote_anchor": "mm",
                        "datasheet_requirement": "Place cap close.",
                        "engineering_baseline": None,
                        "tool_evidence": {"ok": True},
                    },
                    {
                        "task_id": "C_VARIANT_CM",
                        "status": "FAIL",
                        "pdf_id": "TEST_CHIP",
                        "datasheet_page": 1,
                        "quote_anchor": "as close as possible",
                        "datasheet_requirement": "Datasheet specifies capacitor within 0.5 cm (200 mil).",
                        "engineering_baseline": {"limit_mm": 5.0},
                        "tool_evidence": {"distance_mm": 8.0},
                    },
                    {
                        "task_id": "C_DUP",
                        "status": "PASS",
                        "pdf_id": None,
                        "datasheet_page": None,
                        "quote_anchor": None,
                        "datasheet_requirement": "N/A",
                        "engineering_baseline": None,
                        "tool_evidence": {"ok": True},
                    },
                    {
                        "task_id": "C_DUP",
                        "status": "FAIL",
                        "pdf_id": None,
                        "datasheet_page": None,
                        "quote_anchor": None,
                        "datasheet_requirement": "N/A",
                        "engineering_baseline": None,
                        "tool_evidence": {"ok": False},
                    },
                    {
                        "task_id": "C_BOOL_PG",
                        "status": "PASS",
                        "pdf_id": "TEST_CHIP",
                        "datasheet_page": True,
                        "quote_anchor": "as close as possible",
                        "datasheet_requirement": "Place cap close.",
                        "engineering_baseline": None,
                        "tool_evidence": {"ok": True},
                    },
                    {
                        "task_id": "C_FLOAT_PG",
                        "status": "PASS",
                        "pdf_id": "TEST_CHIP",
                        "datasheet_page": 1.5,
                        "quote_anchor": "as close as possible",
                        "datasheet_requirement": "Place cap close.",
                        "engineering_baseline": None,
                        "tool_evidence": {"ok": True},
                    },
                    {
                        "task_id": "C_TRAV",
                        "status": "PASS",
                        "pdf_id": "../SECRET",
                        "datasheet_page": 1,
                        "quote_anchor": "as close as possible",
                        "datasheet_requirement": "Place cap close.",
                        "engineering_baseline": None,
                        "tool_evidence": {"ok": True},
                    },
                ]
            }
            hyd, summ = hydrate_audit_report(cheat_draft, pdf_dir)
            self.assertFalse(summ["validation_passed"])
            self.assertEqual(summ["verified"], 1)  # Only C_VARIANT_CM has valid anchor+page (caught by honesty_errors)
            self.assertEqual(summ["failed"], 4)  # C_SHORT, C_BOOL_PG, C_FLOAT_PG, C_TRAV
            schema_msgs = " | ".join(e["error"] for e in summ["schema_errors"])
            self.assertIn("Duplicate task_id 'C_DUP'", schema_msgs)
            self.assertIn("Invalid 'datasheet_page' True", schema_msgs)
            self.assertIn("Invalid 'datasheet_page' 1.5", schema_msgs)
            self.assertGreaterEqual(len(summ["honesty_errors"]), 1)
            by_tid = {f["task_id"]: f for f in hyd["findings"]}
            self.assertFalse(by_tid["C_SHORT"]["quote_verified"])
            self.assertFalse(by_tid["C_BOOL_PG"]["quote_verified"])
            self.assertFalse(by_tid["C_TRAV"]["quote_verified"])


if __name__ == "__main__":
    unittest.main()
