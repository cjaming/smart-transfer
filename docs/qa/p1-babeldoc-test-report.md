# P1 BabelDOC 验收测试报告

| 项 | 内容 |
|---|---|
| 产品 | 优译 · AI智能翻译（smart-transfer） |
| 阶段 | P1 — 第 4 Agent：测试 |
| 测试分支 | `cursor/p1-babeldoc-test-d174` |
| 实现基线 | `cursor/p1-babeldoc-impl-6d67` @ `2bf3ed88c48e749bdbb322ec6199594291dcb497` |
| 需求 | `docs/requirements/p1-babeldoc-integration.md` |
| 设计 | `docs/design/p1-babeldoc-integration.md` §10 |
| 运维 | `docs/ops/p1-babeldoc-deploy.md` |
| 报告日期 | 2026-08-06（UTC） |
| 结论 | **TEST_PARTIAL**（契约/单测 Pass；真翻译 e2e / AC-01 目视复跑 / AC-08 资产 / AC-09 冒烟 Blocked） |

---

## 1. 环境

| 项 | 值 |
|---|---|
| OS | Linux 6.12.94+ x86_64 |
| Python（主后端） | 3.12.3（`/usr/bin/python3`） |
| BabelDOC 3.12 venv | **不存在**（`p0_babeldoc_verify/.venv` 未创建） |
| `BABELDOC_PYTHON` | 未设置；探针回退到 `.../.venv/bin/python`（不存在） |
| HY-MT | **不可达**（`/api/health` → `hy_mt_status=error`，连接超时） |
| tiktoken 缓存 | **无**（`~/.cache/babeldoc/tiktoken` 不存在） |
| 后端依赖 | 测试前安装 `backend/requirements.txt`（Flask 3.1.3、PyMuPDF 等） |
| 样例 `complex_sample.pdf` | **仓库中缺失**；可用 `format_suite/chart_twocol.pdf` 与 P0 预览图 |

### 环境限制（如实记录）

1. 无 HY-MT → 真翻译 e2e、AC-09 冒烟、AC-06 经 API 的端到端翻译 **Blocked**
2. 无 BabelDOC 3.12 venv / pdf2zh-next → AC-01 本环境复跑、AC-08 预取校验 **Blocked**
3. Soft-cancel（daemon 协作取消）按设计 OQ-04：**P1 不做**；kill+重启即可（实现已覆盖，本报告不要求 soft-cancel）

---

## 2. 命令与结果

### 2.1 主套件（必跑）

```bash
pip install -r backend/requirements.txt
PYTHONPATH=backend python3 -m unittest tests.test_p1_babeldoc_pipeline -v
```

| 结果 | 详情 |
|---|---|
| **Pass** | **17/17 OK**（约 3.4s） |

覆盖扩展（本测试 Agent 加固）：

- 原有：AC-03/04/05（mock）、AC-07 429、health `babeldoc_runtime`、status `pdf_pipeline`、语言映射、Office 路由未改
- 新增：AC-05 取消→槽位释放+下载拒绝；error 不可下载空壳；Office 离线非空产出；Linux 默认解释器路径；`BABELDOC_REQUIRE_REAL_TIKTOKEN=1` 时 approximate 不得 ready

### 2.2 其它相关测试

| 套件 | 结果 | 说明 |
|---|---|---|
| `tests/e2e_api_smoke.py` | **Blocked** | 需运行中后端 + HY-MT + BabelDOC 就绪 |
| `tests/test_all_file_types.py` / `test_file_translation.py` | **Blocked** | 需 API + 翻译引擎 |
| Office handler 离线（已并入主套件） | **Pass** | mock `translate_fn`，docx/xlsx/pptx 产出 >100B |
| `GET /api/health`（Flask test client） | **Pass（schema）** | 见 §3 AC-02 |

### 2.3 Health 实跑摘录（本环境）

```json
{
  "status": "ok",
  "pdf_translator": "babeldoc",
  "pdf_babeldoc_fallback": "1",
  "hy_mt_status": "error",
  "babeldoc_runtime": {
    "ready": false,
    "python": ".../p0_babeldoc_verify/.venv/bin/python",
    "python_exists": false,
    "pdf2zh_import_ok": false,
    "tiktoken_mode": null,
    "daemon_alive": false
  }
}
```

字段齐全；`ready=false` 符合当前缺 venv 事实（非实现失败）。

---

## 3. AC 逐项验收

