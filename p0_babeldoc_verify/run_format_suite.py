# -*- coding: utf-8 -*-
"""Format suite: translate diverse samples and emit PASS/FAIL checks."""
from __future__ import annotations

import os
import re
import sys
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent
REPO = ROOT.parent
BACKEND = REPO / "backend"
INPUT_DIR = ROOT / "input" / "format_suite"
OUT_DIR = ROOT / "output" / "format_suite"
PREVIEW_DIR = ROOT / "preview" / "format_suite"

sys.path.insert(0, str(BACKEND))

# Env required by product jobs
os.environ["PYTHONUTF8"] = "1"
os.environ["PYTHONUNBUFFERED"] = "1"
os.environ["PDF_TRANSLATOR"] = "babeldoc"
os.environ["PDF_BABELDOC_FALLBACK"] = "0"
os.environ["BABELDOC_PERSISTENT"] = "0"
os.environ["BABELDOC_QPS"] = "6"
os.environ["BABELDOC_POOL_WORKERS"] = "6"
os.environ.setdefault("HY_MT_BASE_URL", "http://192.168.0.201:19891")
# 限页调试默认不开自动抽术语（BABELDOC_AUTO_GLOSSARY=auto）
os.environ.setdefault("BABELDOC_AUTO_GLOSSARY", "auto")
os.environ.setdefault("BABELDOC_BUILTIN_GLOSSARY", "1")
# 测速默认走 FAST（短 prompt + 精确术语表）；质量对比可设 BABELDOC_FAST=0
os.environ.setdefault("BABELDOC_FAST", "1")

CJK_RE = re.compile(r"[\u4e00-\u9fff]")
WORD_TEMS_RE = re.compile(r"(?<![A-Za-z])tems(?![A-Za-z])")

SAMPLES = [
    {"name": "grep_harness.pdf", "type": "pdf", "pages": "1-2", "checks": "grep"},
    {
        "name": "attention_is_all_you_need.pdf",
        "type": "pdf",
        "pages": "1-2",
        "checks": "attention",
    },
    {"name": "yolov3.pdf", "type": "pdf", "pages": "1-2", "checks": "chart"},
    {"name": "chart_twocol.pdf", "type": "pdf", "pages": None, "checks": "chart"},
    {"name": "sample.docx", "type": "docx", "pages": None, "checks": "office"},
    {"name": "sample.xlsx", "type": "xlsx", "pages": None, "checks": "office"},
    {"name": "sample.pptx", "type": "pptx", "pages": None, "checks": "office"},
]


def norm_pdf_text(text: str) -> str:
    """PyMuPDF may insert \\x01 between words; normalize for assertions."""
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", text or "")


def has_english_phrase(text: str, phrase: str) -> bool:
    """True if phrase appears as contiguous English (allowing soft separators)."""
    t = norm_pdf_text(text)
    # allow optional whitespace / soft-hyphen junk between words
    parts = re.split(r"\s+", phrase.strip())
    if not parts:
        return False
    pat = r"\s*".join(re.escape(p) for p in parts)
    return bool(re.search(pat, t, flags=re.IGNORECASE))


def has_cjk_near_title(text: str) -> bool:
    """Title band roughly first ~400 chars should contain CJK for translated papers."""
    return has_cjk(norm_pdf_text(text)[:500])


def has_cjk(text: str) -> bool:
    return bool(CJK_RE.search(text or ""))


def count_drawings(pdf_path: Path, page_idx: int = 0) -> int:
    import fitz

    doc = fitz.open(pdf_path)
    try:
        if page_idx >= len(doc):
            return 0
        return len(doc[page_idx].get_drawings())
    finally:
        doc.close()


def page_text(pdf_path: Path, page_idx: int) -> str:
    import fitz

    doc = fitz.open(pdf_path)
    try:
        if page_idx >= len(doc):
            return ""
        return doc[page_idx].get_text("text") or ""
    finally:
        doc.close()


