# P1 部署：BabelDOC PDF 管线（Windows / Linux）

对应需求 FR-08 / FR-14 / AC-08，设计 §6 / §9。

## 1. 一次性安装

```text
uv python install 3.12
uv venv --python 3.12 p0_babeldoc_verify/.venv
uv pip install --python <VENV_PY> pdf2zh-next

# 预取资产（字体 / cmap / DocLayout / tiktoken）
<VENV_PY> p0_babeldoc_verify/prefetch_assets.py
# 字体/cmap 不全时：
<VENV_PY> p0_babeldoc_verify/download_modelscope_assets.py
```

也可使用仓库薄包装：

- Linux/macOS: `scripts/prefetch_babeldoc_assets.sh`
- Windows: `scripts/prefetch_babeldoc_assets.bat`

| OS | `<VENV_PY>` | `.env` 示例 |
|---|---|---|
| Windows | `p0_babeldoc_verify\.venv\Scripts\python.exe` | `BABELDOC_PYTHON=D:\...\Scripts\python.exe` |
| Linux | `p0_babeldoc_verify/.venv/bin/python` | `BABELDOC_PYTHON=/opt/smart-transfer/p0_babeldoc_verify/.venv/bin/python` |

tiktoken 缓存：`~/.cache/babeldoc/tiktoken/<sha1(url)>`。服务账号运行时 **HOME 须与预取用户一致**。

## 2. 生产建议配置

| 变量 | 建议 |
|---|---|
| `PDF_TRANSLATOR` | `babeldoc` |
| `BABELDOC_NO_DUAL` | `1`（默认 mono） |
| `BABELDOC_PAGES` | **空**（全文；生产禁止设页码过滤） |
| `BABELDOC_REQUIRE_REAL_TIKTOKEN` | `1` |
| `BABELDOC_JOB_TIMEOUT` | `600`（可按页数上调） |
| `BABELDOC_READY_CACHE_SEC` | `30` |
| `PDF_BABELDOC_FALLBACK` | `1`（可观测回退）或排障时 `0` |

## 3. 并发与 QPS 叠加（NFR-02）

估测 HY-MT 瞬时压力：

\[
N_{\text{活跃 PDF}} \times \text{BABELDOC\_QPS}
\]

另有文本任务共享同一 HY-MT。目标：压测下以 **429 / 排队** 为主，而非雪崩 502。

| 场景 | `MAX_CONCURRENT_TRANSLATIONS` | `BABELDOC_QPS` | `POOL` |
|---|---|---|---|
| 文本为主、偶发 PDF | 9 | 4–6 | 4–6 |
| PDF 较多 | 2–3 | 4–6 | 4–6 |
| 排障 | 任意 | — | `BABELDOC_PERSISTENT=0` 或 `PDF_TRANSLATOR=simple` |

P1 **不**单独加 PDF 信号量；靠调低 `MAX_CONCURRENT`。

## 4. 发布前 Checklist（AC-08）

- [ ] Python 3.12 venv + pdf2zh-next
- [ ] ModelScope：字体、cmap、DocLayout 预取完成
- [ ] 真实 tiktoken（SHA256 匹配）；`BABELDOC_REQUIRE_REAL_TIKTOKEN=1`
- [ ] `.env`：`PDF_TRANSLATOR=babeldoc`，HY-MT 正确，QPS/并发已调
- [ ] `GET /api/health` → `pdf_translator=babeldoc` 且 `babeldoc_runtime.ready=true`
- [ ] AC-01～07、AC-09 通过
- [ ] 已知限制写入运维说明（扫描件、加密 PDF、大页数耗时）

## 5. Health 字段

`GET /api/health` 含 `babeldoc_runtime`：

- `ready` / `python` / `python_exists` / `pdf2zh_import_ok`
- `tiktoken_mode`：`real` | `approximate`
- `daemon_alive`（信息项，不强制拉起）
- `last_error` / `checked_at` / `cache_ttl_sec`

探针**不会**跑完整 PDF 翻译或强制 DocLayout 冷加载。

## 6. 任务可观测（FR-06）

`GET /api/translate/file/status/<job_id>` 对 PDF 任务暴露：

- `pdf_pipeline`：`babeldoc` | `simple_fallback` | `simple`
- `pdf_fallback_reason`（仅 fallback）
- `babeldoc_tiktoken_mode` / `babeldoc_mode`（可选）

日志关键字：`babeldoc_start`、`babeldoc_done`、`babeldoc_fallback_to_simple`、`pdf_cancel_no_fallback`、`babeldoc_cancel_kill`、`babeldoc_timeout`、`tiktoken_mode=approximate`。
