# P1 需求文档：BabelDOC PDF 翻译产品集成

| 项 | 内容 |
|---|---|
| 产品 | 优译 · AI智能翻译（smart-transfer） |
| 阶段 | P1 — 产品集成（需求整理） |
| 基线 | `main` |
| 依据 | `p0_babeldoc_verify/README.md`（2026-07-21：**Go**） |
| 状态 | REQUIREMENTS_DONE |
| 范围 | 仅 PDF 版面保留管线的产品化；不改 DOCX/XLSX/PPTX 主逻辑 |

---

## 1. 背景与问题

### 1.1 当前痛点（simple 路径）

现有「简单 PDF」路径（`process_pdf_simple`）流程为：抽页文本 → 空白页 `insert_textbox` 重建。对复杂版面会：

- 丢失多栏排版、图表位置与图文环绕；
- 扫描件/图文混排几乎不可用；
- P0 对照预览中，simple 基线对复杂样例出现「空白页」级体验退化。

用户在「文件翻译」Tab 上传 PDF 时，期望得到**可阅读、可下载、版面大体可用**的译文 PDF，而不是纯文本重排。

### 1.2 BabelDOC 价值（P0 已验证）

P0 在本地 HY-MT（`pdf2zh-next` + BabelDOC）上验证：

| 项 | 结论 |
|---|---|
| 管线 | **PASS**（对接 HY-MT OpenAI 兼容端点） |
| 样例耗时 | 约 88s / 2 页复杂样例 |
| 版面 | **保留图表 + 双栏**；simple 基线丢失 |
| 产品决策 | **进入 P1 产品集成**；simple 保留为降级兜底 |

### 1.3 仓库现状（需求边界说明）

仓库内已存在集成脚手架（非本阶段实现目标，供后续 Agent 对齐现状）：

- 路由：`file_handler.HANDLERS["pdf"]` → `process_pdf_routed`（`PDF_TRANSLATOR=babeldoc|simple`）
- 子进程：`babeldoc_pdf.py` + `babeldoc_worker.py`（需 **Python 3.12** + `pdf2zh-next`，与主后端 3.13 隔离）
- 配置：`backend/.env.example` 中 PDF/BabelDOC 相关变量
- 健康检查：`/api/health` 暴露 `pdf_translator`、QPS、fallback 等
- 前端：文件上传 + 进度轮询 +「翻译文档内图片文字」（仅 PDF）
- 测试：`tests/e2e_api_smoke.py` 含 BabelDOC PDF 冒烟；旧文件测试偏格式覆盖、**未强制版面验收**

**P1 目标**是把上述能力收敛为**可部署、可观测、可降级、可验收**的产品行为，并补齐 P0 指出的生产前置条件（真实 tiktoken、完整字体/cmap、并发与降级策略等）。本阶段只定需求，不做设计/编码。

---

## 2. 目标与非目标

### 2.1 目标（In Scope）

1. 用户上传 PDF 时，**默认**走 BabelDOC 版面保留翻译，输出可下载的译文 PDF（mono）。
2. BabelDOC 不可用或任务失败时，按配置**降级**到 simple，任务不无声失败（见 FR-06）。
3. 与现有文件翻译异步任务模型兼容：上传 → `job_id` → 状态/进度 → 下载/取消。
4. 翻译引擎继续走产品已配置的 HY-MT（主路径）；百度等引擎的兼容路径若已存在则保持可用，但不作为 P1 主验收。
5. 暴露足够的健康/配置/任务侧信息，便于运维判断 BabelDOC 是否就绪。
6. 用可重复的验收用例证明：复杂版面样例下 BabelDOC 明显优于 simple（对照 P0 样例或等价样例）。

### 2.2 非目标（Out of Scope）

| ID | 非目标 |
|---|---|
| OOS-01 | 不重做文本翻译、DOCX/XLSX/PPTX 主流程 |
| OOS-02 | 不在 P1 强制交付双语对照 dual PDF 作为默认下载物（可配置关闭即可） |
| OOS-03 | 不把整页扫描 OCR 做成默认必开能力（可选/开关；内嵌图 OCR 维持可选） |
| OOS-04 | 不引入新的前端设计体系或独立 PDF 编辑器 |
| OOS-05 | 不承诺任意加密/表单/矢量特效 PDF 的完美还原 |
| OOS-06 | 不在本阶段做多机集群调度或 GPU 池化 |
| OOS-07 | 不替换 HY-MT 为其他本地模型作为默认引擎 |
| OOS-08 | 不做详细技术方案（属第 2 个 Agent） |

