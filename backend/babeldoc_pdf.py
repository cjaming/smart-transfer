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
    """解析 BabelDOC 解释器路径。

    优先 BABELDOC_PYTHON；否则在仓库 venv 的 Windows/Linux 路径中选存在者。
    均不存在时回退到**当前平台**默认路径（便于 health/日志可读），避免 Linux
    上报不存在的 ``Scripts/python.exe``。
    """
    env = (os.environ.get("BABELDOC_PYTHON") or "").strip()
    win = str(REPO_DIR / "p0_babeldoc_verify" / ".venv" / "Scripts" / "python.exe")
    nix = str(REPO_DIR / "p0_babeldoc_verify" / ".venv" / "bin" / "python")
    # 平台原生路径优先，减少跨平台误报
    defaults = [win, nix] if os.name == "nt" else [nix, win]
    for c in [env, *defaults]:
        if c and Path(c).exists():
            return c
    return defaults[0]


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
_LAST_DAEMON_ERROR: str | None = None
_LAST_TIKTOKEN_MODE: str | None = None

# health 探针缓存
_READY_CACHE: dict | None = None
_READY_CACHE_AT: float = 0.0

_TIKTOKEN_URL = "https://openaipublic.blob.core.windows.net/encodings/o200k_base.tiktoken"
_TIKTOKEN_EXPECTED_SHA256 = (
    "446a9538cb6c348e3516120d7c08b09f57c36495e2acfffe59a5bf8b0cfb1a2d"
)


def get_last_timing() -> dict:
    return dict(_LAST_TIMING)


def _tiktoken_mode_from_cache() -> str:
    """与 worker._has_real_tiktoken 同规则：real | approximate。"""
    import hashlib

    key = hashlib.sha1(_TIKTOKEN_URL.encode()).hexdigest()
    cache = Path.home() / ".cache" / "babeldoc" / "tiktoken" / key
    if not cache.exists():
        return "approximate"
    try:
        digest = hashlib.sha256(cache.read_bytes()).hexdigest()
    except OSError:
        return "approximate"
    return "real" if digest == _TIKTOKEN_EXPECTED_SHA256 else "approximate"


def _ready_cache_ttl() -> float:
    try:
        return float(os.environ.get("BABELDOC_READY_CACHE_SEC", "30"))
    except ValueError:
        return 30.0


def _require_real_tiktoken() -> bool:
    return os.environ.get("BABELDOC_REQUIRE_REAL_TIKTOKEN", "0").strip().lower() in {
        "1", "true", "yes", "on",
    }


def _job_timeout_sec() -> float | None:
    """BABELDOC_JOB_TIMEOUT 墙钟超时（秒）；≤0 表示不限。"""
    raw = (os.environ.get("BABELDOC_JOB_TIMEOUT") or "600").strip()
    try:
        sec = float(raw)
    except ValueError:
        return 600.0
    if sec <= 0:
        return None
    return sec


def daemon_alive() -> bool:
    proc = _daemon_proc
    return proc is not None and proc.poll() is None


def probe_babeldoc_runtime(*, force: bool = False) -> dict:
    """轻量就绪探测（FR-08 / FR-14）。结果按 BABELDOC_READY_CACHE_SEC 缓存。"""
    global _READY_CACHE, _READY_CACHE_AT

    now = time.time()
    ttl = _ready_cache_ttl()
    if (
        not force
        and _READY_CACHE is not None
        and (now - _READY_CACHE_AT) < ttl
    ):
        cached = dict(_READY_CACHE)
        cached["daemon_alive"] = daemon_alive()
        cached["cache_hit"] = True
        return cached

    result: dict = {
        "ready": False,
        "python": None,
        "python_exists": False,
        "pdf2zh_import_ok": False,
        "tiktoken_mode": None,
        "daemon_alive": daemon_alive(),
        "last_error": None,
        "checked_at": now,
        "cache_ttl_sec": ttl,
        "cache_hit": False,
    }

    try:
        py = _default_babeldoc_python()
    except Exception as exc:  # noqa: BLE001
        result["last_error"] = str(exc)[:300]
        _READY_CACHE = dict(result)
        _READY_CACHE_AT = now
        return result

    result["python"] = py
    result["python_exists"] = bool(py and Path(py).exists())
    if not result["python_exists"]:
        result["last_error"] = f"python not found: {py}"
        _READY_CACHE = dict(result)
        _READY_CACHE_AT = now
        return result

    # import 探测（≤5s）
    try:
        proc = subprocess.run(
            [py, "-c", "import pdf2zh_next"],
            capture_output=True,
            text=True,
            timeout=5,
            cwd=str(BACKEND_DIR),
        )
        result["pdf2zh_import_ok"] = proc.returncode == 0
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "import failed")[-300:]
            result["last_error"] = err
    except subprocess.TimeoutExpired:
        result["pdf2zh_import_ok"] = False
        result["last_error"] = "pdf2zh_next import timeout"
    except Exception as exc:  # noqa: BLE001
        result["pdf2zh_import_ok"] = False
        result["last_error"] = str(exc)[:300]

    tiktoken_mode = _LAST_TIKTOKEN_MODE or _tiktoken_mode_from_cache()
    result["tiktoken_mode"] = tiktoken_mode
    if tiktoken_mode == "approximate":
        logger.warning("tiktoken_mode=approximate")

    ready = bool(result["python_exists"] and result["pdf2zh_import_ok"])
    if _require_real_tiktoken() and tiktoken_mode != "real":
        ready = False
        if not result["last_error"]:
            result["last_error"] = "real tiktoken required but mode=approximate"
    result["ready"] = ready

    if _LAST_DAEMON_ERROR:
        result["last_daemon_error"] = _LAST_DAEMON_ERROR[:300]
    timing = get_last_timing()
    if timing:
        result["last_timing_elapsed"] = timing.get("elapsed")

    _READY_CACHE = dict(result)
    _READY_CACHE_AT = now
    return result


