"""
P0 offline verification: BabelDOC via pdf2zh_next + local HY-MT.

Usage:
  p0_babeldoc_verify\\.venv\\Scripts\\python.exe p0_babeldoc_verify\\prefetch_assets.py
  p0_babeldoc_verify\\.venv\\Scripts\\python.exe p0_babeldoc_verify\\run_p0_verify.py
  p0_babeldoc_verify\\.venv\\Scripts\\python.exe p0_babeldoc_verify\\run_p0_verify.py --pdf path\\to\\file.pdf --pages 1-3
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
REPO = ROOT.parent
INPUT_DIR = ROOT / "input"
OUT_DIR = ROOT / "output"
BASELINE_DIR = ROOT / "simple_baseline"
VENV_PY = ROOT / ".venv" / "Scripts" / "python.exe"
ENV_PATH = REPO / "backend" / ".env"

TIKTOKEN_URL = "https://openaipublic.blob.core.windows.net/encodings/o200k_base.tiktoken"
TIKTOKEN_SHA256 = "446a9538cb6c348e3516120d7c08b09f57c36495e2acfffe59a5bf8b0cfb1a2d"
TIKTOKEN_KEY = hashlib.sha1(TIKTOKEN_URL.encode()).hexdigest()


def load_dotenv(path: Path) -> dict[str, str]:
    data: dict[str, str] = {}
    if not path.exists():
        return data
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        data[k.strip()] = v.strip().strip('"').strip("'")
    return data


def resolve_hy_mt() -> tuple[str, str, str]:
    env = load_dotenv(ENV_PATH)
    base = env.get("HY_MT_BASE_URL", "http://192.168.0.201:19891").rstrip("/")
    base_url = base if base.endswith("/v1") else base + "/v1"
    api_key = env.get("HY_MT_API_KEY") or "sk-local"
    model = env.get("HY_MT_MODEL") or ""
    if not model:
        with urllib.request.urlopen(base_url.rstrip("/") + "/models", timeout=15) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        model = payload["data"][0]["id"]
    return base_url, api_key, model


def has_real_tiktoken() -> bool:
    cache = Path.home() / ".cache" / "babeldoc" / "tiktoken" / TIKTOKEN_KEY
    if not cache.exists():
        return False
    return hashlib.sha256(cache.read_bytes()).hexdigest() == TIKTOKEN_SHA256


def patch_approx_tiktoken() -> None:
    """Chunk-size heuristic only; used when Azure o200k download is unreachable."""
    import tiktoken

    class _Approx:
        def encode(self, text, disallowed_special=()):  # noqa: ARG002
            n = max(1, len(text) // 4) if text else 0
            return list(range(n))

        def decode(self, tokens):  # noqa: ARG002
            return ""

    enc = _Approx()
    tiktoken.encoding_for_model = lambda name: enc  # noqa: ARG005
    tiktoken.get_encoding = lambda name: enc  # noqa: ARG005
    print("NOTE: using approximate tiktoken (Azure o200k unreachable).")


def ensure_sample_pdf() -> Path:
    sample = INPUT_DIR / "complex_sample.pdf"
    if sample.exists():
        return sample
    subprocess.check_call([str(VENV_PY), str(ROOT / "make_sample_pdf.py")])
    return sample


async def run_babeldoc_async(pdf: Path, pages: str | None) -> None:
    os.environ.setdefault(
        "TIKTOKEN_CACHE_DIR",
        str(Path.home() / ".cache" / "babeldoc" / "tiktoken"),
    )
    approx = not has_real_tiktoken()
    if approx:
        patch_approx_tiktoken()

    from pdf2zh_next.config.model import BasicSettings
    from pdf2zh_next.config.model import PDFSettings
    from pdf2zh_next.config.model import SettingsModel
    from pdf2zh_next.config.model import TranslationSettings
    from pdf2zh_next.config.translate_engine_model import OpenAISettings
    from pdf2zh_next.high_level import do_translate_async_stream

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    base_url, api_key, model = resolve_hy_mt()
    print(f"HY-MT base_url={base_url}")
    print(f"HY-MT model={model}")
    print(f"Input PDF: {pdf}")

    settings = SettingsModel(
        # debug=True keeps translation in-process so approx tiktoken patch applies
        basic=BasicSettings(input_files={str(pdf)}, debug=approx),
        translation=TranslationSettings(
            lang_in="en",
            lang_out="zh-CN",
            output=str(OUT_DIR),
            qps=2,
            pool_max_workers=2,
            no_auto_extract_glossary=True,
        ),
        pdf=PDFSettings(
            pages=pages,
            no_dual=False,
            no_mono=False,
            watermark_output_mode="no_watermark",
            skip_scanned_detection=True,
        ),
        translate_engine_settings=OpenAISettings(
            openai_model=model,
            openai_base_url=base_url,
            openai_api_key=api_key,
            openai_timeout="120",
        ),
    )
    settings.validate_settings()

    t0 = time.time()
    async for event in do_translate_async_stream(settings, pdf):
        etype = event.get("type")
        if etype in {"progress_start", "progress_update", "progress_end"}:
            print(
                f"[{etype}] {event.get('stage')} "
                f"overall={event.get('overall_progress'):.1f}%"
            )
        elif etype == "error":
            print("ERROR:", event.get("error"), event.get("error_type"))
        elif etype == "finish":
            result = event["translate_result"]
            print(f"Done in {getattr(result, 'total_seconds', time.time() - t0):.1f}s")
            print("mono:", getattr(result, "mono_pdf_path", None))
            print("dual:", getattr(result, "dual_pdf_path", None))
            print(
                "mono(no wm):",
                getattr(result, "no_watermark_mono_pdf_path", None),
            )
            print(
                "dual(no wm):",
                getattr(result, "no_watermark_dual_pdf_path", None),
            )
            break

    produced = sorted(OUT_DIR.rglob("*.pdf"), key=lambda p: p.stat().st_mtime, reverse=True)
    print("Outputs:")
    for p in produced[:12]:
        print(f"  - {p} ({p.stat().st_size} bytes)")


def run_simple_baseline(pdf: Path) -> Path:
    BASELINE_DIR.mkdir(parents=True, exist_ok=True)
    out_pdf = BASELINE_DIR / f"{pdf.stem}.simple.zh.pdf"
    import fitz

    base_url, api_key, model = resolve_hy_mt()

    def translate(text: str) -> str:
        if not text.strip():
            return ""
        payload = {
            "model": model,
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "You are a professional machine translation engine. "
                        "Translate English to Simplified Chinese. "
                        "Output only the translation."
                    ),
                },
                {"role": "user", "content": text},
            ],
            "temperature": 0.1,
        }
        req = urllib.request.Request(
            base_url.rstrip("/") + "/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {api_key}",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=120) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return data["choices"][0]["message"]["content"].strip()

    src = fitz.open(pdf)
    dst = fitz.open()
    for page in src:
        text = page.get_text("text")
        translated = translate(text) if text.strip() else ""
        new_page = dst.new_page(width=page.rect.width, height=page.rect.height)
        if translated:
            new_page.insert_textbox(
                fitz.Rect(40, 40, page.rect.width - 40, page.rect.height - 40),
                translated,
                fontsize=10,
                fontname="china-s",
                align=0,
            )
    dst.save(out_pdf)
    dst.close()
    src.close()
    print(f"Simple baseline written: {out_pdf} ({out_pdf.stat().st_size} bytes)")
    return out_pdf


def main() -> None:
    parser = argparse.ArgumentParser(description="P0 BabelDOC offline verification")
    parser.add_argument("--skip-baseline", action="store_true")
    parser.add_argument("--pdf", type=Path, default=None)
    parser.add_argument("--pages", default="1-2", help="Empty string = all pages")
    args = parser.parse_args()

    if not (ROOT / ".warmup_done").exists():
        print("Assets not ready. Running prefetch_assets.py first...")
        subprocess.check_call([str(VENV_PY), str(ROOT / "prefetch_assets.py")])

    pdf = args.pdf.resolve() if args.pdf else ensure_sample_pdf()
    if not pdf.exists():
        print(f"PDF not found: {pdf}", file=sys.stderr)
        raise SystemExit(1)

    INPUT_DIR.mkdir(parents=True, exist_ok=True)
    staged = INPUT_DIR / pdf.name
    if pdf.resolve() != staged.resolve():
        shutil.copy2(pdf, staged)
        pdf = staged

    pages = args.pages if args.pages else None
    asyncio.run(run_babeldoc_async(pdf, pages=pages))

    if not args.skip_baseline:
        print("=== Simple baseline (current product-style) ===")
        run_simple_baseline(pdf)

    print("\nDone. Compare:")
    print(f"  BabelDOC outputs: {OUT_DIR}")
    print(f"  Simple baseline:  {BASELINE_DIR}")


if __name__ == "__main__":
    main()
