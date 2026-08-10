# 技术/UI 设计：翻译记录列表可滚动查看

| 项 | 内容 |
|---|---|
| 产品 | 优译 · AI智能翻译（smart-transfer） |
| 主题 | 「翻译记录」列表可滚动查看 |
| 基线 | `main` + 需求分支 `cursor/history-list-scroll-req-22a7` |
| 需求文档 | `docs/requirements/history-list-scroll.md` |
| 前端入口 | `translate.html`（单页）；文件翻译 Tab → `#panel-file` / `#historyPanel` / `#historyList` |
| 状态 | `DESIGN_DONE` |
| 范围 | **仅**翻译记录可见性/滚动的布局与 CSS；不改 history API、不改 BabelDOC、不写业务实现代码 |

---

## 0. 设计原则与追溯

1. **保持整页禁滚**：继续保留 `html` / `body` 的 `overflow: hidden`（需求 FR-03 / §7.1 方案 C 不采用）。
2. **滚动落在局部容器**：优先 history 列表区滚动（方案 A）；必要时文件面板补滚动（方案 B）。
3. **工具栏不随条目滚走**：`#historyToolbar`（全选 / 删除所选）固定在滚动区外（FR-04）。
4. **对齐现有区域滚动模式**：参考 `.output-content`、`.reader-scroll` 的 `overflow-y/auto` + flex `min-height: 0` 模式。
5. **不扩数据面**：`limit=30`、删除 API、条目字段与 i18n 键均沿用；主路径不新增文案。

| 需求 / AC | 设计章节 |
|---|---|
| FR-01 / FR-02 / AC-01 | §1、§3、§4 |
| FR-03 / §7.1 方案选型 | §1 |
| FR-04 / AC-02 | §3.2、§4 |
| FR-05 / FR-06 / AC-03 | §5 |
| FR-07 / FR-08 / AC-04 / AC-05 | §6、§8 |
| FR-09 / FR-10 | §6、§9 |
| NFR-01～05 / AC-06 | §5、§7 |
| NFR-06 / NFR-07 | §8 |
| NFR-08 | §1、§9 |
| 实现拆分 | §10 |

---

## 1. 方案选型（A vs B vs C）

### 1.1 对照

| 方案 | 滚动容器 | 工具栏 | 优点 | 风险 |
|---|---|---|---|---|
| **A. history 列表区滚动** | `#historyList`（或 panel 内列表包裹层）`overflow-y: auto` | 留在 `.history-header`，不进入滚动内容 | 与文本区/reader 一致；header/footer/文本 Tab 零侵入；工具栏天然固定 | 上方上传区/文件卡过高时，history 剩余高度可能偏小 |
| **B. 文件面板滚动** | `#panel-file` `overflow-y: auto` | 需 `position: sticky` 或接受滚走后再滚回 | 上传区很高时仍能到达 history | 工具栏易滚出；与「列表区滚动」体感不一致；可能出现面板内大块空白 |
| **C. 整页放开滚动** | 去掉 `html`/`body` `overflow: hidden` | 随页滚动 | 改动最少 | **不推荐**：易回归文本 Tab、sticky header、reader、双滚动条（NFR-07） |

### 1.2 推荐方案与理由

**推荐：以 A 为主路径落地；B 仅作矮视口/上方内容过高时的书面降级开关。**

理由：

1. 需求侧明确偏好 A → 必要时 B，避免 C。
2. 现状 `#panel-file` / `.panel.active` 已是 flex 列 + `min-height: 0`，缺的是「把剩余高度交给 `#historyPanel`，并在 `#historyList` 上开滚」——与 `.output-content` 同构，改动面最小。
3. DOM 已天然分离：`.history-header`（含 `#historyToolbar`）与 `#historyList` 兄弟节点，**无需为 FR-04 重排 DOM**。
4. 前端 `limit=30`，无需虚拟列表（NFR-08）。
5. 上传区 `min-height: 280px` 在常见桌面高度（900 / 1080）下仍给 history 留出足够可视高度；仅在窄高视口需 B 保底。

**明确不采用 C** 作为主方案或「先凑合」方案。

### 1.3 B 的启用条件（实现阶段判定）

先实现纯 A 并做桌面 + ≤768px 验收。若出现以下任一情况，再叠加 B（见 §3.3），仍**不**放开整页滚动：

