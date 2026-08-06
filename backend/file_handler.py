"""
file_handler.py — 文件解析与翻译重建
支持: PDF | DOCX | XLSX | PPTX

PDF 管线由环境变量 PDF_TRANSLATOR 控制：
  - babeldoc（默认）：版面保留，经 pdf2zh-next / BabelDOC + HY-MT
  - simple：抽文本 → 空白页重建（旧逻辑，作兜底）
"""
import os
import io
import logging
import time
from pathlib import Path
from typing import Callable

logger = logging.getLogger(__name__)

# 翻译回调类型: translate(text, src, tgt, return_detected=False) -> str
# 注意：实际传入的 translate() 签名有 return_detected 等可选参数，使用 Callable[..., str]
TranslateFn = Callable[..., str]
CancelFn = Callable[[], bool]


class JobCancelled(Exception):
    """文件翻译任务被用户取消"""
    pass


def _check_cancel(cancel_check: CancelFn | None):
    if cancel_check and cancel_check():
        raise JobCancelled("任务已取消")


def _progress(progress_cb, pct, **kwargs):
    from timing_util import call_progress

    call_progress(progress_cb, pct, **kwargs)


def _pdf_translator_mode() -> str:
    mode = (os.environ.get("PDF_TRANSLATOR") or "babeldoc").strip().lower()
    if mode not in {"babeldoc", "simple"}:
        logger.warning("未知 PDF_TRANSLATOR=%s，回退 babeldoc", mode)
        return "babeldoc"
    return mode


def _babeldoc_fallback_enabled() -> bool:
    # 默认开启：BabelDOC 失败时回退 simple，避免整单失败
    return (os.environ.get("PDF_BABELDOC_FALLBACK") or "1").strip() not in {
        "0", "false", "False", "no", "NO",
    }


def _emit_pipeline(progress_cb, pipeline: str, reason: str | None = None) -> None:
    """经 progress meta 上报 pdf_pipeline / pdf_fallback_reason（FR-06）。"""
    if not progress_cb:
        return
    meta: dict = {"pdf_pipeline": pipeline, "keep_progress": True}
    if reason:
        meta["pdf_fallback_reason"] = str(reason)[:500]
    try:
        progress_cb(-1, meta)
    except TypeError:
        pass
    except Exception:  # noqa: BLE001
        pass
    logger.info("pdf_pipeline=%s%s", pipeline, f" reason={reason[:200]}" if reason else "")


# ══════════════════════════════════════════════════════════
#  PDF
# ══════════════════════════════════════════════════════════

