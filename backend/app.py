"""
app.py — 简译后端主服务
Flask REST API，提供文本翻译和文件翻译两组接口
"""
import os
import uuid
import time
import threading
import logging
from pathlib import Path

from flask import Flask, request, jsonify, send_file
from flask_cors import CORS
from dotenv import load_dotenv

from translator import translate, TranslateError
from file_handler import translate_file, JobCancelled
import job_store

# ── 初始化 ─────────────────────────────────────────────────
load_dotenv(override=True)

# 清除代理环境变量，避免内网地址（如 HY-MT 192.168.x.x）被系统代理拦截
for _proxy_var in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY"):
    os.environ.pop(_proxy_var, None)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-7s  %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger(__name__)

app = Flask(__name__)
CORS(app, resources={r"/api/*": {"origins": "*"}})

# ── 配置 ───────────────────────────────────────────────────
BASE_DIR = Path(__file__).parent
UPLOAD_DIR = job_store.UPLOAD_DIR
OUTPUT_DIR = job_store.OUTPUT_DIR

MAX_MB = int(os.getenv("MAX_CONTENT_LENGTH_MB", "20"))
app.config["MAX_CONTENT_LENGTH"] = MAX_MB * 1024 * 1024

ALLOWED_EXTS = {"pdf", "docx", "xlsx", "pptx"}
LEGACY_EXTS = {"doc", "xls", "ppt"}
FLASK_DEBUG = os.getenv("FLASK_DEBUG", "false").lower() == "true"

# ── 并发限制 ────────────────────────────────────────────────
# HY-MT 是单卡 7B 大模型，并发 >10 后大量超时，硬性限制在 9
MAX_CONCURRENT = int(os.getenv("MAX_CONCURRENT_TRANSLATIONS", "9"))
_concurrent_semaphore = threading.Semaphore(MAX_CONCURRENT)
_concurrent_count = 0          # 当前活跃翻译数
_concurrent_count_lock = threading.Lock()


def _acquire_slot() -> bool:
    """尝试获取并发槽位，立即返回（非阻塞）。成功返回 True，已满返回 False。"""
    global _concurrent_count
    acquired = _concurrent_semaphore.acquire(blocking=False)
    if acquired:
        with _concurrent_count_lock:
            _concurrent_count += 1
    return acquired


def _release_slot():
    """释放并发槽位"""
    global _concurrent_count
    _concurrent_semaphore.release()
    with _concurrent_count_lock:
        _concurrent_count = max(0, _concurrent_count - 1)


def _get_concurrent_count() -> int:
    with _concurrent_count_lock:
        return _concurrent_count


def _get_job(job_id: str) -> dict | None:
    return job_store.get_job(job_id)


def _set_job(job_id: str, data: dict, *, persist: bool = True):
    job_store.set_job(job_id, data, persist=persist)


def _cancel_job(job_id: str) -> bool:
    return job_store.cancel_job(job_id)

# ── 工具函数 ────────────────────────────────────────────────

def allowed_file(filename: str) -> bool:
    return "." in filename and filename.rsplit(".", 1)[1].lower() in ALLOWED_EXTS


def legacy_file(filename: str) -> bool:
    return "." in filename and filename.rsplit(".", 1)[1].lower() in LEGACY_EXTS


def safe_filename(filename: str) -> str:
    """保留原始文件名但过滤危险字符"""
    import re
    name = Path(filename).stem
    ext = Path(filename).suffix
    name = re.sub(r"[^\w\u4e00-\u9fff\- ]", "_", name)[:60]
    return name + ext


def cleanup_old_files():
    """定时清理：FILE_TTL_SECONDS=0 时跳过（单机默认永久保存）。"""
    n = job_store.cleanup_expired()
    if n:
        logger.info("已清理 %d 个过期文件/任务", n)


# ══════════════════════════════════════════════════════════
#  API 路由
# ══════════════════════════════════════════════════════════

@app.route("/api/debug/env")
def debug_env():
    if not FLASK_DEBUG:
        return jsonify({"error": "接口不存在"}), 404
    proxy_vars = {k: v for k, v in os.environ.items() if "proxy" in k.lower()}
    return jsonify({
        "engine": os.getenv("TRANSLATE_ENGINE"),
        "proxies": proxy_vars,
    })