- 矮视口下 `#historyList` 可视高度持续 &lt; ~120px，导致条目操作按钮难以点按（AC-06 风险）；
- 翻译进行中 `.file-card` + `.timing-panel` 展开后，history 被挤到不可用。

组合形态记为 **A+B**：面板可滚以露出 history 最小高度；列表内部仍可滚浏览全部条目。避免「仅 B、工具栏无 sticky」的半吊子方案。

---

## 2. 现状结构（核实）

### 2.1 高度链路（问题根因）

```mermaid
flowchart TB
  html["html/body<br/>height:100%; overflow:hidden"]
  header["header 56px sticky"]
  main["main flex:1; min-height:0"]
  panel["#panel-file.panel.active<br/>flex column; min-height:0"]
  top["lang-bar + file-opt + upload/file-card<br/>无 flex 收缩策略明示"]
  hp["#historyPanel<br/>仅 margin-top；未吃剩余高度"]
  hl["#historyList.history-list<br/>仅 flex column + gap<br/>无 max-height / overflow-y"]

  html --> header
  html --> main
  main --> panel
  panel --> top
  panel --> hp
  hp --> hl
```

结论：整页禁滚正确保留产品意图；**缺的是 history 参与剩余高度分配 + 列表局部 `overflow-y: auto`**。

### 2.2 可参考先例（选择器）

| 选择器 | 模式 | 可借鉴点 |
|---|---|---|
| `.output-content` | `flex:1; overflow-y:auto; min-height:0` | 文本 Tab 区域滚动 |
| `.reader-scroll` | `flex:1; overflow:auto` + 细滚动条样式 | overlay 内滚动；可选 scrollbar 视觉 |
| `.timing-detail` | `max-height` + `overflow-y:auto` | 小块内容上限滚动（history 更适合 flex 填满而非写死 px） |

### 2.3 锚点 DOM（保持 ID，尽量不改结构）

```
#panel-file
  .lang-bar
  .file-opt-row
  .upload-zone | .file-card
  #historyPanel.history-panel
    .history-header
      .history-title
      #historyToolbar.history-toolbar    ← 滚动区外（固定）
    #historyList.history-list           ← 滚动容器（方案 A）
      .history-empty | .history-item*
```

---

## 3. 目标布局与关键 CSS 改动点

### 3.1 目标布局（方案 A）

```mermaid
flowchart TB
  subgraph panelFile["#panel-file — flex column; min-height:0; overflow:hidden"]
    topBlock["上方区块 flex-shrink:0<br/>lang-bar / file-opt / upload|file-card"]
    subgraph historyPanel["#historyPanel — flex:1; min-height:0; flex column"]
      headerBar[".history-header — flex-shrink:0<br/>标题 + #historyToolbar"]
      listScroll["#historyList — flex:1; min-height:0; overflow-y:auto<br/>← 唯一主滚动容器"]
    end
  end
  topBlock --> historyPanel
  headerBar --> listScroll
```

### 3.2 `#historyToolbar` 与滚动区关系

| 元素 | 是否进入滚动内容 | 行为 |
|---|---|---|
| `.history-title` | 否 | 始终在 `#historyPanel` 顶部可见（随 panel 可见区域） |
| `#historyToolbar` | 否 | 与标题同处 `.history-header`；列表滚动时**不**移出视口 |
| `#historyList` 内 `.history-item` | 是 | 唯一随滚轮/触摸移动的内容 |
| `.history-empty` | 在列表容器内但不产生溢出 | 空态居上展示，无强制滚动条 |

**不采用**把工具栏放进 `#historyList` 再用 `position: sticky` 的方案（当前 DOM 已分离，sticky 多余且易与 `overflow` 祖先打架）。

工具栏显隐逻辑（有记录才 `display`）保持现有 JS：`loadHistory` 控制 `#historyToolbar`；设计不要求改交互语义。

### 3.3 选择器级 CSS 改动（伪代码）

> 实现 Agent 按选择器落地；以下为设计约定，非要求原样粘贴。

