# P1 技术设计：BabelDOC PDF 翻译产品集成

| 项 | 内容 |
|---|---|
| 产品 | 优译 · AI智能翻译（smart-transfer） |
| 阶段 | P1 — 产品集成（技术设计） |
| 基线 | `main` + 需求分支 `cursor/p1-babeldoc-requirements-18be` |
| 需求文档 | `docs/requirements/p1-babeldoc-integration.md` |
| P0 依据 | `p0_babeldoc_verify/README.md`（2026-07-21：**Go**） |
| 状态 | DESIGN_DONE |
| 范围 | PDF 版面保留管线的可部署产品化；**不写业务实现代码**（本文可含伪代码/接口示意） |

---

## 0. 设计原则与追溯

1. **以 AC 为准，不以「有 babeldoc 文件」为准**（需求 R-09 / AC-01）。
2. **默认路径**：`PDF_TRANSLATOR=babeldoc` → mono 译文 PDF；dual 默认关闭（FR-01/02，OOS-02）。
3. **失败可观测**：fallback 必须在任务元数据与日志中区分 `babeldoc` vs `simple_fallback`；取消不得冒充成功（FR-06/09）。
4. **健康检查必须含运行时就绪探测**，不能只回配置字符串（FR-08）。
5. **不扩大范围**：不改 Office 主流程、不做扫描 OCR 默认、不做多机调度（OOS-01/03/06）。

| 需求 | 设计章节 |
|---|---|
| FR-01/02/07 | §1、§2、§4 |
| FR-03/09 | §2、§5、§8 |
| FR-04/05 | §1、§4、§9 |
| FR-06/13 | §2、§5 |
| FR-08/14、AC-08 | §6、§9 |
| FR-10 | §3.4、§11 OQ-01 |
| FR-11/12 | §3、§4 |
| FR-15、AC-06 | §3、§10 |
| NFR-01/02 | §7、§8 |
| NFR-04/05 | §5、§6、§8 |
| AC-01～AC-09 | §10 |

---

## 1. 架构总览

### 1.1 运行时拓扑

```mermaid
flowchart TB
  subgraph Client
    FE[translate.html<br/>上传 / 轮询 / 下载 / 取消]
  end

  subgraph Flask["主后端 Flask（可为 Python 3.13）"]
    API["app.py<br/>/api/translate/file/*<br/>/api/health"]
    SEM["Semaphore<br/>MAX_CONCURRENT_TRANSLATIONS"]
    JS[job_store]
    FH["file_handler<br/>HANDLERS[pdf]=process_pdf_routed"]
    SIMPLE[process_pdf_simple]
    BP["babeldoc_pdf.py<br/>daemon / oneshot 调度"]
    READY["babeldoc_ready 探针<br/>解释器 / import / tiktoken"]
  end

  subgraph Py312["独立 Python 3.12 环境 BABELDOC_PYTHON"]
    W["babeldoc_worker.py<br/>--serve 或 --config"]
    P2Z[pdf2zh-next + BabelDOC]
    ASSETS["~/.cache/babeldoc<br/>tiktoken / fonts / cmap / DocLayout"]
  end

  HY[(HY-MT OpenAI 兼容<br/>HY_MT_BASE_URL)]

  FE --> API
  API --> SEM
  SEM --> FH
  API --> JS
  FH -->|PDF_TRANSLATOR=babeldoc| BP
  FH -->|PDF_TRANSLATOR=simple<br/>或 fallback| SIMPLE
  BP <-->|stdin/stdout NDJSON| W
  W --> P2Z
  P2Z --> ASSETS
  P2Z -->|chat/completions| HY
  SIMPLE -->|translate_fn| HY
  API --> READY
  READY -.-> W
```

### 1.2 组件职责（现状 → P1 目标）

| 组件 | 现状 | P1 设计目标 |
|---|---|---|
| `app.py` | 上传线程、信号量、health 仅配置字段 | 透出 `pdf_pipeline`；health 含就绪探测；超时/取消语义对齐 |
| `file_handler.process_pdf_routed` | 有 fallback，但**无任务元数据标记** | 写入 `pdf_pipeline` / `pdf_fallback_reason`；取消不回退 |
| `babeldoc_pdf.py` | daemon + oneshot；取消时 `proc.kill()` | 明确取消/崩溃恢复；可选 job 超时；就绪探测复用路径解析 |
| `babeldoc_worker.py` | warmup、approx tiktoken、mono 输出 | 上报 tiktoken 模式；支持 cancel 协作（见 §8）；语言映射校验 |
| `job_store` | status/progress/timing | 持久化 PDF 管线元数据字段 |
| `p0_babeldoc_verify/*` | P0 预取与对照 | 升为部署资产预取入口（文档化，脚本可薄封装） |

---

## 2. 成功路径与降级路径

### 2.1 成功路径（AC-01 / FR-01/02/03/04）

