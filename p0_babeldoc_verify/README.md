# P0 BabelDOC offline verification

Validates [BabelDOC](https://github.com/funstory-ai/BabelDOC) via `pdf2zh-next` against local HY-MT (`backend/.env`), before product integration.

## Result (2026-07-21)

| Item | Status |
|------|--------|
| Pipeline | **PASS** — pdf2zh_next + HY-MT (`192.168.0.201:19891`) |
| Runtime | ~88s for 2-page sample |
| Layout | **BabelDOC keeps chart + two columns**; simple baseline loses both |
| Outputs | `output/*.mono.pdf`, `output/*.dual.pdf`, `simple_baseline/*.simple.zh.pdf` |
| Previews | `preview/*.png` |

Known caveats for this machine:

- System Python is **3.13**; pdf2zh needs **3.12** → use `p0_babeldoc_verify\.venv`
- Azure `o200k_base.tiktoken` often unreachable → P0 uses **approximate tiktoken** (chunk sizing only). For production, place the real file at `%USERPROFILE%\.cache\babeldoc\tiktoken\fb374d419588a4632f3f557e76b4b70aebbca790` or set `P0_FORCE_TIKTOKEN=1` when network allows
- BabelDOC fonts/models: prefer **ModelScope** (`download_modelscope_assets.py`); DocLayout ONNX already cached

## Setup (done once)

```powershell
python -m uv python install 3.12
python -m uv venv --python 3.12 p0_babeldoc_verify\.venv
python -m uv pip install --python p0_babeldoc_verify\.venv\Scripts\python.exe pdf2zh-next
p0_babeldoc_verify\.venv\Scripts\python.exe p0_babeldoc_verify\prefetch_assets.py
# if fonts/cmaps incomplete:
p0_babeldoc_verify\.venv\Scripts\python.exe p0_babeldoc_verify\download_modelscope_assets.py
```

## Run

```powershell
# Built-in sample (figure + two columns) vs simple baseline
p0_babeldoc_verify\.venv\Scripts\python.exe p0_babeldoc_verify\run_p0_verify.py

# Your complex PDF
p0_babeldoc_verify\.venv\Scripts\python.exe p0_babeldoc_verify\run_p0_verify.py --pdf "D:\path\to\file.pdf" --pages "1-3"
```

Compare:

1. `preview/01_input_p1.png` — original
2. `preview/02_babeldoc_mono_p1.png` — layout-aware
3. `preview/04_simple_baseline_p1.png` — current product path (blank page)

## Verdict for P1

**Go ahead with product integration** (replace/branch `HANDLERS["pdf"]`), wiring the same HY-MT OpenAI endpoint. Keep `simple` as fallback. Resolve real tiktoken + full cmap pack before production rollout.
