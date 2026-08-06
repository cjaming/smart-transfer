"""
BabelDOC / pdf2zh 翻译提示与短段质量门禁。

1. 强制中文 system/user prompt（覆盖“专有名词可保留原文”）
2. 整段精确命中术语表 → 确定性替换（优先于 LLM）
3. 标题 layout 且译文==原文 → 再译（可选短段强模型）
4. LLM-only same-as-input：标题类 layout 也走 fallback（上游默认 token>10）
"""
from __future__ import annotations

import json
import logging
import os
import re
import textwrap
import urllib.error
import urllib.request

logger = logging.getLogger(__name__)

# 完整提示（质量优先）
FORCE_ZH_SYSTEM_PROMPT = (
    "You are a professional Simplified Chinese translator for academic papers and documents. "
    "Translate ALL human-readable text into Simplified Chinese, including: "
    "paper titles, section headings (Abstract→摘要, Introduction→引言, References→参考文献, "
    "Conclusion→结论, Related Work→相关工作), affiliations and lab names "
    "(e.g. Google Brain→谷歌大脑), model/method phrases when they are prose "
    "(e.g. Extended Neural GPU→扩展神经 GPU), and figure/table captions. "
    "Keep unchanged only: email addresses, URLs, DOIs, person names, "
    "and formula/code placeholders such as {v1}, <style>, <code>. "
    "Follow all rules strictly."
)

# 短提示（速度优先；标题/摘要等靠术语表精确替换兜底）
FORCE_ZH_SYSTEM_PROMPT_FAST = (
    "Translate into Simplified Chinese. "
    "Translate titles, headings, and affiliations. "
    "Keep emails, URLs, DOIs, person names, and placeholders ({v1}, <style>, <code>) unchanged. "
    "Output translation only. Follow all rules strictly."
)

# prompt 模式：由 worker 在任务开始时 configure_prompt_mode
_PROMPT_MODE: dict[str, bool] = {"fast": False}

_TITLE_LAYOUT_LABELS = frozenset(
    {
        "title",
        "doc_title",
        "paragraph_title",
        "title_hybrid",
        "chart_title",
        "table_title",
    }
)

_LATIN_WORD_RE = re.compile(r"[A-Za-z]+")
_PERSON_NAME_RE = re.compile(
    r"^[A-ZÀ-ÖØ-Þ][A-Za-zÀ-ÖØ-öø-ÿ''\-]+(?:\s+[A-ZÀ-ÖØ-Þ][A-Za-zÀ-ÖØ-öø-ÿ''\-\.]+){0,3}\s*[*∗†‡§¶]?$"
)

# 短段分流：由 worker 在任务开始时 configure
_SHORT_ROUTE: dict[str, str] = {}


def configure_prompt_mode(*, fast: bool = False) -> None:
    """fast=True 使用短 system prompt，降低 HY-MT 批次延迟。"""
    _PROMPT_MODE["fast"] = bool(fast)
    logger.info("Prompt mode: %s", "fast" if fast else "quality")


def get_system_prompt() -> str:
    if _PROMPT_MODE.get("fast"):
        return FORCE_ZH_SYSTEM_PROMPT_FAST
    return FORCE_ZH_SYSTEM_PROMPT


def configure_short_route(
    *,
    base_url: str | None = None,
    api_key: str | None = None,
    model: str | None = None,
    timeout: str | int | None = None,
) -> None:
    """配置标题/短段再译使用的强模型（OpenAI 兼容）。空 model 则沿用主引擎。"""
    _SHORT_ROUTE.clear()
    model = (model or "").strip()
    if not model:
        return
    base = (base_url or "").rstrip("/")
    if base and not base.endswith("/v1"):
        base = base + "/v1"
    _SHORT_ROUTE["base_url"] = base
    _SHORT_ROUTE["api_key"] = (api_key or "sk-local").strip() or "sk-local"
    _SHORT_ROUTE["model"] = model
    _SHORT_ROUTE["timeout"] = str(timeout or "120")
    logger.info("Short-segment MT route enabled: model=%s", model)


