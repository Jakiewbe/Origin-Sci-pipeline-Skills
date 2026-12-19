<p align="center">
  <img src="assets/hero_banner.jpg" alt="OriginSci v9.4 — OriginPro 原生科研绘图、模板复用与跨 OPJU 组图引擎" width="100%" />
</p>
<p align="center">
  <img src="https://img.shields.io/badge/version-9.4.1-1D4ED8?style=flat-square" alt="Version 9.4.1" />
  <img src="https://img.shields.io/badge/OriginPro-2018--2026%2B%20(2024%20live--verified)-0F766E?style=flat-square" alt="OriginPro 2018-2026+" />
  <img src="https://img.shields.io/badge/modes-51%20canonical%20%C2%B7%2034%20grammar-334155?style=flat-square" alt="51 canonical modes / 34 grammar modes" />
  <img src="https://img.shields.io/badge/architecture-4--Layer%20DAG%20%C2%B7%2031%20Modules-0369A1?style=flat-square" alt="4-Layer Architecture · 31 Modules" />
  <img src="https://img.shields.io/badge/agents-WorkBuddy%20%2F%20Trae%20%2F%20Doubao-4338CA?style=flat-square" alt="Multi-Agent Ready" />
  <img src="https://img.shields.io/badge/license-MIT-475569?style=flat-square" alt="MIT License" />
</p>

<p align="center">
  <a href="#principles"><strong>设计起点</strong></a> &nbsp;·&nbsp;
  <a href="#quickstart"><strong>快速开始</strong></a> &nbsp;·&nbsp;
  <a href="#agents"><strong>多 Agent 部署</strong></a> &nbsp;·&nbsp;
  <a href="#capabilities"><strong>核心能力</strong></a> &nbsp;·&nbsp;
  <a href="#discipline-styles"><strong>学科预设（13 图）</strong></a> &nbsp;·&nbsp;
  <a href="#gallery"><strong>实机拼版（11 组 / 83 图）</strong></a> &nbsp;·&nbsp;
  <a href="#compatibility"><strong>版本支持</strong></a> &nbsp;·&nbsp;
  <a href="#structure"><strong>目录结构</strong></a> &nbsp;·&nbsp;
  <a href="#edit-workspace"><strong>局部编辑与 MCP</strong></a>
</p>

<p align="center">
  输入 CSV / Excel、已有 <code>.opju</code> 或 <code>.otpu</code> 模板，在无头 OriginPro 中直出原生可编辑工程、300/600 DPI 印刷图、<code>Source_Data.xlsx</code> 与 <code>quality_audit.json</code>；无 Origin 环境可生成离线预览与可复现配置。
</p>

### 论文整套图一致性审计

将多张图登记到 <code>paper_manifest.json</code> 后，可在不启动 Origin、也不修改任何工程的情况下运行
<code>python -B skills/origin-sci-pipeline/scripts/run_pipeline.py audit-paper paper_manifest.json</code>。
审计会核对期刊栏宽、字体字号、线宽、共享样品的颜色/线型/标记、配置与数据 SHA-256，并把来源漂移、歧义名称和具体受影响图号写入结构化 JSON。
配置来源需要声明数据哈希；二进制 <code>.opju</code> 还需要同哈希绑定的只读页面快照，审计结果不能替代 Origin 原生重开核验。
通过 <code>run ... --stage --batch-id &lt;id&gt;</code> 生成样板后，再按既有 <code>deploy</code>/<code>rollback</code> 流程复用，手改目标会继续触发保护。

---

<a id="principles"></a>

## 设计起点：四个不可退让的交付事实

OriginSci 从第一天起只有一条约束：把原始数据在一次无头 OriginPro 会话中，直接变成「原生可编辑工程 + 可印刷交付 + 可复现溯源 + 可机械审计的零冲突结果」。其余所有模块，都是围绕这四个交付事实反向推导出来的，而不是事后打补丁。

| 交付事实 | 机制保证 | 不可妥协的边界 |
| :--- | :--- | :--- |
| **100% 原生可编辑** | 全部坐标轴、标题、图例、色标尺均为 Origin 原生对象，双击即可改数据与公式 | 零 <code>_Typography_Overlay</code> 伪覆盖层；只读重开后几何零漂移 |
| **可印刷交付** | 24-bit RGB LZW 300/600 DPI 的 <code>.tif / .pdf / .png</code>，<code>trim_pad_px</code> 匀边裁切 | 印刷页宽、DPI、压缩、色域逐项硬校验 |
| **可复现溯源** | <code>Source_Data.xlsx</code> + <code>*_repro_config.json</code> + <code>_diff_1to1.jpg</code> | 离线 <code>--skip-origin</code> 预览可一键带回 Windows 复现 |
| **零冲突审计** | 沙箱防覆盖事务 + 零 COM 四重像素门禁 + 五态原生体检 | 手改工程必拦截、视觉碰撞必阻断、回滚必无损 |

---

<a id="hero"></a>

<p align="center">
  <img src="assets/gallery/composite_tnr_characterization.jpg" alt="OriginSci v9.4 Times New Roman 9-panel characterization composite plate (a)-(i)" width="96%" />
</p>
<p align="center">
  <sub><strong>拼版 1 · 材料表征与谱学分峰</strong>（<code>mode: "compose_figure"</code> 原生 <code>LayoutPage</code> · 3×3 画框对齐紧凑网格 · <code>183.0 × 128.5 mm</code> · <code>margin = 1.2 mm, gap = 1.6 / 2.0 mm</code> · Times New Roman Bold <code>(a)–(i)</code>；<a href="#gallery">查看全部 11 组拼版</a>）</sub><br/>
  <sub><strong>第 1 行</strong>：(a) XPS C 1s 分峰 · (b) Raman D*/D/D''/G 分峰 · (c) XRD 物相演化瀑布图<br/><strong>第 2 行</strong>：(d) FTIR 红外瀑布图 · (e) BET 吸脱附 + BJH 孔径插图 · (f) Log10 粒径分布双 Y 轴<br/><strong>第 3 行</strong>：(g) EPR 一阶导数谱 · (h) TGA 多样品热重稳定性曲线 · (i) 电导率–压实密度双 Y 轴</sub>
</p>

<p align="center">
  <img src="assets/workflow_banner.svg" alt="OriginSci v9.4 三路安全入口、确定性沙箱与四重像素门禁架构" width="100%" />
</p>

---

<a id="quickstart"></a>

## 快速开始

### 依赖与安装

- **系统与 Origin**：Windows 10/11 + 桌面版 OriginPro（`2024 / 10.1` 已通过实机无头验证，`2018–2026+` 与 `9.0–2017` 提供版本适配；macOS / Linux / 云端沙箱显式传 `--skip-origin` 可输出 300 DPI 离线预览、`_qa_previews`、`Source_Data.xlsx` 与可带回 Windows 复现 `.opju` 的 `*_repro_config.json`）。
- **Python（3.10–3.12）**：请安装至 Python `>= 3.10` 且与 `invoke_sciorigin.ps1` 自动发现（或 `SCIORIGIN_PYTHON` 锁定）一致的同一环境：
  ```powershell
  pip install originpro numpy scipy pandas openpyxl pillow matplotlib
  ```

<a id="agents"></a>

### 多 Agent 安装与运行方式

克隆仓库后，可使用支持原子暂存替换与 SHA-256 校验的 `install_skill.ps1`，或独立打包脚本 `package_skill_zip.py`：