@app.route("/api/debug/socket")
def debug_socket():
    """在后端进程内直接测试 socket 连通性（仅 FLASK_DEBUG=true 时可用）"""
    if not FLASK_DEBUG:
        return jsonify({"error": "接口不存在"}), 404
    import socket as _sock
    import traceback as _tb
    from urllib.parse import urlparse as _urlparse
    base_url = os.getenv("HY_MT_BASE_URL", "http://192.168.0.201:19891")
    parsed = _urlparse(base_url)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or 80
    result = {}
    try:
        with _sock.create_connection((host, port), timeout=3) as s:
            s.sendall(
                f"GET /v1/models HTTP/1.0\r\nHost: {host}:{port}\r\nConnection: close\r\n\r\n".encode()
            )
            raw = b""
            while True:
                chunk = s.recv(4096)
                if not chunk:
                    break
                raw += chunk
        result["status"] = "ok"
        result["response"] = raw[:300].decode("utf-8", errors="replace")
    except Exception as e:
        result["status"] = "error"
        result["error"] = str(e)
        if FLASK_DEBUG:
            result["traceback"] = _tb.format_exc()
    return jsonify(result)


# ── 健康检查 ────────────────────────────────────────────────
@app.route("/api/health")
def health():
    engine = os.getenv("TRANSLATE_ENGINE", "hy_mt")
    info = {"status": "ok", "engine": engine}
    # 附带可用引擎列表
    info["engines"] = ["hy_mt", "baidu"]
    info["pdf_translator"] = (os.getenv("PDF_TRANSLATOR") or "babeldoc").strip().lower()
    info["pdf_babeldoc_fallback"] = (os.getenv("PDF_BABELDOC_FALLBACK") or "1").strip()
    _pages = (os.getenv("BABELDOC_PAGES") or "").strip()
    info["babeldoc_pages"] = _pages if _pages else "all"
    info["babeldoc_qps"] = int(os.getenv("BABELDOC_QPS", "6"))
    info["babeldoc_pool_workers"] = int(os.getenv("BABELDOC_POOL_WORKERS", "6"))
    info["babeldoc_persistent"] = (os.getenv("BABELDOC_PERSISTENT") or "1").strip() not in {
        "0", "false", "False", "no", "NO",
    }
    info["babeldoc_fast"] = (os.getenv("BABELDOC_FAST") or "1").strip().lower() not in {
        "0", "false", "no", "off",
    }
    info["translate_embedded_images"] = (os.getenv("TRANSLATE_EMBEDDED_IMAGES") or "0").strip().lower() in {
        "1", "true", "yes", "on",
    }
    try:
        from babeldoc_embedded_images import ocr_engine_name

        info["embedded_image_ocr"] = ocr_engine_name()
    except Exception:  # noqa: BLE001
        info["embedded_image_ocr"] = None
    try:
        from babeldoc_pdf import get_last_timing

        timing = get_last_timing()
        if timing:
            info["babeldoc_last_timing"] = timing
    except Exception:  # noqa: BLE001
        pass
    # FR-08 / FR-14：BabelDOC 运行时就绪探测
    try:
        from babeldoc_pdf import probe_babeldoc_runtime

        info["babeldoc_runtime"] = probe_babeldoc_runtime()
    except Exception as exc:  # noqa: BLE001
        info["babeldoc_runtime"] = {
            "ready": False,
            "last_error": str(exc)[:300],
        }
    info["office_translate_workers"] = int(os.getenv("OFFICE_TRANSLATE_WORKERS", "4"))
    # 并发状态
    info["concurrency"] = {
        "current": _get_concurrent_count(),
        "max": MAX_CONCURRENT,
        "available": MAX_CONCURRENT - _get_concurrent_count(),
    }
    # HY-MT 连通性检测（用 socket 直连，完全绕过任何代理）
    if engine == "hy_mt":
        base_url = os.getenv("HY_MT_BASE_URL", "http://192.168.0.201:19891")
        try:
            import socket as _sock, json as _json
            from urllib.parse import urlparse as _urlparse
            parsed = _urlparse(base_url)
            host = parsed.hostname
            port = parsed.port or 80
            path = "/v1/models"
            # 原生 socket HTTP GET，完全不经过代理
            with _sock.create_connection((host, port), timeout=3) as s:
                s.sendall(f"GET {path} HTTP/1.0\r\nHost: {host}:{port}\r\nConnection: close\r\n\r\n".encode())
                raw = b""
                while True:
                    chunk = s.recv(4096)
                    if not chunk:
                        break
                    raw += chunk
            body = raw.split(b"\r\n\r\n", 1)[-1]
            models = _json.loads(body).get("data", [])
            info["hy_mt_status"] = "ok"
            info["hy_mt_model"] = models[0]["id"] if models else "unknown"
        except Exception as e:
            info["hy_mt_status"] = "error"
            info["hy_mt_error"] = str(e)
    elif engine == "baidu":
        from translator import baidu_configured

        if not baidu_configured():
            info["baidu_status"] = "error"
            info["baidu_error"] = "未配置 BAIDU_APP_ID + BAIDU_API_KEY（或 APP ID + 密钥）"
        elif (os.getenv("BAIDU_HEALTH_PROBE") or "0").strip() in {"1", "true", "yes", "on"}:
            # 可选：真实请求探测（会消耗字符额度）
            try:
                from translator import _baidu

                zh, _ = _baidu("hello", "en", "zh")
                if not (zh or "").strip():
                    raise RuntimeError("empty result")
                info["baidu_status"] = "ok"
            except Exception as e:  # noqa: BLE001
                info["baidu_status"] = "error"
                info["baidu_error"] = str(e)
        else:
            info["baidu_status"] = "ok"
            info["baidu_configured"] = True
    return jsonify(info)


