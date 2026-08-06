"""
章节标题 / 中英混排译文后处理。

解决：
1. 「4项实验」「5个局限性」等量词冗余
2. 保留英文术语时词间空格被吞（ContextScalingwith）
3. 「数字 + 英文标题」整段未命中术语表时的规范化
"""
from __future__ import annotations

import logging
import re

logger = logging.getLogger(__name__)

# 数字 + 常见章节英文 → 中文（整段归一）
_SECTION_EXACT = [
    (re.compile(r"^\s*(\d+)\s*Experiments?\s*$", re.I), r"\1 实验"),
    (re.compile(r"^\s*(\d+)\s*Limitations?\s*$", re.I), r"\1 局限性"),
    (re.compile(r"^\s*(\d+)\s*Conclusions?\s*$", re.I), r"\1 结论"),
    (re.compile(r"^\s*(\d+)\s*Introductions?\s*$", re.I), r"\1 引言"),
    (re.compile(r"^\s*(\d+)\s*References?\s*$", re.I), r"\1 参考文献"),
    (re.compile(r"^\s*(\d+)\s*Appendix\s*$", re.I), r"附录 \1"),
    (re.compile(r"^\s*(\d+)\s*Related\s+Works?\s*$", re.I), r"\1 相关工作"),
    (re.compile(r"^\s*(\d+)\s*Background\s*$", re.I), r"\1 背景"),
    (re.compile(r"^\s*(\d+)\s*Methodology\s*$", re.I), r"\1 方法"),
    (re.compile(r"^\s*(\d+)\s*Methods?\s*$", re.I), r"\1 方法"),
    (re.compile(r"^\s*(\d+)\s*Results?\s*$", re.I), r"\1 结果"),
    (re.compile(r"^\s*(\d+)\s*Discussion\s*$", re.I), r"\1 讨论"),
]

# 译文侧去掉「数字+项/个+章节词」中的量词
_MEASURE_FIXES = [
    (re.compile(r"(\d+)\s*项\s*(实验)"), r"\1 \2"),
    (re.compile(r"(\d+)\s*个\s*(局限性?)"), r"\1 \2"),
    (re.compile(r"(\d+)\s*个\s*(结论)"), r"\1 \2"),
    (re.compile(r"(\d+)\s*个\s*(附录)"), r"\1 \2"),
    (re.compile(r"第\s*(\d+)\s*项\s*(实验)"), r"第\1 \2"),
    (re.compile(r"第\s*(\d+)\s*个\s*(局限)"), r"第\1 \2"),
]

_LATIN_PHRASE_RE = re.compile(
    r"\b[A-Za-z][A-Za-z0-9.+/-]*(?:\s+[A-Za-z][A-Za-z0-9.+/-]*)+\b"
)
_COMPACT_LATIN_RE = re.compile(r"[A-Za-z][A-Za-z0-9.+/-]{3,}")


def normalize_section_heading(src: str, translated: str) -> str:
    """按原文形态规范化章节标题译文。"""
    if not translated:
        return translated
    src_n = re.sub(r"\s+", " ", (src or "").strip())
    out = translated
    for pat, repl in _SECTION_EXACT:
        if pat.match(src_n):
            fixed = pat.sub(repl, src_n)
            if fixed != out:
                logger.info("section heading normalize: %r -> %r", out[:60], fixed[:60])
            return fixed
    for pat, repl in _MEASURE_FIXES:
        new = pat.sub(repl, out)
        if new != out:
            logger.info("section measure fix: %r -> %r", out[:60], new[:60])
            out = new
    return out


def restore_latin_spaces(src: str, translated: str) -> str:
    """
    若原文有「多词英文短语」，而译文把空格挤掉，则按原文词序插回空格。
    例：Context Scaling with → 译文 ContextScalingwith
    """
    if not src or not translated:
        return translated
    words_all = re.findall(r"[A-Za-z][A-Za-z0-9.+/-]*", src)
    if len(words_all) < 2:
        return translated

    out = translated
    # 从长到短的滑动窗口，优先匹配最长粘连串
    candidates: list[tuple[str, str]] = []
    for length in range(len(words_all), 1, -1):
        for i in range(len(words_all) - length + 1):
            words = words_all[i : i + length]
            compact = "".join(words)
            spaced = " ".join(words)
            if len(compact) >= 6:
                candidates.append((compact, spaced))

    seen_compact: set[str] = set()
    for compact, spaced in candidates:
        key = compact.lower()
        if key in seen_compact:
            continue
        seen_compact.add(key)
        if re.search(re.escape(spaced), out, flags=re.I):
            continue
        m = re.search(re.escape(compact), out, flags=re.I)
        if m:
            out = out[: m.start()] + spaced + out[m.end() :]
            logger.info("latin spaces restored: %r", spaced[:60])
            continue
        # 允许原文词之间已有异常空隙的模糊匹配
        fuzzy = r"\s*".join(re.escape(w) for w in spaced.split())
        fm = re.search(fuzzy, out, flags=re.I)
        if not fm:
            continue
        glued = re.sub(r"\s+", "", fm.group(0))
        if glued.lower() == compact.lower() and fm.group(0) != spaced:
            out = out[: fm.start()] + spaced + out[fm.end() :]
            logger.info("latin spaces restored(fuzzy): %r", spaced[:60])
    return out


def fix_heading_translation(src: str, translated: str, *, is_title: bool = False) -> str:
    """标题优先；正文也做英文空格恢复与量词清理。"""
    if not translated:
        return translated
    out = translated
    out = normalize_section_heading(src, out)
    out = restore_latin_spaces(src, out)
    # 标题再跑一遍量词（防止先恢复空格后仍带「项」）
    if is_title:
        for pat, repl in _MEASURE_FIXES:
            out = pat.sub(repl, out)
    # 中英边界补空格：with噪声 → with 噪声
    out = re.sub(r"([A-Za-z0-9])([\u4e00-\u9fff])", r"\1 \2", out)
    out = re.sub(r"([\u4e00-\u9fff])([A-Za-z])", r"\1 \2", out)
    return out