def process_pdf_simple(src_path: str, out_path: str, src_lang: str, tgt_lang: str,
                       translate_fn: TranslateFn, progress_cb=None,
                       cancel_check: CancelFn | None = None) -> None:
    """
    提取 PDF 文本逐页翻译，输出新 PDF。
    使用系统 CJK 字体支持中文/日文/韩文等。
    """
    import fitz  # PyMuPDF

    t_parse0 = time.perf_counter()
    _progress(progress_cb, 5, stage="parse_document")
    src_doc = fitz.open(src_path)
    out_doc = fitz.open()
    total = len(src_doc)
    parse_sec = time.perf_counter() - t_parse0
    _progress(
        progress_cb, 8, stage="parse_document", stage_seconds=parse_sec,
        stages={"parse_document": round(parse_sec, 2)},
    )

    # 选择支持 CJK 的字体
    cjk_langs = {"zh", "cht", "zh-TW", "ja", "jp", "kor", "ko"}
    use_cjk_font = tgt_lang in cjk_langs
    fontname = "china-s" if use_cjk_font else "helv"

    t_tr0 = time.perf_counter()
    _progress(progress_cb, 10, stage="translate_segments")
    for i, page in enumerate(src_doc):
        _check_cancel(cancel_check)
        text = page.get_text("text")
        if text.strip():
            translated = translate_fn(text, src_lang, tgt_lang)
        else:
            translated = ""

        new_page = out_doc.new_page(width=page.rect.width, height=page.rect.height)
        if translated:
            try:
                new_page.insert_textbox(
                    fitz.Rect(40, 40, page.rect.width - 40, page.rect.height - 40),
                    translated,
                    fontsize=10,
                    fontname=fontname,
                    align=0,
                )
            except Exception:
                new_page.insert_textbox(
                    fitz.Rect(40, 40, page.rect.width - 40, page.rect.height - 40),
                    translated,
                    fontsize=10,
                    fontname="helv",
                    align=0,
                )

        _progress(
            progress_cb,
            int((i + 1) / total * 90) + 5,
            stage="translate_segments",
        )

    tr_sec = time.perf_counter() - t_tr0
    t_w0 = time.perf_counter()
    _progress(
        progress_cb, 95, stage="write_output",
        stages={
            "parse_document": round(parse_sec, 2),
            "translate_segments": round(tr_sec, 2),
        },
    )
    out_doc.save(out_path)
    write_sec = time.perf_counter() - t_w0
    src_doc.close()
    out_doc.close()
    _progress(
        progress_cb, 100, stage="write_output", stage_seconds=write_sec,
        stages={
            "parse_document": round(parse_sec, 2),
            "translate_segments": round(tr_sec, 2),
            "write_output": round(write_sec, 2),
        },
    )


# 兼容旧名
process_pdf = process_pdf_simple


def process_pdf_routed(src_path: str, out_path: str, src_lang: str, tgt_lang: str,
                       translate_fn: TranslateFn, progress_cb=None,
                       cancel_check: CancelFn | None = None,
                       translate_images: bool = False) -> None:
    """按 PDF_TRANSLATOR 选择 BabelDOC 或 simple；BabelDOC 失败时可回退。"""
    mode = _pdf_translator_mode()
    if mode == "simple":
        _emit_pipeline(progress_cb, "simple")
        process_pdf_simple(
            src_path, out_path, src_lang, tgt_lang, translate_fn, progress_cb, cancel_check,
        )
    else:
        from babeldoc_pdf import process_pdf_babeldoc

        try:
            process_pdf_babeldoc(
                src_path, out_path, src_lang, tgt_lang, translate_fn, progress_cb, cancel_check,
            )
            _emit_pipeline(progress_cb, "babeldoc")
        except JobCancelled:
            logger.info("pdf_cancel_no_fallback")
            raise
        except Exception as exc:
            if not _babeldoc_fallback_enabled():
                raise
            reason = str(exc)[:500]
            logger.warning(
                "babeldoc_fallback_to_simple reason=%s",
                reason,
                exc_info=True,
            )
            _emit_pipeline(progress_cb, "simple_fallback", reason=reason)
            if progress_cb:
                from timing_util import call_progress
                call_progress(progress_cb, 5, stage="parse_document")
            process_pdf_simple(
                src_path, out_path, src_lang, tgt_lang, translate_fn, progress_cb, cancel_check,
            )

    if translate_images:
        import time as _time

        from babeldoc_embedded_images import translate_pdf_embedded_images
        from timing_util import call_progress

        t_img0 = _time.perf_counter()
        if progress_cb:
            call_progress(progress_cb, 90, stage="translate_embedded_images")
        translate_pdf_embedded_images(
            out_path,
            src_lang,
            tgt_lang,
            translate_fn,
            progress_cb=progress_cb,
            cancel_check=cancel_check,
        )
        img_sec = round(_time.perf_counter() - t_img0, 2)
        if progress_cb:
            call_progress(
                progress_cb,
                99,
                stage="translate_embedded_images",
                stage_seconds=img_sec,
                stages={"translate_embedded_images": img_sec},
            )


# ══════════════════════════════════════════════════════════
#  DOCX
# ══════════════════════════════════════════════════════════