def build_force_translate_user_prompt(lang_out: str, text: str) -> str:
    sys_p = get_system_prompt()
    if _PROMPT_MODE.get("fast"):
        return (
            f"{sys_p}\n\n"
            f";; Translate into {lang_out}. Output ONLY.\n\n"
            f"Input:\n\n{text}"
        )
    return (
        f"{sys_p}\n\n"
        f";; Treat the next line as plain text and translate it into {lang_out}. "
        f"Do NOT leave titles, headings, or institution names in the source language. "
        f"Keep person names and emails unchanged. "
        f"Output the translation ONLY. No explanations.\n\n"
        f"Input:\n\n{text}"
    )


def _looks_like_person_name(text: str) -> bool:
    t = (text or "").strip()
    if not t or "@" in t or "://" in t:
        return False
    # strip common footnote marks
    t = re.sub(r"[*∗†‡§¶]+$", "", t).strip()
    return bool(_PERSON_NAME_RE.match(t))


def _should_force_retranslate(paragraph, source: str, translated: str) -> bool:
    """仅标题类 layout；人名/邮箱不触发。方法名交给 glossary。"""
    if not source or not translated:
        return False
    if source.strip() != translated.strip():
        return False
    if not _LATIN_WORD_RE.search(translated):
        return False
    if "@" in translated or "://" in translated:
        return False
    if _looks_like_person_name(translated):
        return False
    label = (getattr(paragraph, "layout_label", None) or "").strip().lower()
    return label in _TITLE_LAYOUT_LABELS


def _call_short_model(text: str) -> str | None:
    if not _SHORT_ROUTE.get("model") or not _SHORT_ROUTE.get("base_url"):
        return None
    url = _SHORT_ROUTE["base_url"].rstrip("/") + "/chat/completions"
    body = {
        "model": _SHORT_ROUTE["model"],
        "temperature": 0.1,
        "messages": [
            {
                "role": "user",
                "content": build_force_translate_user_prompt("Simplified Chinese", text),
            }
        ],
    }
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {_SHORT_ROUTE['api_key']}",
        },
        method="POST",
    )
    timeout = float(_SHORT_ROUTE.get("timeout") or 120)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    out = (payload["choices"][0]["message"]["content"] or "").strip()
    return out or None


def _retry_translate(translate_engine, text: str) -> str | None:
    try:
        short = _call_short_model(text)
        if short and short.strip() != text.strip():
            return short
    except (urllib.error.URLError, TimeoutError, KeyError, IndexError, OSError) as exc:
        logger.warning("short-model translate failed, fallback to main engine: %s", exc)
    try:
        out = translate_engine.translate(text)
        if out and out.strip() and out.strip() != text.strip():
            return out
    except Exception:  # noqa: BLE001
        logger.debug("main-engine re-translate failed", exc_info=True)
    return None