| Agent 宿主 | 安装 / 接入方式 | 推荐运行入口 |
| :--- | :--- | :--- |
| **Antigravity / Cursor / Codex / OpenCode / Gemini CLI** | `powershell -ExecutionPolicy Bypass -File .\install_skill.ps1 -Scope Both`（工作区 `.agents/skills/` + 全局插件） | Windows 用 `invoke_sciorigin.ps1`；非 Windows 用 `python3 <SKILL_DIR>/scripts/run_pipeline.py` |
| **Claude Code** | `.\install_skill.ps1 -Scope Workspace -Target ClaudeCode`（或 `-Scope Global`，安装至 `.claude/skills/`） | 同上，按 5 步 SOP 先 `validate` 后 `run` |
| **WorkBuddy / CodeBuddy（腾讯）** | `.\install_skill.ps1 -Scope Both -Target WorkBuddy`（或 `-Target CodeBuddy`），或在桌面端上传 `package_skill_zip.py` 生成的 `.zip` | 支持 `${CODEBUDDY_SKILL_DIR}` 自动定位脚本目录 |
| **Trae（字节）** | `.\install_skill.ps1 -Scope Workspace -Target Trae`（安装至 `.trae/skills/`；一次铺齐全部工作区目录可传 `-Target AllWorkspace`） | Windows 本地 Origin 原生直出 |
| **豆包 Agent / Coze（云端/桌面）** | 运行 `python .\package_skill_zip.py` 生成干净独立的 `dist/origin-sci-pipeline-v9.4.1-skill.zip` 并拖拽上传 | 云端 Linux 沙箱显式加 `--skip-origin` 生成离线预览与 `*_repro_config.json`，带回 Windows 一键渲染 `.opju` |

### 常用命令（三路入口 · 沙箱事务 · 五步防幻觉）

启动脚本 [`invoke_sciorigin.ps1`](./skills/origin-sci-pipeline/scripts/invoke_sciorigin.ps1) 自动启用 UTF-8、校验 Python `>= 3.10`、锁定 `SCIORIGIN_PYTHON`，且**绝不静默降级为 `--skip-origin`**（缺失 `originpro` 时返回结构化 JSON `ERR_ORIGINPRO_MISSING` 并退出 `2`）：

```powershell
# 1. 只读静态诊断本机 Origin 版本、COM 绑定与 9 项能力矩阵（不会启动 Origin64.exe），并查看全部模式与学科预设
powershell -ExecutionPolicy Bypass -File .\skills\origin-sci-pipeline\scripts\invoke_sciorigin.ps1 doctor
powershell -ExecutionPolicy Bypass -File .\skills\origin-sci-pipeline\scripts\invoke_sciorigin.ps1 list-modes

# 2. 只读检视输入表，或只读检视已有 .opju 的工作表与图页结构
powershell -ExecutionPolicy Bypass -File .\skills\origin-sci-pipeline\scripts\invoke_sciorigin.ps1 inspect ".\processed_curves.csv"
powershell -ExecutionPolicy Bypass -File .\skills\origin-sci-pipeline\scripts\invoke_sciorigin.ps1 inspect-opju "D:\Projects\Figure1.opju"

# 3. 从本机模板 / 旧工程提取个人风格（画布占比、四边距、线框比一并复刻）
powershell -ExecutionPolicy Bypass -File .\skills\origin-sci-pipeline\scripts\invoke_sciorigin.ps1 extract-style ".\MyStyle.otpu" -o .\style_preset.json --paper-style-out .\paper_style.json

# 4. 存量 .opju 五态原生体检（native_clean / manual_preserve / surgical_update / safe_redraw / open_error）
powershell -ExecutionPolicy Bypass -File .\skills\origin-sci-pipeline\scripts\invoke_sciorigin.ps1 audit-opju "D:\Projects" --strict

# 5. 写入 UTF-8 无 BOM 任务配置模板（使用 -o 避免 PowerShell 5.1 的 UTF-16 BOM 陷阱）并干跑校验
powershell -ExecutionPolicy Bypass -File .\skills\origin-sci-pipeline\scripts\invoke_sciorigin.ps1 init-template compose_figure -o .\compose_config.json
powershell -ExecutionPolicy Bypass -File .\skills\origin-sci-pipeline\scripts\invoke_sciorigin.ps1 validate .\csv_task.json --journal-spec nature_single_89mm --paper-style .\paper_style.json

# 6. 正式执行出图（所有相对路径统一相对配置文件所在目录解析；无 Origin 时显式加 --skip-origin）
powershell -ExecutionPolicy Bypass -File .\skills\origin-sci-pipeline\scripts\invoke_sciorigin.ps1 run .\csv_task.json --journal-spec nature_single_89mm --paper-style .\paper_style.json

# 7. 批处理样板门禁：暂存渲染 -> 1:1 对照 -> 原子晋升 / 无损回滚
powershell -ExecutionPolicy Bypass -File .\skills\origin-sci-pipeline\scripts\invoke_sciorigin.ps1 run .\batch_task.json --stage --batch-id r1
powershell -ExecutionPolicy Bypass -File .\skills\origin-sci-pipeline\scripts\invoke_sciorigin.ps1 deploy .\out_batch --batch-id r1
powershell -ExecutionPolicy Bypass -File .\skills\origin-sci-pipeline\scripts\invoke_sciorigin.ps1 rollback .\out_batch --batch-id r1
```

### 最小配置示例

**普通 CSV 绘图（只读 `data` 契约，零学科包加载）：**

```json
{
  "title": "Charge_Discharge_Profile",
  "output_dir": "./out_csv",
  "journal_spec": "nature_single_89mm",
  "paper_style": "./paper_style.json",
  "data": {
    "source": "./processed_curves.csv",
    "x": "capacity",
    "y": "voltage",
    "group": "sample_id",
    "x_unit": "mAh/g",
    "y_unit": "V",
    "mark": "line_scatter"
  },
  "export": {
    "formats": ["tif", "pdf"],
    "dpi": 300,
    "compression": "lzw",
    "crop": "page"
  }
}
```

**跨 OPJU 原生组图（`compose_figure`，保留子图双击可编辑）：**

```json
{
  "mode": "compose_figure",
  "title": "Figure1_Composite",
  "output_dir": "./out_compose",
  "journal_spec": "nature_double_183mm",
  "canvas": { "width_mm": 183.0, "height_mm": 135.0, "margin_mm": 2.0, "gap_mm": 2.0 },
  "layout": {
    "type": "rows",
    "rows": [{ "cols": 2 }, { "cols": 2, "col_ratios": [1.25, 0.75] }],
    "row_ratios": [1.0, 1.0]
  },
  "panel_tags": { "enabled": true, "auto": true, "style": "paren_lower", "font": "Times New Roman", "bold": true },
  "panels": [
    { "panel_id": "a", "kind": "opju_graph", "source_opju": "./figA.opju", "graph_name": "Graph1", "row": 0 },
    { "panel_id": "b", "kind": "opju_graph", "source_opju": "./figB.opju", "graph_index": 0, "row": 0 },
    { "panel_id": "c", "kind": "inline_chart_grammar", "row": 1, "spec": { "mode": "xy_fit_and_band", "title": "PanelC", "x": [1, 2, 3, 4], "y": [2.1, 3.9, 6.2, 8.1] } },
    { "panel_id": "d", "kind": "image", "source_image": "./micrograph.png", "row": 1 }
  ]
}
```

---

<a id="capabilities"></a>

## 配图建议与视觉检查

`inspect table.csv --suggest` 对 CSV、TSV 和 Excel 首张表返回 `chart_recommendation`。把 `starter_config` 存在数据文件旁，再执行 `validate`。列名和单位沿用表头原文。对数轴、横向条形图和拆面板由作者确认。缺少可用的 X、Y 列时，草案为 `null`。MCP 使用 `inspect_data(suggest=True)`，路径相对于授权输入根目录。

`run task.json --auto-heal 2` 在一次 Origin 会话里先导出 120 DPI PNG 草稿，最多再试两次排版补丁，最后按原请求保存工程和出版文件。配置项为 `auto_heal`，CLI 参数优先，默认 2，0 跳过草稿。适用于声明式语法及其别名。扩展脚本、存量工程和模板工作流不重放。离线模式只检查 Matplotlib 预览。MCP 使用 `render_plot(auto_heal=2)`。