| AC | 结论 | 证据 / 说明 |
|---|---|---|
| **AC-01** 默认 BabelDOC 成功 + 版面对照 | **Blocked**（本环境无法复跑）；**参考 Pass（P0 历史预览）** | 缺 HY-MT、BabelDOC venv、`complex_sample.pdf`。P0 预览：`preview/02_babeldoc_mono_p1.png` 保留双栏+柱状图；`04_simple_baseline_p1.png` 丢图、单栏重排、大片空白。启发式非白占比：BabelDOC **0.1979** vs simple **0.0396**。**不能**用「有预览文件」代替本环境 live e2e 签字。 |
| **AC-02** health 报告 babeldoc | **Pass**（schema / 默认字段）；HY-MT 连通 **Blocked** | `pdf_translator=babeldoc`、含 fallback/qps/`babeldoc_runtime`。本环境 `hy_mt_status=error`（引擎不可达），不满足 AC 原文「hy_mt_status==ok」——属环境，非代码缺字段。 |
| **AC-03** fallback=1 | **Pass**（自动化 mock） | `test_ac03_fallback_emits_simple_fallback`：`pdf_pipeline=simple_fallback` + reason；status API 暴露字段。真 PDF+错误 `BABELDOC_PYTHON` 联调建议在有 simple 可解析样例的环境补跑。 |
| **AC-04** fallback=0 | **Pass**（自动化） | mock 抛错且不调 simple；配套 `test_error_status_rejects_download`：`status=error` 时下载 400。 |
| **AC-05** 取消 | **Pass**（mock 集成）；真 BabelDOC 取消联调 **Blocked** | `JobCancelled` 不回退；`_run_file_translation` 路径：cancel → `status=cancelled`、槽位释放、下载拒绝。Soft-cancel 按 OQ-04 列为 P1.1，非本阶段 Fail。 |
| **AC-06** Office 回归 | **Pass（离线路由+产出）**；API e2e **Blocked** | HANDLERS 未改；docx/xlsx/pptx mock 翻译非空。经 HTTP+HY-MT 的全链路未跑。 |
| **AC-07** 并发上限 | **Pass** | 占满信号量后文本翻译返回 **429** / `RATE_LIMIT_EXCEEDED`。 |
| **AC-08** tiktoken 生产门禁 | **Blocked**（资产缺失）；门禁逻辑 **Pass** | 无真实缓存；`prefetch` 脚本与 SHA256 校验代码存在；单测：`REQUIRE_REAL_TIKTOKEN=1` + approximate → `ready=false`。上线前须按运维 checklist 预取并校验。 |
| **AC-09** e2e 冒烟 | **Blocked** | `e2e_api_smoke.py` 已断言 `babeldoc_runtime` 字段，但本环境无法启动完整依赖链。 |

---

## 4. 重点检查清单

| 检查项 | 结果 |
|---|---|
| status 返回 `pdf_pipeline` / `pdf_fallback_reason` | **Pass**（`file_status` + 单测） |
| fallback on → `simple_fallback` | **Pass**（mock） |
| fallback off → error，不可空壳下载 | **Pass** |
| cancel 不冒充 `done`、槽位释放 | **Pass**（mock 集成） |
| `/api/health` → `babeldoc_runtime` | **Pass** |
| Office 回归 | **Pass（离线）** / API **Blocked** |

---

## 5. 本轮代码变更（测试加固）

| 变更 | 说明 |
|---|---|
| `backend/babeldoc_pdf.py` | 小修复：无 venv 时默认解释器按 **平台** 回退（Linux → `bin/python`，不再误报 `Scripts/python.exe`） |
| `tests/test_p1_babeldoc_pipeline.py` | 扩至 17 例：取消+槽位+下载、Office 离线、路径、tiktoken 门禁 |
| `docs/qa/p1-babeldoc-test-report.md` | 本报告 |

未做：Office 主流程重做、dual 默认、扫描 OCR 默认、daemon soft-cancel。

---

## 6. 缺口与建议（交回实现 / 运维）

1. **受控环境复跑 AC-01**：安装 3.12 venv + `pdf2zh-next`，配置 HY-MT，补齐 `complex_sample.pdf`（或 `chart_twocol.pdf`），产出 `preview/*_p1.png` + 任务 `pdf_pipeline=babeldoc`，写入本报告附录。
2. **AC-05 真取消联调**：长 PDF + daemon 路径，确认 `babeldoc_cancel_kill` 日志与下一单可拉起。
3. **AC-08**：执行 `scripts/prefetch_babeldoc_assets.sh`，确认 SHA256，生产设 `BABELDOC_REQUIRE_REAL_TIKTOKEN=1`。
4. **AC-09**：后端就绪后跑 `python tests/e2e_api_smoke.py`。
5. 可选：将 `complex_sample.pdf` 纳入仓库或文档明确用 `format_suite/chart_twocol.pdf` 作为 AC-01 替代样例。

### 手工复现步骤（有 HY-MT + BabelDOC 时）

```bash
# 1) venv + 预取
uv python install 3.12
uv venv --python 3.12 p0_babeldoc_verify/.venv
uv pip install --python p0_babeldoc_verify/.venv/bin/python pdf2zh-next
./scripts/prefetch_babeldoc_assets.sh

# 2) .env
# PDF_TRANSLATOR=babeldoc
# BABELDOC_PYTHON=.../p0_babeldoc_verify/.venv/bin/python
# BABELDOC_REQUIRE_REAL_TIKTOKEN=1
# HY_MT_BASE_URL=...

# 3) 启动后端后
python tests/e2e_api_smoke.py
PYTHONPATH=backend python3 -m unittest tests.test_p1_babeldoc_pipeline -v

# 4) AC-01 证据
python scripts/ac01_layout_evidence.py \
  --input p0_babeldoc_verify/input/format_suite/chart_twocol.pdf \
  --babeldoc <babeldoc_out.pdf> \
  --simple <simple_out.pdf> \
  --out-dir preview
```

---

## 7. 链接

- 实现 PR: https://github.com/cjaming/smart-transfer/pull/3
- 设计 PR: https://github.com/cjaming/smart-transfer/pull/2
- 需求 PR: https://github.com/cjaming/smart-transfer/pull/1
- 实现 Agent: https://cursor.com/agents/bc-7757b108-6466-5ec1-af0d-1c0986d16d67
- 测试分支 compare: https://github.com/cjaming/smart-transfer/compare/main...cursor/p1-babeldoc-test-d174

---

## 8. 状态

```
STATUS: TEST_PARTIAL
```

自动化契约与关键路径验证通过；真机 BabelDOC/HY-MT 依赖项未满足，AC-01 live / AC-08 资产 / AC-09 冒烟标记 Blocked，不假装 Pass。
