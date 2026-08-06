"""Generate a small multi-column PDF with text + figure for P0 verification."""
from pathlib import Path

import fitz

OUT = Path(__file__).resolve().parent / "input" / "complex_sample.pdf"
OUT.parent.mkdir(parents=True, exist_ok=True)

doc = fitz.open()
page = doc.new_page(width=595, height=842)  # A4

# Title
page.insert_textbox(
    fitz.Rect(50, 40, 545, 90),
    "Layout-Aware Translation Benchmark: Figures and Two-Column Text",
    fontsize=14,
    fontname="helv",
    align=1,
)

# Abstract box
page.insert_textbox(
    fitz.Rect(50, 100, 545, 160),
    "Abstract. This sample PDF mixes body text, a figure caption, and a "
    "two-column layout. The goal is to compare blank-page text extraction "
    "against BabelDOC layout-preserving translation.",
    fontsize=10,
    fontname="helv",
    align=0,
)

# Fake figure region (colored rectangle + caption)
shape = page.new_shape()
shape.draw_rect(fitz.Rect(80, 180, 515, 320))
shape.finish(color=(0.2, 0.4, 0.7), fill=(0.85, 0.9, 0.97), width=1.5)
# simple "chart" bars
for i, h in enumerate([40, 70, 55, 90, 60]):
    x0 = 120 + i * 70
    shape.draw_rect(fitz.Rect(x0, 300 - h, x0 + 40, 300))
    shape.finish(color=(0.1, 0.3, 0.6), fill=(0.3, 0.55, 0.85), width=0.5)
shape.commit()

page.insert_textbox(
    fitz.Rect(80, 330, 515, 360),
    "Figure 1. Example chart comparing translation quality across pipelines "
    "(higher is better). Graphics and captions must stay in place.",
    fontsize=9,
    fontname="helv",
    align=1,
)

# Two-column body
left = (
    "1. Introduction\n\n"
    "Document translation systems often discard layout. For technical PDFs, "
    "figures, tables, and formulas must remain aligned with nearby prose. "
    "A naive page.get_text() approach collapses reading order and drops images.\n\n"
    "This left column continues with denser paragraphs to stress column "
    "segmentation. BabelDOC should keep this text on the left side after "
    "Chinese translation, instead of dumping everything into one textbox."
)
right = (
    "2. Method\n\n"
    "We evaluate two pipelines: (A) extract-translate-rebuild and (B) "
    "layout-aware rewrite via BabelDOC / PDFMathTranslate-next, both using "
    "the same HY-MT OpenAI-compatible endpoint.\n\n"
    "Success criteria: preserved figure region, readable bilingual or mono "
    "output, and translated body text that still follows a two-column "
    "structure without overlapping the chart."
)

page.insert_textbox(fitz.Rect(50, 380, 285, 780), left, fontsize=10, fontname="helv")
page.insert_textbox(fitz.Rect(310, 380, 545, 780), right, fontsize=10, fontname="helv")

# Page 2 with a formula-like line and table-ish text
page2 = doc.new_page(width=595, height=842)
page2.insert_textbox(
    fitz.Rect(50, 50, 545, 100),
    "3. Results and Discussion",
    fontsize=14,
    fontname="helv",
)
page2.insert_textbox(
    fitz.Rect(50, 110, 545, 200),
    "Attention weights can be summarized as Attention(Q, K, V) = softmax(QK^T / sqrt(d_k)) V. "
    "Formula-like spans should not be aggressively rewritten into unrelated Chinese words.",
    fontsize=10,
    fontname="helv",
)
page2.insert_textbox(
    fitz.Rect(50, 220, 545, 400),
    "Table 1. Pipeline comparison\n"
    "Pipeline | Layout | Figures | Speed\n"
    "Simple PDF | Poor | Lost | Fast\n"
    "BabelDOC | Good | Kept | Slower\n\n"
    "Overall, layout preservation is more important than raw throughput for "
    "complex documents with graphics.",
    fontsize=10,
    fontname="helv",
)

doc.save(OUT)
doc.close()
print(f"Wrote {OUT} ({OUT.stat().st_size} bytes)")
