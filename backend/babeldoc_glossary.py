"""
BabelDOC 术语表解析与确定性替换。

优先走官方 glossary-files；对整段精确匹配（如 Abstract）再做确定性替换，
减少 HY-MT 把专有名词原样留下的概率。

同次任务内：相同原文复用同一译文，避免「一个译一个不译」。
"""
from __future__ import annotations

import csv
import logging
import os
import re
import threading
from pathlib import Path

logger = logging.getLogger(__name__)

BACKEND_DIR = Path(__file__).resolve().parent
BUILTIN_ACADEMIC_ZH = BACKEND_DIR / "glossaries" / "academic_zh.csv"

_WS_RE = re.compile(r"\s+")
_exact_map: dict[str, str] = {}
# 行内替换：较长术语优先；(pattern, target)
_inline_rules: list[tuple[re.Pattern[str], str]] = []
_loaded = False
_loaded_paths_key: str = ""

# 同任务：原文 → 已采纳译文（线程安全）
_job_cache_lock = threading.Lock()
_job_src_cache: dict[str, str] = {}

# 译文侧半英残留归一（LLM 偶发只译一半）；须先于短词「PricewaterhouseCoopers→普华永道」
_RESIDUE_NORMALIZE: list[tuple[re.Pattern[str], str]] = [
    (
        re.compile(r"PricewaterhouseCoopers\s*,\s*美国(?:公司)?", re.I),
        "普华永道美国公司",
    ),
    (
        re.compile(r"PricewaterhouseCoopers\s*,\s*U\.?\s*S\.?", re.I),
        "普华永道美国公司",
    ),
    (
        re.compile(r"普华永道\s*,\s*美国(?:公司)?"),
        "普华永道美国公司",
    ),
    (re.compile(r"PricewaterhouseCoopers", re.I), "普华永道"),
]


def _norm_key(text: str) -> str:
    return _WS_RE.sub(" ", (text or "").strip().lower())


def _load_csv_entries(path: Path) -> list[tuple[str, str]]:
    if not path.is_file():
        return []
    rows: list[tuple[str, str]] = []
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            src = (row.get("source") or "").strip()
            tgt = (row.get("target") or "").strip()
            if src and tgt:
                rows.append((src, tgt))
    return rows


def _safe_for_inline(src: str, tgt: str) -> bool:
    """避免把短词/同形词在正文里误替换（如 Figure→图）。"""
    if not src or not tgt:
        return False
    if src == tgt:
        return False
    # 多词短语或较长专名
    if " " in src or "-" in src:
        return True
    return len(src) >= 12


def resolve_glossary_files(
    *,
    lang_out: str = "zh-CN",
    extra: str | list[str] | None = None,
) -> list[str]:
    """返回逗号拼接用的 glossary 路径列表（内置 + 环境 + 额外）。"""
    paths: list[Path] = []
    use_builtin = os.environ.get("BABELDOC_BUILTIN_GLOSSARY", "1").strip() not in {
        "0",
        "false",
        "False",
        "no",
        "NO",
    }
    # 仅简体中文默认挂学术术语表；其他目标语可自备 CSV
    lo = (lang_out or "").lower().replace("_", "-")
    if use_builtin and lo in {"zh-cn", "zh", "zh-hans"} and BUILTIN_ACADEMIC_ZH.is_file():
        paths.append(BUILTIN_ACADEMIC_ZH)

    env_files = (os.environ.get("BABELDOC_GLOSSARY_FILES") or "").strip()
    chunks: list[str] = []
    if env_files:
        chunks.extend(p.strip() for p in env_files.split(",") if p.strip())
    if isinstance(extra, str) and extra.strip():
        chunks.extend(p.strip() for p in extra.split(",") if p.strip())
    elif isinstance(extra, list):
        chunks.extend(str(p).strip() for p in extra if str(p).strip())

    for c in chunks:
        p = Path(c)
        if p.is_file():
            paths.append(p.resolve())
        else:
            logger.warning("glossary file missing: %s", c)

    # 去重保序
    seen: set[str] = set()
    out: list[str] = []
    for p in paths:
        key = str(p)
        if key not in seen:
            seen.add(key)
            out.append(key)
    return out


def glossaries_setting_value(paths: list[str]) -> str | None:
    return ",".join(paths) if paths else None