```mermaid
sequenceDiagram
  participant U as 用户/前端
  participant A as app.py
  participant S as Semaphore
  participant R as process_pdf_routed
  participant B as babeldoc_pdf
  participant W as worker 3.12
  participant H as HY-MT

  U->>A: POST /api/translate/file/upload
  A->>S: acquire（满则 429）
  A-->>U: job_id
  A->>R: translate_file → HANDLERS[pdf]
  R->>B: process_pdf_babeldoc
  B->>W: job(config)（daemon）或 --config（oneshot）
  W->>H: OpenAI chat/completions（qps/pool）
  H-->>W: 译文片段
  W-->>B: progress / stage / done(mono)
  B-->>R: out_path 存在
  R-->>A: 成功；pdf_pipeline=babeldoc
  A->>S: release
  A-->>U: status=done；可 download *.pdf
```

要点：

- 默认交付 **mono**（`BABELDOC_NO_DUAL=1`）；命名仍为 `{stem}_translated.pdf`（FR-02）。
- 进度经 worker NDJSON → `progress_cb` → `job_store`，前端现有轮询不变（FR-03）。
- 翻译引擎默认 HY-MT；无配置时**不得**静默改走公网模型（FR-04）。百度引擎若已配置，经现有 `/api/openai/v1` 桥接保持可用，但不作为 P1 主验收。

### 2.2 降级路径（FR-06 / AC-03 / AC-04）

```mermaid
sequenceDiagram
  participant R as process_pdf_routed
  participant B as babeldoc_pdf
  participant Sim as process_pdf_simple
  participant J as job_store / logs

  R->>B: process_pdf_babeldoc
  B-->>R: Exception（非 JobCancelled）
  alt PDF_BABELDOC_FALLBACK=1（默认）
    R->>J: 日志 WARNING + 元数据<br/>pdf_pipeline=simple_fallback<br/>pdf_fallback_reason=...
    R->>Sim: 回退 simple
    Sim-->>R: 写出 PDF
    Note over R,J: 任务可 status=done，但必须可区分回退
  else PDF_BABELDOC_FALLBACK=0
    R->>J: 不回退；向上抛错
    Note over R,J: status=error，error 非空，无空壳成功下载
  end
```

**硬约束**：

| 场景 | 行为 | 追溯 |
|---|---|---|
| BabelDOC 抛错 + fallback=1 | `simple_fallback`，任务可 `done` | FR-06、AC-03 |
| BabelDOC 抛错 + fallback=0 | `error`，可读错误 | FR-06、AC-04 |
| `JobCancelled` | **禁止**进入 simple；`cancelled` | FR-06、FR-09、AC-05 |
| `PDF_TRANSLATOR=simple` | 全程 simple；`pdf_pipeline=simple` | FR-07 |

### 2.3 取消路径（FR-09 / AC-05）

```mermaid
sequenceDiagram
  participant U as 用户
  participant A as app.py
  participant J as job_store
  participant B as babeldoc_pdf
  participant W as worker

  U->>A: POST .../cancel/{job_id}
  A->>J: cancelled=true
  Note over B: cancel_check() 为真
  alt oneshot
    B->>W: kill 子进程
  else persistent daemon（P1 目标行为）
    B->>W: 优先 cancel_job 消息；若无响应则重启 daemon
    Note over B,W: 不得把半截 mono 标为 done
  end
  A->>A: release 并发槽
  A-->>U: status=cancelled
```

详见 §8。现状：`_handle_events` 对 daemon 直接 `proc.kill()`，会拆掉常驻进程——P1 需定义为「可接受的强制手段」，并保证下一单能重新拉起（NFR-04）。

---

## 3. 模块职责与改动清单（按文件）

> 下列为**实现阶段**改动指引；本 Agent 只落文档。

### 3.1 `backend/file_handler.py`（FR-01/06/07/11）

| 改动 | 说明 |
|---|---|
| `process_pdf_routed` | 成功 BabelDOC → 标记 `pdf_pipeline="babeldoc"`；fallback → `"simple_fallback"` + reason；强制 simple → `"simple"` |
| 元数据上报 | 经 `progress_cb` 的 meta（推荐）或显式 `pipeline_cb`，避免改 HANDLERS 全局签名过大 |
| 取消 | 保持 `except JobCancelled: raise`（已有）；补日志关键字 `pdf_cancel_no_fallback` |
| `translate_images` | 维持主译文成功后再跑；OCR 缺失跳过且不拖垮主路径（FR-11） |

**伪代码示意：**

