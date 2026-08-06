"""
文档内嵌图片文字翻译（非整页扫描）。

流程：从 PDF 抽取较大位图 → OCR → HY-MT → 擦除原字区域并回绘译文 → 写回。
默认关闭；无 OCR 引擎时开启也只跳过图片并打日志。
"""
from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Callable

logger = logging.getLogger(__name__)

TranslateFn = Callable[..., str]
CancelFn = Callable[[], bool]

# 过小的图标/装饰图跳过
_MIN_SIDE = int(os.environ.get("EMBEDDED_IMAGE_MIN_SIDE", "80"))
_MIN_PIXELS = int(os.environ.get("EMBEDDED_IMAGE_MIN_PIXELS", "12000"))
_MAX_IMAGES = int(os.environ.get("EMBEDDED_IMAGE_MAX_COUNT", "40"))


def _env_enabled(default: str = "0") -> bool:
    return (os.environ.get("TRANSLATE_EMBEDDED_IMAGES") or default).strip().lower() in {
        "1", "true", "yes", "on",
    }


def is_enabled(explicit: bool | None = None) -> bool:
    if explicit is not None:
        return bool(explicit)
    return _env_enabled("0")


def ocr_engine_name() -> str | None:
    """轻量探测已安装的 OCR 包名（不加载模型）。"""
    try:
        import rapidocr_onnxruntime  # noqa: F401

        return "rapidocr"
    except Exception:  # noqa: BLE001
        pass
    try:
        import easyocr  # noqa: F401

        return "easyocr"
    except Exception:  # noqa: BLE001
        pass
    return None


def _ocr_engine():
    """返回 (name, callable(img_bgr)->list[(box, text, score)]) 或 None。"""
    try:
        from rapidocr_onnxruntime import RapidOCR  # type: ignore

        engine = RapidOCR()

        def _run(img):
            result, _ = engine(img)
            out = []
            if not result:
                return out
            for item in result:
                # item: [box, text, score]
                if len(item) >= 3:
                    out.append((item[0], str(item[1]), float(item[2])))
            return out

        return "rapidocr", _run
    except Exception:  # noqa: BLE001
        pass

    try:
        import easyocr  # type: ignore

        reader = easyocr.Reader(["ch_sim", "en"], gpu=False, verbose=False)

        def _run(img):
            out = []
            for box, text, score in reader.readtext(img):
                out.append((box, str(text), float(score)))
            return out

        return "easyocr", _run
    except Exception:  # noqa: BLE001
        pass

    return None, None


def _should_skip_image(width: int, height: int) -> bool:
    if width < _MIN_SIDE or height < _MIN_SIDE:
        return True
    if width * height < _MIN_PIXELS:
        return True
    return False


def _box_to_rect(box) -> tuple[int, int, int, int]:
    xs, ys = [], []
    for p in box:
        if isinstance(p, (list, tuple)) and len(p) >= 2:
            xs.append(float(p[0]))
            ys.append(float(p[1]))
    if not xs:
        return 0, 0, 0, 0
    return int(min(xs)), int(min(ys)), int(max(xs)), int(max(ys))


def _paint_translations(img_bgr, items: list[tuple], translated: list[str]):
    """在图上用浅色块盖住原文并写中文（粗粒度可用）。"""
    import cv2
    import numpy as np

    from PIL import Image, ImageDraw, ImageFont

    rgb = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2RGB)
    pil = Image.fromarray(rgb)
    draw = ImageDraw.Draw(pil)
    font_path = None
    for fp in (
        r"C:\Windows\Fonts\msyh.ttc",
        r"C:\Windows\Fonts\simhei.ttf",
        r"C:\Windows\Fonts\simsun.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
        "/System/Library/Fonts/PingFang.ttc",
    ):
        if Path(fp).is_file():
            font_path = fp
            break

    for (box, _text, _score), zh in zip(items, translated, strict=False):
        if not (zh or "").strip():
            continue
        x0, y0, x1, y1 = _box_to_rect(box)
        if x1 <= x0 or y1 <= y0:
            continue
        pad = 1
        x0, y0 = max(0, x0 - pad), max(0, y0 - pad)
        x1, y1 = min(pil.width, x1 + pad), min(pil.height, y1 + pad)
        crop = rgb[max(0, y0) : min(rgb.shape[0], y1), max(0, x0) : min(rgb.shape[1], x1)]
        if crop.size:
            fill = tuple(int(v) for v in np.median(crop.reshape(-1, 3), axis=0))
        else:
            fill = (255, 255, 255)
        draw.rectangle([x0, y0, x1, y1], fill=fill)
        fs = max(10, min(28, int((y1 - y0) * 0.72)))
        try:
            use_font = (
                ImageFont.truetype(font_path, fs) if font_path else ImageFont.load_default()
            )
        except Exception:  # noqa: BLE001
            use_font = ImageFont.load_default()
        luma = 0.299 * fill[0] + 0.587 * fill[1] + 0.114 * fill[2]
        color = (20, 20, 20) if luma > 140 else (245, 245, 245)
        draw.text((x0 + 2, y0 + 1), zh.strip(), fill=color, font=use_font)

    return cv2.cvtColor(np.asarray(pil), cv2.COLOR_RGB2BGR)