def reload_exact_glossary(paths: list[str] | None = None) -> None:
    """加载整段精确替换 + 安全行内替换规则；路径+mtime 未变则跳过。"""
    global _exact_map, _inline_rules, _loaded, _loaded_paths_key
    files = paths or resolve_glossary_files()
    key = "|".join(
        f"{Path(p).resolve()}:{Path(p).stat().st_mtime_ns if Path(p).is_file() else 0}"
        for p in files
    )
    if _loaded and key == _loaded_paths_key:
        return
    m: dict[str, str] = {}
    pairs: list[tuple[str, str]] = []
    for fp in files:
        for src, tgt in _load_csv_entries(Path(fp)):
            m[_norm_key(src)] = tgt
            if _safe_for_inline(src, tgt):
                pairs.append((src, tgt))
    # 长词优先，避免短短语先吃掉长专名
    pairs.sort(key=lambda x: len(x[0]), reverse=True)
    rules: list[tuple[re.Pattern[str], str]] = []
    for src, tgt in pairs:
        pat = re.compile(rf"(?<![A-Za-z]){re.escape(src)}(?![A-Za-z])")
        rules.append((pat, tgt))
    _exact_map = m
    _inline_rules = rules
    _loaded = True
    _loaded_paths_key = key
    logger.info(
        "Loaded glossary: exact=%s inline=%s from %s file(s)",
        len(m),
        len(rules),
        len(files),
    )


def apply_exact_glossary(text: str) -> str | None:
    """若整段文本精确命中术语表，返回目标译文；否则 None。"""
    global _loaded
    if not _loaded:
        reload_exact_glossary()
    key = _norm_key(text)
    if not key:
        return None
    hit = _exact_map.get(key)
    return hit


def apply_inline_glossary(text: str) -> str:
    """对译文/原文中残留的安全术语做行内替换（FAST 模式不注入 LLM glossary 时用）。"""
    global _loaded
    if not _loaded:
        reload_exact_glossary()
    if not text:
        return text
    out = text
    # 先归一半译残留，再套术语表行内规则
    for pat, tgt in _RESIDUE_NORMALIZE:
        out = pat.sub(tgt, out)
    for pat, tgt in _inline_rules:
        out = pat.sub(tgt, out)
    return out


def clear_job_translation_cache() -> None:
    """每个 BabelDOC 任务开始时清空同文复用缓存。"""
    with _job_cache_lock:
        _job_src_cache.clear()


def _cjk_ratio(text: str) -> float:
    if not text:
        return 0.0
    cjk = sum(1 for c in text if "\u4e00" <= c <= "\u9fff")
    return cjk / max(len(text), 1)


def unify_same_source_translation(src: str, translated: str) -> str:
    """
    同一任务内，相同原文强制同一译文。
    若后到译文中文占比明显更高，则升级缓存（供后续段落使用）。
    """
    key = _norm_key(src)
    if not key or not (translated or "").strip():
        return translated
    with _job_cache_lock:
        prev = _job_src_cache.get(key)
        if prev is None:
            _job_src_cache[key] = translated
            return translated
        # 后到更好则升级，避免「先坏后好」把好译锁定出去；已写出段无法回改
        if _cjk_ratio(translated) > _cjk_ratio(prev) + 0.08:
            if prev.strip() != translated.strip():
                logger.info(
                    "same-source upgrade cache: %r -> %r",
                    prev[:60],
                    translated[:60],
                )
            _job_src_cache[key] = translated
            return translated
        if prev.strip() != translated.strip():
            logger.info(
                "same-source reuse: %r kept %r (discarded %r)",
                src[:50],
                prev[:50],
                translated[:50],
            )
        return prev


def should_auto_extract_glossary(
    *,
    page_count: int | None,
    pages_filter: str | None,
) -> bool:
    """
    BABELDOC_AUTO_GLOSSARY:
      0 / false → 关
      1 / true  → 开
      auto      → 长文开（默认）：页数 >= MIN 且未限页调试
    """
    raw = (os.environ.get("BABELDOC_AUTO_GLOSSARY") or "auto").strip().lower()
    if raw in {"0", "false", "no", "off"}:
        return False
    if raw in {"1", "true", "yes", "on"}:
        return True

    # auto
    if pages_filter:
        # 调试限页（如 1-2）默认不开，避免拖慢 format suite
        return False
    min_pages = int(os.environ.get("BABELDOC_AUTO_GLOSSARY_MIN_PAGES", "8"))
    return (page_count or 0) >= min_pages


def pdf_page_count(path: str | Path) -> int:
    try:
        import fitz

        doc = fitz.open(str(path))
        try:
            return len(doc)
        finally:
            doc.close()
    except Exception:  # noqa: BLE001
        logger.debug("pdf_page_count failed for %s", path, exc_info=True)
        return 0