def pages_text(pdf_path: Path, n: int = 2) -> str:
    import fitz

    doc = fitz.open(pdf_path)
    try:
        parts = []
        for i in range(min(n, len(doc))):
            parts.append(doc[i].get_text("text") or "")
        return "\n".join(parts)
    finally:
        doc.close()


def save_preview(pdf_path: Path, out_png: Path, page_idx: int = 0) -> None:
    import fitz

    doc = fitz.open(pdf_path)
    try:
        if page_idx >= len(doc):
            return
        pix = doc[page_idx].get_pixmap(matrix=fitz.Matrix(1.5, 1.5), alpha=False)
        out_png.parent.mkdir(parents=True, exist_ok=True)
        pix.save(str(out_png))
    finally:
        doc.close()


def pdf_page_count(pdf_path: Path) -> int:
    import fitz

    doc = fitz.open(pdf_path)
    try:
        return len(doc)
    finally:
        doc.close()


def extract_office_text(path: Path) -> str:
    ext = path.suffix.lower()
    if ext == ".docx":
        from docx import Document

        d = Document(str(path))
        parts = [p.text for p in d.paragraphs]
        for t in d.tables:
            for row in t.rows:
                for cell in row.cells:
                    parts.append(cell.text)
        return "\n".join(parts)
    if ext == ".xlsx":
        from openpyxl import load_workbook

        wb = load_workbook(str(path), data_only=True)
        parts = []
        for ws in wb.worksheets:
            for row in ws.iter_rows(values_only=True):
                for v in row:
                    if v is not None:
                        parts.append(str(v))
        return "\n".join(parts)
    if ext == ".pptx":
        from pptx import Presentation

        prs = Presentation(str(path))
        parts = []
        for slide in prs.slides:
            for shape in slide.shapes:
                if hasattr(shape, "text"):
                    parts.append(shape.text)
        return "\n".join(parts)
    return ""


def translate_one(src: Path, out: Path, pages: str | None) -> tuple[float, Exception | None]:
    from file_handler import translate_file
    from translator import translate

    if pages:
        os.environ["BABELDOC_PAGES"] = pages
    else:
        os.environ.pop("BABELDOC_PAGES", None)

    t0 = time.time()
    err = None
    try:
        translate_file(
            src_path=str(src),
            out_path=str(out),
            src_lang="en",
            tgt_lang="zh",
            translate_fn=translate,
            progress_cb=None,
            cancel_check=None,
        )
    except Exception as e:
        err = e
        traceback.print_exc()
    elapsed = time.time() - t0
    return elapsed, err