用 `visual_report` 查看五项分数、空间诊断及前三条建议。各项从 100 分起，每项视觉错误扣 40、警告扣 15，最低 0，总分取五项平均。文字内框重叠超过 20% 触发阻断。白底对比度低于 1.8 或相邻 ΔE76 小于 12 触发提醒。刻度拥挤按物理尺寸估算。数据跨度小于轴范围的 20% 或正值在线性轴上跨越三个数量级时，仅建议复核轴范围或尺度。

`auto_heal_history` 记录每次试改。依次比较视觉阻断数、警告数、评分，只有严格改善才采用，持平或变差立即回退。最终文件重新审计。分数只反映已检查的视觉证据，需另看交付状态、科学审计及最终预览。

## 核心能力（v9.4）

<p align="center">
  <img src="assets/compose_and_style.svg" alt="OriginSci v9.4 五层样式解析优先级与跨 OPJU 原生组图架构" width="100%" />
</p>

1. **三路安全入口，路由从第一天就确定**：① 新数据从零画（`CSV / XLSX` + `extract-style`）——`0/6` 学科包懒加载，并复刻个人模板的绘图区占比 `plot_area_ratio`、四边距 `margins_pct` 与线框粗细比 `stroke_ratios`；② 存量工程分诊更新（`audit-opju` + `update_existing`）——五态原生体检后只做公式 / 锁保护的局部手术；③ 模板与跨工程组图（`render_template` / `compose_figure`）——复用 `.otpu` / `.oth` 并保留原生 `LayoutPage` 实时链接。批处理则走 `run --stage --batch-id` → `deploy` / `rollback` 的 3 图样板门禁。
2. **确定性沙箱与零副作用防覆盖**：[`origin_project_io.py`](./skills/origin-sci-pipeline/scripts/origin_project_io.py) 以 `deliverable_hashes` + OS 文件锁维护交付事务，新建或未手改的管线目录直出，遇到手改 / 存量交付物自动拦截为 `ERR_TARGET_EXISTS_PROTECTED`，绝不覆盖用户工程；`deploy` 原子晋升前先写暂存清单，`rollback` 从 `_backups` 无损还原且保护部署后手改。
3. **五层样式与版面求解**：[`origin_theme.py`](./skills/origin-sci-pipeline/scripts/origin_theme.py) 经 `resolve_style_bundle` 按 `UNIFIED_SPEC < preset < paper_style < journal_spec < style_overrides` 单次顺序覆盖并输出字段级 `_provenance`；[`layout_solver.py`](./skills/origin-sci-pipeline/scripts/layout_solver.py) 提供物理数据感知图例选角（四角落均拥挤时自动升级 `interior_top`）、多面板 `layout` 求解与共享边整数 LU 量化。
4. **顶刊声明式原生原语**：OriginPro 2024 实机验证两步原生标签、XPS 半透明面积填充指峰箭头、原生单层 3D 饼图与 EIS 等效电路矢量宏；跨工程组图前先把源 `.opju` 复制到临时隔离目录并以 `doc -a` 追加至独立 PE 文件夹，源文件全程零改写，合成后子图仍为实时链接（`oc_type_id == 18`）。
5. **受控扩展与零 COM 四重像素审计**：每次正式导出后自动运行 `audit_rendered_deliverables` 并写入 `quality_audit.json`，基于快照包围盒到渲染像素的精确仿射变换，零额外 COM 开销硬阻断曲线穿图例（`ERR_VISUAL_LEGEND_COLLISION`）、文字重叠（`ERR_VISUAL_TEXT_OVERLAP`）、文字越框（`ERR_VISUAL_TEXT_OVERFLOW`）与画框缩水（`ERR_VISUAL_PLOT_AREA_TOO_SMALL`）；`export.trim_pad_px: 24` 支持 `tight_in_page` 精确留白。需要底层样式微调时可显式传 `--allow-origin-extension`，由 [`origin_extension.py`](./skills/origin-sci-pipeline/scripts/origin_extension.py) 强制校验文件 SHA-256、17 项受控 LabTalk 属性白名单或在 `python -I -S` 隔离进程中生成补丁。
6. **已有 `.opju` 副本优先局部编辑工作区（D1–D4）与可选 MCP 适配器**：[`origin_edit_engine.py`](./skills/origin-sci-pipeline/scripts/origin_edit_engine.py) 在独立 `--workspace` 中维护版本修订、暂存执行、只读重开 diff 与可回退撤销，支持 2D 非分组曲线（D1）、单层图例（D2）、非联动坐标轴/标题（D3）及跨图/跨工作区选择性样式复制（D4，`--copy-from-ref`）；可选 [`integrations/originsci_mcp/`](integrations/originsci_mcp/README.md)（`v0.2.0`）暴露 10 个受限 stdio MCP 工具（5 个从零/模板绘图 + 5 个 `.opju` 局部编辑，支持 `plot_job_id` 无缝衔接、只读无锁与 `current_refs` 连改），普通 CLI 无需安装 `mcp`。

### 单一事实来源（SSOT）

原始 v9.4.0 安装包提供 44 种模式。当前源码新增 7 种，请用 `list-modes` 核对本机支持的图型。

- **模式与入口**：`34` 种规范语法模式 + `58` 条短 / 子类型别名 = `92` 项 `GRAMMAR_MODE_ALIASES` 语法路由键；连同 `17` 种原生与领域模式，共 `51` 种规范模式 / `109` 个 CLI `mode` 入口（如 `km`、`volcano`、`radar` 可直接用于 `init-template`、`validate` 与 `run`）。
- **4 层无环深模块架构**：拆解出零学科表格底座 [`tabular_core.py`](./skills/origin-sci-pipeline/scripts/tabular_core.py)、版面与组图求解器 [`layout_solver.py`](./skills/origin-sci-pipeline/scripts/layout_solver.py)、工程生命周期 [`origin_project_io.py`](./skills/origin-sci-pipeline/scripts/origin_project_io.py)、受控 L3 扩展沙箱 [`origin_extension.py`](./skills/origin-sci-pipeline/scripts/origin_extension.py)，以及 [`native_workflows.py`](./skills/origin-sci-pipeline/scripts/native_workflows.py) / [`domain_workflows.py`](./skills/origin-sci-pipeline/scripts/domain_workflows.py) 工作流层；`doctor`、`validate`、`compose_figure`、`render_template`、`update_existing` 全链路 `0/6` 学科包加载。

---

<a id="discipline-styles"></a>

## 按学科选预设

在配置里填 `"style_preset": "style_electrochem"` 即可换用电化学配色、字体和线宽。图型由 `mode` 决定，例如双横轴光谱用 `dual_x_optical_spectrum`。运行 `list-modes` 可查看全部 `style_presets`。

下图由 OriginPro 2024 用合成数据绘制。点开图片可放大查看。