def process_docx(src_path: str, out_path: str, src_lang: str, tgt_lang: str,
                 translate_fn: TranslateFn, progress_cb=None,
                 cancel_check: CancelFn | None = None) -> None:
    """
    遍历 Word 文档中所有段落和表格单元格，原地翻译文本，保留原有样式（字号/粗斜体/颜色等）。
    """
    from docx import Document

    t0 = time.perf_counter()
    _progress(progress_cb, 5, stage="parse_document")
    doc = Document(src_path)
    all_paras = list(doc.paragraphs)

    for table in doc.tables:
        for row in table.rows:
            for cell in row.cells:
                all_paras.extend(cell.paragraphs)

    targets = [p for p in all_paras if p.text.strip()]
    texts = [p.text for p in targets]
    parse_sec = time.perf_counter() - t0
    _progress(
        progress_cb, 15, stage="parse_document", stage_seconds=parse_sec,
        stages={"parse_document": round(parse_sec, 2)},
    )

    t1 = time.perf_counter()
    translated_list = _parallel_via_fn(
        texts, src_lang, tgt_lang, translate_fn, progress_cb, cancel_check,
    )
    tr_sec = time.perf_counter() - t1

    t2 = time.perf_counter()
    _progress(
        progress_cb, 92, stage="write_output",
        stages={
            "parse_document": round(parse_sec, 2),
            "translate_segments": round(tr_sec, 2),
        },
    )
    for para, translated in zip(targets, translated_list, strict=True):
        runs = para.runs
        if runs:
            runs[0].text = translated
            for run in runs[1:]:
                run.text = ""
        else:
            para.clear()
            para.add_run(translated)

    doc.save(out_path)
    write_sec = time.perf_counter() - t2
    _progress(
        progress_cb, 100, stage="write_output", stage_seconds=write_sec,
        stages={
            "parse_document": round(parse_sec, 2),
            "translate_segments": round(tr_sec, 2),
            "write_output": round(write_sec, 2),
        },
    )


def _office_workers() -> int:
    try:
        n = int(os.getenv("OFFICE_TRANSLATE_WORKERS", "4"))
    except ValueError:
        n = 4
    return max(1, min(n, 16))


def _parallel_via_fn(texts, src_lang, tgt_lang, translate_fn, progress_cb, cancel_check):
    """有界并行调用 translate_fn，保持顺序；失败保留原文。"""
    from concurrent.futures import ThreadPoolExecutor, as_completed
    from translator import TranslateCancelled

    n = len(texts)
    out = list(texts)
    _progress(progress_cb, 20, stage="translate_segments")
    if n == 0:
        _progress(progress_cb, 90, stage="translate_segments")
        return out
    workers = _office_workers()
    done = 0

    def _one(i: int, text: str):
        if cancel_check and cancel_check():
            raise TranslateCancelled("任务已取消")
        try:
            return i, translate_fn(text, src_lang, tgt_lang)
        except TranslateCancelled:
            raise
        except Exception as e:  # noqa: BLE001
            logger.warning("翻译失败，保留原文: %s", e)
            return i, text

    try:
        if workers <= 1 or n == 1:
            for i, t in enumerate(texts):
                _check_cancel(cancel_check)
                _, val = _one(i, t)
                out[i] = val
                done += 1
                _progress(
                    progress_cb,
                    20 + int(done / n * 70),
                    stage="translate_segments",
                )
            return out

        with ThreadPoolExecutor(max_workers=workers) as ex:
            futs = [ex.submit(_one, i, t) for i, t in enumerate(texts)]
            for fut in as_completed(futs):
                if cancel_check and cancel_check():
                    for f in futs:
                        f.cancel()
                    raise JobCancelled("任务已取消")
                i, val = fut.result()
                out[i] = val
                done += 1
                _progress(
                    progress_cb,
                    20 + int(done / n * 70),
                    stage="translate_segments",
                )
        return out
    except TranslateCancelled as e:
        raise JobCancelled(str(e)) from e
    except Exception as e:
        # 线程内 TranslateCancelled 经 Future 抛出
        if isinstance(e, TranslateCancelled) or type(e).__name__ == "TranslateCancelled":
            raise JobCancelled(str(e)) from e
        cause = getattr(e, "__cause__", None)
        if isinstance(cause, TranslateCancelled):
            raise JobCancelled(str(cause)) from e
        raise