```python
def process_pdf_routed(...):
    mode = _pdf_translator_mode()
    if mode == "simple":
        _emit_pipeline(progress_cb, "simple")
        process_pdf_simple(...)
    else:
        try:
            process_pdf_babeldoc(...)
            _emit_pipeline(progress_cb, "babeldoc")
        except JobCancelled:
            logger.info("pdf_cancel_no_fallback")
            raise
        except Exception as exc:
            if not _babeldoc_fallback_enabled():
                raise
            logger.warning("babeldoc_fallback_to_simple reason=%s", exc, exc_info=True)
            _emit_pipeline(progress_cb, "simple_fallback", reason=str(exc)[:500])
            process_pdf_simple(...)
    # translate_images 可选...
```

### 3.2 `backend/babeldoc_pdf.py`（FR-05/09，NFR-01/04）

| 改动 | 说明 |
|---|---|
| 路径解析 | 继续 Windows `Scripts/python.exe` → Linux `bin/python`；`BABELDOC_PYTHON` 优先 |
| 取消 | daemon：见 §8；oneshot：kill 当前 Popen |
| 崩溃恢复 | daemon 中途死亡 → `_stop_daemon` → oneshot 重试**一次**（已有雏形）；仍失败交 FR-06 |
| 超时 | 新增 `BABELDOC_JOB_TIMEOUT`（见 §4）；超时视为失败（可 fallback），非取消 |
| 就绪 API | 导出 `probe_babeldoc_runtime()` 供 health 复用（轻量、可缓存） |
| 日志 | 固定关键字：`babeldoc_start` / `babeldoc_done` / `babeldoc_fallback_oneshot` / `babeldoc_cancel_kill` / `babeldoc_timeout` |

### 3.3 `backend/babeldoc_worker.py`（FR-02/10/14，NFR-05）

| 改动 | 说明 |
|---|---|
| tiktoken | warmup 时 emit `tiktoken_mode=real|approximate`；供父进程写入 health/任务 |
| 语言映射 | `_map_lang` 对未知码：P1 推荐 **显式失败**（见 OQ-01），避免乱码文件标成功 |
| cancel | 若实现 soft-cancel：监听 stdin `{"type":"cancel"}` 并中断当前 asyncio 任务（可选增强） |
| 输出 | 仅保证 mono；dual 仍由 `no_dual` 控制 |

### 3.4 `backend/app.py`（FR-03/08/09，AC-02/07）

| 改动 | 说明 |
|---|---|
| job 字段 | 创建/更新时容纳 `pdf_pipeline`、`pdf_fallback_reason`、`babeldoc_tiktoken_mode` |
| `file_status` | 对外暴露上述字段（至少 PDF 任务）；前端展示为 P2 加分 |
| `/api/health` | 扩展就绪块（§6）；保留现有配置字段 |
| 并发 | 保持全局信号量；429 行为不变（AC-07） |
| 取消 | 确认槽位在 `cancelled`/`error`/`done` 路径均 `release`（审一遍 finally） |

### 3.5 `backend/job_store.py`

| 改动 | 说明 |
|---|---|
| 持久化 | history 中保留 `pdf_pipeline` 等字段，便于事后审计（FR-06/13） |
| `list_jobs` | 可选带回 `pdf_pipeline`（非阻塞） |

### 3.6 `backend/.env.example` + 运维文档

| 改动 | 说明 |
|---|---|
| 补齐 | `BABELDOC_JOB_TIMEOUT`、`BABELDOC_READY_CACHE_SEC`、生产 tiktoken 门禁说明 |
| 警告 | `BABELDOC_PAGES` 生产勿设（FR-12）；并发与 QPS 叠加说明（NFR-02） |
| 路径示例 | Windows / Linux 各一行 `BABELDOC_PYTHON` |

### 3.7 测试与资产

| 文件 | 改动 |
|---|---|
| `tests/e2e_api_smoke.py` | 断言 health 就绪字段；status 含 `pdf_pipeline`（若环境可用） |
| 新增测试（实现阶段） | fallback on/off、cancel、Office 回归、可选版面启发式 |
| `p0_babeldoc_verify/` | 文档化为产品预取入口；可选 `scripts/prefetch_babeldoc_assets.(sh|bat)` 薄包装 |
| `docs/ops/` 或 README 段落 | 部署清单映射 AC-08 / FR-14（实现时可写；设计要求必须有） |

### 3.8 明确不改（OOS）

- DOCX/XLSX/PPTX 主逻辑（OOS-01 / FR-15）
- 默认 dual 下载入口（OOS-02）
- 整页扫描 OCR 默认开启（OOS-03）
- 新前端设计体系（OOS-04）
- 多机/GPU 池化（OOS-06）

---

## 4. 配置项表

### 4.1 PDF / BabelDOC 核心