# ── 引擎切换（运行时动态切换，无需重启）──────────────────────
@app.route("/api/engine", methods=["GET"])
def get_engine():
    return jsonify({"engine": os.getenv("TRANSLATE_ENGINE", "hy_mt")})


@app.route("/api/engine", methods=["POST"])
def set_engine():
    body = request.get_json(silent=True) or {}
    engine = body.get("engine", "").strip()
    allowed = {"hy_mt", "baidu"}
    if engine not in allowed:
        return jsonify({"error": f"不支持的引擎，可选：{', '.join(sorted(allowed))}"}), 400
    if engine == "baidu":
        from translator import baidu_configured

        if not baidu_configured():
            return jsonify({
                "error": "未配置百度翻译：请填写 BAIDU_APP_ID + BAIDU_API_KEY（推荐），或 APP ID + 密钥",
            }), 400
    os.environ["TRANSLATE_ENGINE"] = engine
    logger.info("翻译引擎已切换为: %s", engine)
    return jsonify({"engine": engine, "message": f"已切换到 {engine} 引擎"})


# ── OpenAI 兼容桥接（供 BabelDOC 走百度等非 OpenAI 引擎）──────
@app.route("/api/openai/v1/models", methods=["GET"])
def openai_compat_models():
    engine = os.getenv("TRANSLATE_ENGINE", "hy_mt")
    model_id = "baidu-translate" if engine == "baidu" else "proxy-translate"
    return jsonify({
        "object": "list",
        "data": [{"id": model_id, "object": "model", "owned_by": "ai_transfer"}],
    })


@app.route("/api/openai/v1/chat/completions", methods=["POST"])
def openai_compat_chat():
    """把 BabelDOC 的 chat/completions 转到当前翻译引擎。"""
    body = request.get_json(silent=True) or {}
    messages = body.get("messages") or []
    user_text = ""
    for m in reversed(messages):
        if m.get("role") == "user":
            content = m.get("content") or ""
            if isinstance(content, list):
                # 兼容多段 content
                user_text = "".join(
                    (c.get("text") or "") for c in content if isinstance(c, dict)
                )
            else:
                user_text = str(content)
            break
    if not (user_text or "").strip():
        return jsonify({"error": "empty user content"}), 400

    model = str(body.get("model") or "baidu-translate")
    src, tgt = "auto", "zh"
    # model 形如 baidu-translate|auto|zh
    parts = model.split("|")
    if len(parts) >= 3:
        src, tgt = parts[1] or "auto", parts[2] or "zh"
    elif len(parts) == 2:
        tgt = parts[1] or "zh"
    src = request.args.get("src") or src
    tgt = request.args.get("tgt") or tgt

    try:
        result = translate(user_text, src=src, tgt=tgt)
    except Exception as e:  # noqa: BLE001
        return jsonify({"error": {"message": str(e), "type": "translate_error"}}), 502

    return jsonify({
        "id": "chatcmpl-local",
        "object": "chat.completion",
        "model": model,
        "choices": [{
            "index": 0,
            "message": {"role": "assistant", "content": result},
            "finish_reason": "stop",
        }],
        "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
    })


