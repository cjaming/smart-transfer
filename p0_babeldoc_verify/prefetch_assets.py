"""Prefetch BabelDOC assets for networks that cannot reach Azure/HF reliably.

1) Try to seed tiktoken o200k cache (optional; approx tokenizer fallback exists)
2) Prefer ModelScope for DocLayout ONNX
3) Download fonts/cmaps via babeldoc warmup with tiktoken patched if needed
"""
from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
VENV_PY = ROOT / ".venv" / "Scripts" / "python.exe"
CACHE = Path.home() / ".cache" / "babeldoc"
TIKTOKEN_DIR = CACHE / "tiktoken"
MODELS_DIR = CACHE / "models"

EXPECTED_SHA256 = "446a9538cb6c348e3516120d7c08b09f57c36495e2acfffe59a5bf8b0cfb1a2d"
URL_FOR_CACHE_KEY = "https://openaipublic.blob.core.windows.net/encodings/o200k_base.tiktoken"
CACHE_KEY = hashlib.sha1(URL_FOR_CACHE_KEY.encode()).hexdigest()

DOC_LAYOUT_URLS = [
    "https://www.modelscope.cn/models/AI-ModelScope/DocLayout-YOLO-DocStructBench-onnx/resolve/master/doclayout_yolo_docstructbench_imgsz1024.onnx",
    "https://hf-mirror.com/wybxc/DocLayout-YOLO-DocStructBench-onnx/resolve/main/doclayout_yolo_docstructbench_imgsz1024.onnx",
]
DOC_LAYOUT_NAME = "doclayout_yolo_docstructbench_imgsz1024.onnx"
DOC_LAYOUT_SHA3 = "60be061226930524958b5465c8c04af3d7c03bcb0beb66454f5da9f792e3cf2a"


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha3_256_file(path: Path) -> str:
    h = hashlib.sha3_256()
    with path.open("rb") as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def download(url: str, dest: Path, timeout: int = 120) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    print(f"Downloading:\n  {url}\n  -> {dest}")
    req = urllib.request.Request(url, headers={"User-Agent": "babeldoc-p0-prefetch/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp, dest.open("wb") as out:
        while True:
            chunk = resp.read(1024 * 1024)
            if not chunk:
                break
            out.write(chunk)


def ensure_tiktoken() -> bool:
    """Return True if real o200k cache is present.

    Azure blob is often flaky from CN networks and does not support resume.
    Skip long retries here; P0 can use approximate tokenizer.
    Set P0_FORCE_TIKTOKEN=1 to attempt a full download.
    """
    TIKTOKEN_DIR.mkdir(parents=True, exist_ok=True)
    dest = TIKTOKEN_DIR / CACHE_KEY
    if dest.exists() and sha256_bytes(dest.read_bytes()) == EXPECTED_SHA256:
        print(f"tiktoken cache OK: {dest}")
        return True

    if os.environ.get("P0_FORCE_TIKTOKEN") != "1":
        print(
            "tiktoken o200k not cached; skipping Azure download "
            "(set P0_FORCE_TIKTOKEN=1 to force). Using approx tokenizer."
        )
        return False

    url = URL_FOR_CACHE_KEY
    try:
        tmp = dest.with_suffix(".tmp")
        download(url, tmp, timeout=600)
        data = tmp.read_bytes()
        if sha256_bytes(data) != EXPECTED_SHA256:
            tmp.unlink(missing_ok=True)
            print("tiktoken hash mismatch", file=sys.stderr)
            return False
        tmp.replace(dest)
        print(f"tiktoken seeded: {dest} ({dest.stat().st_size} bytes)")
        return True
    except Exception as exc:  # noqa: BLE001
        print(f"tiktoken download failed: {exc}", file=sys.stderr)
        print("Will use approximate tokenizer fallback for P0.", file=sys.stderr)
        return False


def ensure_doclayout() -> None:
    MODELS_DIR.mkdir(parents=True, exist_ok=True)
    dest = MODELS_DIR / DOC_LAYOUT_NAME
    if dest.exists() and sha3_256_file(dest) == DOC_LAYOUT_SHA3:
        print(f"DocLayout model OK: {dest}")
        return

    errors: list[str] = []
    for url in DOC_LAYOUT_URLS:
        try:
            tmp = dest.with_suffix(".tmp")
            download(url, tmp, timeout=600)
            digest = sha3_256_file(tmp)
            if digest != DOC_LAYOUT_SHA3:
                tmp.unlink(missing_ok=True)
                errors.append(f"sha3 mismatch from {url}: {digest}")
                continue
            tmp.replace(dest)
            print(f"DocLayout seeded: {dest} ({dest.stat().st_size} bytes)")
            return
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{url}: {exc}")

    print("Failed to download DocLayout model:", file=sys.stderr)
    for e in errors:
        print(" -", e, file=sys.stderr)
    raise SystemExit(1)


def warmup_fonts_cmaps(use_approx_tiktoken: bool) -> None:
    """Download fonts/cmaps via babeldoc, optionally bypassing Azure tiktoken."""
    code = r"""
import os
from pathlib import Path
os.environ["TIKTOKEN_CACHE_DIR"] = str(Path.home() / ".cache" / "babeldoc" / "tiktoken")

use_approx = os.environ.get("P0_APPROX_TIKTOKEN") == "1"
if use_approx:
    import tiktoken
    class _Approx:
        def encode(self, text, disallowed_special=()):
            # ~4 chars/token heuristic for chunk sizing only
            n = max(1, len(text) // 4) if text else 0
            return list(range(n))
        def decode(self, tokens):
            return ""
    _enc = _Approx()
    tiktoken.encoding_for_model = lambda name: _enc
    tiktoken.get_encoding = lambda name: _enc

import babeldoc.assets.assets as assets
assets.warmup()
print("babeldoc warmup finished")
"""
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["P0_APPROX_TIKTOKEN"] = "1" if use_approx_tiktoken else "0"
    subprocess.check_call([str(VENV_PY), "-c", code], env=env)


def main() -> None:
    os.environ["TIKTOKEN_CACHE_DIR"] = str(TIKTOKEN_DIR)
    has_tiktoken = ensure_tiktoken()
    ensure_doclayout()
    print("Warmup fonts/cmaps via babeldoc...")
    warmup_fonts_cmaps(use_approx_tiktoken=not has_tiktoken)
    marker = ROOT / ".warmup_done"
    marker.write_text(
        "approx_tiktoken\n" if not has_tiktoken else "real_tiktoken\n",
        encoding="utf-8",
    )
    print("Prefetch + warmup done.")
    print(f"tiktoken mode: {'approx' if not has_tiktoken else 'real'}")


if __name__ == "__main__":
    main()