| 环境变量 | 默认值 | 含义 | 追溯 |
|---|---|---|---|
| `PDF_TRANSLATOR` | `babeldoc` | `babeldoc` \| `simple` | FR-01/07 |
| `PDF_BABELDOC_FALLBACK` | `1` | BabelDOC 非取消失败时是否回退 simple | FR-06 |
| `BABELDOC_PYTHON` | 空 → 自动探测 venv | 3.12 + pdf2zh-next 解释器绝对路径 | FR-05 |
| `BABELDOC_QPS` | `6`（baidu 引擎默认 `1`） | BabelDOC→MT 请求速率 | NFR-02 |
| `BABELDOC_POOL_WORKERS` | `6`（baidu 默认 `2`） | 内部线程池 | NFR-02 |
| `BABELDOC_PERSISTENT` | `1` | 常驻 worker 预热 DocLayout | NFR-01/04 |
| `BABELDOC_NO_DUAL` | `1` | 不生成 dual PDF | FR-02、OOS-02 |
| `BABELDOC_PAGES` | 空=全文 | **仅调试**；生产禁止 | FR-12 |
| `BABELDOC_FAST` | `1` | 短 prompt / 关自动术语等 | 性能 |
| `BABELDOC_AUTO_OCR` | `0` | 扫描 workaround；默认关 | OOS-03 |
| `BABELDOC_SKIP_SCANNED_DETECTION` | `1` | 跳过扫描检测 | OOS-03 |
| `BABELDOC_IGNORE_CACHE` | `0` | 忽略翻译缓存 | 调试 |
| `BABELDOC_JOB_TIMEOUT` | `600`（新建） | 单 PDF BabelDOC 墙钟超时（秒）；超时走 FR-06 | NFR-01 |
| `BABELDOC_READY_CACHE_SEC` | `30`（新建） | health 探针结果缓存 TTL | FR-08 |
| `BABELDOC_REQUIRE_REAL_TIKTOKEN` | `0`（新建） | `1` 时 approximate 则 health/`babeldoc_ready=false` 且拒绝上线门禁 | FR-14、AC-08 |
| `P0_FORCE_TIKTOKEN` | 未设 | 预取脚本强制拉真实 o200k | FR-14 |

### 4.2 引擎与全局

| 环境变量 | 默认值 | 含义 | 追溯 |
|---|---|---|---|
| `TRANSLATE_ENGINE` | `hy_mt` | `hy_mt` \| `baidu` | FR-04 |
| `HY_MT_BASE_URL` | 见 `.env.example` | OpenAI 兼容基址 | FR-04 |
| `HY_MT_MODEL` | 空=探测缓存 | 模型 id | FR-04 |
| `HY_MT_TIMEOUT` | `120` | 单次 MT 超时 | NFR-01 |
| `HY_MT_API_KEY` | `sk-local` | 本地通常随意 | NFR-06 |
| `MAX_CONCURRENT_TRANSLATIONS` | `9` | 文本+文件全局并发 | NFR-02、AC-07 |
| `MAX_CONTENT_LENGTH_MB` | `20` | 上传上限 | NFR-01 |
| `TRANSLATE_EMBEDDED_IMAGES` | `0` | 内嵌图文字默认关 | FR-11 |

### 4.3 路径约定

| OS | 默认解释器候选（`BABELDOC_PYTHON` 未设时） |
|---|---|
| Windows | `p0_babeldoc_verify\.venv\Scripts\python.exe` |
| Linux/macOS | `p0_babeldoc_verify/.venv/bin/python` |

探测顺序：显式 `BABELDOC_PYTHON` → Windows 候选 → Linux 候选 → 报错（FR-05）。

### 4.4 推荐生产组合（单卡 HY-MT）

| 场景 | `MAX_CONCURRENT` | `BABELDOC_QPS` | `POOL` | 说明 |
|---|---|---|---|---|
| 文本为主、偶发 PDF | 9 | 4–6 | 4–6 | 默认偏保守 QPS |
| PDF 较多 | 2–3 | 4–6 | 4–6 | 降低并行 PDF 叠加 |
| 排障 | 任意 | — | — | `PDF_TRANSLATOR=simple` 或 `BABELDOC_PERSISTENT=0` |

**叠加公式（运维心智模型）**：

\[
\text{估测 HY-MT 瞬时压力} \approx N_{\text{活跃 PDF}} \times \text{BABELDOC\_QPS}
\]

另有文本任务共享同一 HY-MT。目标：压测下以 **429 / 排队** 为主，而非雪崩 502（NFR-02）。

---

## 5. 任务状态机与元数据

### 5.1 状态机

```mermaid
stateDiagram-v2
  [*] --> uploading: 创建 job
  uploading --> translating: 线程启动 / acquire
  translating --> done: 成功写出 PDF
  translating --> error: 失败且（无 fallback 或 fallback 也失败）
  translating --> cancelled: 用户取消
  done --> [*]
  error --> [*]
  cancelled --> [*]
```

不变式：

- `cancelled` **不能**再变为 `done`（即使磁盘上已有部分文件）。
- 下载接口仅 `status==done` 且文件存在时提供成功交付。
- 并发槽在离开 `translating` 时释放。