# ══════════════════════════════════════════════════════════
#  XLSX
# ══════════════════════════════════════════════════════════

def process_xlsx(src_path: str, out_path: str, src_lang: str, tgt_lang: str,
                 translate_fn: TranslateFn, progress_cb=None,
                 cancel_check: CancelFn | None = None) -> None:
    """
    遍历 Excel 所有 Sheet 的文本单元格，翻译后保存。
    保留数字、公式、日期格式；仅翻译字符串类型单元格。
    """
    import openpyxl

    t0 = time.perf_counter()
    _progress(progress_cb, 5, stage="parse_document")
    wb = openpyxl.load_workbook(src_path)
    all_cells = []
    for ws in wb.worksheets:
        for row in ws.iter_rows():
            for cell in row:
                if isinstance(cell.value, str) and cell.value.strip():
                    all_cells.append(cell)

    texts = [c.value for c in all_cells]
    parse_sec = time.perf_counter() - t0
    _progress(
        progress_cb, 15, stage="parse_document", stage_seconds=parse_sec,
        stages={"parse_document": round(parse_sec, 2)},
    )

    t1 = time.perf_counter()
    translated_list = _parallel_via_fn(
        texts, src_lang, tgt_lang, translate_fn, progress_cb, cancel_check,
    )
    tr_sec = time.perf_counter() - t1
    for cell, translated in zip(all_cells, translated_list, strict=True):
        cell.value = translated

    t2 = time.perf_counter()
    _progress(
        progress_cb, 92, stage="write_output",
        stages={
            "parse_document": round(parse_sec, 2),
            "translate_segments": round(tr_sec, 2),
        },
    )
    wb.save(out_path)
    write_sec = time.perf_counter() - t2
    _progress(
        progress_cb, 100, stage="write_output", stage_seconds=write_sec,
        stages={
            "parse_document": round(parse_sec, 2),
            "translate_segments": round(tr_sec, 2),
            "write_output": round(write_sec, 2),
        },
    )


# ══════════════════════════════════════════════════════════
#  PPTX
# ══════════════════════════════════════════════════════════

def process_pptx(src_path: str, out_path: str, src_lang: str, tgt_lang: str,
                 translate_fn: TranslateFn, progress_cb=None,
                 cancel_check: CancelFn | None = None) -> None:
    """
    遍历 PPT 所有幻灯片的文本框和表格，翻译文本内容，保留原始样式。
    """
    from pptx import Presentation

    t0 = time.perf_counter()
    _progress(progress_cb, 5, stage="parse_document")
    prs = Presentation(src_path)
    units: list[tuple] = []

    def _collect_shape(shape):
        if shape.has_text_frame:
            for para in shape.text_frame.paragraphs:
                original = "".join(run.text for run in para.runs)
                if original.strip():
                    units.append((para, original))
        if shape.has_table:
            for row in shape.table.rows:
                for cell in row.cells:
                    for para in cell.text_frame.paragraphs:
                        original = "".join(run.text for run in para.runs)
                        if original.strip():
                            units.append((para, original))
        if shape.shape_type == 6:
            for s in shape.shapes:
                _collect_shape(s)

    for slide in prs.slides:
        for shape in slide.shapes:
            _collect_shape(shape)

    texts = [t for _, t in units]
    parse_sec = time.perf_counter() - t0
    _progress(
        progress_cb, 15, stage="parse_document", stage_seconds=parse_sec,
        stages={"parse_document": round(parse_sec, 2)},
    )

    t1 = time.perf_counter()
    translated_list = _parallel_via_fn(
        texts, src_lang, tgt_lang, translate_fn, progress_cb, cancel_check,
    )
    tr_sec = time.perf_counter() - t1
    for (para, _), translated in zip(units, translated_list, strict=True):
        if para.runs:
            para.runs[0].text = translated
            for run in para.runs[1:]:
                run.text = ""

    t2 = time.perf_counter()
    _progress(
        progress_cb, 92, stage="write_output",
        stages={
            "parse_document": round(parse_sec, 2),
            "translate_segments": round(tr_sec, 2),
        },
    )
    prs.save(out_path)
    write_sec = time.perf_counter() - t2
    _progress(
        progress_cb, 100, stage="write_output", stage_seconds=write_sec,
        stages={
            "parse_document": round(parse_sec, 2),
            "translate_segments": round(tr_sec, 2),
            "write_output": round(write_sec, 2),
        },
    )


