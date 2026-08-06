"""
P1 BabelDOC 单元/契约测试（不依赖 HY-MT / 真 PDF 翻译）。

覆盖：
  AC-03  fallback=1 → pdf_pipeline=simple_fallback
  AC-04  fallback=0 → 抛错（由上层标 error）
  AC-05  JobCancelled 不回退
  AC-07  并发满 → 429（app 契约，需 flask test client）
  FR-08  health babeldoc_runtime schema
  OQ-01  未知语言码失败
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
BACKEND = REPO / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))


class TestPdfPipelineMetadata(unittest.TestCase):
    """AC-03 / AC-04 / AC-05 — process_pdf_routed 元数据与取消语义。"""

    def setUp(self):
        self._env = {
            "PDF_TRANSLATOR": "babeldoc",
            "PDF_BABELDOC_FALLBACK": "1",
        }
        self._patchers = [
            mock.patch.dict(os.environ, self._env, clear=False),
        ]
        for p in self._patchers:
            p.start()

    def tearDown(self):
        for p in self._patchers:
            p.stop()

    def _collect_meta(self):
        meta_events = []

        def progress_cb(pct, meta=None):
            if meta:
                meta_events.append(dict(meta))

        return meta_events, progress_cb

    def test_ac03_fallback_emits_simple_fallback(self):
        from file_handler import process_pdf_routed

        meta_events, progress_cb = self._collect_meta()
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "in.pdf"
            out = Path(td) / "out.pdf"
            src.write_bytes(b"%PDF-1.4 stub")
            # simple 需要真实 PDF；mock simple 与 babeldoc
            with mock.patch(
                "babeldoc_pdf.process_pdf_babeldoc",
                side_effect=RuntimeError("boom-babeldoc"),
            ), mock.patch(
                "file_handler.process_pdf_simple",
            ) as simple:
                process_pdf_routed(
                    str(src), str(out), "en", "zh",
                    translate_fn=lambda *a, **k: "x",
                    progress_cb=progress_cb,
                )
                simple.assert_called_once()

        pipelines = [m.get("pdf_pipeline") for m in meta_events if m.get("pdf_pipeline")]
        self.assertIn("simple_fallback", pipelines)
        reasons = [
            m.get("pdf_fallback_reason")
            for m in meta_events
            if m.get("pdf_fallback_reason")
        ]
        self.assertTrue(any("boom-babeldoc" in (r or "") for r in reasons))

    def test_ac04_fallback_disabled_raises(self):
        from file_handler import process_pdf_routed

        os.environ["PDF_BABELDOC_FALLBACK"] = "0"
        meta_events, progress_cb = self._collect_meta()
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "in.pdf"
            out = Path(td) / "out.pdf"
            src.write_bytes(b"%PDF-1.4 stub")
            with mock.patch(
                "babeldoc_pdf.process_pdf_babeldoc",
                side_effect=RuntimeError("boom-no-fallback"),
            ), mock.patch("file_handler.process_pdf_simple") as simple:
                with self.assertRaises(RuntimeError):
                    process_pdf_routed(
                        str(src), str(out), "en", "zh",
                        translate_fn=lambda *a, **k: "x",
                        progress_cb=progress_cb,
                    )
                simple.assert_not_called()
        pipelines = [m.get("pdf_pipeline") for m in meta_events if m.get("pdf_pipeline")]
        self.assertNotIn("simple_fallback", pipelines)

    def test_ac05_cancel_does_not_fallback(self):
        from file_handler import JobCancelled, process_pdf_routed

        meta_events, progress_cb = self._collect_meta()
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "in.pdf"
            out = Path(td) / "out.pdf"
            src.write_bytes(b"%PDF-1.4 stub")
            with mock.patch(
                "babeldoc_pdf.process_pdf_babeldoc",
                side_effect=JobCancelled("任务已取消"),
            ), mock.patch("file_handler.process_pdf_simple") as simple:
                with self.assertRaises(JobCancelled):
                    process_pdf_routed(
                        str(src), str(out), "en", "zh",
                        translate_fn=lambda *a, **k: "x",
                        progress_cb=progress_cb,
                    )
                simple.assert_not_called()
        pipelines = [m.get("pdf_pipeline") for m in meta_events if m.get("pdf_pipeline")]
        self.assertEqual(pipelines, [])

    def test_forced_simple_pipeline(self):
        from file_handler import process_pdf_routed

        os.environ["PDF_TRANSLATOR"] = "simple"
        meta_events, progress_cb = self._collect_meta()
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "in.pdf"
            out = Path(td) / "out.pdf"
            src.write_bytes(b"%PDF-1.4 stub")
            with mock.patch("file_handler.process_pdf_simple") as simple:
                process_pdf_routed(
                    str(src), str(out), "en", "zh",
                    translate_fn=lambda *a, **k: "x",
                    progress_cb=progress_cb,
                )
                simple.assert_called_once()
        pipelines = [m.get("pdf_pipeline") for m in meta_events if m.get("pdf_pipeline")]
        self.assertIn("simple", pipelines)

    def test_babeldoc_success_emits_babeldoc(self):
        from file_handler import process_pdf_routed

        meta_events, progress_cb = self._collect_meta()
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "in.pdf"
            out = Path(td) / "out.pdf"
            src.write_bytes(b"%PDF-1.4 stub")
            with mock.patch("babeldoc_pdf.process_pdf_babeldoc") as bd:
                process_pdf_routed(
                    str(src), str(out), "en", "zh",
                    translate_fn=lambda *a, **k: "x",
                    progress_cb=progress_cb,
                )
                bd.assert_called_once()
        pipelines = [m.get("pdf_pipeline") for m in meta_events if m.get("pdf_pipeline")]
        self.assertIn("babeldoc", pipelines)


class TestHealthRuntimeSchema(unittest.TestCase):
    """AC-02 / FR-08 — probe + health schema（mock 探针）。"""

    def test_probe_missing_python(self):
        from babeldoc_pdf import probe_babeldoc_runtime

        with mock.patch(
            "babeldoc_pdf._default_babeldoc_python",
            return_value="/nonexistent/python-xyz",
        ), mock.patch("babeldoc_pdf._READY_CACHE", None), mock.patch(
            "babeldoc_pdf._READY_CACHE_AT", 0.0
        ):
            result = probe_babeldoc_runtime(force=True)
        self.assertFalse(result["ready"])
        self.assertFalse(result["python_exists"])
        self.assertIn("python", result)
        self.assertIn("tiktoken_mode", result)
        self.assertIn("cache_ttl_sec", result)

    def test_health_includes_runtime(self):
        # Flask test client
        os.environ.setdefault("TRANSLATE_ENGINE", "hy_mt")
        from app import app

        fake = {
            "ready": True,
            "python": "/fake/python",
            "python_exists": True,
            "pdf2zh_import_ok": True,
            "tiktoken_mode": "approximate",
            "daemon_alive": False,
            "last_error": None,
            "checked_at": 1.0,
            "cache_ttl_sec": 30,
        }
        with mock.patch("babeldoc_pdf.probe_babeldoc_runtime", return_value=fake):
            client = app.test_client()
            resp = client.get("/api/health")
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertEqual(data.get("status"), "ok")
        self.assertIn("babeldoc_runtime", data)
        self.assertEqual(data["babeldoc_runtime"]["python_exists"], True)
        self.assertIn("pdf_translator", data)


class TestConcurrency429(unittest.TestCase):
    """AC-07 — 打满并发返回 429。"""

    def test_rate_limit_exceeded(self):
        import app as app_mod

        # 占满所有槽位
        held = []
        while app_mod._acquire_slot():
            held.append(True)
        try:
            client = app_mod.app.test_client()
            # 文本翻译也会抢槽
            resp = client.post(
                "/api/translate/text",
                json={"text": "hi", "src": "en", "tgt": "zh"},
            )
            self.assertEqual(resp.status_code, 429)
            body = resp.get_json()
            self.assertEqual(body.get("code"), "RATE_LIMIT_EXCEEDED")
        finally:
            for _ in held:
                app_mod._release_slot()


class TestLangMapping(unittest.TestCase):
    """OQ-01 / FR-10。"""

    def test_unknown_lang_raises(self):
        from babeldoc_worker import _map_lang

        with self.assertRaises(ValueError):
            _map_lang("xx-UNKNOWN", is_source=True)

    def test_known_langs(self):
        from babeldoc_worker import _map_lang

        self.assertEqual(_map_lang("zh", is_source=False), "zh-CN")
        self.assertEqual(_map_lang("jp", is_source=True), "ja")
        self.assertEqual(_map_lang("auto", is_source=True), "en")


class TestFileStatusFields(unittest.TestCase):
    """status API 暴露 pdf_pipeline。"""

    def test_status_exposes_pipeline(self):
        import app as app_mod
        import job_store

        jid = "test-pipeline-job-001"
        job_store.set_job(jid, {
            "job_id": jid,
            "status": "done",
            "progress": 100,
            "error": None,
            "pdf_pipeline": "simple_fallback",
            "pdf_fallback_reason": "boom",
            "orig_name": "a.pdf",
            "out_name": "a_translated.pdf",
        }, persist=False)
        try:
            client = app_mod.app.test_client()
            resp = client.get(f"/api/translate/file/status/{jid}")
            self.assertEqual(resp.status_code, 200)
            data = resp.get_json()
            self.assertEqual(data.get("pdf_pipeline"), "simple_fallback")
            self.assertEqual(data.get("pdf_fallback_reason"), "boom")
        finally:
            with job_store._lock:
                job_store._jobs.pop(jid, None)


class TestOfficeHandlersUntouched(unittest.TestCase):
    """AC-06 / OOS-01 — Office 主流程未改路由。"""

    def test_handlers_map(self):
        from file_handler import HANDLERS, process_docx, process_xlsx, process_pptx
        from file_handler import process_pdf_routed

        self.assertIs(HANDLERS["docx"], process_docx)
        self.assertIs(HANDLERS["xlsx"], process_xlsx)
        self.assertIs(HANDLERS["pptx"], process_pptx)
        self.assertIs(HANDLERS["pdf"], process_pdf_routed)


if __name__ == "__main__":
    unittest.main()