# ── 文本翻译 ────────────────────────────────────────────────
@app.route("/api/translate/text", methods=["POST"])
def translate_text():
    """
    POST /api/translate/text
    Body: { "text": str, "src": str, "tgt": str }
    Response: { "result": str, "detected": str|null }
    """
    body = request.get_json(silent=True) or {}
    text = (body.get("text") or "").strip()
    src = body.get("src", "auto")
    tgt = body.get("tgt", "zh")

    if not text:
        return jsonify({"error": "text 不能为空"}), 400
    if len(text) > 5000:
        return jsonify({"error": "文本超过 5000 字符限制"}), 400

    if not _acquire_slot():
        current = _get_concurrent_count()
        logger.warning("并发限制触发: 当前活跃翻译 %d / %d", current, MAX_CONCURRENT)
        return jsonify({
            "error": f"当前翻译请求过多（最大并发 {MAX_CONCURRENT}），请稍后重试",
            "code": "RATE_LIMIT_EXCEEDED",
            "max_concurrent": MAX_CONCURRENT,
            "current": current,
        }), 429

    try:
        result, detected = translate(text, src, tgt, return_detected=True)
    except TranslateError as e:
        logger.warning("文本翻译失败: %s", e)
        return jsonify({"error": str(e)}), 502
    except Exception as e:
        logger.exception("文本翻译异常")
        return jsonify({"error": "翻译服务暂时不可用，请稍后重试"}), 500
    finally:
        _release_slot()

    return jsonify({"result": result, "detected": detected})


# ── 文件上传并启动翻译任务 ───────────────────────────────────
@app.route("/api/translate/file/upload", methods=["POST"])
def upload_file():
    """
    POST /api/translate/file/upload  (multipart/form-data)
    Fields: file, src, tgt, translate_images (可选, 0/1；默认关；仅 PDF 内嵌图文字)
    Response: { "job_id": str }
    """
    if "file" not in request.files:
        return jsonify({"error": "未收到文件"}), 400

    f = request.files["file"]
    if not f.filename:
        return jsonify({"error": "文件名为空"}), 400
    if legacy_file(f.filename):
        return jsonify({
            "error": "不支持旧版 Office 格式（.doc/.xls/.ppt），请另存为 .docx/.xlsx/.pptx 后上传",
        }), 400
    if not allowed_file(f.filename):
        return jsonify({"error": "不支持的文件格式，请上传 PDF/Word/Excel/PPT（.docx/.xlsx/.pptx）"}), 400

    src = request.form.get("src", "auto")
    tgt = request.form.get("tgt", "zh")
    # 文档内嵌图片文字翻译：请求显式传参优先；否则看环境默认（默认关）
    _ti = (request.form.get("translate_images") or "").strip().lower()
    if _ti in {"1", "true", "yes", "on"}:
        translate_images = True
    elif _ti in {"0", "false", "no", "off"}:
        translate_images = False
    else:
        translate_images = (os.getenv("TRANSLATE_EMBEDDED_IMAGES") or "0").strip().lower() in {
            "1", "true", "yes", "on",
        }

    # 保存上传/译文到独立目录；文件名带 job_id 前缀避免冲突，保留可读原名
    job_id = str(uuid.uuid4())
    short_id = job_id.replace("-", "")[:8]
    orig_name = safe_filename(f.filename)
    ext = Path(orig_name).suffix
    stem = Path(orig_name).stem
    upload_path = UPLOAD_DIR / f"{short_id}_{orig_name}"
    t_save0 = time.perf_counter()
    f.save(upload_path)
    save_upload_sec = round(time.perf_counter() - t_save0, 3)
    file_size = upload_path.stat().st_size

    out_name = f"{stem}_translated{ext}"
    out_path = OUTPUT_DIR / f"{short_id}_{out_name}"

    # 并发检查：超出限制时拒绝新任务
    if not _acquire_slot():
        upload_path.unlink(missing_ok=True)
        current = _get_concurrent_count()
        logger.warning("文件翻译并发限制触发: 当前 %d / %d", current, MAX_CONCURRENT)
        return jsonify({
            "error": f"当前翻译任务过多（最大并发 {MAX_CONCURRENT}），请稍后重试",
            "code": "RATE_LIMIT_EXCEEDED",
            "max_concurrent": MAX_CONCURRENT,
            "current": current,
        }), 429

    now = time.time()
    _set_job(job_id, {
        "status": "uploading",
        "progress": 0,
        "orig_name": orig_name,
        "out_name": out_name,
        "upload_path": str(upload_path),
        "out_path": str(out_path),
        "src": src,
        "tgt": tgt,
        "translate_images": translate_images,
        "file_size": file_size,
        "error": None,
        "cancelled": False,
        "created_at": now,
        "started_at": now,
        "timing_extras": {
            "save_upload": save_upload_sec,
        },
    })

    thread = threading.Thread(
        target=_run_file_translation,
        args=(job_id, str(upload_path), str(out_path), src, tgt, translate_images),
        daemon=True,
    )
    thread.start()

    return jsonify({"job_id": job_id})