---

## 3. 用户故事 / 使用场景

### US-01 默认版面保留翻译

**作为**需要翻译论文/报告 PDF 的用户，  
**我希望**上传后得到保留图表与分栏的中文 PDF，  
**以便**直接阅读或转发，而不是面对空白重排页。

### US-02 与现有文件流程一致

**作为**已熟悉「文件翻译」的用户，  
**我希望**仍使用：选语言 → 上传 → 看进度 → 下载/在线阅读（若支持）→ 可取消，  
**以便**无需学习新入口。

### US-03 失败可感知、可降级

**作为**用户，  
**当** BabelDOC 环境异常或某份 PDF 处理失败时，  
**我希望**系统在允许降级时仍给出可用译文，或给出明确错误，  
**且**任务状态/日志能区分「BabelDOC 成功」与「已回退 simple」。

### US-04 运维确认就绪

**作为**部署人员，  
**我希望**通过健康检查确认：PDF 模式、BabelDOC 解释器/依赖、HY-MT 连通、fallback 开关，  
**以便**上线前发现「主后端起来了但 PDF 版面管线不可用」。

### US-05 内嵌图文字可选

**作为**用户，  
**我希望**默认不翻译插图内文字；需要时勾选「翻译文档内图片文字」，  
**以便**在速度与完整度之间自行权衡（P0/现状：该能力较慢且依赖 OCR）。

### US-06 并发受控

**作为**单卡 HY-MT 部署方，  
**我希望** PDF 与文本翻译共享合理并发上限，避免打满导致大面积超时，  
**以便**服务在多人同时用时仍可用。

---

## 4. 功能需求（FR）

### FR-01 默认 PDF 管线为 BabelDOC

- **描述**：当 `PDF_TRANSLATOR` 未设置或为 `babeldoc` 时，PDF 文件翻译必须走 BabelDOC（pdf2zh-next）管线。
- **优先级**：P0
- **验收见**：AC-01、AC-02

### FR-02 输出物为 mono 译文 PDF

- **描述**：默认向用户交付**单语译文 PDF**（mono）。文件可通过现有下载接口获取；扩展名仍为 `.pdf`，命名遵循现有 `{stem}_translated.pdf` 约定。
- **优先级**：P0
- **说明**：`BABELDOC_NO_DUAL` 默认保持关闭 dual 以节省时间/磁盘；不要求前端提供 dual 下载入口（OOS-02）。

### FR-03 异步任务生命周期不变

- **描述**：继续使用现有 API：
  - `POST /api/translate/file/upload`
  - `GET /api/translate/file/status/{job_id}`
  - `GET /api/translate/file/download/{job_id}`
  - 取消接口保持可用
- 进度需持续更新（至少有 translating 阶段百分比或 stage 信息），前端现有轮询可工作。
- **优先级**：P0

### FR-04 HY-MT 对接

- **描述**：BabelDOC 翻译请求必须使用产品配置的 HY-MT OpenAI 兼容端点（`HY_MT_BASE_URL` 等），与 P0 一致。
- **优先级**：P0
- **约束**：不得在无配置时静默改走公网第三方模型作为默认。

### FR-05 Python 3.12 隔离运行时

- **描述**：BabelDOC/pdf2zh-next 必须在独立的 Python 3.12 环境中执行（通过 `BABELDOC_PYTHON` 或仓库约定的 `p0_babeldoc_verify/.venv`），不得要求主 Flask 进程降级到 3.12。
- **优先级**：P0
- **失败行为**：解释器缺失或无法启动时，按 FR-06 处理。

### FR-06 降级与失败策略

- **描述**：
  - `PDF_BABELDOC_FALLBACK=1`（默认）：BabelDOC 抛错（非用户取消）时回退 `process_pdf_simple`，任务可完成；必须在**日志**中记录回退原因；任务元数据中应能识别发生过回退（字段名由设计阶段确定，需求要求「可观测」）。
  - `PDF_BABELDOC_FALLBACK=0`：BabelDOC 失败则任务 `status=error`，返回可读错误信息，不静默给空文件。
  - 用户取消（`JobCancelled`）不得触发 simple 回退冒充成功。
- **优先级**：P0

### FR-07 强制 simple 模式（运维开关）

- **描述**：`PDF_TRANSLATOR=simple` 时全走旧路径，便于排障与对比。
- **优先级**：P1

### FR-08 健康检查暴露 PDF 管线状态