<table>
<tr>
<td width="50%" align="center">
<strong>电化学 · 三种扫速的循环伏安曲线</strong><br/>
<a href="./assets/gallery/disciplines/electrochem.png">
<img src="./assets/gallery/disciplines/electrochem.png" alt="电化学 · 三种扫速的循环伏安曲线"/>
</a><br/>
<code>style_electrochem</code>
</td>
<td width="50%" align="center">
<strong>光谱学 · 处理前后的归一化拉曼谱</strong><br/>
<a href="./assets/gallery/disciplines/spectroscopy.png">
<img src="./assets/gallery/disciplines/spectroscopy.png" alt="光谱学 · 处理前后的归一化拉曼谱"/>
</a><br/>
<code>style_spectroscopy</code>
</td>
</tr>
<tr>
<td width="50%" align="center">
<strong>材料力学 · 合金应力与应变</strong><br/>
<a href="./assets/gallery/disciplines/mechanics.png">
<img src="./assets/gallery/disciplines/mechanics.png" alt="材料力学 · 合金应力与应变"/>
</a><br/>
<code>style_mechanics</code>
</td>
<td width="50%" align="center">
<strong>光子学 · 波长与光子能量双横轴</strong><br/>
<a href="./assets/gallery/disciplines/photonics.png">
<img src="./assets/gallery/disciplines/photonics.png" alt="光子学 · 波长与光子能量双横轴"/>
</a><br/>
<code>style_photonics</code>
</td>
</tr>
<tr>
<td width="50%" align="center">
<strong>生态学 · 叶面积指数的季节变化</strong><br/>
<a href="./assets/gallery/disciplines/ecology.png">
<img src="./assets/gallery/disciplines/ecology.png" alt="生态学 · 叶面积指数的季节变化"/>
</a><br/>
<code>style_ecology</code>
</td>
<td width="50%" align="center">
<strong>药理学 · 四参数拟合与 IC₅₀</strong><br/>
<a href="./assets/gallery/disciplines/pharmacology.png">
<img src="./assets/gallery/disciplines/pharmacology.png" alt="药理学 · 四参数拟合与 IC₅₀"/>
</a><br/>
<code>style_pharmacology</code>
</td>
</tr>
<tr>
<td width="50%" align="center">
<strong>地球科学 · 共用深度轴的三道测井曲线</strong><br/>
<a href="./assets/gallery/disciplines/geoscience.png">
<img src="./assets/gallery/disciplines/geoscience.png" alt="地球科学 · 共用深度轴的三道测井曲线"/>
</a><br/>
<code>style_geoscience</code>
</td>
<td width="50%" align="center">
<strong>机器学习 · 预测值与残差</strong><br/>
<a href="./assets/gallery/disciplines/machine_learning.png">
<img src="./assets/gallery/disciplines/machine_learning.png" alt="机器学习 · 预测值与残差"/>
</a><br/>
<code>style_machine_learning</code>
</td>
</tr>
<tr>
<td width="50%" align="center">
<strong>生物医学 · 分组分布与显著性</strong><br/>
<a href="./assets/gallery/disciplines/biomedicine.png">
<img src="./assets/gallery/disciplines/biomedicine.png" alt="生物医学 · 分组分布与显著性"/>
</a><br/>
<code>style_biomedicine</code>
</td>
<td width="50%" align="center">
<strong>AI 分类 · ROC 曲线</strong><br/>
<a href="./assets/gallery/disciplines/ai_classification.png">
<img src="./assets/gallery/disciplines/ai_classification.png" alt="AI 分类 · ROC 曲线"/>
</a><br/>
<code>style_ai_classification</code>
</td>
</tr>
<tr>
<td width="50%" align="center">
<strong>环境科学 · 污染物季节热图</strong><br/>
<a href="./assets/gallery/disciplines/environment.png">
<img src="./assets/gallery/disciplines/environment.png" alt="环境科学 · 污染物季节热图"/>
</a><br/>
<code>style_environment</code>
</td>
<td width="50%" align="center">
<strong>化学工程 · 三元相图</strong><br/>
<a href="./assets/gallery/disciplines/chemical_engineering.png">
<img src="./assets/gallery/disciplines/chemical_engineering.png" alt="化学工程 · 三元相图"/>
</a><br/>
<code>style_chemical_engineering</code>
</td>
</tr>
<tr>
<td colspan="2" align="center">
<strong>半导体 · 转移特性与输出特性</strong><br/>
<a href="./assets/gallery/disciplines/semiconductor.png">
<img src="./assets/gallery/disciplines/semiconductor.png" alt="半导体 · 转移特性与输出特性" width="78%"/>
</a><br/>
<code>style_semiconductor</code>
</td>
</tr>
</table>

ROC 图用合成评分对比两个分类器。半导体双图使用同一个长沟道 NMOS 模型，阈值电压为 0.5 V，两幅图共用漏极电流刻度。

循环伏安曲线按扫描顺序连线，回扫段保留原始顺序。拉曼谱各自除以本条曲线的峰值。机器学习示例的残差为预测值减参考值，蓝色带表示零线两侧各 1.96 倍残差样本标准差。

在仓库根目录用装有项目依赖的 Python 3.10+ 运行 [示例脚本](./examples/discipline_gallery.py)。每次指定一个新目录。第一条命令只生成并校验 13 份配置，第二条需要 Windows、OriginPro 和 `originpro`，会导出两份可编辑工程和 TIFF。

```powershell
python -B examples/discipline_gallery.py --out ./demo_configs
python -B examples/discipline_gallery.py --out ./demo_native --only electrochem geoscience --render
```

去掉 `--only electrochem geoscience` 可生成全部 13 张图。渲染后，可用以下命令核对示例配置和 README 预览是否与导出结果一致。

```powershell
python -B examples/discipline_gallery.py --out ./demo_native --only electrochem geoscience --check-previews
```

---

<a id="gallery"></a>

## 实机出图样例（11 组原生拼版，共 83 幅子图）

全部独立学科合成样图均由无头 OriginPro 2024 渲染，按字体预设分为 **Times New Roman（加粗小写括号 `(a), (b), ...`，拼版 1–5、8–9）** 与 **Arial（加粗大写 `A, B, ...`，拼版 6–7、10–11）** 两组，下表与正文均按字体分组排列；10 组 `compose_figure` 拼版经原生 `LayoutPage` 按画框四边锚定对齐与等比紧裁槽位严格拼合（`margin = 1.2 mm`、`gap = 1.6 / 2.0 mm`），另含 1 组 `model_sensitivity` 2×2 共享图例原生审计拼版；其中拼版 8–11（共 36 幅子图，含 4D 曲面与 L 型联动等 7 个新增图型）由 OpenCode（`opencode-go/deepseek-v4.1-flash`）经 OriginSci MCP（`v0.2.0`）直调 `validate_plot_config` + `render_plot` 原生出图并拼版，全部通过视觉无冲突审计。