```css
/* --- 方案 A：主路径 --- */

/* 文件面板：作为高度边界；默认不靠整页滚 */
#panel-file.panel.active {
  /* 已有：display:flex; flex-direction:column; flex:1; min-height:0 */
  overflow: hidden;          /* 明确裁切，把滚动下放到 historyList */
}

/* 上方区块不参与压缩，避免上传区被挤扁 */
#panel-file > .lang-bar,
#panel-file > .file-opt-row,
#panel-file > .upload-zone,
#panel-file > .file-card {
  flex-shrink: 0;
}

/* history 吃掉剩余高度 */
.history-panel /* #historyPanel */ {
  margin-top: 28px;          /* 可保留现有 */
  flex: 1 1 auto;
  min-height: 0;             /* 关键：允许在父 flex 内收缩 */
  display: flex;
  flex-direction: column;
  text-align: left;
}

.history-header {
  flex-shrink: 0;            /* 标题 + 工具栏固定在滚动区外 */
  /* 其余现有样式保留 */
}

.history-list /* #historyList */ {
  display: flex;
  flex-direction: column;
  gap: 8px;
  flex: 1 1 auto;
  min-height: 0;
  overflow-y: auto;          /* 主滚动 */
  overscroll-behavior: contain; /* 减少滚动链传到外层 */
  -webkit-overflow-scrolling: touch;
  /* 可选：scrollbar-width: thin; 对齐 .reader-scroll，非必须 */
}

/* 键盘可达（NFR-04）：容器可聚焦时方向键/Page 键可滚 */
.history-list:focus {
  outline: none;             /* 若加 tabindex，可用 :focus-visible 画细 outline */
}
.history-list:focus-visible {
  outline: 2px solid var(--primary);
  outline-offset: 2px;
}
```

```css
/* --- 方案 B：仅当 §1.3 条件触发时叠加 --- */

#panel-file.panel.active {
  overflow-y: auto;          /* 覆盖 A 的 overflow:hidden */
}

.history-panel {
  /* 保证被挤占时仍有可操作最小高度 */
  min-height: min(40vh, 240px);
}

/* 若采用 B 且希望标题在面板滚动时仍可见，可追加：
.history-header {
  position: sticky;
  top: 0;
  z-index: 1;
  background: var(--bg);     /* 与 main 背景一致，避免透出 */
}
   纯 A 不需要 sticky。 */
```

### 3.4 可选极少量 DOM / 属性改动（非业务逻辑）

| 改动 | 目的 | 是否必须 |
|---|---|---|
| `#historyList` 增加 `tabindex="0"` | 便于键盘聚焦后滚动（NFR-04） | 建议 |
| `#historyList` 增加 `role="list"` / 条目 `role="listitem"` | 可达性增强 | 可选，非本需求验收必项 |
| 新增包裹层 class | **不推荐**；现有 ID 已够用 | 避免 |

**禁止**：为滚动而改 `loadHistory` 的 API URL、字段拼接、删除流程；禁止改 `html`/`body` overflow 作为主修复。

### 3.5 动态高度

翻译中 `.file-card.show` + timing 展开会减少 `#historyPanel` 剩余高度。只要 `#historyPanel` / `#historyList` 使用 `flex:1; min-height:0; overflow-y:auto`，剩余高度变化时列表滚动区自动变矮，**仍可滚完所有条目**（需求 §7.2）。无需 JS 监听 resize。

---

## 4. 短列表 / 空态 / 长列表行为

| 场景 | 期望 UI | 对应需求 |
|---|---|---|
| **空列表**（0 条） | `#historyList` 内仅 `.history-empty`（`historyEmpty`）；工具栏隐藏（现逻辑）；容器可占剩余高度但**无滚动条**或不可拖 | FR-05、AC-03 |
| **短列表**（1～数条，未溢出） | 条目正常堆叠；`overflow-y: auto` 不产生可滚内容；允许列表下方留白（flex 剩余空间），**不得**为「好看」设过大固定 `min-height` 制造假滚动 | FR-06、AC-03、US-03 |
| **长列表**（溢出可视区，最多约 30 条） | 出现可感知滚动（系统滚动条或 overlay 滚动指示）；可滚到最后一条并操作勾选/删/下载/阅读 | FR-01/02、AC-01、US-01 |
| **刷新后**（Tab 切换、翻译完成、删除） | `loadHistory` 重绘后滚动能力仍在；**不要求**保留 `scrollTop`（可选增强） | FR-07 |