- **描述**：`GET /api/health` 至少包含：
  - `pdf_translator`
  - `pdf_babeldoc_fallback`
  - BabelDOC 相关关键配置摘要（如 qps / pool / persistent / pages）
  - HY-MT（或当前引擎）连通性
  - **建议（P1 应落地）**：BabelDOC 运行时是否可解析（解释器存在、worker 可导入或最近一次错误），避免只报告「配置写了 babeldoc」但环境未装好。
- **优先级**：P0（配置字段）；P1（运行时就绪探测）

### FR-09 取消任务

- **描述**：翻译中取消时，应终止 BabelDOC 子进程/worker 任务，释放并发槽位，状态为 `cancelled`，不留下半截「done」输出作为成功交付。
- **优先级**：P0

### FR-10 语言映射

- **描述**：前端文件翻译语言码（如 `zh`/`cht`/`en`/`ja`/`auto` 等）需映射到 BabelDOC/pdf2zh 可识别码；不支持的组合应失败并提示，或明确降级策略（设计阶段定，需求要求「不产生错误目标语乱码文件还标成功」）。
- **优先级**：P1

### FR-11 内嵌图片文字（可选）

- **描述**：保持请求参数/前端开关 `translate_images`；默认关闭。开启时仅作用于 PDF，在主译文生成后再处理内嵌图文字；缺少 OCR 依赖时应跳过或明确报错（不得拖垮主译文成功路径，除非配置要求严格失败）。
- **优先级**：P2（已有雏形则巩固行为；不做新 UI）

### FR-12 页范围调试开关

- **描述**：`BABELDOC_PAGES` 仅用于运维/调试；**生产默认全文**。文档与 `.env.example` 必须警告勿在生产误设。
- **优先级**：P1

### FR-13 前端体验底线

- **描述**：
  - 不强制新增「BabelDOC」品牌开关给普通用户；
  - 上传区文案可暗示 PDF 支持版面保留（可选文案优化，非阻塞）；
  - 进度与错误提示沿用现有 i18n 机制；
  - 若发生 FR-06 回退，**至少**后端可观测；前端展示回退提示为加分项（P2）。
- **优先级**：P1（后端可观测）；P2（前端提示）

### FR-14 资源与资产就绪

- **描述**：生产部署清单必须覆盖 P0 caveats：
  1. 真实 `o200k_base.tiktoken` 缓存（禁止仅依赖 approximate 上生产）；
  2. BabelDOC 字体/cmap（优先 ModelScope 预取脚本路径）；
  3. DocLayout ONNX 等模型已缓存或可离线加载。
- **优先级**：P0（上线门禁）

### FR-15 与 Office 格式共存

- **描述**：同一服务内 PDF 走 BabelDOC 时，DOCX/XLSX/PPTX 行为不变；回归测试不得破坏。
- **优先级**：P0

---

## 5. 非功能需求（NFR）

### NFR-01 性能

| 指标 | 要求 |
|---|---|
| 参考基线 | P0：约 88s / 2 页复杂样例（本地 HY-MT，具体机器可变） |
| P1 门槛 | 同等硬件与模型下，同一样例端到端（上传→done）应 **≤ 150s**（含冷启动缓冲）；常驻 worker 开启时，**第二单**应明显快于冷启动首单（设计阶段给出测量方法） |
| 超时 | 单任务应有合理上限（建议 ≥ HY-MT timeout × 页数量级，具体值设计定）；超时走 FR-06 |
| 体积 | 继续遵守 `MAX_CONTENT_LENGTH_MB`（默认 20MB） |

### NFR-02 并发

- 全局 `MAX_CONCURRENT_TRANSLATIONS`（默认 9，单卡建议 ≤9）继续约束文本+文件任务。
- BabelDOC 内部 `BABELDOC_QPS` / `BABELDOC_POOL_WORKERS` 默认建议 4–8；与全局并发叠加时，**不得**导致 HY-MT 大面积超时（验收：并发压测下以 429 或排队失败为主，而非雪崩 502）。
- PDF 任务较多时，运维文档应建议下调全局并发或 QPS（需求要求有文档说明，不要求自动自适应）。

### NFR-03 兼容性

- 主后端 Python：可为 3.13（现状）；BabelDOC：**3.12 only**。
- OS：至少覆盖团队主力部署环境（Windows 已有 bat/脚本路径；Linux 需 `bin/python` 路径可用）。
- 输入：可搜索文本型 PDF 为 P1 主路径；纯扫描件不作为默认必过项（见 OOS-03）。

### NFR-04 降级与韧性