def check_pdf(sample: dict, src: Path, out: Path, err: Exception | None) -> tuple[str, list[str]]:
    notes: list[str] = []
    fails: list[str] = []

    if err is not None:
        fails.append(f"exception: {type(err).__name__}: {err}")
        return "FAIL", fails

    if not out.exists():
        fails.append("output missing")
        return "FAIL", fails

    size = out.stat().st_size
    notes.append(f"out={size}B")
    if size <= 10_000:
        fails.append(f"output too small ({size}B)")

    # preview + drawings
    preview = PREVIEW_DIR / f"{src.stem}_page1.png"
    try:
        save_preview(out, preview, 0)
        notes.append(f"preview={preview.name}")
    except Exception as e:
        fails.append(f"preview failed: {e}")

    in_draw = count_drawings(src, 0)
    out_draw = count_drawings(out, 0)
    notes.append(f"drawings in/out={in_draw}/{out_draw}")

    p1 = page_text(out, 0)
    top = " ".join(norm_pdf_text(p1).split())[:180]
    notes.append(f"top='{top}'")

    if not has_cjk(p1):
        fails.append("page1 no CJK")

    checks = sample.get("checks")
    if checks in {"chart", "attention"} or src.stem in {
        "chart_twocol",
        "yolov3",
        "attention_is_all_you_need",
    }:
        if in_draw >= 5 and out_draw == 0:
            fails.append(f"figures lost (in_draw={in_draw}, out_draw=0)")

    if checks == "attention" or src.stem == "attention_is_all_you_need":
        first2 = pages_text(out, 2)
        # 1) 主标题应已译为中文（不得整句保留英文）
        if has_english_phrase(p1, "Attention Is All You Need"):
            fails.append('main title still English: "Attention Is All You Need"')
        if not has_cjk_near_title(p1):
            fails.append("title band missing CJK")
        # 2) 常见未译漏项
        forbidden = [
            ("Abstract", 'heading "Abstract" left untranslated (expect 摘要)'),
            ("Google Brain", '"Google Brain" left untranslated'),
            ("Extended Neural GPU", '"Extended Neural GPU" left untranslated'),
        ]
        # Abstract as standalone heading: require no lone Abstract word near top,
        # but body may cite it — check page1 top half / first 1500 chars strictly
        top_band = norm_pdf_text(p1)[:1500]
        if re.search(r"(?m)^\s*Abstract\s*$", top_band) or re.search(
            r"(?<![A-Za-z])Abstract(?![A-Za-z])", top_band
        ):
            # allow if 摘要 also present nearby (some dual remnants) — still fail if Abstract remains
            fails.append(forbidden[0][1])
        rest = norm_pdf_text(first2)
        if has_english_phrase(rest, "Google Brain"):
            fails.append(forbidden[1][1])
        if has_english_phrase(rest, "Extended Neural GPU"):
            fails.append(forbidden[2][1])
        # positive: 摘要 + 术语表主标题译名
        norm_p1 = norm_pdf_text(p1)
        if "摘要" not in norm_p1:
            fails.append('missing Chinese heading "摘要"')
        if "注意力就是你所需的一切" in norm_p1 or "注意力即你所需" in norm_p1:
            notes.append("glossary_title=hit")
        if "谷歌大脑" in norm_p1:
            notes.append("glossary_affil=hit")
        if "摘要" in norm_p1 and not fails:
            notes.append("attention_correctness=ok_candidates")

    if checks == "grep" or src.stem == "grep_harness":
        if not has_cjk(p1):
            fails.append("grep title/CJK missing on page1")
        first2 = pages_text(out, 2)
        if WORD_TEMS_RE.search(first2):
            fails.append('standalone word "tems" found on first 2 pages')
        in_p1 = page_text(src, 0)
        candidates = re.findall(r"\b([A-Z][a-z]+(?:\s+[A-Z][a-z]+)+)\b", in_p1)
        top_in = in_p1[:800]
        kept = 0
        for name in candidates[:8]:
            surname = name.split()[-1]
            if len(surname) >= 3 and surname in first2:
                kept += 1
        if kept == 0:
            latin_words = re.findall(r"\b[A-Z][a-z]{2,}\b", top_in)
            stop = {
                "The",
                "This",
                "Abstract",
                "Introduction",
                "Figure",
                "Table",
                "And",
                "For",
                "With",
                "From",
                "That",
                "Are",
                "Our",
                "We",
            }
            surnames = [w for w in latin_words if w not in stop][:12]
            for s in surnames:
                if s in first2:
                    kept += 1
        if kept == 0:
            fails.append("author names not detected as preserved")
        else:
            notes.append(f"authors_kept~{kept}")

    return ("PASS" if not fails else "FAIL"), notes + (
        [f"FAIL:{f}" for f in fails] if fails else []
    )