def _run_file_translation(job_id: str, upload_path: str, out_path: str,
                           src: str, tgt: str, translate_images: bool = False):
    """后台线程：执行文件翻译（退出时自动释放并发槽位）"""
    from timing_util import enrich_timing, label_for

    job = _get_job(job_id)
    if not job:
        _release_slot()
        return
    t0 = time.time()
    extras = dict(job.get("timing_extras") or {})
    translate_images = bool(job.get("translate_images", translate_images))
    # 开始翻译：立即落盘一次；随后进度只写内存
    job_store.take_persist_seconds()  # 清零，本任务单独累计
    _set_job(job_id, {
        **job,
        "status": "translating",
        "progress": 5,
        "started_at": t0,
        "translate_images": translate_images,
        "timing": enrich_timing({"stages": {}}, extras=extras),
    }, persist=True)

    def progress_cb(pct: int, meta: dict | None = None):
        job = _get_job(job_id)
        if not job or job.get("cancelled"):
            return
        elapsed = round(time.time() - t0, 1)
        keep = bool(meta and meta.get("keep_progress"))
        cur_pct = job.get("progress") or 5
        if keep or pct < 0:
            new_pct = cur_pct
        else:
            new_pct = max(5, min(int(pct), 95))

        timing = dict(job.get("timing") or {})
        stages = dict(timing.get("stages") or {})
        extras_now = dict(job.get("timing_extras") or {})
        if meta:
            if meta.get("stages"):
                for k, v in meta["stages"].items():
                    try:
                        stages[k] = float(v)
                    except (TypeError, ValueError):
                        pass
            stage = meta.get("stage")
            if stage:
                timing["current_stage"] = stage
                timing["current_stage_label"] = meta.get("stage_label") or label_for(
                    str(stage)
                )
                if meta.get("stage_seconds") is not None and "stages" not in meta:
                    try:
                        stages[str(stage)] = stages.get(str(stage), 0.0) + float(
                            meta["stage_seconds"]
                        )
                    except (TypeError, ValueError):
                        pass
        timing["stages"] = stages
        timing = enrich_timing(timing, extras=extras_now)
        timing["wall_elapsed"] = elapsed
        timing["elapsed"] = elapsed
        update = {
            **job,
            "progress": new_pct,
            "elapsed": elapsed,
            "timing": timing,
        }
        if meta:
            if meta.get("pdf_pipeline"):
                update["pdf_pipeline"] = meta["pdf_pipeline"]
            if "pdf_fallback_reason" in meta:
                update["pdf_fallback_reason"] = meta.get("pdf_fallback_reason")
            if meta.get("babeldoc_tiktoken_mode"):
                update["babeldoc_tiktoken_mode"] = meta["babeldoc_tiktoken_mode"]
            if meta.get("babeldoc_mode"):
                update["babeldoc_mode"] = meta["babeldoc_mode"]
        # 进度更新不阻塞写 history，避免拖慢 IPC / worker
        _set_job(job_id, update, persist=False)

    def cancel_check() -> bool:
        job = _get_job(job_id)
        return bool(job and job.get("cancelled"))

    def _finalize_job(update: dict):
        """终态：合并写盘耗时后强制 persist。"""
        job = _get_job(job_id) or {}
        timing = dict(update.get("timing") or job.get("timing") or {})
        stages = dict(timing.get("stages") or {})
        persist_sec = job_store.take_persist_seconds()
        if persist_sec >= 0.001:
            stages["job_persist"] = round(
                stages.get("job_persist", 0.0) + persist_sec, 3
            )
        extras_now = dict(job.get("timing_extras") or {})
        wall = update.get("elapsed")
        if wall is not None:
            known = {
                "setup_config", "stage_gap", "copy_output", "job_persist",
                "pipeline_overhead",
            }
            babel_sum = sum(
                float(v) for k, v in stages.items()
                if k not in known
            )
            meta_sum = sum(float(stages.get(k, 0) or 0) for k in (
                "setup_config", "stage_gap", "copy_output", "job_persist",
            ))
            residual = round(max(0.0, float(wall) - babel_sum - meta_sum), 2)
            # 仅残留仍大时展示，避免噪声
            if residual >= 0.5 and (babel_sum + meta_sum) < float(wall) * 0.95:
                stages["pipeline_overhead"] = residual
            else:
                stages.pop("pipeline_overhead", None)
            timing["stages"] = stages
            timing["wall_elapsed"] = wall
            timing["elapsed"] = wall
            timing["current_stage"] = None
            timing["current_stage_label"] = None
            timing = enrich_timing(timing, extras=extras_now)
            update = {**update, "timing": timing}
        _set_job(job_id, {**job, **update}, persist=True)

    try:
        translate_file(
            src_path=upload_path,
            out_path=out_path,
            src_lang=src,
            tgt_lang=tgt,
            translate_fn=translate,
            progress_cb=progress_cb,
            cancel_check=cancel_check,
            translate_images=translate_images,
        )
        job = _get_job(job_id)
        wall = round(time.time() - t0, 1)
        if job and job.get("cancelled"):
            if not job_store.persist_enabled():
                Path(out_path).unlink(missing_ok=True)
            _finalize_job({
                "status": "cancelled",
                "error": "任务已取消",
                "elapsed": wall,
                "finished_at": time.time(),
            })
            logger.info("文件翻译已取消: job=%s", job_id)
        elif job:
            timing = dict(job.get("timing") or {})
            try:
                from babeldoc_pdf import get_last_timing

                last = get_last_timing() or {}
                if last.get("stages"):
                    timing["stages"] = last["stages"]
                if last.get("elapsed") is not None:
                    timing["babeldoc_elapsed"] = last["elapsed"]
                if last.get("fast") is not None:
                    timing["fast"] = last["fast"]
            except Exception:  # noqa: BLE001
                pass
            timing["wall_elapsed"] = wall
            timing["elapsed"] = wall
            _finalize_job({
                "status": "done",
                "progress": 100,
                "elapsed": wall,
                "timing": timing,
                "finished_at": time.time(),
            })
            logger.info("文件翻译完成: job=%s elapsed=%ss", job_id, wall)
    except JobCancelled:
        job = _get_job(job_id)
        wall = round(time.time() - t0, 1)
        if not job_store.persist_enabled():
            Path(out_path).unlink(missing_ok=True)
        if job:
            _finalize_job({
                "status": "cancelled",
                "error": "任务已取消",
                "elapsed": wall,
                "finished_at": time.time(),
            })
        logger.info("文件翻译已取消: job=%s", job_id)
    except TranslateError as e:
        logger.warning("文件翻译 TranslateError: %s", e)
        job = _get_job(job_id)
        if job:
            _finalize_job({
                "status": "error",
                "error": str(e),
                "elapsed": round(time.time() - t0, 1),
                "finished_at": time.time(),
            })
    except Exception:
        logger.exception("文件翻译异常: job=%s", job_id)
        job = _get_job(job_id)
        if job:
            _finalize_job({
                "status": "error",
                "error": "文件翻译失败，请检查文件内容后重试",
                "elapsed": round(time.time() - t0, 1),
                "finished_at": time.time(),
            })
    finally:
        # 单机持久化：保留上传原文件；非持久化模式才删除
        if not job_store.persist_enabled():
            try:
                Path(upload_path).unlink(missing_ok=True)
            except OSError:
                pass
        _release_slot()