### 5.2 任务元数据字段（FR-06 / FR-13 / NFR-05）

| 字段 | 类型 | 写入时机 | 是否进 status API | 说明 |
|---|---|---|---|---|
| `status` | enum | 全程 | 是 | 现有 |
| `progress` | 0–100 | 全程 | 是 | 现有 |
| `error` | str\|null | 失败 | 是 | 现有 |
| `timing` / `stages` | object | 进度 | 是 | 区分 parse/translate/write 等 |
| **`pdf_pipeline`** | `babeldoc` \| `simple_fallback` \| `simple` \| null | PDF 定管线后 | **是（P1）** | **FR-06 核心可观测字段** |
| **`pdf_fallback_reason`** | str\|null | 仅 fallback | **是（P1）** | 截断至 ~500 字符 |
| `babeldoc_tiktoken_mode` | `real` \| `approximate` \| null | worker 上报后 | 建议是 | 对齐 FR-14 |
| `babeldoc_mode` | `daemon` \| `oneshot` \| null | 可选 | 可选 | 排障 |
| `cancelled` | bool | 取消 | 内部 | 现有 |

**日志关键字（必须可 grep）：**

- `babeldoc_start`
- `babeldoc_done mono=...`
- `babeldoc_fallback_to_simple reason=...`
- `pdf_pipeline=babeldoc|simple_fallback|simple`
- `pdf_cancel_no_fallback`
- `babeldoc_cancel_kill`
- `tiktoken_mode=approximate`（告警级）

前端展示回退提示为 **P2 加分**；P1 以后端可观测为完成线（FR-13）。

---

## 6. Health / 就绪探测设计（FR-08 / AC-02 / AC-08）

### 6.1 响应结构（在现有字段上扩展）

```json
{
  "status": "ok",
  "engine": "hy_mt",
  "pdf_translator": "babeldoc",
  "pdf_babeldoc_fallback": "1",
  "babeldoc_qps": 6,
  "babeldoc_pool_workers": 6,
  "babeldoc_persistent": true,
  "babeldoc_pages": "all",
  "babeldoc_fast": true,
  "hy_mt_status": "ok",
  "concurrency": {"current": 0, "max": 9, "available": 9},
  "babeldoc_runtime": {
    "ready": true,
    "python": "/path/to/python",
    "python_exists": true,
    "pdf2zh_import_ok": true,
    "tiktoken_mode": "real",
    "daemon_alive": true,
    "last_error": null,
    "checked_at": 0,
    "cache_ttl_sec": 30
  }
}
```

当 `PDF_TRANSLATOR=simple` 时，`babeldoc_runtime` 仍可返回探测结果，但 `ready` 可不阻塞整体 `status=ok`（服务可仅用 simple）。

### 6.2 探测步骤（轻量、可缓存）

| 步骤 | 操作 | 失败影响 |
|---|---|---|
| 1 | 解析解释器路径并 `Path.exists()` | `ready=false` |
| 2 | 子进程：`python -c "import pdf2zh_next"`，超时 ≤5s | `ready=false` |
| 3 | 复用 tiktoken 哈希校验（与 worker `_has_real_tiktoken` 同规则） | 记录 `tiktoken_mode`；若 `BABELDOC_REQUIRE_REAL_TIKTOKEN=1` 则 `ready=false` |
| 4 | 若 persistent：检查 `_daemon_proc.poll() is None`（不强制每次拉起） | `daemon_alive` 信息项 |
| 5 | 附带 `get_last_timing()` / 最近 daemon 错误摘要 | 可观测 |

**禁止**：在 health 里跑完整 PDF 翻译或强制 DocLayout 冷加载（避免阻塞探针）。

结果缓存 `BABELDOC_READY_CACHE_SEC`（默认 30s），避免高频轮询打爆。

### 6.3 上线门禁（FR-14 / AC-08）与 health 关系

| 门禁项 | 检查方式 | 签字条件 |
|---|---|---|
| 真实 tiktoken | 缓存文件 SHA256 == 期望值 | 必须 `tiktoken_mode=real` |
| 字体/cmap | ModelScope 预取完成；抽样存在 | 预取脚本 exit 0 |
| DocLayout ONNX | 缓存路径存在且哈希可选校验 | 预取脚本 exit 0 |
| 解释器 | `babeldoc_runtime.python_exists && pdf2zh_import_ok` | ready |

生产建议：`BABELDOC_REQUIRE_REAL_TIKTOKEN=1`。开发/P0 对照机可保持 0 + approximate（但**不得**生产签字）。

---

## 7. 并发与背压策略（NFR-02 / AC-07 / US-06）

### 7.1 两层限流

