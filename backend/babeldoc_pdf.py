"""
babeldoc_pdf.py — 通过 Python 3.12 子进程调用 BabelDOC / pdf2zh-next。

产品后端可能是 Python 3.13，而 pdf2zh-next 需要 3.10–3.12，因此用
BABELDOC_PYTHON 指向独立环境（默认：仓库内 p0_babeldoc_verify/.venv）。

默认启用常驻 worker（BABELDOC_PERSISTENT=1）：预热 DocLayout 后复用进程，
降低短文档的冷启动成本。失败时自动回退到一次性子进程。
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import tempfile
import threading
import time
import urllib.request
from pathlib import Path
from typing import Callable

logger = logging.getLogger(__name__)

BACKEND_DIR = Path(__file__).resolve().parent
REPO_DIR = BACKEND_DIR.parent
WORKER_SCRIPT = BACKEND_DIR / "babeldoc_worker.py"

TranslateFn = Callable[..., str]
CancelFn = Callable[[], bool]

# HY-MT 模型名进程内缓存，避免每单探测 /v1/models
_hy_mt_model_cache: str = ""

# 常驻 worker
_daemon_lock = threading.Lock()
_daemon_proc: subprocess.Popen | None = None
_daemon_stderr = None


def _default_babeldoc_python() -> str:
    candidates = [
        os.environ.get("BABELDOC_PYTHON", "").strip(),
        str(REPO_DIR / "p0_babeldoc_verify" / ".venv" / "Scripts" / "python.exe"),
        str(REPO_DIR / "p0_babeldoc_verify" / ".venv" / "bin" / "python"),
    ]
    for c in candidates:
        if c and Path(c).exists():
            return c
    return candidates[1]


def _resolve_hy_mt() -> tuple[str, str, str, str]:
    global _hy_mt_model_cache
    base = os.environ.get("HY_MT_BASE_URL", "http://127.0.0.1:19891").rstrip("/")
    base_url = base if base.endswith("/v1") else base + "/v1"
    api_key = os.environ.get("HY_MT_API_KEY") or "sk-local"
    model = (os.environ.get("HY_MT_MODEL") or "").strip()
    if not model:
        if _hy_mt_model_cache:
            model = _hy_mt_model_cache
        else:
            models_url = base_url.rstrip("/") + "/models"
            with urllib.request.urlopen(models_url, timeout=15) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            model = payload["data"][0]["id"]
            _hy_mt_model_cache = model
            logger.info("Cached HY-MT model id: %s", model)
    timeout = os.environ.get("HY_MT_TIMEOUT", "120")
    return base_url, api_key, model, timeout


def _resolve_mt_endpoint() -> tuple[str, str, str, str]:
    """按当前 TRANSLATE_ENGINE 选择 BabelDOC 的 OpenAI 兼容端点。

    baidu 等非 OpenAI 引擎走本机 Flask `/api/openai/v1` 桥接。
    """
    engine = (os.environ.get("TRANSLATE_ENGINE") or "hy_mt").strip().lower()
    if engine == "baidu":
        host = (os.environ.get("FLASK_HOST") or "127.0.0.1").strip()
        if host in {"0.0.0.0", "::"}:
            host = "127.0.0.1"
        port = (os.environ.get("FLASK_PORT") or "5000").strip()
        base_url = f"http://{host}:{port}/api/openai/v1"
        timeout = os.environ.get("BAIDU_TIMEOUT", "30")
        # model 编码语言：baidu-translate|{src}|{tgt}，由 /api/openai 桥接解析
        return base_url, "sk-local", "baidu-translate", timeout
    return _resolve_hy_mt()


def _normalize_pages(raw: str | None) -> str | None:
    if raw is None:
        return None
    pages = raw.strip()
    if not pages or pages.lower() in {"all", "*", "full", "none", "0"}:
        return None
    return pages


def _persistent_enabled() -> bool:
    return os.environ.get("BABELDOC_PERSISTENT", "1").strip() not in {
        "0", "false", "False", "no", "NO",
    }


def _env_flag(name: str, default: str = "0") -> bool:
    return os.environ.get(name, default).strip().lower() not in {
        "0", "false", "no", "off", "",
    }


def _build_cfg(
    src_path: str,
    out_path: str,
    src_lang: str,
    tgt_lang: str,
    work_dir: Path,
) -> dict:
    from babeldoc_glossary import glossaries_setting_value
    from babeldoc_glossary import pdf_page_count
    from babeldoc_glossary import resolve_glossary_files
    from babeldoc_glossary import should_auto_extract_glossary

    base_url, api_key, model, timeout = _resolve_mt_endpoint()
    pages = _normalize_pages(os.environ.get("BABELDOC_PAGES"))
    page_count = pdf_page_count(src_path)
    engine = (os.environ.get("TRANSLATE_ENGINE") or "hy_mt").strip().lower()

    # BABELDOC_FAST=1（默认）：短 prompt、关自动抽术语、LLM 不注入术语表（精确替换仍开）
    fast_mode = _env_flag("BABELDOC_FAST", "1")
    auto_glossary = False if fast_mode else should_auto_extract_glossary(
        page_count=page_count, pages_filter=pages,
    )
    # llm_glossary: fast 默认关；可用 BABELDOC_LLM_GLOSSARY=1 强制开
    if os.environ.get("BABELDOC_LLM_GLOSSARY", "").strip() != "":
        llm_glossary = _env_flag("BABELDOC_LLM_GLOSSARY", "0")
    else:
        llm_glossary = not fast_mode

    lang_out = (tgt_lang or "zh").strip().lower()
    if lang_out in {"zh", "zh-cn", "zh-hans"}:
        glossary_lang = "zh-CN"
    else:
        glossary_lang = tgt_lang or "zh-CN"
    glossary_paths = resolve_glossary_files(lang_out=glossary_lang)

    short_base = (os.environ.get("BABELDOC_SHORT_BASE_URL") or "").strip() or base_url
    short_key = (os.environ.get("BABELDOC_SHORT_API_KEY") or "").strip() or api_key
    short_model = (os.environ.get("BABELDOC_SHORT_MODEL") or "").strip()
    short_timeout = (os.environ.get("BABELDOC_SHORT_TIMEOUT") or timeout).strip()

    # 百度标准版 QPS 较低；未显式配置时降到 1
    default_qps = "1" if engine == "baidu" else "6"
    default_pool = "2" if engine == "baidu" else "6"
    qps = int(os.environ.get("BABELDOC_QPS", default_qps))
    pool = int(os.environ.get("BABELDOC_POOL_WORKERS", default_pool))

    return {
        "src_path": str(Path(src_path).resolve()),
        "out_path": str(Path(out_path).resolve()),
        "work_dir": str(work_dir),
        "src_lang": src_lang,
        "tgt_lang": tgt_lang,
        "openai_base_url": base_url,
        "openai_api_key": api_key,
        "openai_model": (
            f"baidu-translate|{src_lang or 'auto'}|{tgt_lang or 'zh'}"
            if engine == "baidu"
            else model
        ),
        "openai_timeout": timeout,
        "qps": qps,
        "pool_max_workers": pool,
        "no_dual": os.environ.get("BABELDOC_NO_DUAL", "1") != "0",
        "no_auto_extract_glossary": not auto_glossary,
        "glossaries": glossaries_setting_value(glossary_paths),
        "llm_glossary": llm_glossary,
        "fast_mode": fast_mode,
        "skip_scanned_detection": os.environ.get("BABELDOC_SKIP_SCANNED_DETECTION", "1") != "0",
        "auto_enable_ocr_workaround": os.environ.get("BABELDOC_AUTO_OCR", "0") == "1",
        "pages": pages,
        "split_short_lines": os.environ.get("BABELDOC_SPLIT_SHORT_LINES", "1") != "0",
        "short_line_split_factor": float(
            os.environ.get("BABELDOC_SHORT_LINE_SPLIT_FACTOR", "0.85")
        ),
        "ignore_cache": os.environ.get("BABELDOC_IGNORE_CACHE", "0") == "1",
        "page_count": page_count,
        "auto_extract_glossary": auto_glossary,
        "short_openai_base_url": short_base if short_model else "",
        "short_openai_api_key": short_key if short_model else "",
        "short_openai_model": short_model,
        "short_openai_timeout": short_timeout if short_model else "",
    }


def _write_cfg(cfg: dict, work_dir: Path) -> str:
    with tempfile.NamedTemporaryFile(
        mode="w",
        suffix=".json",
        delete=False,
        encoding="utf-8",
        dir=str(work_dir),
    ) as f:
        json.dump(cfg, f, ensure_ascii=False)
        return f.name


# 最近一次任务的阶段耗时（供 /api/health 或调试查看）
_LAST_TIMING: dict = {}


def get_last_timing() -> dict:
    return dict(_LAST_TIMING)


def _handle_events(
    proc: subprocess.Popen,
    *,
    progress_cb,
    cancel_check,
    until_done: bool,
) -> str | None:
    """Read stdout NDJSON until done/error/process exit. Returns error message or None."""
    from file_handler import JobCancelled

    global _LAST_TIMING
    err_msg = None
    assert proc.stdout is not None
    while True:
        if cancel_check and cancel_check():
            proc.kill()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
            raise JobCancelled("任务已取消")

        line = proc.stdout.readline()
        if not line:
            if proc.poll() is not None:
                break
            time.sleep(0.05)
            continue

        line = line.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            logger.debug("babeldoc worker non-json: %s", line[:200])
            continue

        etype = event.get("type")
        if etype == "progress" and progress_cb:
            from timing_util import call_progress

            call_progress(
                progress_cb,
                int(event.get("percent", 0)),
                stage=event.get("stage"),
                stages=event.get("stages"),
            )
        elif etype == "stage":
            stage_name = event.get("stage") or "unknown"
            stage_sec = float(event.get("seconds") or 0)
            logger.info("babeldoc stage: %s %.2fs", stage_name, stage_sec)
            if progress_cb:
                from timing_util import call_progress

                call_progress(
                    progress_cb,
                    None,  # 保留当前进度百分比
                    stage=stage_name,
                    stage_seconds=stage_sec,
                    stages=event.get("stages"),
                )
        elif etype == "error":
            err_msg = event.get("message") or "BabelDOC error"
            if until_done:
                break
        elif etype == "done":
            from timing_util import enrich_timing

            stages = event.get("stages") or {}
            _LAST_TIMING = enrich_timing({
                "elapsed": event.get("elapsed"),
                "stages": stages,
                "fast": event.get("fast"),
                "mono": event.get("mono"),
                "current_stage": None,
            })
            if event.get("elapsed") is not None:
                logger.info(
                    "babeldoc done: elapsed=%ss fast=%s stages=%s",
                    event.get("elapsed"),
                    event.get("fast"),
                    stages,
                )
            if progress_cb:
                from timing_util import call_progress

                call_progress(progress_cb, 100, stages=stages)
            if until_done:
                return None
        elif etype == "ready":
            logger.info("BabelDOC persistent worker ready")
        elif etype == "log":
            logger.info("babeldoc: %s", event.get("message"))

        if until_done and etype in {"done", "error"}:
            break
    return err_msg


def _stop_daemon_unlocked() -> None:
    global _daemon_proc, _daemon_stderr
    proc = _daemon_proc
    _daemon_proc = None
    if proc and proc.poll() is None:
        try:
            if proc.stdin:
                proc.stdin.write(json.dumps({"type": "shutdown"}) + "\n")
                proc.stdin.flush()
        except Exception:  # noqa: BLE001
            pass
        try:
            proc.kill()
        except Exception:  # noqa: BLE001
            pass
        try:
            proc.wait(timeout=3)
        except Exception:  # noqa: BLE001
            pass
    if _daemon_stderr:
        try:
            _daemon_stderr.close()
        except Exception:  # noqa: BLE001
            pass
        _daemon_stderr = None


def _ensure_daemon(py: str) -> subprocess.Popen:
    global _daemon_proc, _daemon_stderr
    if _daemon_proc is not None and _daemon_proc.poll() is None:
        return _daemon_proc

    _stop_daemon_unlocked()
    log_path = BACKEND_DIR / "outputs" / "babeldoc_daemon.stderr.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    _daemon_stderr = log_path.open("a", encoding="utf-8", errors="replace")
    proc = subprocess.Popen(
        [py, str(WORKER_SCRIPT), "--serve"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=_daemon_stderr,
        text=True,
        encoding="utf-8",
        errors="replace",
        cwd=str(BACKEND_DIR),
        bufsize=1,
    )
    # 等待 ready
    assert proc.stdout is not None
    deadline = time.time() + 180
    while time.time() < deadline:
        if proc.poll() is not None:
            raise RuntimeError("BabelDOC daemon exited during warmup")
        line = proc.stdout.readline()
        if not line:
            time.sleep(0.05)
            continue
        try:
            event = json.loads(line.strip())
        except json.JSONDecodeError:
            continue
        if event.get("type") == "ready":
            _daemon_proc = proc
            logger.info("Started BabelDOC persistent worker pid=%s", proc.pid)
            return proc
        if event.get("type") == "error":
            raise RuntimeError(event.get("message") or "daemon warmup error")
        if event.get("type") == "log":
            logger.info("babeldoc: %s", event.get("message"))
    proc.kill()
    raise RuntimeError("BabelDOC daemon warmup timeout")


def _run_via_daemon(
    cfg_path: str,
    *,
    progress_cb,
    cancel_check,
) -> None:
    py = _default_babeldoc_python()
    with _daemon_lock:
        proc = _ensure_daemon(py)
        assert proc.stdin is not None
        try:
            proc.stdin.write(
                json.dumps({"type": "job", "config_path": cfg_path}, ensure_ascii=False)
                + "\n"
            )
            proc.stdin.flush()
        except Exception:
            _stop_daemon_unlocked()
            raise

        err_msg = _handle_events(
            proc, progress_cb=progress_cb, cancel_check=cancel_check, until_done=True,
        )
        if proc.poll() is not None:
            _stop_daemon_unlocked()
            raise RuntimeError(err_msg or "BabelDOC daemon died mid-job")
        if err_msg:
            raise RuntimeError(err_msg)


def _run_oneshot(
    cfg: dict,
    cfg_path: str,
    work_dir: Path,
    *,
    progress_cb,
    cancel_check,
) -> None:
    from file_handler import JobCancelled

    py = _default_babeldoc_python()
    cmd = [py, str(WORKER_SCRIPT), "--config", cfg_path]
    logger.info(
        "启动 BabelDOC worker(oneshot): python=%s src=%s pages=%s qps=%s pool=%s",
        py,
        cfg.get("src_path"),
        cfg.get("pages") or "ALL",
        cfg.get("qps"),
        cfg.get("pool_max_workers"),
    )

    stderr_path = work_dir / "worker.stderr.log"
    stderr_f = stderr_path.open("w", encoding="utf-8", errors="replace")
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=stderr_f,
        text=True,
        encoding="utf-8",
        errors="replace",
        cwd=str(BACKEND_DIR),
    )
    try:
        err_msg = _handle_events(
            proc, progress_cb=progress_cb, cancel_check=cancel_check, until_done=False,
        )
        rc = proc.wait(timeout=10)
        stderr = ""
        try:
            stderr_f.flush()
            if stderr_path.exists():
                stderr = stderr_path.read_text(encoding="utf-8", errors="replace")[-4000:]
        except Exception:  # noqa: BLE001
            pass
        if rc != 0:
            raise RuntimeError(
                err_msg
                or f"BabelDOC worker failed (exit={rc})"
                + (f": {stderr[-800:]}" if stderr else "")
            )
    finally:
        if proc.poll() is None:
            proc.kill()
        try:
            stderr_f.close()
        except Exception:  # noqa: BLE001
            pass


def process_pdf_babeldoc(
    src_path: str,
    out_path: str,
    src_lang: str,
    tgt_lang: str,
    translate_fn: TranslateFn,  # noqa: ARG001
    progress_cb: Callable[..., None] | None = None,
    cancel_check: CancelFn | None = None,
) -> None:
    """
    版面保留 PDF 翻译（BabelDOC via pdf2zh-next）。
    translate_fn 保留以兼容 HANDLERS 签名；实际翻译走 HY-MT OpenAI 兼容接口。
    """
    py = _default_babeldoc_python()
    if not Path(py).exists():
        raise RuntimeError(
            f"未找到 BabelDOC Python 环境: {py}\n"
            "请先完成 P0 安装，或设置 BABELDOC_PYTHON 指向 Python 3.12 + pdf2zh-next 的解释器。"
        )
    if not WORKER_SCRIPT.exists():
        raise RuntimeError(f"缺少 worker 脚本: {WORKER_SCRIPT}")

    work_dir = Path(out_path).resolve().parent / f".babeldoc_work_{Path(out_path).stem}"
    work_dir.mkdir(parents=True, exist_ok=True)
    cfg = _build_cfg(src_path, out_path, src_lang, tgt_lang, work_dir)
    cfg_path = _write_cfg(cfg, work_dir)

    logger.info(
        "BabelDOC job: src=%s pages=%s page_count=%s qps=%s pool=%s "
        "persistent=%s fast=%s auto_glossary=%s llm_glossary=%s short_model=%s",
        src_path,
        cfg.get("pages") or "ALL",
        cfg.get("page_count"),
        cfg.get("qps"),
        cfg.get("pool_max_workers"),
        _persistent_enabled(),
        cfg.get("fast_mode"),
        cfg.get("auto_extract_glossary"),
        cfg.get("llm_glossary"),
        cfg.get("short_openai_model") or "-",
    )

    try:
        if _persistent_enabled():
            try:
                _run_via_daemon(
                    cfg_path, progress_cb=progress_cb, cancel_check=cancel_check,
                )
            except Exception as exc:
                from file_handler import JobCancelled

                if isinstance(exc, JobCancelled):
                    raise
                logger.warning(
                    "常驻 BabelDOC worker 失败，回退 oneshot: %s", exc, exc_info=True,
                )
                with _daemon_lock:
                    _stop_daemon_unlocked()
                _run_oneshot(
                    cfg, cfg_path, work_dir,
                    progress_cb=progress_cb, cancel_check=cancel_check,
                )
        else:
            _run_oneshot(
                cfg, cfg_path, work_dir,
                progress_cb=progress_cb, cancel_check=cancel_check,
            )

        if not Path(out_path).exists():
            raise RuntimeError("BabelDOC finished but output PDF missing")
    finally:
        try:
            Path(cfg_path).unlink(missing_ok=True)
        except Exception:  # noqa: BLE001
            pass