滚动条样式：系统默认即可；若复用 `.reader-scroll` 的 thin scrollbar，仅限 `#historyList`，避免改全局。

---

## 5. 桌面与窄屏

### 5.1 桌面（≥768px，视口高约 900 / 1080）

- 上方上传区约 280px+ 时，history 仍应有可观高度；长列表在 `#historyList` 内滚动（NFR-01）。
- 指针悬停列表上，滚轮/触控板滚动列表（NFR-03）；`overscroll-behavior: contain` 避免无意义冒泡。

### 5.2 窄屏（≤768px）

- 沿用现有 `@media (max-width: 768px)` 的 `main` padding；**不必**为 history 单开一套视觉皮肤。
- `.history-item` 内 `.history-actions` 已 `flex-wrap: wrap`：折行后条目变高，仍须能滚入视口并点击（NFR-02、AC-06、FR-09）。
- 触摸拖动在 `#historyList` 上滚动（NFR-05）；iOS 依赖 `-webkit-overflow-scrolling: touch`。
- 若矮屏下 A 验收失败 → 启用 §3.3 方案 B，而不是放开 `body` 滚动。

### 5.3 键盘（NFR-04）

- 建议 `#historyList[tabindex="0"]`：聚焦后浏览器默认处理方向键 / PageUp / PageDown / Home / End。
- 焦点在条目内 checkbox/按钮时，亦允许浏览器默认滚动「滚入可视」行为；不必自写快捷键矩阵。

---

## 6. 交互与非改动边界

| 能力 | 设计态度 |
|---|---|
| 勾选 / 全选 / 单删 / 批量删 | **不改 JS 语义**；仅保证滚到底后控件可达（FR-08、AC-04） |
| 下载原文/译文、在线阅读 | **不改**；reader 仍用自身 overlay + `.reader-scroll`（AC-05） |
| `GET .../history?limit=30` | **不改契约**；不强制与后端默认 50 对齐 |
| i18n | 主路径沿用现有键；**不**新增「滚动提示」类文案（FR-10） |
| 虚拟列表 / 无限加载 | **不做**（OOS-05、NFR-08） |

---

## 7. 回归风险清单

| ID | 区域 | 风险 | 缓解 |
|---|---|---|---|
| R-01 | **文本 Tab** | 误改 `main` / `.panel.active` 通用规则导致文本区双滚动或高度坍缩 | 优先用 `#panel-file` / `.history-*` 限定选择器；改 `.panel.active` 须两边手测 |
| R-02 | **reader overlay** | 改 `body` overflow 或全局滚动条样式影响阅读器 | **禁止**用方案 C；reader 开闭继续自管 `document.body.style.overflow` |
| R-03 | **footer / header** | 面板 `overflow` 或 flex 误设导致 footer 被顶出/裁切 | 保持 `body` 列 flex：`header` + `main flex:1` + `footer`；滚动不出现在 `body` |
| R-04 | **上传区** | `flex-shrink` 未关闭时上传区被压扁 | 上方区块显式 `flex-shrink: 0` |
| R-05 | **工具栏** | 误把 toolbar 放进滚动列表 | 保持 header / list 兄弟结构 |
| R-06 | **嵌套滚动（A+B）** | 滚轮在列表与面板间抢事件 | 仅在触发 B 时出现；列表加 `overscroll-behavior: contain`；验收时确认可触达底部 |
| R-07 | **短列表空白** | `flex:1` 造成大块空白被误认为「假滚动」 | 确认无滚动条或不可拖；勿设过大 `min-height`（除非启用 B 的最小高度保底） |
| R-08 | **删除后列表** | `innerHTML` 重绘后滚动容器类名丢失 | 类写在静态 `#historyList` 上，不要靠 JS 每次注入滚动样式 |

---

## 8. 验收映射（需求 AC / FR → 设计验证点）

