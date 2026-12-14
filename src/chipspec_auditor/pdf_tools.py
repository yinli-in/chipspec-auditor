from __future__ import annotations

import os
import re
import time
import urllib.request
import uuid
from pathlib import Path
from typing import Any


class EncryptedPdfError(ValueError):
    """Raised when a PDF requires a non-empty user password to read."""


# Detect catastrophic-backtracking ReDoS patterns (nested quantifiers like (a+)+, (a*)*, (a|aa)+, (.+){2,})
_REDOS_NESTED_QUANT_RE = re.compile(r"\((?:[^()\\]|\\.)*[+*?\}][^()]*\)\s*(?:[+*]|\{\s*\d+\s*,)")
_REDOS_BACKREF_QUANT_RE = re.compile(r"\\[1-9]\s*(?:[+*]|\{\s*\d+\s*,)")
MAX_REGEX_QUERY_LEN = 256


def _is_redos_risk(query: str) -> bool:
    if len(query) > MAX_REGEX_QUERY_LEN:
        return True
    if _REDOS_NESTED_QUANT_RE.search(query):
        return True
    if _REDOS_BACKREF_QUANT_RE.search(query):
        return True
    return False

# Private Use Area (PUA) + invisible format/control chars (e.g. \uF020, \x00/\x01 from PDF symbol fonts)
_PUA_RE = re.compile(r"[\uE000-\uF8FF\u200B-\u200F\uFEFF\x00-\x08\x0b\x0c\x0e-\x1f]+")

AUTO_KEYWORDS = [
    "pin", "pinout", "layout", "guideline", "decoupling", "bypass", "capacitor",
    "reset", "nrst", "power", "supply", "output", "open-collector", "open-drain",
    "pull-up", "pullup", "application", "enable", "schematic", "reference",
    "typical", "antenna", "keepout", "pcb",
    "引脚", "布局", "指南", "上拉", "开漏", "集电极", "旁路", "电源", "供电",
    "原理图", "外围", "典型", "典型电路", "参考", "应用", "电容", "去耦", "退耦", "滤波",
    "复位", "天线", "净空", "注意", "靠近", "封装",
]

_DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)


def _require_pymupdf():
    try:
        import pymupdf  # type: ignore
        return pymupdf
    except ImportError as exc:
        raise RuntimeError(
            "PyMuPDF (pymupdf) is required for PDF datasheet tools. Install with: pip install pymupdf"
        ) from exc


def _open_verified_pdf(pdf_path: Path):
    """
    Open a PDF strictly verifying the %PDF- magic header and filetype='pdf' so PyMuPDF never
    silently parses an HTML error page or corrupt binary file renamed to .pdf.
    """
    if not pdf_path.exists() or not pdf_path.is_file():
        raise FileNotFoundError(f"PDF not found: {pdf_path}")
    with pdf_path.open("rb") as fh:
        head = fh.read(1024)
    if b"%PDF-" not in head:
        raise ValueError(f"INVALID_OR_CORRUPT_PDF: '{pdf_path.name}' does not have a valid %PDF- header.")
    pymupdf = _require_pymupdf()
    try:
        doc = pymupdf.open(pdf_path, filetype="pdf")
    except Exception as exc:
        raise ValueError(f"INVALID_OR_CORRUPT_PDF: failed to open '{pdf_path.name}': {exc}") from exc
    if getattr(doc, "needs_pass", False):
        try:
            unlocked = bool(doc.authenticate(""))
        except Exception:
            unlocked = False
        if not unlocked or getattr(doc, "needs_pass", False):
            try:
                doc.close()
            except Exception:
                pass
            raise EncryptedPdfError(
                f"ENCRYPTED_PASSWORD_REQUIRED_PDF: '{pdf_path.name}' is password-locked and cannot be decrypted without a user password."
            )
    return doc


_HIGH_PRIORITY_TOC_KWS = (
    "pinout", "pin ", "power", "regulator", "vreg", "decoupling", "bypass",
    "capacitor", "layout", "guideline", "reset", "nrst", "electrical",
    "schematic", "typical", "application", "antenna", "keepout",
    "引脚", "电源", "供电", "布局", "去耦", "退耦", "旁路", "电容", "原理图", "典型电路", "外围", "复位", "天线", "注意",
)
_LOW_PRIORITY_TOC_NOISE = (
    "instruction set", "spinlock", "register", "registers", "pio ", "dma ",
    "timer", "uart", "spi ", "i2c ", "pwm ", "software", "debug", "rom ",
)