# ── 查询翻译进度 ────────────────────────────────────────────
@app.route("/api/translate/file/status/<job_id>")
def file_status(job_id: str):
    """
    GET /api/translate/file/status/<job_id>
    Response: { "status": "uploading"|"translating"|"done"|"error",
                "progress": 0-100,
                "error": str|null }
    """
    job = _get_job(job_id)
    if not job:
        return jsonify({"error": "任务不存在或已过期"}), 404
    # 进行中刷新墙钟已用时
    if job.get("status") == "translating" and job.get("started_at"):
        job = {
            **job,
            "elapsed": round(time.time() - float(job["started_at"]), 1),
        }
    payload = {
        "status": job["status"],
        "progress": job["progress"],
        "error": job.get("error"),
        "elapsed": job.get("elapsed"),
        "orig_name": job.get("orig_name"),
        "out_name": job.get("out_name"),
    }
    # FR-06 / FR-13：PDF 管线可观测字段
    for key in (
        "pdf_pipeline",
        "pdf_fallback_reason",
        "babeldoc_tiktoken_mode",
        "babeldoc_mode",
    ):
        if job.get(key) is not None:
            payload[key] = job.get(key)
    timing = job_store.public_timing(job)
    if timing:
        payload["timing"] = timing
    if job.get("timing", {}).get("current_stage_label") or job.get("timing", {}).get(
        "current_stage"
    ):
        payload["current_stage"] = (
            job["timing"].get("current_stage_label")
            or job["timing"].get("current_stage")
        )
    return jsonify(payload)