- 解释器缺失、依赖缺失、worker 崩溃、HY-MT 短暂失败：行为符合 FR-06。
- 常驻 worker（`BABELDOC_PERSISTENT`）异常退出后，下一单应能拉起或回退到一次性子进程，最终符合 FR-06，不得卡死队列。

### NFR-05 可观测性

- 日志关键字：BabelDOC 启动、stage 耗时、成功 mono 路径、fallback 原因、取消 kill。
- `/api/health` 见 FR-08。
- 任务 `timing`/`stages` 应能区分主要阶段（解析/翻译/写出等），便于对照 P0。
- 建议记录是否使用 **approximate tiktoken**（若发生，健康检查或日志必须告警，满足 FR-14 门禁）。

### NFR-06 安全与隐私

- 上传/输出文件权限与现有 `job_store` 策略一致；不因 BabelDOC 工作目录泄漏到静态可猜 URL。
- 不把 API Key 写入前端；BabelDOC 子进程环境变量传递需避免打进客户端响应。

### NFR-07 可部署性

- 文档化一键/清单式安装：3.12 venv、`pdf2zh-next`、prefetch 资产、tiktoken、`.env` 关键项。
- 缺资产时的失败信息对运维可读（中文或明确英文关键路径）。

---

## 6. 验收标准

### 6.1 Given / When / Then

#### AC-01 默认 BabelDOC 成功路径

- **Given** 已配置 HY-MT 可用，BabelDOC 3.12 环境与资产就绪，`PDF_TRANSLATOR=babeldoc`
- **And** 使用 P0 复杂样例（或 `p0_babeldoc_verify` 等价含双栏+图表示例）
- **When** 用户经前端或 API 上传并翻译 en→zh
- **Then** 任务 `status=done`，可下载 PDF，文件大小 > 1KB
- **And** 目视/截图对比：译文页保留双栏与图表区域（不得等同于 simple 空白重排）

#### AC-02 health 报告 babeldoc

- **Given** 服务已启动且默认配置
- **When** `GET /api/health`
- **Then** `pdf_translator == "babeldoc"`，并包含 fallback/qps 等关键字段
- **And** `hy_mt_status == "ok"`（引擎为 hy_mt 时）

#### AC-03 fallback 开启

- **Given** `PDF_BABELDOC_FALLBACK=1`，且人为制造 BabelDOC 失败（如错误的 `BABELDOC_PYTHON`）
- **When** 上传可被 simple 处理的文本 PDF
- **Then** 任务仍可 `done`（simple 输出）
- **And** 日志或任务元数据标明发生了 BabelDOC→simple 回退

#### AC-04 fallback 关闭

- **Given** `PDF_BABELDOC_FALLBACK=0`，BabelDOC 不可用
- **When** 上传 PDF
- **Then** 任务 `status=error`，错误信息非空，无「成功下载空壳」

#### AC-05 取消

- **Given** 一个进行中的 BabelDOC PDF 任务
- **When** 用户取消
- **Then** 状态为 `cancelled`，并发槽位释放，不标记为 `done`

#### AC-06 Office 回归

- **Given** 同环境
- **When** 翻译样例 docx/xlsx/pptx
- **Then** 行为与 P1 前一致（成功下载、内容非空）

#### AC-07 并发上限

- **Given** `MAX_CONCURRENT_TRANSLATIONS=N`
- **When** 第 N+1 个翻译请求到达
- **Then** 返回 429 / `RATE_LIMIT_EXCEEDED`（与现网文本/文件行为一致）

#### AC-08 tiktoken 生产门禁

- **Given** 生产配置检查
- **When** 部署验收
- **Then** 不得在仅 approximate tiktoken 的状态下签字上线；真实缓存文件存在且校验通过（或 `P0_FORCE_TIKTOKEN`/等价网络拉取成功）

#### AC-09 e2e 冒烟

- **Given** 后端已启动
- **When** 运行 `tests/e2e_api_smoke.py`（或 P1 补充的等价套件）
- **Then** health + 文本翻译 + BabelDOC PDF 路径通过

### 6.2 Checklist（发布前）

- [ ] Python 3.12 venv + `pdf2zh-next` 已安装
- [ ] ModelScope/预取：字体、cmap、DocLayout 就绪
- [ ] 真实 tiktoken 已就位（AC-08）
- [ ] `.env`：`PDF_TRANSLATOR=babeldoc`，HY-MT 地址正确，QPS/并发已按单卡调优
- [ ] AC-01～AC-07、AC-09 通过
- [ ] 已知限制已写入运维说明（扫描件、加密 PDF、页数过大耗时等）

---

## 7. 风险与依赖