| 需求项 | 设计验证点 |
|---|---|
| **AC-01** / FR-01/02 | `#historyList` 为滚动容器；≥溢出条数时滚到最后一条，勾选与操作按钮可见可点 |
| **AC-02** / FR-04 | 列表滚到底后，无需整页滚动即可点「全选」「删除所选」 |
| **AC-03** / FR-05/06 | 0～2 条：空态/短列表正常；无干扰性大滚动条 |
| **AC-04** / FR-08 | 全选→批量删、单删、勾选底部再删：确认框 / API / Toast / 刷新与改前一致 |
| **AC-05** / FR-08 | 滚到底后的「译文」「原文」「在线阅读」行为不变 |
| **AC-06** / NFR-02 | ≤768px 可滚到底并完成勾选/删除；不足则启用 B 后再验 |
| **FR-03** | 未移除 `html`/`body overflow:hidden` 作为修复手段 |
| **FR-07** | Tab 切换、翻译完成、删除后再次 `loadHistory`，滚动仍可用 |
| **FR-09** | 条目字段与按钮显隐逻辑不变；窄屏折行仍可点 |
| **FR-10** | 中/英切换后滚动行为一致；无新 i18n 键 |
| **NFR-03/05** | 滚轮、触控板、触摸可滚 |
| **NFR-04** | 列表可聚焦（建议 tabindex）后键盘可滚 |
| **NFR-06/07** | 文本 Tab、reader、footer 无新增双滚动条/裁切 |
| **NFR-08** | 30 条内流畅；无虚拟列表 |

Checklist 对齐需求 §6.2，实现/测试 Agent 可直接勾选。

---

## 9. 明确不做

- 不改后端 history/delete API 与 limit 策略。
- 不做 BabelDOC / 上传区 / reader 主视觉重做。
- 不引入虚拟列表、无限滚动、筛选排序。
- 不新增必交付文案键。
- 不以方案 C（整页放开）作为默认实现。

---

## 10. 给实现 Agent 的有序任务清单

1. **只读确认**：打开 `translate.html`，核对 `#panel-file`、`#historyPanel`、`#historyToolbar`、`#historyList` 与 `.history-*` 现状样式；对照本文 §2、§3。
2. **落地方案 A（CSS）**：
   - `#panel-file`：`overflow: hidden`（在 `.active` 场景）。
   - 上方 `.lang-bar` / `.file-opt-row` / `.upload-zone` / `.file-card`：`flex-shrink: 0`。
   - `#historyPanel`（`.history-panel`）：`flex:1; min-height:0; display:flex; flex-direction:column`。
   - `.history-header`：`flex-shrink: 0`。
   - `#historyList`（`.history-list`）：`flex:1; min-height:0; overflow-y:auto; overscroll-behavior:contain`（+ 可选 touch 惯性）。
3. **键盘（建议）**：给 `#historyList` 加 `tabindex="0"`，`:focus-visible` 样式按 §3.3。
4. **禁止项自检**：未改 `html`/`body` overflow 主策略；未改 history API / `loadHistory` 业务逻辑；未动 BabelDOC。
5. **桌面验收**：文件 Tab + 足够多记录（造数或现有数据）→ AC-01/02/04/05；短列表/空态 → AC-03。
6. **窄屏验收**：≤768px → AC-06；操作按钮折行仍可点。
7. **回归**：切文本 Tab 确认无双滚动/高度异常（R-01）；打开/关闭 reader（R-02）；看 header/footer（R-03）。
8. **条件启用 B**：若步骤 6/7 中 history 可视高度过小，按 §3.3 叠加 `#panel-file { overflow-y:auto }` + `#historyPanel` 最小高度（及可选 sticky header），再重跑 AC-01/02/06。
9. **中英切换**：扫一遍滚动与工具栏文案（FR-10）。
10. **提交**：仅改实现所需文件（预期主要是 `translate.html` 样式/极少量属性）；PR 描述附 AC checklist。

---

## 11. 实现拆分摘要（供下游）

| 切片 | 内容 | 预估触点 |
|---|---|---|
| Impl-1 | 方案 A flex + `#historyList` 滚动 | `translate.html` `<style>` 中 `.history-*` / `#panel-file` 相关 |
| Impl-2 | `tabindex` / `:focus-visible`（建议） | `translate.html` `#historyList` 属性 + 少量 CSS |
| Impl-3 | 条件方案 B（仅验收失败时） | 同上文件追加 `#panel-file` overflow 与 min-height |
| Impl-4 | 手工/测试验收对照 §8 | 不强制新自动化；按需求 §6.2 checklist |

**预期 diff 范围**：几乎纯前端布局/CSS；零后端；零 API；零 i18n 新增。

---

## 12. 状态

`STATUS: DESIGN_DONE`
