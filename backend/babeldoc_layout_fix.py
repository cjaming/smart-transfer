"""
BabelDOC 版面后处理：缓解标题换行丢失、作者多栏被合并、标题尾部残字等问题。

BabelDOC 官方已知限制：
- Lines are not supported（段落内硬换行不保留）
- Author/reference sections get merged into one paragraph

思路：
1. 标题类段落：按原始 pdf_line 拆成多个段落，避免译后整段重排成一行
2. 疑似多栏（作者信息等）：按行内 X 方向间隙推断栏中心，再把各行字符投影到栏
3. 同行短碎片合并/丢弃：版面框切短时（如 Systems → 残留 tems）会变成独立短段，
   且常低于 min_text_length 被直通保留；合并回左侧同行段，或丢弃标题旁残片。
   注意：不要用白色底框盖标题，否则译后标题会被盖住只剩残符。
"""
from __future__ import annotations

import logging
import random
import re
import statistics
from collections import Counter

logger = logging.getLogger(__name__)

BASE58_ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"

TITLE_LABELS = {
    "title",
    "doc_title",
    "paragraph_title",
    "title_hybrid",
    "chart_title",
    "table_title",
}

_LATIN_ORPHAN_RE = re.compile(r"^[A-Za-z][A-Za-z''\-]*$")


def _new_debug_id(length: int = 5) -> str:
    return "".join(random.choice(BASE58_ALPHABET) for _ in range(length))


def _paragraph_lines(paragraph):
    lines = []
    for composition in paragraph.pdf_paragraph_composition or []:
        if composition.pdf_line and composition.pdf_line.pdf_character:
            lines.append(composition.pdf_line)
    return lines


def _char_text(ch) -> str:
    return getattr(ch, "char_unicode", None) or ""


def _is_whitespace_char(ch) -> bool:
    t = _char_text(ch)
    return (not t) or t.isspace()


def _char_center_x(ch) -> float:
    box = ch.visual_bbox.box
    return (box.x + box.x2) / 2.0


def _para_text(paragraph) -> str:
    return (paragraph.unicode or "").strip()


def _is_latin_orphan_text(text: str) -> bool:
    """极短拉丁碎片，如标题被切出的 'tems'（避免误伤正常短词）。"""
    t = (text or "").strip()
    if not t or len(t) > 6:
        return False
    if any(c.isspace() for c in t):
        return False
    return bool(_LATIN_ORPHAN_RE.match(t))


def _same_baseline(a, b, tol_ratio: float = 0.45) -> bool:
    if not a.box or not b.box:
        return False
    ah = max(a.box.y2 - a.box.y, 1.0)
    bh = max(b.box.y2 - b.box.y, 1.0)
    am = (a.box.y + a.box.y2) / 2.0
    bm = (b.box.y + b.box.y2) / 2.0
    return abs(am - bm) <= tol_ratio * min(ah, bh)


def _merge_paragraph_chars_into(left, right, finder) -> bool:
    """Append right paragraph's line characters into left (same-line orphan merge)."""
    from babeldoc.format.pdf.document_il import PdfLine
    from babeldoc.format.pdf.document_il import PdfParagraphComposition

    left_lines = _paragraph_lines(left)
    right_lines = _paragraph_lines(right)
    if not right_lines:
        return False

    right_chars = []
    for line in right_lines:
        right_chars.extend(line.pdf_character or [])
    if not right_chars:
        return False

    if left_lines:
        target = left_lines[-1]
        merged = list(target.pdf_character or []) + right_chars
        merged.sort(key=lambda c: c.visual_bbox.box.x)
        target.pdf_character = merged
        finder.update_line_data(target)
    else:
        new_line = PdfLine(
            pdf_character=sorted(right_chars, key=lambda c: c.visual_bbox.box.x)
        )
        finder.update_line_data(new_line)
        left.pdf_paragraph_composition = [PdfParagraphComposition(pdf_line=new_line)]

    if left.box and right.box:
        left.box.x = min(left.box.x, right.box.x)
        left.box.y = min(left.box.y, right.box.y)
        left.box.x2 = max(left.box.x2, right.box.x2)
        left.box.y2 = max(left.box.y2, right.box.y2)

    finder.update_paragraph_data(left, update_unicode=True)
    return True