def check_office(src: Path, out: Path, err: Exception | None) -> tuple[str, list[str]]:
    notes: list[str] = []
    fails: list[str] = []
    if err is not None:
        fails.append(f"exception: {type(err).__name__}: {err}")
        return "FAIL", fails
    if not out.exists():
        fails.append("output missing")
        return "FAIL", fails
    size = out.stat().st_size
    notes.append(f"out={size}B")
    try:
        text = extract_office_text(out)
        notes.append(f"text_len={len(text)} top='{' '.join(text.split())[:120]}'")
        if not has_cjk(text):
            fails.append("no CJK in output")
    except Exception as e:
        fails.append(f"open/extract failed: {e}")
    return ("PASS" if not fails else "FAIL"), notes + ([f"FAIL:{f}" for f in fails] if fails else [])


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    PREVIEW_DIR.mkdir(parents=True, exist_ok=True)

    only = (os.environ.get("FORMAT_SUITE_ONLY") or "").strip().lower()
    samples = SAMPLES
    if only:
        samples = [
            s
            for s in SAMPLES
            if only in s["name"].lower() or only == (s.get("checks") or "")
        ]
        if not samples:
            print(f"FORMAT_SUITE_ONLY={only!r} matched no samples")
            return 2

    results = []
    print("=" * 72)
    print("FORMAT SUITE")
    print(f"input={INPUT_DIR}")
    print(f"output={OUT_DIR}")
    if only:
        print(f"filter={only}")
    print("=" * 72)

    for sample in samples:
        name = sample["name"]
        src = INPUT_DIR / name
        print(f"\n--- {name} ---")
        if not src.exists():
            results.append({
                "name": name,
                "type": sample["type"],
                "result": "FAIL",
                "seconds": 0.0,
                "notes": "input missing",
            })
            print("SKIP/FAIL: input missing")
            continue

        stem = src.stem
        ext = src.suffix
        out = OUT_DIR / f"{stem}.zh{ext}"

        pages = sample["pages"]
        if sample["type"] == "pdf" and pages is None:
            # short/custom: all pages
            pages = None
        elif sample["type"] == "pdf" and pages:
            # only set 1-2 for long papers
            n = pdf_page_count(src)
            if n <= 2:
                pages = None
            notes_pages = pages or "ALL"
        else:
            notes_pages = "N/A"

        if sample["type"] == "pdf":
            print(f"pages={pages or 'ALL'} (doc has {pdf_page_count(src)})")
        else:
            print("pages=full")

        elapsed, err = translate_one(src, out, pages if sample["type"] == "pdf" else None)
        print(f"elapsed={elapsed:.1f}s err={err}")

        if sample["type"] == "pdf":
            result, notes = check_pdf(sample, src, out, err)
        else:
            result, notes = check_office(src, out, err)

        note_str = "; ".join(notes)
        print(f"RESULT={result} | {note_str}")
        results.append({
            "name": name,
            "type": sample["type"],
            "result": result,
            "seconds": round(elapsed, 1),
            "notes": note_str,
        })

    print("\n" + "=" * 72)
    print("| Sample | Type | Result | Seconds | Notes |")
    print("|---|---|---|---|---|")
    for r in results:
        notes = r["notes"].replace("|", "/")
        print(f"| {r['name']} | {r['type']} | {r['result']} | {r['seconds']} | {notes} |")

    passed = sum(1 for r in results if r["result"] == "PASS")
    failed = sum(1 for r in results if r["result"] == "FAIL")
    overall = "PASS" if failed == 0 and passed > 0 else "FAIL"
    print(f"\nOVERALL: {overall} ({passed} PASS / {failed} FAIL / {len(results)} total)")
    print("=" * 72)

    # Also write markdown report
    report = ROOT / "output" / "format_suite" / "REPORT.md"
    lines = [
        "# Format Suite Report",
        "",
        f"Overall: **{overall}** ({passed} PASS / {failed} FAIL / {len(results)} total)",
        "",
        "| Sample | Type | Result | Seconds | Notes |",
        "|---|---|---|---|---|",
    ]
    for r in results:
        notes = r["notes"].replace("|", "/")
        lines.append(f"| {r['name']} | {r['type']} | {r['result']} | {r['seconds']} | {notes} |")
    report.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Wrote {report}")
    return 0 if overall == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