def _emit_meta(progress_cb, **fields) -> None:
    if not progress_cb or not fields:
        return
    meta = {**fields, "keep_progress": True}
    try:
        progress_cb(-1, meta)
    except TypeError:
        pass
    except Exception:  # noqa: BLE001
        pass


def _handle_events(
    proc: subprocess.Popen,
    *,
    progress_cb,
    cancel_check,
    until_done: bool,
    deadline: float | None = None,
) -> str | None:
    """Read stdout NDJSON until done/error/process exit. Returns error message or None."""
    from file_handler import JobCancelled

    global _LAST_TIMING, _LAST_TIKTOKEN_MODE
    err_msg = None
    assert proc.stdout is not None
    while True:
        if cancel_check and cancel_check():
            logger.info("babeldoc_cancel_kill pid=%s", getattr(proc, "pid", None))
            proc.kill()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
            raise JobCancelled("任务已取消")

        if deadline is not None and time.time() >= deadline:
            logger.warning("babeldoc_timeout pid=%s", getattr(proc, "pid", None))
            proc.kill()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
            raise TimeoutError("BabelDOC job exceeded BABELDOC_JOB_TIMEOUT")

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
            mono = event.get("mono")
            _LAST_TIMING = enrich_timing({
                "elapsed": event.get("elapsed"),
                "stages": stages,
                "fast": event.get("fast"),
                "mono": mono,
                "current_stage": None,
            })
            if event.get("elapsed") is not None:
                logger.info(
                    "babeldoc_done mono=%s elapsed=%ss fast=%s stages=%s",
                    mono,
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
            if event.get("tiktoken_mode"):
                _LAST_TIKTOKEN_MODE = event["tiktoken_mode"]
                _emit_meta(progress_cb, babeldoc_tiktoken_mode=event["tiktoken_mode"])
        elif etype == "tiktoken":
            mode = event.get("mode") or event.get("tiktoken_mode")
            if mode:
                _LAST_TIKTOKEN_MODE = mode
                if mode == "approximate":
                    logger.warning("tiktoken_mode=approximate")
                else:
                    logger.info("tiktoken_mode=%s", mode)
                _emit_meta(progress_cb, babeldoc_tiktoken_mode=mode)
        elif etype == "log":
            msg = event.get("message") or ""
            logger.info("babeldoc: %s", msg)
            # 兼容旧 worker：从 log 推断 approximate
            if "approximate tiktoken" in msg.lower():
                _LAST_TIKTOKEN_MODE = "approximate"
                _emit_meta(progress_cb, babeldoc_tiktoken_mode="approximate")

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
    global _daemon_proc, _daemon_stderr, _LAST_TIKTOKEN_MODE, _LAST_DAEMON_ERROR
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
            _LAST_DAEMON_ERROR = "BabelDOC daemon exited during warmup"
            raise RuntimeError(_LAST_DAEMON_ERROR)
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
            mode = event.get("tiktoken_mode")
            if mode:
                _LAST_TIKTOKEN_MODE = mode
            logger.info("Started BabelDOC persistent worker pid=%s", proc.pid)
            return proc
        if event.get("type") == "error":
            _LAST_DAEMON_ERROR = event.get("message") or "daemon warmup error"
            raise RuntimeError(_LAST_DAEMON_ERROR)
        if event.get("type") == "tiktoken":
            mode = event.get("mode") or event.get("tiktoken_mode")
            if mode:
                _LAST_TIKTOKEN_MODE = mode
        if event.get("type") == "log":
            logger.info("babeldoc: %s", event.get("message"))
            if "approximate tiktoken" in (event.get("message") or "").lower():
                _LAST_TIKTOKEN_MODE = "approximate"
    proc.kill()
    _LAST_DAEMON_ERROR = "BabelDOC daemon warmup timeout"
    raise RuntimeError(_LAST_DAEMON_ERROR)


def _run_via_daemon(
    cfg_path: str,
    *,
    progress_cb,
    cancel_check,
    deadline: float | None = None,
) -> None:
    global _LAST_DAEMON_ERROR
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

        _emit_meta(progress_cb, babeldoc_mode="daemon")
        try:
            err_msg = _handle_events(
                proc,
                progress_cb=progress_cb,
                cancel_check=cancel_check,
                until_done=True,
                deadline=deadline,
            )
        except Exception:
            # 取消/超时会 kill 进程；清理 daemon 句柄，下一单重新拉起
            if proc.poll() is not None:
                _stop_daemon_unlocked()
            raise

        if proc.poll() is not None:
            _stop_daemon_unlocked()
            _LAST_DAEMON_ERROR = err_msg or "BabelDOC daemon died mid-job"
            raise RuntimeError(_LAST_DAEMON_ERROR)
        if err_msg:
            _LAST_DAEMON_ERROR = err_msg
            raise RuntimeError(err_msg)


def _run_oneshot(
    cfg: dict,
    cfg_path: str,
    work_dir: Path,
    *,
    progress_cb,
    cancel_check,
    deadline: float | None = None,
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
    _emit_meta(progress_cb, babeldoc_mode="oneshot")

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
            proc,
            progress_cb=progress_cb,
            cancel_check=cancel_check,
            until_done=False,
            deadline=deadline,
        )
        # 超时/取消后 proc 已 kill；正常路径再 wait
        if proc.poll() is None:
            wait_timeout = 10.0
            if deadline is not None:
                wait_timeout = max(1.0, min(10.0, deadline - time.time()))
            try:
                rc = proc.wait(timeout=wait_timeout)
            except subprocess.TimeoutExpired:
                logger.warning("babeldoc_timeout waiting oneshot exit")
                proc.kill()
                raise TimeoutError("BabelDOC job exceeded BABELDOC_JOB_TIMEOUT")
        else:
            rc = proc.returncode or 0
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
    except JobCancelled:
        raise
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

    pages_raw = (os.environ.get("BABELDOC_PAGES") or "").strip()
    if pages_raw and pages_raw.lower() not in {"all", "*", "full", "none", "0"}:
        logger.warning(
            "BABELDOC_PAGES=%s set — production should leave empty for full document (FR-12)",
            pages_raw,
        )

    work_dir = Path(out_path).resolve().parent / f".babeldoc_work_{Path(out_path).stem}"
    work_dir.mkdir(parents=True, exist_ok=True)
    cfg = _build_cfg(src_path, out_path, src_lang, tgt_lang, work_dir)
    cfg_path = _write_cfg(cfg, work_dir)

    timeout_sec = _job_timeout_sec()
    deadline = (time.time() + timeout_sec) if timeout_sec else None

    logger.info(
        "babeldoc_start src=%s pages=%s page_count=%s qps=%s pool=%s "
        "persistent=%s fast=%s auto_glossary=%s llm_glossary=%s short_model=%s "
        "timeout=%s",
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
        timeout_sec if timeout_sec else "none",
    )

    try:
        if _persistent_enabled():
            try:
                _run_via_daemon(
                    cfg_path,
                    progress_cb=progress_cb,
                    cancel_check=cancel_check,
                    deadline=deadline,
                )
            except Exception as exc:
                from file_handler import JobCancelled

                if isinstance(exc, (JobCancelled, TimeoutError)):
                    raise
                logger.warning(
                    "babeldoc_fallback_oneshot reason=%s", exc, exc_info=True,
                )
                with _daemon_lock:
                    _stop_daemon_unlocked()
                _run_oneshot(
                    cfg, cfg_path, work_dir,
                    progress_cb=progress_cb, cancel_check=cancel_check,
                    deadline=deadline,
                )
        else:
            _run_oneshot(
                cfg, cfg_path, work_dir,
                progress_cb=progress_cb, cancel_check=cancel_check,
                deadline=deadline,
            )

        if not Path(out_path).exists():
            raise RuntimeError("BabelDOC finished but output PDF missing")
    finally:
        try:
            Path(cfg_path).unlink(missing_ok=True)
        except Exception:  # noqa: BLE001
            pass