def _merge_same_line_orphans(page, finder) -> int:
    """Merge short same-line Latin fragments into the left neighbor paragraph.

    Typical failure: DocLayout title box ends mid-word (Systems → leftover 'tems'),
    orphan length < min_text_length → passthrough → visible English tail.
    """
    paragraphs = list(page.pdf_paragraph or [])
    if len(paragraphs) < 2:
        return 0

    indexed = list(enumerate(paragraphs))
    indexed.sort(
        key=lambda it: (
            -round(((it[1].box.y + it[1].box.y2) / 2.0) if it[1].box else 0, 1),
            (it[1].box.x if it[1].box else 0),
        )
    )

    absorb_into: dict[int, int] = {}
    for i, (idx_r, right) in enumerate(indexed):
        if idx_r in absorb_into:
            continue
        text_r = _para_text(right)
        if not _is_latin_orphan_text(text_r):
            continue
        if not right.box:
            continue

        best = None
        best_gap = None
        for idx_l, left in indexed[:i]:
            if idx_l in absorb_into or idx_l in absorb_into.values():
                continue
            if not left.box or not _same_baseline(left, right):
                continue
            if left.box.x >= right.box.x:
                continue
            gap = right.box.x - left.box.x2
            label_l = (left.layout_label or "").lower()
            max_gap = 55.0 if label_l in TITLE_LABELS else 22.0
            if gap < -5 or gap > max_gap:
                continue
            if best is None or gap < best_gap:
                best = idx_l
                best_gap = gap

        if best is not None:
            absorb_into[idx_r] = best

    if not absorb_into:
        return 0

    merged_count = 0
    drop: set[int] = set()
    for orphan_idx, host_idx in absorb_into.items():
        while host_idx in absorb_into:
            host_idx = absorb_into[host_idx]
        if orphan_idx == host_idx or orphan_idx in drop:
            continue
        host = paragraphs[host_idx]
        orphan = paragraphs[orphan_idx]
        if _merge_paragraph_chars_into(host, orphan, finder):
            drop.add(orphan_idx)
            merged_count += 1
            logger.info(
                "layout fix: merged orphan %r into %r",
                _para_text(orphan)[:40],
                _para_text(host)[:60],
            )

    if drop:
        page.pdf_paragraph = [p for i, p in enumerate(paragraphs) if i not in drop]
    return merged_count


def _drop_title_adjacent_orphans(page) -> int:
    """移除紧挨标题右侧的极短拉丁残片（不画白底，避免盖住译后标题）。

    残片不进入 render units 即不会出现在 mono PDF 中。
    """
    paragraphs = list(page.pdf_paragraph or [])
    if not paragraphs:
        return 0

    drop: set[int] = set()
    for i, orphan in enumerate(paragraphs):
        text = _para_text(orphan)
        if not _is_latin_orphan_text(text) or not orphan.box:
            continue
        beside_title = False
        for j, left in enumerate(paragraphs):
            if i == j or not left.box:
                continue
            label = (left.layout_label or "").lower()
            if label not in TITLE_LABELS:
                continue
            if not _same_baseline(left, orphan):
                continue
            if left.box.x >= orphan.box.x:
                continue
            gap = orphan.box.x - left.box.x2
            if -2 <= gap <= 60:
                beside_title = True
                break
        if beside_title:
            drop.add(i)
            logger.info("layout fix: dropped title-adjacent orphan %r", text)

    if drop:
        page.pdf_paragraph = [p for i, p in enumerate(paragraphs) if i not in drop]
    return len(drop)


def _split_title_paragraph_by_lines(paragraph, finder):
    from babeldoc.format.pdf.document_il import PdfParagraph
    from babeldoc.format.pdf.document_il import PdfParagraphComposition

    label = (paragraph.layout_label or "").lower()
    if label not in TITLE_LABELS:
        return None

    lines = _paragraph_lines(paragraph)
    if len(lines) < 2:
        return None

    new_paras = []
    for line in lines:
        para = PdfParagraph(
            pdf_paragraph_composition=[PdfParagraphComposition(pdf_line=line)],
            layout_id=paragraph.layout_id,
            debug_id=_new_debug_id(),
            layout_label=paragraph.layout_label,
            unicode="",
            xobj_id=paragraph.xobj_id,
        )
        finder.update_paragraph_data(para, update_unicode=True)
        new_paras.append(para)
    return new_paras


def _cluster_line_chars_by_gap(chars, min_gap: float, *, ignore_whitespace: bool = True):
    if not chars:
        return []
    usable = [c for c in chars if not (ignore_whitespace and _is_whitespace_char(c))]
    if not usable:
        return []
    ordered = sorted(usable, key=lambda c: c.visual_bbox.box.x)
    segments = [[ordered[0]]]
    for prev, ch in zip(ordered, ordered[1:], strict=False):
        gap = ch.visual_bbox.box.x - prev.visual_bbox.box.x2
        if gap >= min_gap:
            segments.append([ch])
        else:
            segments[-1].append(ch)
    return segments


def _segment_center(seg) -> float:
    xs = [_char_center_x(c) for c in seg]
    return statistics.median(xs)


def _infer_column_centers(line_segments: list[list], n_col: int) -> list[float] | None:
    per_col: list[list[float]] = [[] for _ in range(n_col)]
    for segs in line_segments:
        if len(segs) != n_col:
            continue
        ordered = sorted(segs, key=_segment_center)
        for i, seg in enumerate(ordered):
            per_col[i].append(_segment_center(seg))
    if any(not vals for vals in per_col):
        return None
    return [statistics.median(vals) for vals in per_col]


