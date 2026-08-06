#!/usr/bin/env python3
"""
AC-01 版面对照证据钩子（启发式 + 可选截图）。

不以「文件存在」为通过条件。推荐流程：
1. 用 BabelDOC / simple 各产出一份 mono PDF
2. 本脚本渲染首页预览到 preview/
3. 输出文本 block 数与非白像素占比启发式
4. 人工 checklist：双栏/图表是否保留（结论写入测试报告）

用法：
  python scripts/ac01_layout_evidence.py \\
    --input p0_babeldoc_verify/input/complex_sample.pdf \\
    --babeldoc path/to/babeldoc_mono.pdf \\
    --simple path/to/simple.pdf \\
    --out-dir preview
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def _analyze_pdf_fixed(path: Path) -> tuple[dict, bytes]:
    import fitz

    doc = fitz.open(path)
    page_count = len(doc)
    page = doc[0]
    blocks = page.get_text("blocks")
    text_blocks = [b for b in blocks if len(b) >= 5 and str(b[4]).strip()]
    pix = page.get_pixmap(matrix=fitz.Matrix(1.5, 1.5), alpha=False)
    samples = pix.samples
    n = pix.width * pix.height
    non_white = 0
    for i in range(0, len(samples), 3):
        r, g, b = samples[i], samples[i + 1], samples[i + 2]
        if r < 250 or g < 250 or b < 250:
            non_white += 1
    ratio = non_white / max(1, n)
    info = {
        "path": str(path),
        "pages": page_count,
        "text_blocks_p1": len(text_blocks),
        "non_white_ratio_p1": round(ratio, 4),
        "width": pix.width,
        "height": pix.height,
    }
    png_bytes = pix.tobytes("png")
    doc.close()
    return info, png_bytes


def main() -> int:
    ap = argparse.ArgumentParser(description="AC-01 layout evidence hook")
    ap.add_argument("--input", type=Path, help="源 PDF")
    ap.add_argument("--babeldoc", type=Path, required=True, help="BabelDOC mono PDF")
    ap.add_argument("--simple", type=Path, help="simple 基线 PDF（可选）")
    ap.add_argument("--out-dir", type=Path, default=Path("preview"))
    args = ap.parse_args()

    out_dir = args.out_dir
    out_dir.mkdir(parents=True, exist_ok=True)

    report: dict = {
        "ac": "AC-01",
        "note": (
            "启发式不能单独替代目视。请对照 preview/*.png："
            "BabelDOC 应保留双栏与图表；simple 明显退化。"
        ),
        "manual_checklist": [
            "双栏结构是否保留",
            "图表/公式区域是否错乱",
            "任务元数据 pdf_pipeline=babeldoc",
            "下载文件 >1KB 且 status=done",
        ],
    }

    try:
        import fitz  # noqa: F401
    except ImportError:
        print("PyMuPDF (fitz) required", file=sys.stderr)
        return 2

    if args.input and args.input.exists():
        info, png = _analyze_pdf_fixed(args.input)
        (out_dir / "input_p1.png").write_bytes(png)
        report["input"] = info

    if not args.babeldoc.exists():
        print(f"missing babeldoc pdf: {args.babeldoc}", file=sys.stderr)
        return 1
    info, png = _analyze_pdf_fixed(args.babeldoc)
    (out_dir / "babeldoc_mono_p1.png").write_bytes(png)
    report["babeldoc"] = info

    if args.simple and args.simple.exists():
        info, png = _analyze_pdf_fixed(args.simple)
        (out_dir / "simple_p1.png").write_bytes(png)
        report["simple"] = info
        # 启发式：babeldoc 文本块应不少于 simple（布局保留通常更多结构化块）
        b_blocks = report["babeldoc"]["text_blocks_p1"]
        s_blocks = report["simple"]["text_blocks_p1"]
        report["heuristic"] = {
            "babeldoc_blocks_gte_simple": b_blocks >= s_blocks,
            "babeldoc_non_white": report["babeldoc"]["non_white_ratio_p1"],
            "simple_non_white": report["simple"]["non_white_ratio_p1"],
        }

    report_path = out_dir / "ac01_layout_report.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    print(f"\nWrote {report_path} and preview PNGs under {out_dir}")
    print("MANUAL: confirm dual-column + figures preserved vs simple degradation.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