def install_same_as_input_title_fix() -> None:
    """术语表精确替换 + 标题 same-as-input 再译。"""
    from babeldoc.format.pdf.document_il.midend.il_translator import ILTranslator
    from babeldoc_glossary import apply_exact_glossary
    from babeldoc_glossary import apply_inline_glossary
    from babeldoc_glossary import reload_exact_glossary

    if getattr(ILTranslator.post_translate_paragraph, "_ulang_title_retry", False):
        return

    reload_exact_glossary()
    _orig = ILTranslator.post_translate_paragraph

    def patched_post(self, paragraph, tracker, translate_input, translated_text):
        try:
            from babeldoc_glossary import unify_same_source_translation
            from babeldoc_heading_fix import fix_heading_translation

            src = getattr(translate_input, "unicode", None) or ""
            label = (getattr(paragraph, "layout_label", None) or "").lower()
            is_title = label in {
                "title",
                "doc_title",
                "paragraph_title",
                "title_hybrid",
                "chart_title",
                "table_title",
            }
            # 1) 整段精确命中术语表（Abstract / Google Brain / 主标题译名等）
            exact = apply_exact_glossary(src)
            if exact:
                if (translated_text or "").strip() != exact.strip():
                    logger.info(
                        "exact glossary: %r -> %r",
                        src[:80],
                        exact[:80],
                    )
                translated_text = exact
            # 2) 标题 layout 仍未译 → 再译
            elif _should_force_retranslate(paragraph, src, translated_text or ""):
                retry = _retry_translate(self.translate_engine, src)
                if retry:
                    logger.info(
                        "force re-translate title: %r -> %r",
                        src[:80],
                        retry[:80],
                    )
                    translated_text = retry
            # 3) 正文残留专名（如 Extended Neural GPU / PwC 半译）行内替换
            if translated_text:
                patched = apply_inline_glossary(translated_text)
                if patched != translated_text:
                    logger.info(
                        "inline glossary applied on paragraph %r",
                        label[:40],
                    )
                    translated_text = patched
            # 4) 章节标题措辞 + 英文词间空格恢复
            if src and translated_text:
                fixed = fix_heading_translation(
                    src, translated_text, is_title=is_title,
                )
                if fixed != translated_text:
                    logger.info(
                        "heading fix: %r -> %r",
                        (translated_text or "")[:60],
                        fixed[:60],
                    )
                    translated_text = fixed
            # 5) 同原文复用同一译文（机构名等多段重复）
            if src and translated_text:
                translated_text = unify_same_source_translation(src, translated_text)
        except Exception:  # noqa: BLE001
            logger.debug("title/glossary post-fix skipped", exc_info=True)
        return _orig(self, paragraph, tracker, translate_input, translated_text)

    patched_post._ulang_title_retry = True  # type: ignore[attr-defined]
    ILTranslator.post_translate_paragraph = patched_post  # type: ignore[method-assign]

    # LLM-only：标题 layout 在 same-as-input 时也 fallback（默认仅 token>10）
    try:
        import inspect

        import babeldoc.format.pdf.document_il.midend.il_translator_llm_only as llm_mod

        meth = llm_mod.ILTranslatorLLMOnly.translate_paragraph
        if not getattr(meth, "_ulang_same_fix", False):
            src = textwrap.dedent(inspect.getsource(meth))
            old = (
                "same_as_input\n"
                "                        and input_token_count > 10\n"
                "                        and not self.translation_config.disable_same_text_fallback"
            )
            new = (
                "same_as_input\n"
                "                        and (\n"
                "                            input_token_count > 10\n"
                "                            or (inputs[id_][2].layout_label or \"\")\n"
                "                            in {\n"
                "                                \"title\", \"doc_title\", \"paragraph_title\",\n"
                "                                \"title_hybrid\", \"chart_title\", \"table_title\",\n"
                "                            }\n"
                "                        )\n"
                "                        and not self.translation_config.disable_same_text_fallback"
            )
            if old in src:
                src = src.replace(old, new, 1)
                ns = dict(vars(llm_mod))
                exec(compile(src, inspect.getfile(meth), "exec"), ns)
                new_fn = ns["translate_paragraph"]
                new_fn._ulang_same_fix = True  # type: ignore[attr-defined]
                llm_mod.ILTranslatorLLMOnly.translate_paragraph = new_fn
                logger.info("Title-aware same-as-input fallback enabled")
            else:
                logger.debug("same-as-input pattern not found; skipped")
    except Exception:  # noqa: BLE001
        logger.debug("same-as-input threshold patch skipped", exc_info=True)

    logger.info("Installed glossary + title re-translate gate")


def install_translate_prompt_fixes() -> None:
    """安装强制中文 prompt + 术语/标题门禁。"""
    from pdf2zh_next.translator.base_translator import BaseTranslator

    if not getattr(BaseTranslator.prompt, "_ulang_force_zh", False):

        def patched_prompt(self, text):
            return [
                {
                    "role": "user",
                    "content": build_force_translate_user_prompt(self.lang_out, text),
                }
            ]

        patched_prompt._ulang_force_zh = True  # type: ignore[attr-defined]
        BaseTranslator.prompt = patched_prompt  # type: ignore[method-assign]

        try:
            from babeldoc.translator import translator as bdt

            if hasattr(bdt, "OpenAITranslator") and not getattr(
                bdt.OpenAITranslator.prompt, "_ulang_force_zh", False
            ):

                def bd_prompt(self, text):
                    return [
                        {"role": "system", "content": get_system_prompt()},
                        {
                            "role": "user",
                            "content": (
                                f";; Translate into {self.lang_out}. "
                                f"Do NOT leave titles/headings/affiliations untranslated. "
                                f"Keep person names unchanged. "
                                f"Output translation ONLY.\n\nInput:\n\n{text}"
                            ),
                        },
                    ]

                bd_prompt._ulang_force_zh = True  # type: ignore[attr-defined]
                bdt.OpenAITranslator.prompt = bd_prompt  # type: ignore[method-assign]
        except Exception:  # noqa: BLE001
            logger.debug("babeldoc OpenAITranslator prompt patch skipped", exc_info=True)

        logger.info("Installed force-translate prompts")

    install_same_as_input_title_fix()