def _assign_chars_to_columns(chars, centers: list[float]) -> list[list]:
    buckets: list[list] = [[] for _ in centers]
    for ch in chars:
        if _is_whitespace_char(ch):
            continue
        cx = _char_center_x(ch)
        best = min(range(len(centers)), key=lambda i: abs(cx - centers[i]))
        buckets[best].append(ch)
    for bucket in buckets:
        bucket.sort(key=lambda c: c.visual_bbox.box.x)
    return buckets


def _looks_multicolumn_candidate(paragraph, n_col: int) -> bool:
    if n_col < 2:
        return False
    label = (paragraph.layout_label or "").lower()
    text = paragraph.unicode or ""
    if "author" in label:
        return True
    if text.count("@") >= 2:
        return True
    if paragraph.box and (paragraph.box.x2 - paragraph.box.x) > 300 and n_col >= 2:
        return True
    return False


def _split_paragraph_into_columns(paragraph, finder, min_gap: float = 18.0):
    from babeldoc.format.pdf.document_il import PdfLine
    from babeldoc.format.pdf.document_il import PdfParagraph
    from babeldoc.format.pdf.document_il import PdfParagraphComposition

    lines = _paragraph_lines(paragraph)
    if len(lines) < 1:
        return None

    line_segments = [
        _cluster_line_chars_by_gap(
            line.pdf_character, min_gap=min_gap, ignore_whitespace=True
        )
        for line in lines
    ]

    counts = [len(s) for s in line_segments if s]
    if not counts:
        return None
    n_col, freq = Counter(counts).most_common(1)[0]
    if n_col < 2 or freq < max(1, int(len(counts) * 0.5)):
        return None
    if not _looks_multicolumn_candidate(paragraph, n_col):
        return None

    centers = _infer_column_centers(line_segments, n_col)
    if not centers:
        for segs in line_segments:
            if len(segs) == n_col:
                centers = [_segment_center(s) for s in sorted(segs, key=_segment_center)]
                break
    if not centers or len(centers) != n_col:
        return None

    cells: list[list] = []
    for line in lines:
        buckets = _assign_chars_to_columns(line.pdf_character or [], centers)
        for bucket in buckets:
            if bucket:
                cells.append(bucket)

    new_paras = []
    for chars in cells:
        new_line = PdfLine(pdf_character=chars)
        finder.update_line_data(new_line)
        para = PdfParagraph(
            pdf_paragraph_composition=[PdfParagraphComposition(pdf_line=new_line)],
            layout_id=paragraph.layout_id,
            debug_id=_new_debug_id(),
            layout_label=paragraph.layout_label,
            unicode="",
            xobj_id=paragraph.xobj_id,
        )
        finder.update_paragraph_data(para, update_unicode=True)
        new_paras.append(para)

    if len(new_paras) < 2:
        return None
    return new_paras


def apply_layout_fixes(document, finder) -> None:
    """Run after ParagraphFinder.process."""
    title_splits = 0
    column_splits = 0
    orphan_merges = 0
    orphan_drops = 0

    for page in document.page or []:
        paragraphs = list(page.pdf_paragraph or [])
        if not paragraphs:
            continue

        rebuilt = []
        for para in paragraphs:
            title_parts = _split_title_paragraph_by_lines(para, finder)
            if title_parts:
                rebuilt.extend(title_parts)
                title_splits += len(title_parts) - 1
                continue

            col_parts = _split_paragraph_into_columns(para, finder)
            if col_parts:
                rebuilt.extend(col_parts)
                column_splits += len(col_parts) - 1
                continue

            rebuilt.append(para)

        page.pdf_paragraph = rebuilt
        orphan_merges += _merge_same_line_orphans(page, finder)
        # 勿再画白色标题底：会盖住译后标题（只剩 ? 等残符）
        orphan_drops += _drop_title_adjacent_orphans(page)

        try:
            finder.fix_overlapping_paragraphs(page)
        except Exception:  # noqa: BLE001
            logger.debug("fix_overlapping_paragraphs skipped", exc_info=True)

    if title_splits or column_splits or orphan_merges or orphan_drops:
        logger.info(
            "layout fix: title_line_splits=%s column_splits=%s "
            "orphan_merges=%s orphan_drops=%s",
            title_splits,
            column_splits,
            orphan_merges,
            orphan_drops,
        )


def install_layout_fixes() -> None:
    """Monkeypatch ParagraphFinder.process to append layout fixes."""
    from babeldoc.format.pdf.document_il.midend.paragraph_finder import ParagraphFinder

    if getattr(ParagraphFinder.process, "_ulang_layout_fix", False):
        return

    original = ParagraphFinder.process

    def patched(self, document):
        original(self, document)
        try:
            apply_layout_fixes(document, self)
        except Exception:  # noqa: BLE001
            logger.exception("BabelDOC layout fix failed; continuing without it")

    patched._ulang_layout_fix = True  # type: ignore[attr-defined]
    ParagraphFinder.process = patched  # type: ignore[method-assign]
    logger.info(
        "Installed BabelDOC layout fixes "
        "(title lines + author columns + orphan merge)"
    )
