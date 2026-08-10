# 测试报告：翻译记录列表可滚动查看

| 项 | 内容 |
|---|---|
| 产品 | 优译 · AI智能翻译（smart-transfer） |
| 主题 | 「翻译记录」列表滚动修复验收 |
| 实现基线 | `cursor/history-list-scroll-impl-2055`（`4d33c90`） |
| 测试分支 | `cursor/history-list-scroll-test-a715` |
| 需求 | `docs/requirements/history-list-scroll.md` |
| 设计 | `docs/design/history-list-scroll.md` |
| 环境 | Headless Chrome 148 + puppeteer-core；**无后端 API**（history DOM 注入模拟） |
| 执行时间 | 2026-08-10 |
| 状态 | **`STATUS: TEST_PARTIAL`** |

---

## 1. 结论摘要

布局类验收（AC-01 / AC-02 / AC-03 / AC-06 / 文本 Tab 与 `body overflow:hidden` / 键盘滚动）在 headless 测量下 **Pass**。  
AC-04 / AC-05 的 **真实 API 持久化、下载、在线阅读** 因无后端标为 **Blocked**；仅验证了确认框与按钮可达等 UI 路径。

测试中发现并 **小修** 一处方案 B 高度不足问题（见 §4）：矮+窄视口下折行条目高度（≈221px）大于 `#historyList` 可视高度（≈202px），最后一条无法完整落入滚动视口。

---

## 2. 环境与命令

```bash
# 依赖（仅 QA 脚本）
npm install puppeteer-core

# 可复现验收（静态托管 translate.html + 注入 mock 列表，拦截 :5000/api）
node docs/qa/scripts/history-list-scroll-qa.mjs
```

- Chrome：`/usr/local/bin/google-chrome`（148.0.7778.96）
- 结果 JSON：`docs/qa/artifacts/history-list-scroll-qa-results.json`
- 截图目录：`docs/qa/artifacts/*.png`
- 说明：页面 `API_BASE` 指向 `hostname:5000`；本环境无 Flask/后端，故用 DOM 注入 `N` 条 `.history-item` 并 stub `loadHistory`，专门验收 **CSS/布局滚动**，不假装后端 Pass。

---

## 3. 验收矩阵

| ID | 场景 | 方法 / 关键数据 | 结果 |
|---|---|---|---|
| **AC-01** | 桌面 1280×900，20 条 | `#historyList` `overflow-y:auto`；`scrollHeight=1512` / `clientHeight=229` / `scrollTop=1283`；最后一条完整可见且可勾选 | **Pass** |
| **AC-02** | 同上，滚到底后操作工具栏 | 工具栏在列表上方且仍在视口内；全选勾中全部；「删除所选」可点 | **Pass** |
| **AC-03** | 0 条 / 2 条 | 空态可见、工具栏隐藏、不可滚；短列表 `canScroll=false`（允许 flex 剩余高度） | **Pass** |
| **AC-04** | 滚到底后点删除 | 确认框弹出（UI）；**真实 DELETE API / 列表刷新持久化** | **Blocked**（UI 路径 Pass） |
| **AC-05** | 滚到底后译文/原文/在线阅读 | 按钮存在且可达；**真实下载 / reader 打开** | **Blocked**（UI 路径 Pass） |
| **AC-06** | 375×700（A+B）+ 768×900 | 见下表；小修后 `listH=282` ≥ `itemH≈221`，末条完整可见可勾选 | **Pass**（修后） |
| **NFR-04** | 聚焦 `#historyList` + PageDown/End | `scrollTop 0 → 422` | **Pass** |
| **NFR-07** | 文本 Tab / reader | `html`/`body` 保持 `overflow:hidden`；reader overlay 默认 `display:none`；无整页双滚动 | **Pass** |
| 方案 A only | 高度 900 | `#panel-file` `overflow:hidden`；列表可滚；header 非 sticky | **Pass** |

### AC-06 测量（小修后）

| 视口 | panel.overflowY | list.clientHeight | last.itemHeight | 末条完整可见 |
|---|---|---|---|---|
| 375×700 | `auto`（方案 B） | 282 | ≈221 | 是 |
| 768×900 | `hidden`（方案 A） | （可滚） | — | 是（滚到底） |

截图：`ac01-before-scroll.png` / `ac01-after-scroll.png` / `ac02-toolbar.png` / `ac03-empty.png` / `ac03-short.png` / `ac06-narrow-before.png` / `ac06-narrow-after.png` / `ac06-768.png` / `nfr04-keyboard.png` / `nfr07-text-tab.png`。

---

## 4. 缺陷与小修

### BUG-01（已修）矮+窄视口方案 B 最小高度不足

| 项 | 内容 |
|---|---|
| 现象 | `@media (max-height: 820px)` 下 `.history-panel { min-height: min(40vh, 240px) }` → 列表可视约 **202px**；375 宽下操作按钮折行后条目约 **221px**，末条无法完整落入 `#historyList` |
| 影响 | AC-06 / NFR-02 |
| 修复 | `translate.html`：方案 B 将 panel `min-height` 调整为 `min(52vh, 320px)`，并为 `#panel-file .history-list` 增加 `min-height: 240px` |
| 验证 | 复跑 QA：AC-06 Pass（`listH=282`） |

### 观察（未改，OOS）

- 极窄屏下 `.history-item` 横向空间紧张、折行后较挤：属既有条目布局，**非本次滚动容器引入**；FR-09 要求可点击即可。未扩大范围重做条目视觉。

---

## 5. Checklist（需求 §6.2）

- [x] 多条记录时，最后一条可见且可操作（mock）
- [x] 滚轮可滚动（程序化 + wheel；触控板/真机触摸未测）
- [x] 键盘在列表焦点下可滚动（PageDown / End）
- [x] 短列表 / 空列表无干扰性大滚动条
- [ ] 全选、批量删、单删 **端到端 API** — Blocked
- [ ] 下载原文/译文、在线阅读 **端到端** — Blocked
- [x] 文本 Tab 与 reader overlay 无新增布局回归（静态结构 + overflow）
- [ ] 中/英 UI 切换后滚动 — 未专项测（滚动为 CSS，与 i18n 无关；标 N/A 偏保守则记未测）

---

## 6. 范围确认

| 项 | 结果 |
|---|---|
| 未改 history API / BabelDOC | 是 |
| 未放开 `html`/`body` 整页滚动（方案 C） | 是（测量 `overflow:hidden`） |
| 工具栏在 `.history-header`、列表外 | 是 |
| `#historyList tabindex="0"` | 是 |

---

## 7. 建议下游

1. 有后端环境时补跑 AC-04 / AC-05 真链路（删除持久化、下载、reader）。  
2. 可选：真机触摸滚动（NFR-05）与中英切换冒烟。  
3. 合并前包含本分支对方案 B `min-height` 的小修。

---

## 8. 状态

`STATUS: TEST_PARTIAL`

（布局 AC 已 Pass 并含小修；交互端到端因无后端 Blocked。）