| ID | 风险/依赖 | 影响 | 缓解（需求级） |
|---|---|---|---|
| R-01 | **tiktoken** Azure 源常不可达；approximate 仅够跑通 | 分块不准、质量/稳定性风险 | FR-14 / AC-08 作为上线门禁；预置缓存文件 |
| R-02 | **字体/cmap** 不全 | 中文缺字、版面错乱 | 部署清单强制 ModelScope 预取；失败可观测 |
| R-03 | **Python 3.12** 与主进程 3.13 分裂 | 环境漂移、路径错误 | FR-05；health 探测解释器；文档明确 `BABELDOC_PYTHON` |
| R-04 | **HY-MT 单卡** 并发 >10 易超时 | 服务雪崩 | 保持全局信号量；调低 QPS/并发；NFR-02 |
| R-05 | 复杂/扫描/加密 PDF | 失败或质量差 | 明确支持边界；fallback；可选 OCR 非默认 |
| R-06 | 常驻 worker 内存占用 | 多任务机器压力 | 可关 `BABELDOC_PERSISTENT`；监控 daemon 日志 |
| R-07 | 上游 `pdf2zh-next`/BabelDOC API 变更 | worker 断裂 | 锁定版本；冒烟测试守门 |
| R-08 | 回退 simple 用户无感 | 误以为版面保留成功 | FR-06 元数据 + 日志；P2 前端提示 |
| R-09 | 仓库脚手架与「产品完成」差距 | 误判已完工 | 以本需求 AC 为准，不以「有文件」为准 |

**外部依赖**：本地 HY-MT 服务；`pdf2zh-next`；BabelDOC 模型与字体资源；可选 RapidOCR（仅内嵌图）。

---

## 8. 给后续 Agent 的交接说明

### 8.1 给第 2 个 Agent（整理设计）— 必读关注点

1. **集成点**：`file_handler.process_pdf_routed` / `HANDLERS["pdf"]`；`babeldoc_pdf.py` 进程边界；`app.py` 上传线程与并发槽位。
2. **运行时拓扑**：Flask（可能 3.13）→ 3.12 worker（persistent 或 one-shot）→ HY-MT OpenAI API；画清配置项与失败路径。
3. **FR-06 可观测**：定义任务字段（例如 `pdf_pipeline: babeldoc|simple_fallback`）及 status API 是否暴露给前端。
4. **FR-08 就绪探测**：设计轻量检查（解释器存在、`pdf2zh` 可导入、tiktoken 真伪、最近 daemon 错误），避免重操作阻塞 health。
5. **性能**：常驻 worker 预热、QPS/pool 与 `MAX_CONCURRENT_TRANSLATIONS` 的推荐组合；第二单加速如何测。
6. **资产与路径**：Windows `Scripts/python.exe` vs Linux `bin/python`；tiktoken 缓存路径；ModelScope 预取与产品安装步骤合并方案。
7. **取消与杀进程**：daemon 模式下取消单任务，避免误杀整个常驻进程或相反地杀不干净。
8. **测试设计**：在 e2e 外增加「版面保留」断言策略（页渲染对比/启发式），明确哪些用人工 checklist。
9. **明确 OOS**：dual 默认关闭、扫描 OCR 非默认、不做 Office 改造。
10. **不要**在设计阶段扩大为多模型路由重构；优先把 BabelDOC 默认路径做成可发布。

### 8.2 给实现 / 测试 Agent（预告）

- 实现以本文件 FR/NFR/AC 为完成定义；改动应集中在 PDF 管线、健康检查、文档与测试。
- 测试至少覆盖：AC-01、AC-03、AC-04、AC-06、AC-09；AC-01 需保留或生成对照预览证据。
- 无 HY-MT 的 CI 环境：允许标记集成测试为手动/受控环境执行，但需在文档写明。

### 8.3 流水线位置

```
[Agent1 整理需求] ← 本文档
    → [Agent2 整理设计]
        → [Agent3 实现]
            → [Agent4 测试]
```

---

## 9. 参考材料

- `p0_babeldoc_verify/README.md` — P0 结论与 caveats
- `backend/file_handler.py` — PDF 路由与 fallback
- `backend/babeldoc_pdf.py` / `babeldoc_worker.py` — 子进程集成
- `backend/app.py` — API、并发、health
- `backend/.env.example` — 配置项
- `translate.html` — 文件翻译 UX
- `tests/e2e_api_smoke.py` / `tests/test_file_translation.py` / `tests/test_all_file_types.py`

---

**STATUS: REQUIREMENTS_DONE**