```mermaid
flowchart LR
  REQ[翻译请求] --> G{全局 Semaphore<br/>MAX_CONCURRENT_TRANSLATIONS}
  G -->|满| R429[429 RATE_LIMIT_EXCEEDED]
  G -->|获得槽| JOB[文本或文件任务]
  JOB --> PDF{是否 BabelDOC PDF}
  PDF -->|是| INNER[BABELDOC_QPS × POOL<br/>打向 HY-MT]
  PDF -->|否| TXT[translator 直连 HY-MT]
```

- **入口背压**：全局信号量（已有）——第 N+1 请求 429（AC-07）。
- **内部节流**：BabelDOC QPS/POOL——限制**单任务内**对 HY-MT 的并发请求。
- **风险**：`MAX_CONCURRENT` 个 PDF 同时跑时，有效 QPS ≈ `MAX * BABELDOC_QPS`。必须靠运维配置组合抑制（§4.4），P1 **不做**自动自适应（OOS-06）。

### 7.2 P1 不新增的项（开放问题见 §11）

- 单独的「PDF 专用信号量」：推荐作为 **OQ-02**；默认不实现，用文档约束。
- 跨进程分布式限流：OOS。

### 7.3 性能验收测量（NFR-01）

| 指标 | 方法 |
|---|---|
| 首单冷启动 | 重启后端（或 `BABELDOC_PERSISTENT=0` 后首单）；P0 样例 en→zh；记录 wall ≤150s |
| 第二单加速 | `BABELDOC_PERSISTENT=1`；同进程连续两单；第二单 wall 应明显低于首单（建议 ≤70% 首单或绝对值差 ≥15s，以实测记入测试报告） |
| 超时 | `BABELDOC_JOB_TIMEOUT` 触发后走 FR-06 |

---

## 8. Worker 生命周期（NFR-04 / FR-09）

### 8.1 启动

| 模式 | 行为 |
|---|---|
| `BABELDOC_PERSISTENT=1` | 首单 `_ensure_daemon`：启动 `--serve`，warmup（tiktoken/layout/DocLayout），等 `ready`（超时 180s） |
| `=0` | 每单 `--config` oneshot |

### 8.2 正常任务

daemon：stdin `{"type":"job","config_path":...}` → stdout progress/stage/done → 进程保持。  
oneshot：进程随任务结束退出。

### 8.3 取消（P1 规范）

| 优先级 | 策略 | 说明 |
|---|---|---|
| P0 必达 | 检测到 cancel → 停止等待结果；**不** fallback simple；job=`cancelled`；释放槽位 | FR-09 |
| oneshot | `Popen.kill()` + wait | 现有 |
| daemon（推荐实现顺序） | **①** 若已实现：stdin `cancel` 中断当前 job，daemon 继续；**②** 否则：kill daemon + `_stop_daemon`，下一单重新 `_ensure_daemon` | 允许短暂失去常驻优势 |
| 半截输出 | 若 `out_path` 已部分写入，取消后不得标 `done`；下载拒绝 | AC-05 |

### 8.4 超时

- 墙钟超过 `BABELDOC_JOB_TIMEOUT` → 按失败处理（可 fallback），日志 `babeldoc_timeout`。
- 与用户取消区分：超时 ≠ `JobCancelled`。

### 8.5 崩溃恢复

```mermaid
flowchart TD
  A[daemon 任务中] --> B{进程退出 / 无 done}
  B -->|JobCancelled| C[向上 cancelled]
  B -->|其他| D[stop daemon]
  D --> E[oneshot 重试一次]
  E -->|成功| F[pdf_pipeline=babeldoc]
  E -->|失败| G{FALLBACK?}
  G -->|1| H[simple_fallback]
  G -->|0| I[error]
  J[下一新任务] --> K[_ensure_daemon 重新拉起]
```

**不得**：因 daemon 死亡导致全局队列永久卡死（NFR-04）。实现时确认 `_daemon_lock` 不会在异常路径死锁。

### 8.6 关闭

- stdin `shutdown` 或进程退出；Flask 进程退出时 daemon 为子进程，随父进程消亡（可接受）；可选 `atexit` 清理。

---

## 9. 部署与资产预取（Windows / Linux）

### 9.1 一次性安装

```text
# 共用：安装 Python 3.12 venv + pdf2zh-next
uv python install 3.12
uv venv --python 3.12 p0_babeldoc_verify/.venv
uv pip install --python <VENV_PY> pdf2zh-next

# 预取资产
<VENV_PY> p0_babeldoc_verify/prefetch_assets.py
<VENV_PY> p0_babeldoc_verify/download_modelscope_assets.py   # 字体/cmap 不全时

# 真实 tiktoken（生产必做）
# 将 o200k 放到 ~/.cache/babeldoc/tiktoken/<sha1-key>
# 或 P0_FORCE_TIKTOKEN=1 且网络可达时由 prefetch 拉取
```

