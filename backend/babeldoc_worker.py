"""
babeldoc_worker.py — 在 Python 3.12 + pdf2zh-next 环境中运行的 PDF 翻译子进程。

模式：
  --config PATH   单次任务（兼容旧调用）
  --serve         常驻：预热 DocLayout 后循环读 stdin 任务，摊掉冷启动

stdout NDJSON：
  {"type":"ready"}
  {"type":"progress","percent":0-100}
  {"type":"done","mono":"..."}
  {"type":"error","message":"..."}
  {"type":"log","message":"..."}

stdin（仅 --serve）：
  {"type":"job","config_path":"..."}
  {"type":"shutdown"}
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import shutil
import sys
import time
import traceback
from pathlib import Path

_WARMED = False


def _emit(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _has_real_tiktoken() -> bool:
    url = "https://openaipublic.blob.core.windows.net/encodings/o200k_base.tiktoken"
    key = hashlib.sha1(url.encode()).hexdigest()
    expected = "446a9538cb6c348e3516120d7c08b09f57c36495e2acfffe59a5bf8b0cfb1a2d"
    cache = Path.home() / ".cache" / "babeldoc" / "tiktoken" / key
    if not cache.exists():
        return False
    return hashlib.sha256(cache.read_bytes()).hexdigest() == expected


def _patch_approx_tiktoken() -> None:
    import tiktoken

    class _Approx:
        def encode(self, text, disallowed_special=()):  # noqa: ARG002
            n = max(1, len(text) // 4) if text else 0
            return list(range(n))

        def decode(self, tokens):  # noqa: ARG002
            return ""

    enc = _Approx()
    tiktoken.encoding_for_model = lambda name: enc  # noqa: ARG005
    tiktoken.get_encoding = lambda name: enc  # noqa: ARG005


def _map_lang(code: str, *, is_source: bool) -> str:
    """Map product language codes to BabelDOC / pdf2zh codes.

    OQ-01：未知语言码显式失败，避免乱码文件标成功（FR-10）。
    ``auto`` 源语保持「当 en」并打日志。
    """
    c = (code or "").strip()
    mapping = {
        "zh": "zh-CN",
        "cht": "zh-TW",
        "zh-tw": "zh-TW",
        "zh-cn": "zh-CN",
        "zh-hans": "zh-CN",
        "zh-hant": "zh-TW",
        "en": "en",
        "ja": "ja",
        "jp": "ja",
        "ko": "ko",
        "kor": "ko",
        "fr": "fr",
        "de": "de",
        "es": "es",
        "ru": "ru",
        "pt": "pt",
        "it": "it",
        "ar": "ar",
    }
    if c.lower() == "auto":
        mapped = "en" if is_source else "zh-CN"
        _emit({
            "type": "log",
            "message": f"lang auto mapped to {mapped} (is_source={is_source})",
        })
        return mapped
    if not c:
        return "en" if is_source else "zh-CN"
    mapped = mapping.get(c.lower())
    if mapped:
        return mapped
    role = "source" if is_source else "target"
    raise ValueError(
        f"unsupported language code for BabelDOC ({role}): {code!r}"
    )


def _warmup() -> str:
    """一次性预热：tiktoken patch、layout/prompt fix、DocLayout 模型缓存。

    返回 tiktoken_mode: real | approximate。
    """
    global _WARMED
    if _WARMED:
        return "real" if _has_real_tiktoken() else "approximate"

    os.environ.setdefault(
        "TIKTOKEN_CACHE_DIR",
        str(Path.home() / ".cache" / "babeldoc" / "tiktoken"),
    )
    if _has_real_tiktoken():
        tiktoken_mode = "real"
    else:
        _patch_approx_tiktoken()
        tiktoken_mode = "approximate"
        _emit({"type": "log", "message": "using approximate tiktoken (no debug boxes)"})
    _emit({"type": "tiktoken", "mode": tiktoken_mode, "tiktoken_mode": tiktoken_mode})

    from babeldoc_layout_fix import install_layout_fixes
    from babeldoc_translate_prompt import FORCE_ZH_SYSTEM_PROMPT
    from babeldoc_translate_prompt import install_translate_prompt_fixes

    install_translate_prompt_fixes()
    install_layout_fixes()

    # 缓存 DocLayout，避免每单重新 load ONNX
    from babeldoc.docvision.doclayout import DocLayoutModel

    _shared = {"model": None}
    _orig = DocLayoutModel.load_available

    def _cached_load():
        if _shared["model"] is None:
            _shared["model"] = _orig()
        return _shared["model"]

    DocLayoutModel.load_available = staticmethod(_cached_load)  # type: ignore[method-assign]
    DocLayoutModel.load_available()
    _emit({"type": "log", "message": "DocLayout model preloaded"})
    # 供 _run 写入 Settings；warmup 时先确保常量可导入
    _ = FORCE_ZH_SYSTEM_PROMPT
    _WARMED = True
    return tiktoken_mode


async def _run(cfg: dict) -> None:
    _warmup()

    from babeldoc_glossary import glossaries_setting_value
    from babeldoc_glossary import reload_exact_glossary
    from babeldoc_glossary import resolve_glossary_files
    from babeldoc_glossary import clear_job_translation_cache
    from babeldoc_translate_prompt import configure_prompt_mode
    from babeldoc_translate_prompt import configure_short_route
    from babeldoc_translate_prompt import get_system_prompt
    from babeldoc.format.pdf.high_level import async_translate as babeldoc_translate
    from pdf2zh_next.config.model import BasicSettings
    from pdf2zh_next.config.model import PDFSettings
    from pdf2zh_next.config.model import SettingsModel
    from pdf2zh_next.config.model import TranslationSettings
    from pdf2zh_next.config.translate_engine_model import OpenAISettings
    from pdf2zh_next.high_level import create_babeldoc_config

    clear_job_translation_cache()
    t_job0 = time.perf_counter()
    src_path = Path(cfg["src_path"]).resolve()
    out_path = Path(cfg["out_path"]).resolve()
    work_dir = Path(cfg.get("work_dir") or (out_path.parent / f".babeldoc_{out_path.stem}"))
    work_dir.mkdir(parents=True, exist_ok=True)

    lang_in = _map_lang(cfg.get("src_lang", "en"), is_source=True)
    lang_out = _map_lang(cfg.get("tgt_lang", "zh"), is_source=False)

    base_url = cfg["openai_base_url"].rstrip("/")
    if not base_url.endswith("/v1"):
        base_url = base_url + "/v1"

    ignore_cache = bool(cfg.get("ignore_cache", False)) or (
        os.environ.get("BABELDOC_IGNORE_CACHE", "0") == "1"
    )
    fast_mode = bool(cfg.get("fast_mode", False))
    configure_prompt_mode(fast=fast_mode)
    system_prompt = get_system_prompt()

    # 术语表：精确替换始终加载；LLM 注入可由 llm_glossary 关闭（fast 默认关）
    glossary_csv = (cfg.get("glossaries") or "").strip()
    if not glossary_csv:
        glossary_csv = glossaries_setting_value(
            resolve_glossary_files(lang_out=lang_out)
        ) or ""
    exact_paths = [p.strip() for p in glossary_csv.split(",") if p.strip()]
    if exact_paths:
        reload_exact_glossary(exact_paths)
        _emit({"type": "log", "message": f"exact_glossary_files={len(exact_paths)}"})

    use_llm_glossary = bool(cfg.get("llm_glossary", not fast_mode))
    llm_glossary_csv = glossary_csv if (use_llm_glossary and glossary_csv) else None

    configure_short_route(
        base_url=cfg.get("short_openai_base_url") or None,
        api_key=cfg.get("short_openai_api_key") or None,
        model=cfg.get("short_openai_model") or None,
        timeout=cfg.get("short_openai_timeout") or None,
    )

    no_auto = bool(cfg.get("no_auto_extract_glossary", True))
    if cfg.get("auto_extract_glossary") is True:
        no_auto = False
    elif cfg.get("auto_extract_glossary") is False:
        no_auto = True
    if fast_mode:
        no_auto = True

    settings = SettingsModel(
        basic=BasicSettings(input_files={str(src_path)}, debug=False),
        translation=TranslationSettings(
            lang_in=lang_in,
            lang_out=lang_out,
            output=str(work_dir),
            qps=int(cfg.get("qps", 6)),
            pool_max_workers=int(cfg.get("pool_max_workers", 6)),
            no_auto_extract_glossary=no_auto,
            glossaries=llm_glossary_csv,
            custom_system_prompt=system_prompt,
            ignore_cache=ignore_cache,
        ),
        pdf=PDFSettings(
            pages=cfg.get("pages") or None,
            no_dual=bool(cfg.get("no_dual", True)),
            no_mono=False,
            watermark_output_mode="no_watermark",
            skip_scanned_detection=bool(cfg.get("skip_scanned_detection", True)),
            auto_enable_ocr_workaround=bool(cfg.get("auto_enable_ocr_workaround", False)),
            split_short_lines=bool(cfg.get("split_short_lines", True)),
            short_line_split_factor=float(cfg.get("short_line_split_factor", 0.85)),
        ),
        translate_engine_settings=OpenAISettings(
            openai_model=cfg["openai_model"],
            openai_base_url=base_url,
            openai_api_key=cfg.get("openai_api_key") or "sk-local",
            openai_timeout=str(cfg.get("openai_timeout", 120)),
        ),
    )
    settings.validate_settings()
    babeldoc_config = create_babeldoc_config(settings, src_path)
    babeldoc_config.debug = False
    babeldoc_config.custom_system_prompt = system_prompt
    setup_sec = time.perf_counter() - t_job0
    _emit({
        "type": "log",
        "message": (
            f"fast={fast_mode} auto_extract_glossary={not no_auto} "
            f"llm_glossary={bool(llm_glossary_csv)} "
            f"short_model={cfg.get('short_openai_model') or '-'} "
            f"setup={setup_sec:.2f}s"
        ),
    })

    last_pct = -1
    mono: Path | None = None
    stage_times: dict[str, float] = {"setup_config": setup_sec}
    cur_stage: str | None = None
    cur_stage_t: float | None = None
    gap_t0: float | None = None  # 仅在 progress_end 之后计间隙
    stage_gap_acc = 0.0

    async for event in babeldoc_translate(translation_config=babeldoc_config):
        etype = event.get("type")
        now = time.perf_counter()
        if etype == "progress_start":
            if gap_t0 is not None:
                stage_gap_acc += now - gap_t0
                gap_t0 = None
            if cur_stage and cur_stage_t is not None:
                stage_times[cur_stage] = stage_times.get(cur_stage, 0.0) + (
                    now - cur_stage_t
                )
            cur_stage = event.get("stage") or "unknown"
            cur_stage_t = now
            overall = event.get("overall_progress")
            if overall is not None:
                pct = int(max(0, min(100, float(overall))))
                if pct != last_pct:
                    last_pct = pct
                    _emit({
                        "type": "progress",
                        "percent": pct,
                        "stage": cur_stage,
                        "stages": {
                            k: round(v, 2)
                            for k, v in sorted(
                                stage_times.items(), key=lambda x: -x[1]
                            )
                        },
                    })
        elif etype in {"progress_update", "progress_end"}:
            if etype == "progress_end" and cur_stage and cur_stage_t is not None:
                dt = now - cur_stage_t
                stage_times[cur_stage] = stage_times.get(cur_stage, 0.0) + dt
                stages_live = {
                    k: round(v, 2)
                    for k, v in sorted(stage_times.items(), key=lambda x: -x[1])
                }
                _emit({
                    "type": "stage",
                    "stage": cur_stage,
                    "seconds": round(dt, 2),
                    "stages": stages_live,
                })
                cur_stage = None
                cur_stage_t = None
                gap_t0 = now
            overall = event.get("overall_progress")
            if overall is not None:
                pct = int(max(0, min(100, float(overall))))
                if pct != last_pct:
                    last_pct = pct
                    _emit({
                        "type": "progress",
                        "percent": pct,
                        "stage": event.get("stage") or cur_stage,
                        "stages": {
                            k: round(v, 2)
                            for k, v in sorted(
                                stage_times.items(), key=lambda x: -x[1]
                            )
                        },
                    })
        elif etype == "error":
            raise RuntimeError(event.get("error") or "BabelDOC translation error")
        elif etype == "finish":
            if cur_stage and cur_stage_t is not None:
                stage_times[cur_stage] = stage_times.get(cur_stage, 0.0) + (
                    now - cur_stage_t
                )
            result = event["translate_result"]
            candidates = [
                getattr(result, "no_watermark_mono_pdf_path", None),
                getattr(result, "mono_pdf_path", None),
            ]
            for c in candidates:
                if c:
                    p = Path(c)
                    if p.exists():
                        mono = p
                        break
            break

    if not mono or not mono.exists():
        found = sorted(
            (
                p
                for p in work_dir.rglob("*.mono.pdf")
                if ".debug." not in p.name
            ),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        if not found:
            found = sorted(
                work_dir.rglob("*.mono.pdf"),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
        if found:
            mono = found[0]
        else:
            raise RuntimeError("BabelDOC finished but mono PDF not found")

    if stage_gap_acc >= 0.01:
        stage_times["stage_gap"] = stage_gap_acc

    t_copy0 = time.perf_counter()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    mono_resolved = mono.resolve()
    out_resolved = out_path.resolve()
    if mono_resolved == out_resolved:
        pass
    else:
        try:
            # 同盘优先原子替换，避免大文件完整拷贝
            os.replace(str(mono_resolved), str(out_resolved))
        except OSError:
            shutil.copy2(mono_resolved, out_resolved)
    copy_sec = time.perf_counter() - t_copy0
    if copy_sec >= 0.001:
        stage_times["copy_output"] = copy_sec

    elapsed = round(time.perf_counter() - t_job0, 2)
    stages_rounded = {
        k: round(v, 2)
        for k, v in sorted(stage_times.items(), key=lambda x: -x[1])
    }
    top = ", ".join(f"{k}={v}s" for k, v in list(stages_rounded.items())[:6])
    _emit({"type": "log", "message": f"timing total={elapsed}s | {top}"})
    _emit({"type": "progress", "percent": 100, "stages": stages_rounded})
    _emit({
        "type": "done",
        "mono": str(out_path),
        "elapsed": elapsed,
        "stages": stages_rounded,
        "fast": fast_mode,
    })


def _serve() -> None:
    """常驻循环：预热后等待 stdin 任务。"""
    try:
        tiktoken_mode = _warmup()
        _emit({"type": "ready", "tiktoken_mode": tiktoken_mode})
    except Exception as exc:  # noqa: BLE001
        _emit({"type": "error", "message": f"warmup failed: {exc}",
               "trace": traceback.format_exc()[-1500:]})
        raise SystemExit(1) from exc

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            _emit({"type": "error", "message": f"invalid json: {line[:120]}"})
            continue

        mtype = msg.get("type")
        if mtype == "shutdown":
            _emit({"type": "log", "message": "shutdown"})
            return
        if mtype != "job":
            _emit({"type": "error", "message": f"unknown message type: {mtype}"})
            continue

        cfg_path = msg.get("config_path")
        if not cfg_path:
            _emit({"type": "error", "message": "missing config_path"})
            continue
        try:
            cfg = json.loads(Path(cfg_path).read_text(encoding="utf-8"))
            asyncio.run(_run(cfg))
        except Exception as exc:  # noqa: BLE001
            _emit({
                "type": "error",
                "message": str(exc),
                "trace": traceback.format_exc()[-2000:],
            })


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", help="JSON config file path (one-shot)")
    parser.add_argument(
        "--serve",
        action="store_true",
        help="Persistent mode: preload models, accept jobs on stdin",
    )
    args = parser.parse_args()
    if args.serve:
        _serve()
        return
    if not args.config:
        parser.error("require --config or --serve")
    try:
        cfg = json.loads(Path(args.config).read_text(encoding="utf-8"))
        asyncio.run(_run(cfg))
    except Exception as exc:  # noqa: BLE001
        _emit({"type": "error", "message": str(exc), "trace": traceback.format_exc()[-2000:]})
        raise SystemExit(1) from exc


if __name__ == "__main__":
    main()