| 拼版 | 预设与标注规范 | 排布与物理尺寸（mm） | 覆盖主题 |
| :--- | :--- | :---: | :--- |
| [拼版 1 · 表征与谱学](#hero) | Times New Roman Bold · `(a)–(i)` | `3×3` · `183.0 × 128.5` | XPS/Raman 分峰、XRD/FTIR 叠谱、BET、粒度、EPR、TGA 热重稳定性、电导率（见文首） |
| [拼版 2 · 电化学与原位二维](#plate-2) | Times New Roman Bold · `(a)–(i)` | `3×3` · `183.0 × 119.4` | 倍率充放电、短脉冲、Ragone、Bode、Nyquist、DRT、充放电 Q–V、dQ/dV、原位二维联图 |
| [拼版 3 · 统计、柱线与热图](#plate-3) | Times New Roman Bold · `(a)–(i)` | `3×3` · `183.0 × 128.1` | 多色系梯度柱、堆积柱、箱线抖动、回归 95% CI、双 Y 轴、相关热图、显著性、4PL IC<sub>50</sub> |
| [拼版 4 · 催化、波谱与物理](#plate-4) | Times New Roman Bold · `(a)–(f)` | `2×3` · `183.0 × 89.4` | 催化自由能、<sup>1</sup>H NMR、三元组分相图、UV-Vis/PL 双 X 轴、二维矢量场、ROC |
| [拼版 5 · 多候选模型分峰审计](#plate-5) | Times New Roman Bold · `(a)–(d)` | `2×2` · 原生共享图例 | `model_sensitivity` 4 候选模型并行拟合、`CEN_BOUND` / `AUDIT PASS` / `HIGH_NRMSE` 诊断 |
| [拼版 8 · 开放 L 轴、4D DRT 与电化学](#plate-8) | Times New Roman Bold · `(a)–(i)` | `3×3` · `183.0 × 136.5` | 4D DRT 曲面、L 型原位 XRD、开放 L 轴 Bode、GITT 插图、双 Y 轴循环、Arrhenius 双 X 顶轴拟合、100% SEI 柱、EIS 哑铃、ORR 自由能台阶 |
| [拼版 9 · 开放 L 轴、催化相图与谱学](#plate-9) | Times New Roman Bold · `(a)–(i)` | `3×3` · `183.0 × 139.7` | 三元催化剂相图、MLIP-DFT L 型 KDE、2D 催化 PES 等高线、SEIRAS 峰脊、合金凸包、固体 <sup>13</sup>C NMR、UV-Vis 双 X 轴、断轴 TAS、PCE 渐变柱 |
| [拼版 6 · 生医、AI4S 与地学](#plate-6) | Arial Bold · A–F | `2×3` · `183.0 × 89.7` | Kaplan–Meier 生存+风险表、小提琴、火山图、消融森林图、雷达图、三道深度剖面 |
| [拼版 7 · 物理与双预设对照](#plate-7) | Arial Bold · A–D | `2×2` · `183.0 × 124.1` | 断轴瞬态吸收、极坐标辐射图，及 Nyquist / 双 Y 轴与 TNR 同源预设对照 |
| [拼版 10 · AI4S 开放 L 轴、流场与归因](#plate-10) | Arial Bold · A–I | `3×3` · `183.0 × 135.9` | PDE 矢量流场、4D Pareto 气泡、强扩展残差、多晶型混淆矩阵、PR 曲线、SHAP 棒棒糖、消融森林图、能力雷达、推理延迟堆叠柱 |
| [拼版 11 · 生医与气候开放 L 轴合集](#plate-11) | Arial Bold · A–I | `3×3` · `183.0 × 130.9` | 三臂生存曲线+风险表、4PL IC<sub>50</sub>、单细胞小提琴、显著性柱点、基因火山图、Bland-Altman、三道 CTD 剖面、季风极坐标、SSP 温升置信带 |

### Times New Roman 预设合集（`style_publication_minimal` · 加粗小写括号 `(a), (b), ...`）

> 拼版 1（表征与谱学 `(a)–(i)`）已在[文首主图](#hero)展示，以下为其余 6 组新罗马拼版。

<a id="plate-2"></a>

#### 拼版 2 · 电化学动力学与原位二维场
<sub>画框对齐 <code>3×3</code> 网格 · <code>183.0 × 119.4 mm</code> · Times New Roman Bold <code>(a)–(i)</code></sub>

<p align="center">
  <img src="assets/gallery/composite_tnr_electrochem.jpg" alt="Times New Roman electrochemistry and operando 2D 9-panel composite plate (a)-(i)" width="96%" />
</p>
<p align="center">
  <sub><strong>第 1 行</strong>：(a) 0.1C–10C 倍率放电 · (b) 1C–50C 脉冲弛豫对齐与极化拆解 · (c) Ragone 双对数图<br/><strong>第 2 行</strong>：(d) Bode 双层阻抗（|Z| 与 -Phase） · (e) Nyquist 1:1 等比阻抗 + 高频插图 · (f) DRT 二维云图<br/><strong>第 3 行</strong>：(g) 恒流充放电电压–比容量曲线（Q–V） · (h) 微分容量氧化还原峰（dQ/dV） · (i) 原位二维云图与同步电压曲线联动</sub>
</p>

<a id="plate-3"></a>

#### 拼版 3 · 统计语法、柱线组合与矩阵热图
<sub>画框对齐 <code>3×3</code> 网格 · <code>183.0 × 128.1 mm</code> · Times New Roman Bold <code>(a)–(i)</code></sub>

<p align="center">
  <img src="assets/gallery/composite_tnr_stats_bars.jpg" alt="Times New Roman statistical grammar, bar charts, regression and heatmap composite plate (a)-(i)" width="96%" />
</p>
<p align="center">
  <sub><strong>第 1 行</strong>：(a) 单系列渐变柱状图 + SD 与数值标注 · (b) 绝对值堆积柱 · (c) 100% 归一化堆积柱<br/><strong>第 2 行</strong>：(d) 箱线图与对称抖动散点（Okabe-Ito） · (e) 线性回归与 95% 置信带 · (f) 双 Y 轴堆积柱与趋势线<br/><strong>第 3 行</strong>：(g) Pearson 相关性矩阵热力图 · (h) ANOVA / Tukey 柱点显著性 · (i) 药理 4PL IC<sub>50</sub> 剂量响应</sub>
</p>

<a id="plate-4"></a>

#### 拼版 4 · 化学催化、光学双轴、二维矢量场与 ROC
<sub>画框对齐 <code>2×3</code> 网格 · <code>183.0 × 89.4 mm</code> · Times New Roman Bold <code>(a)–(f)</code></sub>

<p align="center">
  <img src="assets/gallery/composite_tnr_chem_optics_physics.jpg" alt="Times New Roman chemistry, optics, fluid physics and ROC composite plate (a)-(f)" width="96%" />
</p>
<p align="center">
  <sub><strong>第 1 行</strong>：(a) 催化自由能阶梯图 · (b) <sup>1</sup>H NMR 反向化学位移轴与积分 · (c) 原生三元组分相图<br/><strong>第 2 行</strong>：(d) UV-Vis/PL 波长–光子能量公式双 X 轴（<code>1239.84/x</code> eV） · (e) 二维涡旋矢量场 + <code>viridis</code> · (f) 多模型 ROC 曲线</sub>
</p>

<a id="plate-5"></a>

#### 拼版 5 · 多候选模型分峰敏感性审计（`mode: "model_sensitivity"`）
<sub>原生 <code>2×2</code> 共享单行图例与共享外坐标轴网格 · Times New Roman Bold <code>(a)–(d)</code></sub>

<p align="center">
  <img src="assets/gallery/demo_model_sensitivity.jpg" alt="Times New Roman 2x2 multi-model XPS deconvolution sensitivity audit plate (a)-(d)" width="78%" />
</p>
<p align="center">
  <sub><strong>第 1 行</strong>：(a) Model M1（严格约束窗口 · <code>CEN_BOUND</code>） · (b) Model M2（峰位锚定最优解 · <code>AUDIT PASS</code>）<br/><strong>第 2 行</strong>：(c) Model M3（偏移劈裂 · <code>CEN_BOUND</code>） · (d) Model M4（3 峰欠拟合 · <code>HIGH_NRMSE</code>）</sub>
</p>

<a id="plate-8"></a>

#### 拼版 8 · 开放 L 轴、4D DRT 与电化学（OpenCode MCP 零重复版）
<sub>画框对齐 <code>3×3</code> 网格 · <code>183.0 × 136.5 mm</code> · Times New Roman Bold <code>(a)–(i)</code>（含 6 张开放 L 轴）</sub>

<p align="center">
  <img src="assets/gallery/composite_tnr_electrochem_4d_lshape.jpg" alt="Times New Roman open L-axis, 4D DRT surface, L-shape operando XRD and electrochemistry 9-panel composite plate (a)-(i)" width="96%" />
</p>
<p align="center">
  <sub><strong>第 1 行</strong>：(a) 4D DRT 弛豫时间投影曲面（<code>surface_4d_colormap</code>） · (b) L 型原位 XRD-电压联图（<code>lshape_operando_triple</code>） · (c) 开放 L 轴 EIS Bode 双联（<code>bode_dual_panel</code>）<br/><strong>第 2 行</strong>：(d) 开放 L 轴 GITT 脉冲 + 局域放大（<code>curve_with_inset</code>） · (e) 开放顶框循环容量与 CE% 双 Y 轴（<code>dual_y_combo</code>） · (f) Arrhenius 双 X 顶轴拟合（<code>xy_fit_and_band</code>）<br/><strong>第 3 行</strong>：(g) 开放 L 轴 SEI 100% 归一化堆叠柱（<code>bar_stacked_100pct</code>） · (h) 开放 L 轴 EIS 分量哑铃图（<code>dumbbell_slope_plot</code>） · (i) 开放 L 轴 ORR 自由能台阶图（<code>free_energy_diagram</code>）</sub>
</p>

<a id="plate-9"></a>

#### 拼版 9 · 开放 L 轴、催化相图、凸包与谱学（OpenCode MCP 零重复版）
<sub>画框对齐 <code>3×3</code> 网格 · <code>183.0 × 139.7 mm</code> · Times New Roman Bold <code>(a)–(i)</code>（含 5 张开放 L 轴）</sub>

<p align="center">
  <img src="assets/gallery/composite_tnr_catalysis_mlip_4d.jpg" alt="Times New Roman ternary phase diagram, MLIP L-shape KDE, 2D PES contour and open L-axis spectroscopy 9-panel composite plate (a)-(i)" width="96%" />
</p>
<p align="center">
  <sub><strong>第 1 行</strong>：(a) 三元催化剂活性相图（<code>ternary_diagram</code>） · (b) MLIP–DFT L 型边缘 KDE 联合分布（<code>marginal_joint_lshape</code>） · (c) 2D 催化势能面 <code>magma</code> 等高线（<code>contour_pseudocolor_2d</code>）<br/><strong>第 2 行</strong>：(d) 开放 L 轴原位 SEIRAS CO* 峰脊演化（<code>ridge_joyplot</code>） · (e) 开放 L 轴二元合金凸包（<code>chart_grammar</code>） · (f) 开放 L 轴固体 <sup>13</sup>C MAS NMR（<code>nmr_spectrum</code>）<br/><strong>第 3 行</strong>：(g) UV-Vis/PL 双 X 光子能量轴（<code>dual_x_optical_spectrum</code>） · (h) 开放 L 轴超快 TAS 断轴动力学（<code>broken_axis_plot</code>） · (i) 开放 L 轴钙钛矿 PCE 渐变柱（<code>bar_grouped_gradient</code>）</sub>
</p>

### Arial 预设合集（`style_arial_clean` · 加粗大写 `A, B, ...`）

<a id="plate-6"></a>

#### 拼版 6 · 临床生存、生物医学、机器学习与多道剖面
<sub>画框对齐 <code>2×3</code> 网格 · <code>183.0 × 89.7 mm</code> · Arial Bold <code>A–F</code></sub>

<p align="center">
  <img src="assets/gallery/composite_arial_biomed_ml.jpg" alt="Arial biomedical, omics, ML and earth science composite plate A-F" width="96%" />
</p>
<p align="center">
  <sub><strong>第 1 行</strong>：A. Kaplan–Meier 生存曲线与对齐风险表 · B. 小提琴 KDE + Okabe-Ito 显著性 · C. 组学差异表达火山图<br/><strong>第 2 行</strong>：D. 消融实验森林图（95% CI） · E. 六维模型雷达评测图 · F. 三道水柱/测井深度剖面</sub>
</p>

<a id="plate-7"></a>

#### 拼版 7 · 超快光谱、极坐标辐射与 TNR/Arial 双预设对照
<sub>画框对齐 <code>2×2</code> 网格 · <code>183.0 × 124.1 mm</code> · Arial Bold <code>A–D</code>（其中 C、D 与拼版 2 (e)、拼版 3 (f) 同源数据对照）</sub>

<p align="center">
  <img src="assets/gallery/composite_arial_physics_electrochem.jpg" alt="Arial ultrafast physics, polar optics and electrochemistry composite plate A-D" width="96%" />
</p>
<p align="center">
  <sub><strong>第 1 行</strong>：A. 超快瞬态吸收断轴动力学 · B. 原生 0–360° 极坐标辐射方向图<br/><strong>第 2 行</strong>：C. Nyquist 1:1 等比阻抗 + 高频插图（Arial 预设） · D. 双 Y 轴堆积柱与趋势线（Arial 预设）</sub>
</p>

<a id="plate-10"></a>

#### 拼版 10 · AI4S 开放 L 轴、流场与多维归因（OpenCode MCP 零重复版）
<sub>画框对齐 <code>3×3</code> 网格 · <code>183.0 × 135.9 mm</code> · Arial Bold <code>A–I</code>（含 6 张开放 L 轴）</sub>

<p align="center">
  <img src="assets/gallery/composite_arial_ai4s_4d_lshape.jpg" alt="Arial 2D PDE quiver flow, open L-axis 4D Pareto bubble, confusion matrix and SHAP attribution 9-panel composite plate A-I" width="96%" />
</p>
<p align="center">
  <sub><strong>第 1 行</strong>：A. 2D PDE 涡量与流场矢量（<code>vector_quiver_field</code>） · B. 开放 L 轴 AI4S 4D Pareto 气泡（<code>bubble_4d_scatter</code>） · C. 开放 L 轴分布式强扩展残差（<code>parity_residual_plot</code>）<br/><strong>第 2 行</strong>：D. 多晶型 5×5 混淆矩阵（<code>matrix_heatmap</code>） · E. 开放 L 轴多模型 PR 曲线（<code>roc_pr_curve</code>） · F. 开放 L 轴双向 SHAP 棒棒糖（<code>dumbbell_slope_plot</code>）<br/><strong>第 3 行</strong>：G. 开放 L 轴模型消融森林图（<code>forest_ablation_plot</code>） · H. 六维模型能力蜘蛛雷达（<code>polar_radar_plot</code>） · I. 开放 L 轴推理耗时堆叠柱（<code>bar_stacked</code>）</sub>
</p>

<a id="plate-11"></a>

#### 拼版 11 · 临床生存、免疫组学与地球气候开放 L 轴合集（OpenCode MCP 零重复版）
<sub>画框对齐 <code>3×3</code> 网格 · <code>183.0 × 130.9 mm</code> · Arial Bold <code>A–I</code>（含 7 张开放 L 轴）</sub>

<p align="center">
  <img src="assets/gallery/composite_arial_biomed_climate_4d.jpg" alt="Arial open L-axis Kaplan-Meier survival, 4PL IC50, single-cell violin, volcano, CTD multitrack and SSP warming bands 9-panel composite plate A-I" width="96%" />
</p>
<p align="center">
  <sub><strong>第 1 行</strong>：A. 开放 L 轴三臂生存曲线+风险表（<code>kaplan_meier_plot</code>） · B. 开放 L 轴 4PL IC<sub>50</sub> 曲线（<code>dose_response_4pl</code>） · C. 开放 L 轴单细胞小提琴（<code>stat_violin_raincloud</code>）<br/><strong>第 2 行</strong>：D. 开放 L 轴生物标志物柱点显著性（<code>stat_bar_dot_sig</code>） · E. 开放 L 轴差异基因火山图（<code>volcano_plot</code>） · F. 开放 L 轴 Bland-Altman 一致性（<code>chart_grammar</code>）<br/><strong>第 3 行</strong>：G. 海洋 CTD 三道深度剖面（<code>multi_track_profile</code>） · H. 季风风向极坐标辐射图（<code>polar_radar_plot</code>） · I. 开放 L 轴 SSP 温升不确定度带（<code>chart_grammar</code>）</sub>
</p>

<details>
<summary><strong>展开：全部 51 种模式索引、6 个可选学科包与 9 种期刊栏宽规格</strong></summary>

### 34 种通用图型语法模式（`chart_grammar`）
- **基础与组合**：`chart_grammar`、`xy_fit_and_band`、`bar_grouped_gradient`、`bar_stacked`、`bar_stacked_100pct`、`dual_y_combo`、`curve_with_inset`、`broken_axis_plot`、`dual_x_optical_spectrum`、`parity_residual_plot`
- **统计与生信/机器学习**：`stat_distribution`、`stat_bar_dot_sig`、`stat_violin_raincloud`、`volcano_plot`、`dose_response_4pl`、`kaplan_meier_plot`、`roc_pr_curve`、`forest_ablation_plot`、`dumbbell_slope_plot`
- **多维 4D、L 型与非笛卡尔**：`surface_4d_colormap`、`marginal_joint_lshape`、`lshape_operando_triple`、`ridge_joyplot`、`bubble_4d_scatter`、`contour_pseudocolor_2d`、`matrix_heatmap`、`vector_quiver_field`、`ternary_diagram`、`polar_radar_plot`（含别名 `polar_plot` / `radar_plot`）、`multi_track_profile`
- **谱学与物理化学**：`bode_dual_panel`、`electrochem_kinetics`（含子类型 `pulse_align` / `galvanostatic_dqdv` / `ragone`）、`free_energy_diagram`、`nmr_spectrum`

### 17 种原生工程与领域分析模式
- **零学科包原生工作流（3 种）**：`render_template`（模板/主题复用）、`update_existing`（副本优先工程更新）、`compose_figure`（跨 OPJU 原生 `LayoutPage` 组图）
- **可选仪器表征与电化学管线（14 种）**：`raw_preview`、`deconvolve`、`batch_deconvolve`、`replot_deconv`、`model_sensitivity`、`waterfall`、`xy_trend`、`nyquist`、`neware_galvanostatic`、`bet_porosity`、`conductivity`、`particle_size`、`epr_spectrum`、`composite_figure`

### 6 个按需懒加载学科包（`list-packs`）
`materials_electrochem` · `biomed_omics` · `chem_catalysis` · `physics_optics_mech` · `geo_env` · `ml_ai4s`

### 9 种顶刊物理版面规格（[`journal_specs.json`](./skills/origin-sci-pipeline/presets/journal_specs.json)）

> 注：画廊与组图示例统一按字体成对规范渲染——**Times New Roman 配加粗小写括号 `(a), (b), (c)`**，**Arial 配加粗大写 `A, B, C`**；下表为 `journal_specs.json` 内置的期刊原始默认字号与预设标记。

| `journal_spec` | 对应规范 | 宽 × 高（mm） | 标题 / 刻度 / 图例（pt） | 预设标注 |
| :--- | :--- | :---: | :---: | :---: |
| `presentation_4_3` | 默认 4:3 汇报规格 | `264.2 × 198.1` | `28 / 24 / 22` | a, b, c |
| `nature_single_89mm` | Nature 单栏 | `89.0 × 66.8` | `8.0 / 7.0 / 6.5` | a, b, c |
| `nature_double_183mm` | Nature 双栏 | `183.0 × 122.0` | `8.5 / 7.5 / 7.0` | a, b, c |
| `science_single_55mm` | Science 单栏 | `55.0 × 44.0` | `7.5 / 6.5 / 6.0` | A, B, C |
| `science_double_184mm` | Science 双栏 | `184.0 × 124.0` | `8.5 / 7.5 / 7.0` | A, B, C |
| `cell_single_85mm` | Cell 单栏 | `85.0 × 64.0` | `8.0 / 7.0 / 6.5` | A, B, C |
| `cell_double_174mm` | Cell 双栏 | `174.0 × 118.0` | `8.5 / 7.5 / 7.0` | A, B, C |
| `acs_single_3.25in` | ACS 单栏（3.25 in） | `82.6 × 61.9` | `8.5 / 7.5 / 7.0` | a, b, c |
| `ieee_single_3.5in` | IEEE 单栏（3.50 in） | `88.9 × 66.7` | `8.5 / 7.5 / 7.0` | (a), (b), (c) |

在 GitHub 独立仓库中可运行 `python .\examples\generate_synthetic_gallery.py --part all` 本地复现拼版 1–7 展示图；运行 `python .\examples\gallery_part7_v95_new_modes.py --reuse-session` 与 `python .\examples\gallery_part6_v90_composites.py --reuse-session` 可本地复现拼版 8–11 的 36 幅子图及全部 11 组展示拼版（共 83 幅展示子图）。

</details>

---

<a id="compatibility"></a>

## OriginPro 版本支持与边界

详细能力探测与回退链由 [`origin_compat.py`](./skills/origin-sci-pipeline/scripts/origin_compat.py) 自动执行（`doctor` 可输出完整 9 项能力矩阵）。

| OriginPro 版本 | 工程保存格式 | 兼容档位 | 验证状态 | 说明 |
| :--- | :---: | :--- | :--- | :--- |
| **2024 (`10.1`)** | `.opju` | `full_native` | `live_verified` | 本机实机全量验证（含 `compose_figure`、`render_template`、`update_existing`） |
| **2023 (`10.0`), 2025–2026+ (`10.2+`)** | 仅 `.opju` | `full_native` | `docs_inferred` | Origin 2023 起移除 `.opj` 保存接口，写入 `.opj` 时自动改存 `.opju` 并提示 |
| **2021–2022b (`9.8–9.95`)** | `.opju` / `.opj` | `full_native` | `docs_inferred` | 支持原生 `originpro`、`.otpu` 模板与 LZW TIFF |
| **2018–2020b (`9.5–9.75`)** | `.opju` / `.opj` | `compat_native` | `unverified_legacy` | 经 `OriginExt` COM 适配，模板自动回退 `.otp` |
| **9.0–2017 (`9.0–9.4`)** | 仅 `.opj` | `legacy_opj` | `unverified_legacy` | 经 `win32com` 旧接口导出 `.opj` |
| **无 Origin (`--skip-origin`)** | 无 | 离线模式 | `live_verified` | 导出 `Source_Data.xlsx`、300 DPI 离线预览 PNG、`_qa_previews` 与可复现 `*_repro_config.json`；`compose_figure` 与 `origin_extension` 需真实 Origin 会话 |

---

<a id="structure"></a>

## 目录结构

```text
origin-sci-pipeline/
├── plugin.json                                     # 插件清单 (v9.4.1)
├── README.md
├── integrations/originsci_mcp/                     # 可选 MCP stdio 适配器（v0.2.0 · 10 工具：从零绘图 + 局部编辑，普通 CLI 零依赖）
├── assets/
│   ├── hero_banner.jpg                             # README 顶部宽幅门头图（v9.4 实体光影版）
│   ├── hero_banner.svg                             # 顶部门头图纯矢量版本（v9.4）
│   ├── logo.svg                                    # 套件矢量徽标
│   ├── workflow_banner.svg                         # v9.4 三路安全入口、确定性沙箱与四重像素门禁架构图
│   ├── compose_and_style.svg                       # 五层样式解析与跨 OPJU 组图架构图
│   └── gallery/                                    # OriginPro 2024 实机合成展示图（11 组拼版 + disciplines/ 13 张学科预设图）
└── skills/origin-sci-pipeline/                     # 独立技能树（31 个 Python 模块 · 4 层无环架构）
    ├── SKILL.md                                    # 跨 Agent 技能入口与防幻觉工作流
    ├── presets/                                    # 通用样式、13 种学科样式、期刊栏宽与图型目录
    └── scripts/                                    # 4 层无环架构（L0 基础 -> L1 几何/I-O -> L2 引擎 -> L3 编排）
        ├── invoke_sciorigin.ps1                    # Python >=3.10 + originpro 启动脚本（UTF-8、-B 零字节码、零静默降级）
        ├── run_pipeline.py                         # [L3] CLI 编排入口（doctor/extract-style/audit-opju/validate/run/deploy/rollback）
        ├── native_workflows.py                     # [L3] 语法出图、render_template、update_existing 与 compose_figure 编排
        ├── domain_workflows.py                     # [L3] 14 种可选表征/谱学/电化学领域工作流编排
        ├── chart_grammar.py                        # [L2] 34 种声明式图型编译器与多维/L 型语法路由 SSOT
        ├── validator.py                            # [L2] data 契约、audit_rendered_deliverables 视觉/OPJU 交付审计、拼错键诊断
        ├── plotter.py                              # [L2] 无 Origin 高质量离线预览渲染器（mathtext 零缺字告警）
        ├── origin_extension.py                     # [L2] 受控 L3 扩展沙箱（SHA-256 锁定、17 项白名单、-I -S 隔离）
        ├── origin_builder.py                       # [L2] Origin 会话状态（含共享会话）、出版级导出与原生绘图原语
        ├── origin_edit_engine.py                   # [L2] 局部编辑工作区引擎（D1–D4 曲线/图例/坐标轴编辑与跨图样式复制）
        ├── origin_domain_builders.py               # [L2] 12 个过程式表征/电化学工程构建器
        ├── origin_native_ops.py                    # [L2] render_template、update_existing、compose_figure 与 L3 扩展应用
        ├── origin_renderer.py                      # [L2] 声明式图型原生渲染引擎与面板图例/布局绑定
        ├── layout_solver.py                        # [L1] 多面板 plot_area 求解器、组图 LU 量化与轴标题单位拼接
        ├── origin_project_io.py                    # [L1] PE 目录隔离导入、公式/锁保护副本更新与只读重开快照
        ├── parsers.py / fitting.py / stat_engine.py / electrochem_transforms.py   # [L1] 可选解析、分峰、统计与电化学变换
        ├── origin_compat.py                        # [L0] 零依赖 9 项 doctor 能力矩阵、版本回退链与缓存 Origin C 桥
        ├── origin_theme.py                         # [L0] 单次 L0–L4 五层样式解析、复现主题选址与独立 export 契约
        ├── tabular_core.py                         # [L0] 零学科表格读取、有表头嗅探、严格布尔与 SHA-256 基础工具
        ├── curve_models.py / excel_exporter.py     # [L0] 9 类回归置信带模型与 Source_Data.xlsx 导出器
        └── packs/                                  # [L0 注册表 + L1 6 个按需懒加载学科子包]
```

GitHub 仓库（`Origin-Sci-pipeline-Skills`）额外包含多宿主原子安装脚本 `install_skill.ps1`、桌面/云端独立打包脚本 `package_skill_zip.py`、13 学科预设画廊脚本 `examples/discipline_gallery.py`、合成拼版脚本 `examples/generate_synthetic_gallery.py` 与 `LICENSE`；套件矢量徽标见 [assets/logo.svg](assets/logo.svg)。

---

<a id="edit-workspace"></a>

## 已有 .opju 局部编辑工作区（D1–D4）与可选 MCP 适配器

面向已有 `.opju` 的副本优先局部编辑工作区：导入 `--workspace` 复制为初始修订 `r0`（源工程全程只读），按修订作用域对象引用精准定位目标；每次 `apply-edit` 在暂存副本执行原生修改后重开磁盘工程，逐页比对结构、数据绑定、公式与锁，审计并生成前后局部高亮预览；支持一键回退 `undo-edit`。

- **D1 曲线样式**（2D 非分组、实色、未锁定列 `line` / `scatter` / `line_symbol`）：`line_color`（`#RRGGBB`，拒纯黑 `#000000` 并提示 `#010101` 避免 Origin 索引重映射）、`line_width_pt`（0.25–20 pt）、`line_style`（`solid|dash|dot|dash_dot`）、`symbol_color`（`#RRGGBB`）、`symbol_size_pt`（1–48 pt）。
- **D2 图例编辑**（单层活动、未旋转且左/上对齐的无内联字体覆盖 2D 图例，引用后缀 `-legend`）：`position_preset`（`top_right|top_left|bottom_right|bottom_left`）、`anchor_page_pct`（`[x_pct, y_pct]`）、`font_size_pt`（4–72 pt）。
- **D3 坐标轴与标题**（非联动线性 / `log10` 2D 轴 `XB`/`YL`，引用后缀 `-axis-x` / `-axis-y`）：`limits`（`[lo, hi]`）、`title_text`、`title_font_size_pt`（4–72 pt）。
- **D4 跨图 / 跨工程选择性样式复制**（`plan-edit --copy-from-ref` / MCP `plan_edit(..., copy_from=...)`）：支持同工程跨页或同工作区根下跨已检视工作区复制兼容曲线样式、图例字号/位置或轴标题字号，明确排除数据、`limits` 与 `title_text`（不兼容目标返回 `ERR_PLOT_GROUPED`、`ERR_PLOT_COLOR_MAPPED`、`ERR_AXIS_LINKED`、`ERR_COPY_PROPERTY_FORBIDDEN` 等结构化错误）。

```powershell
# 1. 检视工程（复制到工作区 r0，输出图页/曲线/图例/坐标轴/可编辑原因/预览）
python -B skills\origin-sci-pipeline\scripts\run_pipeline.py inspect-project "D:\Data\Figure.opju" --workspace "D:\Work\ws1"
# 2. 预览图页（工作区相对路径；ref 带工作区+源摘要前缀，来自 inspect-project）
python -B skills\origin-sci-pipeline\scripts\run_pipeline.py preview-graph --workspace "D:\Work\ws1" --revision r0 --page w<8hex>-r0-g1
# 3. 生成绑定版本的直接修改计划（不写工程；拒绝跨工作区引用、不支持目标与无效字段）
python -B skills\origin-sci-pipeline\scripts\run_pipeline.py plan-edit --workspace "D:\Work\ws1" --base-revision r0 --target w<8hex>-r0-g1-l1-p2 --changes '[{\"property\":\"line_color\",\"expected\":\"#FF0000\",\"value\":\"#174A83\"}]'
# 4. 或跨图/跨工作区选择性样式复制计划（排除数据、limits 与 title_text）
python -B skills\origin-sci-pipeline\scripts\run_pipeline.py plan-edit --workspace "D:\Work\ws1" --base-revision r0 --target w<8hex>-r0-g2-l1-p1 --copy-from-ref w<8hex>-r0-g1-l1-p2
# 5. 执行（暂存副本 → Origin 原生修改 → 另存 → 释放 → 只读重开 → 结构 diff → 审计 → 预览区域校验 → 提交新版本 r1）
python -B skills\origin-sci-pipeline\scripts\run_pipeline.py apply-edit --workspace "D:\Work\ws1" --plan-id pl-<16 hex> --request-id req-001
# 6. 撤销（仅切回已校验父版本，保留全部历史版本）
python -B skills\origin-sci-pipeline\scripts\run_pipeline.py undo-edit --workspace "D:\Work\ws1" --expect-current r1 --request-id undo-001
```

可选 MCP stdio 适配器 [`integrations/originsci_mcp/README.md`](integrations/originsci_mcp/README.md)（`v0.2.0`）暴露 10 个受限工具：**5 个从零/模板绘图工具**（`list_plot_catalog`、`inspect_data`、`scaffold_plot_config`、`validate_plot_config`、`render_plot`）与 **5 个 `.opju` 编辑工具**（`inspect_project`、`preview_graph`、`plan_edit`、`apply_edit`、`undo_edit`），支持 `render_plot` 输出经 `plot_job_id` 无缝转入 `inspect_project` 精修、只读/离线工具无锁并发、以及 `apply_edit`/`undo_edit` 内联返回 `current_refs` 连续链式改图；OriginPro 原生写入操作经工作区根进程间互斥锁串行保护并禁用 `origin_extension`/`writeback`/`delivery`；普通 CLI 全程零 `mcp` 依赖。可复建样例见 `examples\build_edit_samples.py`（`--out-dir verified_demos\edit_samples`），专项回归测试见 `tests/originsci_edit/run_edit_tests.py`。

---

## License

Released under the MIT License.