def sanitize_pdf_text(text: str) -> str:
    """Strip PUA icon glyphs (\\uE000-\\uF8FF), rejoin ASCII line-break hyphens (decou-\\npling), and normalize whitespace."""
    cleaned = _PUA_RE.sub(" ", text or "")
    cleaned = cleaned.replace("\u00a0", " ")
    # Rejoin narrow-column word breaks like 'decou-\npling' -> 'decoupling' before collapsing newlines
    cleaned = re.sub(r"(?<=[A-Za-z])-\s*\r?\n\s*(?=[A-Za-z])", "", cleaned)
    cleaned = re.sub(r"[ \t]*\r?\n[ \t]*", " ", cleaned)
    cleaned = re.sub(r" {2,}", " ", cleaned)
    return cleaned.strip()


def check_pdf_text_quality(pdf_path: Path, sample_pages: int = 10) -> dict[str, Any]:
    """
    Detect whether a PDF has usable extractable text vs. pure scanned images / garbled glyphs.
    Strips TOC leader dots/dashes and whitespace before computing readable ratio so long manuals
    with multi-page dotted Tables of Contents (e.g. 1380-page RP2350 datasheet) are never falsely rejected.
    """
    with _open_verified_pdf(pdf_path) as doc:
        total_pages = len(doc)
        sample_n = min(total_pages, sample_pages)
        raw_chars = 0
        non_leader_chars = 0
        readable_chars = 0
        for i in range(sample_n):
            t = sanitize_pdf_text(doc[i].get_text())
            raw_chars += len(t)
            stripped = re.sub(r"[.\-_=·…\s]+", "", t)
            non_leader_chars += len(stripped)
            readable_chars += len(re.findall(r"[A-Za-z0-9\u4e00-\u9fff]", stripped))
    ratio = (readable_chars / non_leader_chars) if non_leader_chars > 0 else 0.0
    is_text = readable_chars >= 150 and ratio >= 0.45
    return {
        "total_pages": total_pages,
        "sampled_pages": sample_n,
        "raw_chars": raw_chars,
        "readable_chars": readable_chars,
        "readable_ratio": round(ratio, 3),
        "is_usable_text_pdf": is_text,
    }


def _atomic_write_bytes(dest_path: Path, data: bytes) -> None:
    """Atomically write bytes via a unique same-directory temp file + os.replace() to prevent concurrent partial writes."""
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dest_path.parent / f".{dest_path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
    try:
        with tmp_path.open("wb") as fh:
            fh.write(data)
            fh.flush()
        last_exc: Exception | None = None
        for attempt in range(5):
            try:
                os.replace(tmp_path, dest_path)
                last_exc = None
                break
            except PermissionError as exc:
                last_exc = exc
                time.sleep(0.03 * (attempt + 1))
        if last_exc is not None:
            # If another concurrent process already landed a valid file of identical size, accept it cleanly
            if dest_path.exists() and dest_path.stat().st_size == len(data):
                return
            raise last_exc
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def fetch_datasheet_pdf(url: str, dest_path: Path, timeout: int = 20) -> dict[str, Any]:
    """
    Download a datasheet PDF from either a direct PDF URL or an LCSC HTML datasheet page
    (automatically extracting embedded atta.szlcsc.com PDF links). Validates text extractability
    and writes atomically via temp file + os.replace().
    """
    if dest_path.exists() and dest_path.stat().st_size > 4096:
        try:
            q = check_pdf_text_quality(dest_path)
            return {"ok": q["is_usable_text_pdf"], "source": "cache", "path": str(dest_path), "quality": q}
        except EncryptedPdfError as exc:
            return {"ok": False, "error": str(exc), "path": str(dest_path)}
        except ValueError:
            pass  # Corrupt cache file -> re-fetch cleanly

    if not url or not url.strip():
        return {"ok": False, "error": "NO_DATASHEET_URL"}

    try:
        req = urllib.request.Request(url.strip(), headers={"User-Agent": _DEFAULT_UA})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = resp.read()
        source = "direct_pdf"
        if not data.startswith(b"%PDF-"):
            html_txt = data.decode("utf-8", errors="ignore")
            m = re.search(r"https?://atta\.szlcsc\.com/[^\s\"'<>]+\.pdf(?:\?[^\s\"'<>]*)?", html_txt, re.I)
            if not m:
                m = re.search(r"https?://[^\s\"'<>]+\.pdf(?:\?[^\s\"'<>]*)?", html_txt, re.I)
            if not m:
                return {"ok": False, "error": "HTML_NO_EMBEDDED_PDF_LINK", "url": url}
            pdf_url = m.group(0)
            req2 = urllib.request.Request(pdf_url, headers={"User-Agent": _DEFAULT_UA})
            with urllib.request.urlopen(req2, timeout=timeout) as resp2:
                data = resp2.read()
            source = "html_extracted_pdf"
        if not data.startswith(b"%PDF-"):
            return {"ok": False, "error": "RESPONSE_NOT_PDF", "url": url}

        _atomic_write_bytes(dest_path, data)
        q = check_pdf_text_quality(dest_path)
        if not q["is_usable_text_pdf"]:
            return {"ok": False, "error": "SCANNED_OR_GARBLED_PDF", "path": str(dest_path), "quality": q}
        return {"ok": True, "source": source, "path": str(dest_path), "quality": q}
    except Exception as exc:
        return {"ok": False, "error": f"FETCH_FAILED: {exc}", "url": url}