@app.route("/api/translate/file/meta/<job_id>", methods=["POST"])
def file_meta(job_id: str):
    """客户端补充耗时（如上传往返时间）。Body: { upload_sec: number }"""
    from timing_util import enrich_timing

    job = _get_job(job_id)
    if not job:
        return jsonify({"error": "任务不存在或已过期"}), 404
    body = request.get_json(silent=True) or {}
    extras = dict(job.get("timing_extras") or {})
    if "upload_sec" in body:
        try:
            extras["upload"] = round(float(body["upload_sec"]), 3)
        except (TypeError, ValueError):
            return jsonify({"error": "upload_sec 无效"}), 400
    timing = dict(job.get("timing") or {})
    extras_use = dict(extras)
    if "upload" in extras_use:
        extras_use.pop("save_upload", None)
    timing = enrich_timing(timing, extras=extras_use)
    _set_job(job_id, {
        **job,
        "timing_extras": extras,
        "timing": timing,
    }, persist=False)
    return jsonify({"ok": True, "timing": job_store.public_timing(_get_job(job_id) or {})})


@app.route("/api/translate/file/history")
def file_history():
    """GET /api/translate/file/history?limit=50 — 单机历史任务列表"""
    try:
        limit = int(request.args.get("limit", "50"))
    except ValueError:
        limit = 50
    return jsonify({"items": job_store.list_jobs(limit=limit)})


@app.route("/api/translate/file/history/<job_id>", methods=["DELETE"])
def file_history_delete_one(job_id: str):
    """删除单条翻译记录及关联文件。"""
    result = job_store.delete_jobs([job_id])
    if result["count"] == 0:
        return jsonify({"error": "任务不存在或已删除"}), 404
    return jsonify({"ok": True, **result})


