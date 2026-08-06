"""
单机版任务/文件持久化。

- 上传与译文分别落盘到 uploads/、outputs/
- 任务元数据写入 jobs/history.json（重启可恢复下载）
- FILE_TTL_SECONDS=0 或 PERSIST_FILES=1 时不做过期清理
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent
UPLOAD_DIR = BASE_DIR / "uploads"
OUTPUT_DIR = BASE_DIR / "outputs"
JOBS_DIR = BASE_DIR / "jobs"
HISTORY_PATH = JOBS_DIR / "history.json"

UPLOAD_DIR.mkdir(exist_ok=True)
OUTPUT_DIR.mkdir(exist_ok=True)
JOBS_DIR.mkdir(exist_ok=True)

_lock = threading.Lock()
_jobs: dict[str, dict] = {}
_dirty = False
_last_persist_at = time.time()
_persist_seconds_acc = 0.0  # 累计写盘耗时（秒），供调试/任务 timing
_PERSIST_DEBOUNCE_SEC = 2.0


def persist_enabled() -> bool:
    if os.environ.get("PERSIST_FILES", "1").strip().lower() in {
        "0", "false", "no", "off",
    }:
        return False
    return True


def take_persist_seconds() -> float:
    """取出并清零累计写盘耗时。"""
    global _persist_seconds_acc
    with _lock:
        sec = _persist_seconds_acc
        _persist_seconds_acc = 0.0
        return round(sec, 3)


def file_ttl_seconds() -> int:
    """0 = 永不过期（单机默认）。"""
    try:
        return int(os.environ.get("FILE_TTL_SECONDS", "0"))
    except ValueError:
        return 0


def _load_history() -> None:
    if not HISTORY_PATH.exists():
        return
    try:
        data = json.loads(HISTORY_PATH.read_text(encoding="utf-8"))
        if isinstance(data, list):
            for item in data:
                jid = item.get("job_id")
                if jid:
                    _jobs[jid] = item
            logger.info("已加载历史任务 %d 条", len(_jobs))
    except Exception:  # noqa: BLE001
        logger.warning("加载 history.json 失败", exc_info=True)


def _save_history_unlocked() -> None:
    """按 created_at 倒序写盘（最多保留 2000 条）。"""
    global _dirty, _last_persist_at, _persist_seconds_acc
    items = sorted(
        _jobs.values(),
        key=lambda j: j.get("created_at") or 0,
        reverse=True,
    )[:2000]
    t0 = time.perf_counter()
    tmp = HISTORY_PATH.with_suffix(".tmp")
    tmp.write_text(
        json.dumps(items, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    tmp.replace(HISTORY_PATH)
    _persist_seconds_acc += time.perf_counter() - t0
    _dirty = False
    _last_persist_at = time.time()


def get_job(job_id: str) -> dict | None:
    with _lock:
        job = _jobs.get(job_id)
        return dict(job) if job else None


def set_job(
    job_id: str,
    data: dict,
    *,
    persist: bool = True,
) -> None:
    """
    persist=False: 只更新内存（翻译进度用）；dirty 且距上次写盘 ≥2s 时防抖落盘。
    persist=True:  立即写入 history.json（创建/完成/失败/取消）。
    """
    global _dirty
    with _lock:
        data = {**data, "job_id": job_id}
        _jobs[job_id] = data
        if not persist_enabled():
            return
        if not persist:
            _dirty = True
            if (time.time() - _last_persist_at) >= _PERSIST_DEBOUNCE_SEC:
                try:
                    _save_history_unlocked()
                except Exception:  # noqa: BLE001
                    logger.warning("防抖写入 history.json 失败", exc_info=True)
            return
        try:
            _save_history_unlocked()
        except Exception:  # noqa: BLE001
            logger.warning("写入 history.json 失败", exc_info=True)


def flush_history() -> None:
    """强制把内存任务刷到 history.json。"""
    with _lock:
        if not persist_enabled():
            return
        try:
            _save_history_unlocked()
        except Exception:  # noqa: BLE001
            logger.warning("flush history.json 失败", exc_info=True)


def cancel_job(job_id: str) -> bool:
    with _lock:
        job = _jobs.get(job_id)
        if not job:
            return False
        if job.get("status") in ("done", "error", "cancelled"):
            return False
        job["cancelled"] = True
        return True


def _unlink_job_files(job: dict) -> None:
    for key in ("out_path", "upload_path"):
        p = job.get(key)
        if not p:
            continue
        try:
            Path(p).unlink(missing_ok=True)
        except OSError:
            logger.warning("删除任务文件失败: %s", p, exc_info=True)
    # BabelDOC 临时目录（若存在）
    out = job.get("out_path")
    if out:
        work = Path(out).parent / f".babeldoc_{Path(out).stem}"
        if work.is_dir():
            import shutil

            try:
                shutil.rmtree(work, ignore_errors=True)
            except Exception:  # noqa: BLE001
                pass


def delete_jobs(job_ids: list[str]) -> dict:
    """
    删除历史任务及关联文件。
    进行中的任务会先标记取消再删除元数据（文件可能仍被占用，尽力删除）。
    """
    deleted: list[str] = []
    missing: list[str] = []
    with _lock:
        for jid in job_ids:
            jid = (jid or "").strip()
            if not jid:
                continue
            job = _jobs.pop(jid, None)
            if not job:
                missing.append(jid)
                continue
            if job.get("status") in ("translating", "uploading"):
                job["cancelled"] = True
            _unlink_job_files(job)
            deleted.append(jid)
        if deleted:
            try:
                _save_history_unlocked()
            except Exception:  # noqa: BLE001
                logger.warning("删除后写 history 失败", exc_info=True)
    return {"deleted": deleted, "missing": missing, "count": len(deleted)}


def list_jobs(limit: int = 50) -> list[dict]:
    with _lock:
        items = sorted(
            _jobs.values(),
            key=lambda j: j.get("created_at") or 0,
            reverse=True,
        )[: max(1, min(limit, 200))]
        # 对外精简字段
        out = []
        for j in items:
            out.append({
                "job_id": j.get("job_id"),
                "status": j.get("status"),
                "progress": j.get("progress"),
                "orig_name": j.get("orig_name"),
                "out_name": j.get("out_name"),
                "src": j.get("src"),
                "tgt": j.get("tgt"),
                "created_at": j.get("created_at"),
                "finished_at": j.get("finished_at"),
                "elapsed": j.get("elapsed"),
                "file_size": j.get("file_size"),
                "error": j.get("error"),
                "pdf_pipeline": j.get("pdf_pipeline"),
                "pdf_fallback_reason": j.get("pdf_fallback_reason"),
                "has_output": bool(
                    j.get("out_path") and Path(j["out_path"]).exists()
                ),
                "has_upload": bool(
                    j.get("upload_path") and Path(j["upload_path"]).exists()
                ),
            })
        return out


def cleanup_expired() -> int:
    """按 TTL 清理；TTL=0 或持久化开启且 TTL=0 时跳过。"""
    ttl = file_ttl_seconds()
    if ttl <= 0:
        return 0
    now = time.time()
    removed = 0
    for d in (UPLOAD_DIR, OUTPUT_DIR):
        for f in d.iterdir():
            if not f.is_file():
                continue
            # 保留元数据
            if f.name in {"history.json", "history.tmp"}:
                continue
            try:
                if now - f.stat().st_mtime > ttl:
                    f.unlink()
                    removed += 1
            except OSError:
                pass

    with _lock:
        expired = [
            jid
            for jid, job in _jobs.items()
            if now - (job.get("created_at") or now) > ttl
            and job.get("status") in {"done", "error", "cancelled"}
        ]
        for jid in expired:
            job = _jobs.pop(jid, None) or {}
            for key in ("out_path", "upload_path"):
                p = job.get(key)
                if p:
                    try:
                        Path(p).unlink(missing_ok=True)
                    except OSError:
                        pass
            removed += 1
        if expired:
            try:
                _save_history_unlocked()
            except Exception:  # noqa: BLE001
                logger.warning("清理后写 history 失败", exc_info=True)
    return removed


def public_timing(job: dict) -> dict[str, Any] | None:
    timing = job.get("timing")
    elapsed = job.get("elapsed")
    extras = job.get("timing_extras")
    if not timing and elapsed is None and not extras:
        return None
    try:
        from timing_util import enrich_timing

        # 客户端上报了「文件上传」时，不再单独展示服务端 save（避免重复）
        extras_use = dict(extras or {})
        if "upload" in extras_use:
            extras_use.pop("save_upload", None)
        out = enrich_timing(
            dict(timing) if isinstance(timing, dict) else {},
            extras=extras_use or None,
        )
    except Exception:  # noqa: BLE001
        out = dict(timing) if isinstance(timing, dict) else {}
    if elapsed is not None:
        out.setdefault("elapsed", elapsed)
        out["wall_elapsed"] = elapsed
        # 含上传的总计（若有）
        upload_sec = (extras or {}).get("upload")
        if upload_sec is not None:
            try:
                out["total_with_upload"] = round(
                    float(elapsed) + float(upload_sec), 1
                )
            except (TypeError, ValueError):
                pass
    return out or None


# 启动时加载
_load_history()