| OS | `<VENV_PY>` | `.env` 示例 |
|---|---|---|
| Windows | `p0_babeldoc_verify\.venv\Scripts\python.exe` | `BABELDOC_PYTHON=D:\...\Scripts\python.exe` |
| Linux | `p0_babeldoc_verify/.venv/bin/python` | `BABELDOC_PYTHON=/opt/smart-transfer/p0_babeldoc_verify/.venv/bin/python` |

tiktoken 缓存路径：`Path.home() / ".cache" / "babeldoc" / "tiktoken" / <sha1(url)>`（与 P0/worker 一致）。服务账号运行时注意 **HOME** 与预取用户一致。

### 9.2 发布前 Checklist（映射需求 §6.2）

- [ ] 3.12 venv + pdf2zh-next
- [ ] ModelScope：字体、cmap、DocLayout
- [ ] 真实 tiktoken（AC-08）；`BABELDOC_REQUIRE_REAL_TIKTOKEN=1` 建议开启
- [ ] `.env`：`PDF_TRANSLATOR=babeldoc`，HY-MT 正确，QPS/并发已调
- [ ] `GET /api/health` → `pdf_translator=babeldoc` 且 `babeldoc_runtime.ready=true`
- [ ] AC-01～07、AC-09
- [ ] 已知限制写入运维说明（扫描件、加密 PDF、大页数耗时）

### 9.3 安全（NFR-06）

- 工作目录 `.babeldoc_work_*` 置于 job 输出旁，不挂静态可猜 URL。
- cfg JSON 含 api_key：仅本地临时文件，任务结束删除（现有 `unlink`）；不得进入 status API。
- health 只暴露路径是否存在/就绪布尔，不回传密钥。

---

## 10. 测试策略 → 需求 AC 映射

| AC | 测试类型 | 策略 | 自动化 |
|---|---|---|---|
| **AC-01** | 端到端 + **版面对照** | 用 `p0_babeldoc_verify/input/complex_sample.pdf`；`status=done`、下载 >1KB；**目视/截图**对比双栏+图表；可选启发式：渲染首页非近空白、文本块数 > simple 基线 | 流程自动；**版面结论人工 checklist 或预览图入库** |
| AC-02 | API | `GET /api/health` 字段断言 + `babeldoc_runtime` | 是 |
| AC-03 | 集成 | 错误 `BABELDOC_PYTHON` + fallback=1 → done + `pdf_pipeline=simple_fallback` | 是 |
| AC-04 | 集成 | fallback=0 → `error`，不可「空壳成功下载」 | 是 |
| AC-05 | 集成 | 翻译中 cancel → `cancelled`，槽位释放 | 是（可延长 PDF） |
| AC-06 | 回归 | 样例 docx/xlsx/pptx 成功非空 | 是（现有 `test_all_file_types` 等） |
| AC-07 | API | 打满并发 → 429 | 是 |
| AC-08 | 部署门禁 | 脚本校验 tiktoken 哈希；CI 无资产则标 manual | 半自动 |
| AC-09 | 冒烟 | `tests/e2e_api_smoke.py` 扩展就绪字段 | 是（需 HY-MT） |

### 10.1 AC-01 版面验收（关键）

**不以「产出文件名含 babeldoc / 文件存在」为通过条件。**

推荐证据包（实现/测试 Agent 提交）：

1. `preview/input_p1.png`、`preview/babeldoc_mono_p1.png`、`preview/simple_p1.png`（可复用 P0 工具链）
2. 一句话结论：BabelDOC 保留双栏与图表；simple 明显退化
3. 任务元数据：`pdf_pipeline=babeldoc`

启发式（可选自动，不能单独替代目视）：

- PyMuPDF 渲染像素非白占比；或文本 block 数量阈值。

### 10.2 无 HY-MT 的 CI

- 单元/契约：路由元数据、fallback 分支、health schema（mock 探针）可跑。
- 真翻译 e2e：标记为受控环境手动；文档写明依赖 `HY_MT_BASE_URL`。

---

## 11. 风险与开放问题

### 11.1 风险（继承并设计缓解）

| ID | 风险 | 设计缓解 |
|---|---|---|
| R-01 | tiktoken Azure 不可达 | 预置缓存；`BABELDOC_REQUIRE_REAL_TIKTOKEN`；health 告警 |
| R-02 | 字体/cmap 不全 | 部署强制 ModelScope 预取 |
| R-03 | 3.12/3.13 分裂 | `BABELDOC_PYTHON` + health 探测 |
| R-04 | 单卡雪崩 | §4.4 组合 + 全局信号量 |
| R-06 | 常驻内存 | 可关 persistent；daemon 日志 |
| R-08 | 回退用户无感 | **强制** `pdf_pipeline` 元数据；P2 前端 |
| R-cancel | daemon 取消误杀/杀不干净 | §8 双级策略 + 下一单拉起 |