@app.route("/api/translate/file/history/delete", methods=["POST"])
def file_history_delete_batch():
    """
    批量删除翻译记录。
    Body: { "job_ids": ["uuid", ...] }
    """
    body = request.get_json(silent=True) or {}
    ids = body.get("job_ids") or body.get("ids") or []
    if not isinstance(ids, list) or not ids:
        return jsonify({"error": "job_ids 不能为空"}), 400
    ids = [str(x).strip() for x in ids if str(x).strip()]
    if not ids:
        return jsonify({"error": "job_ids 不能为空"}), 400
    if len(ids) > 200:
        return jsonify({"error": "单次最多删除 200 条"}), 400
    result = job_store.delete_jobs(ids)
    return jsonify({"ok": True, **result})


@app.route("/api/translate/file/cancel/<job_id>", methods=["POST"])
def file_cancel(job_id: str):
    """取消进行中的文件翻译任务"""
    if not _cancel_job(job_id):
        job = _get_job(job_id)
        if not job:
            return jsonify({"error": "任务不存在或已过期"}), 404
        return jsonify({"error": "任务已结束，无法取消"}), 400
    return jsonify({"status": "cancelled", "message": "取消请求已发送"})


# ── 下载译文 / 原文 ──────────────────────────────────────────
@app.route("/api/translate/file/download/<job_id>")
def file_download(job_id: str):
    """
    GET /api/translate/file/download/<job_id>?kind=out|src&inline=0|1
    kind=out 下载译文（默认）；kind=src 下载上传原文件
    inline=1 时浏览器内联预览（在线阅读用）
    """
    job = _get_job(job_id)
    if not job:
        return jsonify({"error": "任务不存在或已过期"}), 404

    kind = (request.args.get("kind") or "out").strip().lower()
    inline = (request.args.get("inline") or "0").strip().lower() in {
        "1", "true", "yes", "on",
    }

    if kind == "src":
        path = Path(job.get("upload_path") or "")
        name = job.get("orig_name") or path.name
        if not path.exists():
            return jsonify({"error": "原文件不存在"}), 410
        return send_file(
            path,
            as_attachment=not inline,
            download_name=name,
            mimetype=_guess_mime(name),
            max_age=0,
        )

    if job["status"] != "done":
        return jsonify({"error": "文件尚未翻译完成"}), 400

    out_path = Path(job["out_path"])
    if not out_path.exists():
        return jsonify({"error": "译文文件不存在"}), 410

    return send_file(
        out_path,
        as_attachment=not inline,
        download_name=job["out_name"],
        mimetype=_guess_mime(job.get("out_name") or out_path.name),
        max_age=0,
    )


def _guess_mime(filename: str) -> str | None:
    ext = Path(filename or "").suffix.lower()
    return {
        ".pdf": "application/pdf",
        ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    }.get(ext)


# ══════════════════════════════════════════════════════════
#  错误处理
# ══════════════════════════════════════════════════════════

@app.errorhandler(413)
def too_large(e):
    return jsonify({"error": f"文件超过 {MAX_MB}MB 限制，请压缩后重新上传"}), 413


@app.errorhandler(404)
def not_found(e):
    return jsonify({"error": "接口不存在"}), 404


@app.errorhandler(405)
def method_not_allowed(e):
    return jsonify({"error": "请求方式不正确"}), 405


# ══════════════════════════════════════════════════════════
#  启动
# ══════════════════════════════════════════════════════════

def _start_cleanup_scheduler():
    """TTL>0 时每 10 分钟清理；单机默认 TTL=0 不清理。"""
    if job_store.file_ttl_seconds() <= 0:
        logger.info("文件持久化开启（FILE_TTL_SECONDS=0），跳过定时清理")
        return

    def loop():
        while True:
            time.sleep(600)
            cleanup_old_files()

    t = threading.Thread(target=loop, daemon=True)
    t.start()


if __name__ == "__main__":
    _start_cleanup_scheduler()
    port = int(os.getenv("FLASK_PORT", "5000"))
    host = os.getenv("FLASK_HOST", "127.0.0.1")
    debug = FLASK_DEBUG
    logger.info("简译后端启动 → http://%s:%d", host, port)
    logger.info("翻译引擎: %s", os.getenv("TRANSLATE_ENGINE", "hy_mt"))
    logger.info(
        "文件持久化: persist=%s ttl=%ss",
        job_store.persist_enabled(),
        job_store.file_ttl_seconds(),
    )
    app.run(host=host, port=port, debug=debug)