def compact_pdf_toc_index(pdf_path: Path, pdf_id: str) -> dict[str, Any]:
    """
    Return a compact, deduplicated TOC keyword index without dumping full pages into context.
    When a real manufacturer PDF lacks embedded TOC bookmarks (common in Chinese/older datasheets),
    automatically falls back to a lightweight per-page keyword index so the auditor can still jump
    straight to pinout / layout / decoupling pages, and flags scanned/encrypted/corrupt PDFs clearly.
    """
    try:
        doc = _open_verified_pdf(pdf_path)
    except EncryptedPdfError as exc:
        return {
            "pdf_id": pdf_id,
            "total_pages": 0,
            "toc_matches": [],
            "warning": "ENCRYPTED_PASSWORD_REQUIRED_PDF",
            "error": str(exc),
        }
    except (FileNotFoundError, ValueError) as exc:
        return {
            "pdf_id": pdf_id,
            "total_pages": 0,
            "toc_matches": [],
            "warning": "INVALID_OR_CORRUPT_PDF",
            "error": str(exc),
        }
    with doc:
        total_pages = len(doc)
        toc = doc.get_toc()
        scored_hits: list[tuple[int, int, dict[str, Any]]] = []
        for level, title, page in toc:
            t_clean = sanitize_pdf_text(title)
            low = t_clean.lower()
            if not any(k in low for k in AUTO_KEYWORDS):
                continue
            score = 0
            if any(k in low for k in _HIGH_PRIORITY_TOC_KWS):
                score += 4
            if level <= 2:
                score += 2
            if any(n in low for n in _LOW_PRIORITY_TOC_NOISE):
                score -= 3
            scored_hits.append((score, int(page), {"title": t_clean, "page": page}))
        scored_hits.sort(key=lambda x: (-x[0], x[1]))
        toc_hits = [item for _, _, item in sorted(scored_hits[:30], key=lambda x: x[1])]
        fallback_pages: list[dict[str, Any]] = []
        raw_chars_sampled = 0
        if not toc_hits:
            for idx in range(total_pages):
                txt = sanitize_pdf_text(doc[idx].get_text())
                if idx < 10:
                    raw_chars_sampled += len(txt)
                low = txt.lower()
                matched_kws = [k for k in AUTO_KEYWORDS if k in low]
                if matched_kws:
                    fallback_pages.append({"page": idx + 1, "keywords": matched_kws[:5]})
            fallback_pages.sort(key=lambda x: (-len(x["keywords"]), x["page"]))

    result: dict[str, Any] = {
        "pdf_id": pdf_id,
        "total_pages": total_pages,
        "toc_matches": toc_hits,
    }
    if not toc_hits:
        result["toc_fallback_keyword_pages"] = fallback_pages[:10]
        if raw_chars_sampled < 200 and not fallback_pages:
            result["warning"] = "SCANNED_OR_NO_EXTRACTABLE_TEXT_PDF"
    return result


