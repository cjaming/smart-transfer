"""Minimal PDF reproducing title (2 lines) + 3 author columns."""
from pathlib import Path

import fitz

OUT = Path(__file__).resolve().parent / "input" / "title_author_layout.pdf"
OUT.parent.mkdir(parents=True, exist_ok=True)

doc = fitz.open()
page = doc.new_page(width=612, height=792)  # letter-ish

# Two-line centered title
page.insert_textbox(
    fitz.Rect(72, 72, 540, 100),
    "Is Grep All You Need?",
    fontsize=16,
    fontname="times-bold",
    align=1,
)
page.insert_textbox(
    fitz.Rect(72, 100, 540, 128),
    "How Agent Harnesses Reshape Agentic Search",
    fontsize=14,
    fontname="times-bold",
    align=1,
)

# Three author columns
authors = [
    ("Sahil Sen", "PricewaterhouseCoopers, U.S.", "sahil.s.sen@pwc.com"),
    ("Akhil Kasturi", "PricewaterhouseCoopers, U.S.", "akhil.kasturi@pwc.com"),
    ("Elias Lumer", "PricewaterhouseCoopers, U.S.", "elias.lumer@pwc.com"),
]
cols = [(72, 220), (226, 386), (392, 540)]
for (x0, x1), (name, aff, email) in zip(cols, authors, strict=True):
    page.insert_textbox(fitz.Rect(x0, 150, x1, 168), name, fontsize=10, fontname="helv", align=1)
    page.insert_textbox(fitz.Rect(x0, 168, x1, 186), aff, fontsize=8, fontname="helv", align=1)
    page.insert_textbox(fitz.Rect(x0, 186, x1, 204), email, fontsize=8, fontname="helv", align=1)

page.insert_textbox(
    fitz.Rect(72, 240, 540, 400),
    "Abstract. This paragraph is body text used to establish a median line width "
    "so that short title lines can be split by BabelDOC paragraph finding. "
    "Agent harnesses reshape search workflows beyond plain grep.",
    fontsize=10,
    fontname="times-roman",
    align=0,
)

doc.save(OUT)
doc.close()
print(OUT)