def _translate_shape(shape, src_lang, tgt_lang, translate_fn):
    """递归处理 shape 内的文本框和表格（兼容旧调用）"""
    if shape.has_text_frame:
        for para in shape.text_frame.paragraphs:
            original = "".join(run.text for run in para.runs)
            if not original.strip():
                continue
            try:
                translated = translate_fn(original, src_lang, tgt_lang)
            except Exception as e:
                logger.warning("PPT 段落翻译失败: %s", e)
                continue
            if para.runs:
                para.runs[0].text = translated
                for run in para.runs[1:]:
                    run.text = ""

    if shape.has_table:
        for row in shape.table.rows:
            for cell in row.cells:
                for para in cell.text_frame.paragraphs:
                    original = "".join(run.text for run in para.runs)
                    if not original.strip():
                        continue
                    try:
                        translated = translate_fn(original, src_lang, tgt_lang)
                    except Exception as e:
                        logger.warning("PPT 表格翻译失败: %s", e)
                        continue
                    if para.runs:
                        para.runs[0].text = translated
                        for run in para.runs[1:]:
                            run.text = ""

    if shape.shape_type == 6:
        for s in shape.shapes:
            _translate_shape(s, src_lang, tgt_lang, translate_fn)


# ══════════════════════════════════════════════════════════
#  统一入口
# ══════════════════════════════════════════════════════════

HANDLERS = {
    "pdf": process_pdf_routed,
    "docx": process_docx,
    "xlsx": process_xlsx,
    "pptx": process_pptx,
}


def translate_file(src_path: str, out_path: str, src_lang: str, tgt_lang: str,
                   translate_fn: TranslateFn, progress_cb=None,
                   cancel_check: CancelFn | None = None,
                   translate_images: bool = False) -> None:
    """
    根据文件扩展名路由到对应处理器。

    Args:
        src_path:     原始文件绝对路径
        out_path:     输出文件绝对路径
        src_lang:     源语言代码（"auto" 表示自动检测）
        tgt_lang:     目标语言代码
        translate_fn: 翻译函数 (text, src, tgt) -> str
        progress_cb:  进度回调 (0-100) -> None，可为 None
        cancel_check: 取消检查 () -> bool，返回 True 时中止任务
        translate_images: 是否翻译文档内嵌图片中的文字（默认关闭；目前仅 PDF）
    """
    ext = Path(src_path).suffix.lstrip(".").lower()
    handler = HANDLERS.get(ext)
    if not handler:
        raise ValueError(f"不支持的文件格式: .{ext}")
    if ext == "pdf":
        handler(
            src_path, out_path, src_lang, tgt_lang, translate_fn, progress_cb, cancel_check,
            translate_images=translate_images,
        )
        return
    if translate_images:
        logger.info("内嵌图片翻译目前仅支持 PDF，已忽略该选项（格式=.%s）", ext)
    handler(src_path, out_path, src_lang, tgt_lang, translate_fn, progress_cb, cancel_check)
