"""E2E smoke test against running Flask backend."""
from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

BASE = "http://127.0.0.1:5000"
REPO = Path(__file__).resolve().parents[1]
SAMPLE_PDF = REPO / "p0_babeldoc_verify" / "input" / "complex_sample.pdf"
OUT_DIR = REPO / "p0_babeldoc_verify" / "output"
OUT_DIR.mkdir(parents=True, exist_ok=True)


def http_json(method: str, url: str, data=None, headers=None, timeout=30):
    body = None
    hdrs = dict(headers or {})
    if data is not None and not isinstance(data, (bytes, bytearray)):
        body = json.dumps(data).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")
    elif isinstance(data, (bytes, bytearray)):
        body = data
    req = urllib.request.Request(url, data=body, headers=hdrs, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
        ctype = resp.headers.get("Content-Type", "")
        if "application/json" in ctype or raw[:1] in (b"{", b"["):
            return resp.status, json.loads(raw.decode("utf-8"))
        return resp.status, raw


def multipart_upload(url: str, file_path: Path, fields: dict) -> tuple[int, dict]:
    boundary = "----CursorE2EBoundary7f3a"
    chunks: list[bytes] = []
    for k, v in fields.items():
        chunks.append(f"--{boundary}\r\n".encode())
        chunks.append(f'Content-Disposition: form-data; name="{k}"\r\n\r\n'.encode())
        chunks.append(str(v).encode("utf-8"))
        chunks.append(b"\r\n")
    filename = file_path.name
    chunks.append(f"--{boundary}\r\n".encode())
    chunks.append(
        f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'.encode()
    )
    chunks.append(b"Content-Type: application/pdf\r\n\r\n")
    chunks.append(file_path.read_bytes())
    chunks.append(b"\r\n")
    chunks.append(f"--{boundary}--\r\n".encode())
    body = b"".join(chunks)
    return http_json(
        "POST",
        url,
        data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        timeout=60,
    )


def main() -> int:
    failed = 0

    print("=== 1) health ===")
    try:
        status, health = http_json("GET", f"{BASE}/api/health")
        print(json.dumps(health, ensure_ascii=False, indent=2))
        assert status == 200
        assert health.get("status") == "ok"
        assert health.get("pdf_translator") == "babeldoc", health.get("pdf_translator")
        assert health.get("hy_mt_status") == "ok", health.get("hy_mt_status")
        print("PASS health")
    except Exception as exc:
        print("FAIL health:", exc)
        failed += 1
        return failed

    print("\n=== 2) text translate ===")
    try:
        status, data = http_json(
            "POST",
            f"{BASE}/api/translate/text",
            {"text": "Hello, layout-aware PDF translation.", "src": "en", "tgt": "zh"},
            timeout=120,
        )
        print("status", status, "result:", (data.get("result") or "")[:120])
        assert status == 200
        assert data.get("result")
        print("PASS text")
    except Exception as exc:
        print("FAIL text:", exc)
        failed += 1

    print("\n=== 3) PDF file translate (BabelDOC) ===")
    if not SAMPLE_PDF.exists():
        print("FAIL pdf: sample missing", SAMPLE_PDF)
        return failed + 1
    try:
        status, data = multipart_upload(
            f"{BASE}/api/translate/file/upload",
            SAMPLE_PDF,
            {"src": "en", "tgt": "zh"},
        )
        print("upload:", status, data)
        assert status == 200
        job_id = data["job_id"]
        t0 = time.time()
        last = None
        while time.time() - t0 < 300:
            st, job = http_json("GET", f"{BASE}/api/translate/file/status/{job_id}")
            if job != last:
                print(
                    f"  status={job.get('status')} progress={job.get('progress')} "
                    f"error={job.get('error')}"
                )
                last = job
            if job.get("status") in {"done", "error", "cancelled"}:
                break
            time.sleep(2)
        assert job.get("status") == "done", job
        st, blob = http_json(
            "GET",
            f"{BASE}/api/translate/file/download/{job_id}",
            timeout=60,
        )
        assert st == 200
        assert isinstance(blob, (bytes, bytearray))
        assert len(blob) > 1000
        out = OUT_DIR / "e2e_api_babeldoc.pdf"
        out.write_bytes(blob)
        print(f"PASS pdf download -> {out} ({len(blob)} bytes)")
    except Exception as exc:
        print("FAIL pdf:", exc)
        failed += 1

    print("\n=== summary ===")
    print("FAILED" if failed else "ALL PASSED", f"({failed} failures)")
    return failed


if __name__ == "__main__":
    sys.exit(main())