def translate_pdf_embedded_images(
    pdf_path: str,
    src_lang: str,
    tgt_lang: str,
    translate_fn: TranslateFn,
    *,
    progress_cb=None,
    cancel_check: CancelFn | None = None,
) -> dict:
    """
    就地改写 pdf_path 中的内嵌位图。
    返回 {processed, skipped, engine, reason}。
    """
    import fitz

    name, ocr = _ocr_engine()
    if not ocr:
        logger.warning(
            "已开启内嵌图片翻译，但未安装 OCR（建议: pip install rapidocr-onnxruntime）。已跳过。"
        )
        return {
            "processed": 0,
            "skipped": 0,
            "engine": None,
            "reason": "ocr_unavailable",
        }

    try:
        import cv2
        import numpy as np
    except Exception as exc:  # noqa: BLE001
        logger.warning("内嵌图片翻译需要 opencv-python: %s", exc)
        return {
            "processed": 0,
            "skipped": 0,
            "engine": name,
            "reason": "opencv_unavailable",
        }

    doc = fitz.open(pdf_path)
    processed = 0
    skipped = 0
    seen_xref: set[int] = set()
    # 收集 (xref, page_index) 去重 xref
    jobs: list[tuple[int, int]] = []
    for page_index in range(len(doc)):
        page = doc[page_index]
        for info in page.get_images(full=True):
            xref = int(info[0])
            if xref in seen_xref:
                continue
            seen_xref.add(xref)
            jobs.append((xref, page_index))

    jobs = jobs[:_MAX_IMAGES]
    total = max(len(jobs), 1)
    logger.info(
        "embedded image translate: engine=%s candidates=%s",
        name,
        len(jobs),
    )

    for i, (xref, _page_index) in enumerate(jobs):
        if cancel_check and cancel_check():
            break
        if progress_cb:
            try:
                from timing_util import call_progress

                call_progress(
                    progress_cb,
                    90 + int(i / total * 8),
                    stage="translate_embedded_images",
                )
            except Exception:  # noqa: BLE001
                progress_cb(90 + int(i / total * 8))

        try:
            pix = fitz.Pixmap(doc, xref)
            if pix.n >= 5:  # CMYK etc
                pix = fitz.Pixmap(fitz.csRGB, pix)
            if pix.alpha:
                pix = fitz.Pixmap(pix, 0)  # drop alpha
            w, h = pix.width, pix.height
            if _should_skip_image(w, h):
                skipped += 1
                continue
            img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(h, w, pix.n)
            if pix.n == 1:
                img_bgr = cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
            else:
                img_bgr = cv2.cvtColor(img, cv2.COLOR_RGB2BGR)

            ocr_items = ocr(img_bgr)
            # 过滤低置信度 / 太短
            ocr_items = [
                it for it in ocr_items
                if it[2] >= 0.45 and len((it[1] or "").strip()) >= 2
            ]
            if not ocr_items:
                skipped += 1
                continue

            texts = [it[1] for it in ocr_items]
            translated: list[str] = []
            for t in texts:
                if cancel_check and cancel_check():
                    break
                try:
                    translated.append(translate_fn(t, src_lang, tgt_lang))
                except Exception as exc:  # noqa: BLE001
                    logger.debug("image text translate fail: %s", exc)
                    translated.append(t)

            if len(translated) != len(ocr_items):
                skipped += 1
                continue

            new_bgr = _paint_translations(img_bgr, ocr_items, translated)
            ok, buf = cv2.imencode(".png", new_bgr)
            if not ok:
                skipped += 1
                continue
            doc.update_stream(xref, buf.tobytes())
            processed += 1
        except Exception:  # noqa: BLE001
            logger.debug("embedded image xref=%s failed", xref, exc_info=True)
            skipped += 1

    if processed:
        tmp = str(Path(pdf_path).with_suffix(".imgzh.pdf"))
        doc.save(tmp, garbage=3, deflate=True)
        doc.close()
        Path(tmp).replace(pdf_path)
    else:
        doc.close()

    logger.info(
        "embedded image translate done: processed=%s skipped=%s",
        processed,
        skipped,
    )
    return {
        "processed": processed,
        "skipped": skipped,
        "engine": name,
        "reason": "ok",
    }