### 11.2 开放问题（不阻塞设计；给推荐默认）

| ID | 问题 | 推荐默认 |
|---|---|---|
| **OQ-01** | 未知语言码：失败 vs 原样透传 | **失败并 `error`**（映射表外）；`auto` 源语保持现有「当 en」行为并打日志。不产生乱码成功文件（FR-10） |
| **OQ-02** | 是否单独 `BABELDOC_MAX_INFLIGHT` | **P1 不做**；靠调低 `MAX_CONCURRENT`。若压测仍雪崩再加 |
| **OQ-03** | status API 是否对所有客户端暴露 `pdf_fallback_reason` | **暴露**（便于排障）；文案可截断。前端展示可选 |
| **OQ-04** | daemon soft-cancel 是否必须 | **P1：kill+重启即可达标 AC-05**；soft-cancel 列为 P1.1 优化 |
| **OQ-05** | `BABELDOC_JOB_TIMEOUT` 是否随页数公式化 | **先固定默认 600s**；文档建议 `≥ HY_MT_TIMEOUT × 页数经验系数`；需要时再公式化 |
| **OQ-06** | approximate tiktoken 时是否拒绝接单 | 仅当 `BABELDOC_REQUIRE_REAL_TIKTOKEN=1` 时拒绝/ready=false；否则警告仍可跑（非生产） |

---

## 12. 给第 3 个 Agent（实现）的任务拆分清单

按依赖顺序执行；每项可单独 PR 或同一 PR 内分 commit。

### A. 可观测与 FR-06（优先）

- [ ] **A1** 在 `process_pdf_routed` 写入 `pdf_pipeline` / `pdf_fallback_reason`（经 progress meta）
- [ ] **A2** `app.py` / `job_store` 持久化并在 `file_status` 返回
- [ ] **A3** 日志关键字按 §5.2 落地；确认 `JobCancelled` 不回退
- [ ] **A4** 单测/轻量测试：fallback=1/0 元数据与状态（可 mock BabelDOC）

### B. Health 就绪（FR-08 / FR-14）

- [ ] **B1** 实现 `probe_babeldoc_runtime()`（路径 / import / tiktoken / daemon / 缓存）
- [ ] **B2** 扩展 `/api/health` 响应；更新 `e2e_api_smoke` 断言
- [ ] **B3** `.env.example` 增加 `BABELDOC_REQUIRE_REAL_TIKTOKEN`、`BABELDOC_READY_CACHE_SEC`、`BABELDOC_JOB_TIMEOUT`
- [ ] **B4** 部署文档段落：Windows/Linux 路径 + 预取 + AC-08 checklist

### C. Worker 生命周期与取消

- [ ] **C1** 审 `cancel` + semaphore `release` 全路径
- [ ] **C2** 按 §8 实现 daemon 取消（kill+重启达标即可）与超时
- [ ] **C3** 崩溃 → oneshot 一次 → FR-06；无死锁
- [ ] **C4** worker 上报 `tiktoken_mode`

### D. 语言与配置打磨

- [ ] **D1** 未知语言码按 OQ-01 失败
- [ ] **D2** 确认默认 mono / `BABELDOC_PAGES` 警告 / dual 关闭
- [ ] **D3** 运维说明：并发与 QPS 叠加表（§4.4）

### E. 测试与验收证据

- [ ] **E1** AC-03/04/05/07 自动化
- [ ] **E2** AC-06 Office 回归
- [ ] **E3** AC-01：跑通复杂样例 + **版面对照预览证据**（截图入库或测试报告）
- [ ] **E4** AC-09 冒烟更新；无 HY-MT CI 说明

### F. 明确不做

- [ ] **F1** 不改 Office 主流程
- [ ] **F2** 不把 dual/扫描 OCR 做成默认
- [ ] **F3** 不引入多机调度

---

## 13. 实现边界小结

| 做 | 不做 |
|---|---|
| 默认 BabelDOC mono PDF 产品路径 | 重做 Office / 新 UI 体系 |
| fallback 可观测 + 取消正确 | 用「有文件」代替版面验收 |
| health 运行时探测 + 资产门禁 | health 里跑满页翻译 |
| 文档化并发叠加与预取 | 自动弹性限流 / GPU 池 |

---

## 14. 参考

- 需求：`docs/requirements/p1-babeldoc-integration.md`
- P0：`p0_babeldoc_verify/README.md`
- 代码：`backend/file_handler.py`、`babeldoc_pdf.py`、`babeldoc_worker.py`、`app.py`、`job_store.py`
- 配置：`backend/.env.example`
- 测试：`tests/e2e_api_smoke.py`、`tests/test_file_translation.py`、`tests/test_all_file_types.py`
- 上游需求 Agent：https://cursor.com/agents/bc-57ff72d8-fe46-59fc-8e39-97d07ff318be

---

**STATUS: DESIGN_DONE**