def search_pdf_pages(pdf_path: Path, pdf_id: str, query: str, max_hits: int = 10) -> dict[str, Any]:
    """
    Full-text regex search across all pages with PUA glyph sanitization and ReDoS guard.
    - Nested-quantifier ReDoS patterns or >256-char queries fall back safely to O(N) literal search.
    - Invalid regex syntax (e.g. 'VDD[3:0]' or '[unclosed') falls back safely to literal escaped search.
    - Multi-word plain queries returning 0 exact-phrase hits fall back to same-page ALL-terms matching.
    """
    match_mode = "regex"
    if _is_redos_risk(query):
        pat = re.compile(re.escape(query[:MAX_REGEX_QUERY_LEN]), re.I)
        match_mode = "literal_redos_guard_fallback"
    else:
        try:
            pat = re.compile(query, re.I)
        except re.error:
            pat = re.compile(re.escape(query), re.I)
            match_mode = "literal_escaped_fallback"

    hits: list[dict[str, Any]] = []
    page_texts: list[str] = []
    try:
        doc = _open_verified_pdf(pdf_path)
    except EncryptedPdfError as exc:
        return {
            "ok": False,
            "pdf_id": pdf_id,
            "query": query,
            "match_mode": match_mode,
            "total_pages": 0,
            "hit_count": 0,
            "hits": [],
            "warning": "ENCRYPTED_PASSWORD_REQUIRED_PDF",
            "error": str(exc),
        }
    with doc:
        total_pages = len(doc)
        for idx in range(total_pages):
            txt = sanitize_pdf_text(doc[idx].get_text())
            page_texts.append(txt)
            m = pat.search(txt)
            if m and len(hits) < max_hits:
                s = max(0, m.start() - 80)
                e = min(len(txt), m.end() + 180)
                hits.append({"page": idx + 1, "snippet": txt[s:e].strip()})

    # Multi-word plain-query fallback: match pages containing all whitespace-separated tokens
    if not hits and not re.search(r"[|()[\]^$*+?\\]", query):
        terms = [t.strip() for t in query.split() if t.strip()]
        if len(terms) >= 2:
            match_mode = "all_terms_fallback"
            low_terms = [t.lower() for t in terms]
            for idx, txt in enumerate(page_texts):
                low_txt = txt.lower()
                if all(t in low_txt for t in low_terms):
                    pos = low_txt.find(low_terms[0])
                    s = max(0, pos - 80)
                    e = min(len(txt), pos + 180)
                    hits.append({"page": idx + 1, "snippet": txt[s:e].strip()})
                    if len(hits) >= max_hits:
                        break

    return {
        "pdf_id": pdf_id,
        "query": query,
        "match_mode": match_mode,
        "total_pages": total_pages,
        "hit_count": len(hits),
        "hits": hits,
    }


def read_pdf_pages(pdf_path: Path, pdf_id: str, pages: list[int], max_chars_per_page: int = 4500) -> dict[str, Any]:
    """Read one or multiple pages in a single batched call with PUA/NBSP sanitization and explicit truncation flag."""
    out_pages: list[dict[str, Any]] = []
    try:
        doc = _open_verified_pdf(pdf_path)
    except EncryptedPdfError as exc:
        return {
            "ok": False,
            "pdf_id": pdf_id,
            "total_pages": 0,
            "pages": [],
            "warning": "ENCRYPTED_PASSWORD_REQUIRED_PDF",
            "error": str(exc),
        }
    with doc:
        total_pages = len(doc)
        for pg in pages:
            if 1 <= pg <= total_pages:
                txt = sanitize_pdf_text(doc[pg - 1].get_text())
                entry: dict[str, Any] = {"page": pg, "text": txt[:max_chars_per_page]}
                if len(txt) > max_chars_per_page:
                    entry["truncated"] = True
                    entry["total_chars"] = len(txt)
                out_pages.append(entry)
            else:
                out_pages.append({"page": pg, "error": f"Page {pg} out of range 1..{total_pages}"})
    return {"pdf_id": pdf_id, "total_pages": total_pages, "pages": out_pages}


def _norm_char_for_match(ch: str) -> str:
    return (
        ch.lower()
        .replace("µ", "u")
        .replace("μ", "u")
        .replace("’", "'")
        .replace("‘", "'")
        .replace("“", '"')
        .replace("”", '"')
    )


def extract_verbatim_from_page(pdf_path: Path, page: int, anchor: str) -> tuple[bool, str | None]:
    """Deterministically extract exact verbatim text from the real PDF page around `anchor`."""
    if not isinstance(page, int) or isinstance(page, bool) or not anchor or not anchor.strip():
        return False, None
    try:
        with _open_verified_pdf(pdf_path) as doc:
            if page < 1 or page > len(doc):
                return False, None
            raw_page_text = doc[page - 1].get_text()
    except (FileNotFoundError, ValueError):
        return False, None

    flat = sanitize_pdf_text(raw_page_text)
    anc = sanitize_pdf_text(anchor)
    if not anc:
        return False, None
    m = re.search(re.escape(anc), flat, re.I)
    if m:
        s, e = m.start(), m.end()
    else:
        # Space-insensitive + micro-normalized fallback for Chinese/wrapped lines
        chars: list[str] = []
        idx_map: list[int] = []
        for idx, ch in enumerate(flat):
            if not ch.isspace():
                chars.append(_norm_char_for_match(ch))
                idx_map.append(idx)
        needle = re.sub(r"\s+", "", _norm_char_for_match(anc))
        pos = "".join(chars).find(needle)
        if pos == -1:
            return False, None
        s = idx_map[pos]
        e = idx_map[min(len(idx_map) - 1, pos + len(needle) - 1)] + 1

    left = max(0, s - 60)
    right = min(len(flat), e + 150)
    return True, flat[left:right].strip()
