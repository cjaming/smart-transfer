"""Sequentially download missing BabelDOC fonts/cmaps from ModelScope only."""
from __future__ import annotations

import hashlib
import sys
import time
import urllib.request
from pathlib import Path

from babeldoc.assets.embedding_assets_metadata import CMAP_METADATA
from babeldoc.assets.embedding_assets_metadata import EMBEDDING_FONT_METADATA

CACHE = Path.home() / ".cache" / "babeldoc"
FONTS = CACHE / "fonts"
CMAPS = CACHE / "cmap"
FONT_BASE = "https://www.modelscope.cn/datasets/awwaawwa/BabelDOCAssets/resolve/master/fonts"
CMAP_BASE = "https://www.modelscope.cn/datasets/awwaawwa/BabelDOCAssets/resolve/master/cmap"


def sha3_256_file(path: Path) -> str:
    h = hashlib.sha3_256()
    with path.open("rb") as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def download(url: str, dest: Path, expected: str, retries: int = 5) -> bool:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() and sha3_256_file(dest) == expected:
        return True
    for i in range(1, retries + 1):
        tmp = dest.with_suffix(dest.suffix + ".tmp")
        try:
            print(f"[{i}/{retries}] {dest.name}")
            req = urllib.request.Request(url, headers={"User-Agent": "p0-prefetch/1.0"})
            with urllib.request.urlopen(req, timeout=300) as resp, tmp.open("wb") as out:
                while True:
                    chunk = resp.read(1024 * 1024)
                    if not chunk:
                        break
                    out.write(chunk)
            digest = sha3_256_file(tmp)
            if digest != expected:
                tmp.unlink(missing_ok=True)
                print(f"  hash mismatch: {digest}")
                continue
            tmp.replace(dest)
            print(f"  OK {dest.stat().st_size} bytes")
            return True
        except Exception as exc:  # noqa: BLE001
            print(f"  fail: {exc}")
            tmp.unlink(missing_ok=True)
            time.sleep(min(2 * i, 10))
    return False


def main() -> None:
    missing_fonts = []
    for name, meta in EMBEDDING_FONT_METADATA.items():
        path = FONTS / name
        expected = meta["sha3_256"]
        if path.exists() and sha3_256_file(path) == expected:
            continue
        missing_fonts.append((name, expected))

    missing_cmaps = []
    for name, expected in CMAP_METADATA.items():
        path = CMAPS / name
        if path.exists() and sha3_256_file(path) == expected:
            continue
        missing_cmaps.append((name, expected))

    print(f"Missing fonts: {len(missing_fonts)} / {len(EMBEDDING_FONT_METADATA)}")
    print(f"Missing cmaps: {len(missing_cmaps)} / {len(CMAP_METADATA)}")

    failed = []
    for name, expected in missing_fonts:
        ok = download(f"{FONT_BASE}/{name}", FONTS / name, expected)
        if not ok:
            failed.append(f"font:{name}")

    for name, expected in missing_cmaps:
        ok = download(f"{CMAP_BASE}/{name}", CMAPS / name, expected)
        if not ok:
            failed.append(f"cmap:{name}")

    if failed:
        print("FAILED:", len(failed), file=sys.stderr)
        for f in failed[:30]:
            print(" -", f, file=sys.stderr)
        # For P0 en->zh, continue if CN fonts exist
        cn_needed = [
            "SourceHanSansCN-Regular.ttf",
            "SourceHanSansCN-Bold.ttf",
            "SourceHanSerifCN-Regular.ttf",
            "LXGWWenKaiGB-Regular.1.520.ttf",
        ]
        still = [n for n in cn_needed if not (FONTS / n).exists()]
        if still:
            print("Critical CN fonts missing:", still, file=sys.stderr)
            raise SystemExit(1)
        print("Some non-critical assets missing; continuing for P0 CN path.")
    else:
        print("All fonts/cmaps present.")

    marker = Path(__file__).resolve().parent / ".warmup_done"
    marker.write_text("modelscope_sequential\n", encoding="utf-8")
    print("Wrote", marker)


if __name__ == "__main__":
    main()
