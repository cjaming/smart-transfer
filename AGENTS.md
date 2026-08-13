# smart-transfer

Flask backend plus a static HTML frontend for document/text translation (优译).

## Local / Cloud Agent setup

1. Install dependencies (idempotent):

   ```bash
   bash .cursor/install.sh
   ```

2. Start the API (listens on `FLASK_HOST`/`FLASK_PORT`, default `0.0.0.0:5000`):

   ```bash
   bash .cursor/start.sh
   ```

3. Optional UI: from the repo root, `python3 -m http.server 8080 --bind 0.0.0.0` and open `http://127.0.0.1:8080/translate.html`. The page calls `http://<host>:5000/api`.

Health check: `GET http://127.0.0.1:5000/api/health` should return `"status": "ok"`.

## Cursor Cloud specific instructions

- Python 3.12 is required. The product backend uses `backend/.venv`. BabelDOC / `pdf2zh-next` is optional and lives in a separate 3.12 venv (`p0_babeldoc_verify/.venv` or `BABELDOC_PYTHON`); skip it unless you are working on PDF layout-preserving translation.
- Copy `backend/.env.example` to `backend/.env` if missing. Do not commit `.env`.
- Default engine is local HY-MT (`HY_MT_BASE_URL`, often a LAN address such as `192.168.0.201:19891`). In Cloud Agents that host is usually unreachable; `/api/health` still returns `status: ok` with `hy_mt_status: error`. Text/file translation will fail until a reachable engine is configured (HY-MT URL or Baidu keys via Cursor Secrets: `BAIDU_APP_ID`, `BAIDU_API_KEY`, and `TRANSLATE_ENGINE=baidu`).
- Do not put long-running servers in `install`. `install` only creates the venv and installs `backend/requirements.txt`. The Flask process belongs in `start`.
- Integration tests under `tests/` expect a running API on port 5000 and a working translation engine; they are not a substitute for the health check.

## Layout

- `backend/app.py` — Flask REST API
- `translate.html` — web UI
- `backend/requirements.txt` — Python dependencies
- `p0_babeldoc_verify/` — optional BabelDOC / pdf2zh-next verification
