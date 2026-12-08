<p align="center">
  <img src="assets/hero_banner.svg" alt="SciOrigin v9.3 — OriginPro 原生科研绘图、模板复用与跨 OPJU 组图引擎" width="100%" />
</p>

<p align="center">
  <img src="https://img.shields.io/badge/version-9.3.0-1D4ED8?style=flat-square" alt="Version 9.3.0" />
  <img src="https://img.shields.io/badge/OriginPro-2018--2026%2B%20(2024%20live--verified)-0F766E?style=flat-square" alt="OriginPro 2018-2026+" />
  <img src="https://img.shields.io/badge/modes-44%20native%20%2B%20grammar-334155?style=flat-square" alt="44 Modes" />
  <img src="https://img.shields.io/badge/architecture-4--Layer%20DAG%20%C2%B7%2030%20Modules-0369A1?style=flat-square" alt="4-Layer Architecture · 30 Modules" />
  <img src="https://img.shields.io/badge/agents-Global%20%2B%20WorkBuddy%20%2F%20Trae%20%2F%20Doubao-4338CA?style=flat-square" alt="Multi-Agent Ready" />
  <img src="https://img.shields.io/badge/license-MIT-475569?style=flat-square" alt="MIT License" />
</p>

<p align="center">
  <a href="#quickstart"><strong>快速开始</strong></a> &nbsp;·&nbsp;
  <a href="#agents"><strong>多 Agent 部署</strong></a> &nbsp;·&nbsp;
  <a href="#release-v93"><strong>v9.3 更新说明</strong></a> &nbsp;·&nbsp;
  <a href="#capabilities"><strong>核心能力</strong></a> &nbsp;·&nbsp;
  <a href="#gallery"><strong>实机拼版（6 组 / 42 图）</strong></a> &nbsp;·&nbsp;
  <a href="#compatibility"><strong>版本支持</strong></a> &nbsp;·&nbsp;
  <a href="#structure"><strong>目录结构</strong></a>
</p>

<p align="center">
  输入 CSV / Excel、已有 <code>.opju</code> 或 <code>.otpu</code> 模板，在无头 OriginPro 中直出原生可编辑工程、300/600 DPI 印刷图、<code>Source_Data.xlsx</code> 与 <code>quality_audit.json</code>；无 Origin 环境可生成离线预览与可复现配置。
</p>

---

<a id="hero"></a>

<p align="center">
  <img src="assets/gallery/composite_tnr_characterization.jpg" alt="SciOrigin v9.2 Times New Roman 9-panel characterization composite plate (a)-(i)" width="96%" />
</p>
<p align="center">
  <sub><strong>拼版 1 · 材料表征与谱学分峰</strong>（<code>mode: "compose_figure"</code> 原生 <code>LayoutPage</code> · 3×3 网格 · <code>183.0 × 158.6 mm</code> · <code>margin/gap = 2.0 mm</code> · Times New Roman Bold <code>(a)–(i)</code>；<a href="#gallery">查看全部 6 组拼版</a>）</sub><br/>
  <sub><strong>第 1 行</strong>：(a) XPS C 1s 分峰 · (b) Raman D*/D/D''/G 分峰 · (c) XRD 物相演化瀑布图<br/><strong>第 2 行</strong>：(d) FTIR 红外瀑布图 · (e) BET 吸脱附 + BJH 孔径插图 · (f) Log10 粒径分布双 Y 轴<br/><strong>第 3 行</strong>：(g) EPR 一阶导数谱 · (h) 电导率–压实密度双 Y 轴 · (i) 2×2 多候选模型敏感性审计</sub>
</p>

<p align="center">
  <img src="assets/workflow_banner.svg" alt="SciOrigin v9.2 architecture pipeline" width="100%" />
</p>

<a id="quickstart"></a>

## 快速开始

### 依赖与安装

- **系统与 Origin**：Windows 10/11 + 桌面版 OriginPro（`2024 / 10.1` 已通过实机无头验证，`2018–2026+` 与 `9.0–2017` 提供版本适配；macOS / Linux / 云端沙箱显式传 `--skip-origin` 可输出 300 DPI 离线预览、`_qa_previews`、`Source_Data.xlsx` 与可带回 Windows 复现 `.opju` 的 `*_repro_config.json`）。
- **Python（3.10–3.12）**：
  ```powershell
  pip install originpro numpy scipy pandas openpyxl pillow matplotlib
  ```

<a id="agents"></a>

### 多 Agent 安装与运行方式（国内外主流 Agent）

克隆仓库后，可使用支持原子暂存替换与 SHA-256 校验的 `install_skill.ps1` 或独立打包脚本 `package_skill_zip.py`：

| Agent 宿主 | 安装 / 接入方式 | 推荐运行入口 |
| :--- | :--- | :--- |
| **Antigravity / Cursor / Codex / OpenCode / Gemini CLI** | `powershell -ExecutionPolicy Bypass -File .\install_skill.ps1 -Scope Both`（工作区 `.agents/skills/` + 全局插件） | Windows 用 `invoke_sciorigin.ps1`；非 Windows 用 `python3 <SKILL_DIR>/scripts/run_pipeline.py` |
| **Claude Code** | `.\install_skill.ps1 -Scope Workspace -Target ClaudeCode`（或 `-Scope Global`，安装至 `.claude/skills/`） | 同上，按 5 步 SOP 先 `validate` 后 `run` |
| **WorkBuddy / CodeBuddy（腾讯）** | `.\install_skill.ps1 -Scope Both -Target WorkBuddy`（或 `-Target CodeBuddy`），或在桌面端上传 `package_skill_zip.py` 生成的 `.zip` | 支持 `${CODEBUDDY_SKILL_DIR}` 自动定位脚本目录 |
| **Trae（字节）** | `.\install_skill.ps1 -Scope Workspace -Target Trae`（安装至 `.trae/skills/`；一次铺齐全部工作区目录可传 `-Target AllWorkspace`） | Windows 本地 Origin 原生直出 |
| **豆包 Agent / Coze（云端/桌面）** | 运行 `python .\package_skill_zip.py` 生成干净独立的 `dist/origin-sci-pipeline-v9.3.0-skill.zip` 并拖拽上传 | 云端 Linux 沙箱显式加 `--skip-origin` 生成离线预览与 `*_repro_config.json`，带回 Windows 一键渲染 `.opju` |

### 常用命令（5 步防幻觉闭环）

启动脚本 [`invoke_sciorigin.ps1`](./skills/origin-sci-pipeline/scripts/invoke_sciorigin.ps1) 自动启用 UTF-8、校验 Python `>= 3.10`、锁定 `SCIORIGIN_PYTHON`，且**绝不静默降级为 `--skip-origin`**（缺失 `originpro` 时返回结构化 JSON `ERR_ORIGINPRO_MISSING` 并退出 `2`）：

```powershell
# 1. 只读静态诊断本机 Origin 版本、COM 绑定与 9 项能力矩阵（不会启动 Origin64.exe）
powershell -ExecutionPolicy Bypass -File .\skills\origin-sci-pipeline\scripts\invoke_sciorigin.ps1 doctor

# 2. 核对数据列名/单位，或只读检视已有 .opju 的工作表与图页结构
powershell -ExecutionPolicy Bypass -File .\skills\origin-sci-pipeline\scripts\invoke_sciorigin.ps1 inspect ".\processed_curves.csv"
powershell -ExecutionPolicy Bypass -File .\skills\origin-sci-pipeline\scripts\invoke_sciorigin.ps1 inspect-opju "D:\Projects\Figure1.opju"

# 3. 写入 UTF-8 无 BOM 任务配置模板（使用 -o 避免 PowerShell 5.1 的 UTF-16 BOM 陷阱）
powershell -ExecutionPolicy Bypass -File .\skills\origin-sci-pipeline\scripts\invoke_sciorigin.ps1 init-template compose_figure -o .\compose_config.json

# 4. 零 Origin 启动干跑预检（校验 JSON、相对路径、数据契约、排版与扩展白名单）
powershell -ExecutionPolicy Bypass -File .\skills\origin-sci-pipeline\scripts\invoke_sciorigin.ps1 validate .\csv_task.json --journal-spec nature_single_89mm --paper-style .\paper_style.json

# 5. 正式执行出图（所有相对路径统一相对配置文件所在目录解析；无 Origin 时显式加 --skip-origin）
powershell -ExecutionPolicy Bypass -File .\skills\origin-sci-pipeline\scripts\invoke_sciorigin.ps1 run .\csv_task.json --journal-spec nature_single_89mm --paper-style .\paper_style.json
powershell -ExecutionPolicy Bypass -File .\skills\origin-sci-pipeline\scripts\invoke_sciorigin.ps1 run .\compose_config.json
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

<a id="release-v93"></a>
<a id="release-v92"></a>

## v9.3.0 更新说明（Release Highlights）

`v9.3.0` 面向高密度科研排版、存量 `.opju` 升级与批处理零误覆写安全，收敛 **“三路精准路由（`extract-style` / `audit-opju` / `--stage`+`deploy`+`rollback`）→ 零 COM 四重像素/包围盒视觉审计门禁 → 声明式双通道数据标签、单层 3D 饼图、XPS 半透明基线填充排斥弯折引线与 EIS 等效电路矢量宏”** 闭环（完整独立技能树共 **50 个文件 / 30 个 Python 模块**）：

- **三路安全路由与批处理 3 图样板门禁（`v9.3.0`）**：`extract-style` 新增画布占比（`plot_area_ratio`）、四边距（`margins_pct`）、线框比（`stroke_ratios`）与图例背景模式度量；`audit-opju [--strict]` 对存量工程执行 `native_clean` / `manual_preserve`（自动保护 3D 图层、手绘矢量与电镜插图）/ `surgical_update` / `safe_redraw` / `open_error` 五态分级；新建或未手改管线目录直出，遇到手改/存量交付物自动触发 `ERR_TARGET_EXISTS_PROTECTED`，支持 `run --stage --batch-id <id>` 生成 `_qa_previews/*_diff_1to1.jpg` 比对后再执行原子备份 `deploy` 或 `rollback`。
- **零 COM 四重像素/物理框视觉审计与 24px 仿射匀边裁切**：`audit_rendered_deliverables` 基于快照包围盒到渲染像素的精确仿射变换，零额外 COM 开销拦截图例压线（`ERR_RENDER_LEGEND_CURVE_COLLISION`）、文字重叠（`ERR_RENDER_TEXT_OVERLAP`）、图例越界（`ERR_RENDER_LEGEND_OVERFLOW`）与画布萎缩（`ERR_RENDER_CANVAS_SHRINKAGE`）；`export.trim_pad_px: 24` 支持 `tight_in_page` 精确留白。
- **物理数据感知图例选角、双通道原生标签与谱学/电化学高阶原语**：四角落均拥挤（`min_score >= 4.0`）时自动升级 `interior_top` 并预留多行净空；统一 `Theme.Label` 双通道原生标签（折线上下错位 `0x01000000` 同色系、分组柱顶标签、100% 堆叠柱 `< 4.5%` 窄段自动隐藏、热力图 `Color=-9` 自动反色与 `+1.2%` 紧贴 `SPECTRUM1`）；新增原生单层 2D/3D 饼图（`plot:=225` + `0x20000000` 离散 `.pal` + `corner_note`）、XPS 预拟合跳过重拟合与 `fill_to_baseline` 半透明填充（`fill_alpha=0.28`）+ 排斥弯折箭头（`PeakArr_*`/`PeakLbl_*`）、阻尼补偿等线宽插图边框及 EIS 等效电路矢量宏（`Circ_*`）。

### v9.2.2 / v9.2.1 历史核心基线

`v9.2.2` 面向首次安装用户与各课题组既有 Origin 模板库，打通 **“本机模板零启动发现 → 双路径配置自动生成（跨 44 模式风格提取 + 1:1 模板绑定脚手架）→ 外向刻度/横排图例/模板导出全保真渲染”** 闭环（完整独立技能树共 **50 个文件 / 30 个 Python 模块**）：

- **本机 Origin 模板库零启动发现与双路径配置生成（`v9.2.2`）**
  - **零 COM 秒级资产检索（`doctor` + `list-templates`）**：自动通过注册表与默认路径定位本机 Origin `User Files` 目录，无需启动 `Origin64.exe` 或加载 `numpy` 即可检索全部个人 `.otpu`/`.otp` 模板、`.oth` 主题与 `.pal` 色板；`inspect` 扩展支持 `.otpu`/`.otp`/`.oth`/`.pal`/`.opju` 副本只读检查，并给出首次使用路由建议。
  - **路径 A · 个人科研风格配置一键合成（`extract-style`）**：支持从单个或多个 `.otpu`/`.otp`/`.oth`/`.pal`/`.opju`（含 `plot:=?` 未绑定曲线槽位唤醒、`.oth` XML Base64 色板离线直解、RIFF/JASC `.pal` 解析、行内 `\f:`/`\b` 富文本与 `layer.fixed` 物理字号反解）生成标准 `style_preset` JSON 与 `paper_style.json`，让全部 44 种模式直接继承个人字体、字重、封闭框/`open_l`、内向/外向刻度（`tick_direction`）、图例边框/横排及专属色板。
  - **路径 B · 原生模板与旧工程任务配置脚手架（`init-template --from [--data]`）**：`init-template render_template --from <tpl.otpu|theme.oth> [--data <csv/xlsx>]` 与 `init-template update_existing --from <old.opju> [--data <csv/xlsx>]` 自动探测图层数、`cloneable` 属性、曲线类型及非公式列，生成可直接校验运行的 `bindings` 配置。
  - **存量模板导出与索引色保真修复**：修复 Origin 1–24 索引色与负值自动色解码，补齐渲染端 `tick_direction="out"|"both"`、`legend_box`、`legend_layout="horizontal"` 与纯色柱填充权重支持，并消除存量模板 `attach=2` 数据坐标轴标题与 `Legend.background=1` 带框图例在无头 COM 导出中的偏移与顶横线。

0. **100% 原生 Origin 图形对象与 `v9.2.1` 实测硬化**
   - **真原生可编辑对象（零伪覆盖层）**：所有新建 `.opju` 统一使用 Origin 原生坐标轴与刻度标签（含分类轴 `layer.*.label.type=2` 数据集绑定与 `0–100%` 顶净空原生态刻度）、原生坐标轴标题（`XB`、`YL`、`YR`、`XT`、`ZF`，`attach=0` 图层框比例锚定，双击或顶栏公式栏可直接编辑）、原生 `Legend`（`\l(lay.plot)` 实时联动图块）、原生 `SPECTRUM1` 色标尺与热力图/柱顶原生 `Theme.Label`，不再生成 `_Typography_Overlay` 或 `Anchors`/`ColorBar64` 辅助表；无头 COM `expGraph` 导出通过瞬态 `try...finally` 护盾消除文本假上划线并在导出后无条件还原全部原生对象。
   - **多序列带误差棒簇状柱（`bar_grouped_gradient` `K >= 2`）修复**：改用按列索引写入与逐序列 `gl.add_plot(..., colyerr=...)` + 编组前 `Theme` 提交 + `gl.group()` + 1052B 离散 `.pal`，彻底消除 `plotxy` 将误差列误绘为独立矮柱的问题，并在 `snapshot_graph_bindings` 精确识别三元依赖误差棒。
   - **`update_existing` 旧工程覆盖层保护**：`rescale="fit_affected"` 自动跳过历史 `.opju` 中的 `is_typography_overlay` 覆盖层，并在 `audit_project_update` 与 `verify_graph_layers_unbroken` 对覆盖层范围与几何漂移执行阻断校验。

1. **4 层无环深模块架构与机械门禁（`L0–L3` DAG · 30 模块）**
   - 拆解并收敛出零学科表格底座 [`tabular_core.py`](./skills/origin-sci-pipeline/scripts/tabular_core.py)、统一版面与组图几何求解器 [`layout_solver.py`](./skills/origin-sci-pipeline/scripts/layout_solver.py)、Origin 工程生命周期 [`origin_project_io.py`](./skills/origin-sci-pipeline/scripts/origin_project_io.py)、受控 L3 扩展沙箱 [`origin_extension.py`](./skills/origin-sci-pipeline/scripts/origin_extension.py)，以及 [`native_workflows.py`](./skills/origin-sci-pipeline/scripts/native_workflows.py) / [`domain_workflows.py`](./skills/origin-sci-pipeline/scripts/domain_workflows.py) 工作流层（`run_pipeline.py` 由 `7,682` 行收敛至 `2,277` 行编排入口，退役冗余 `pubstyle.py`）。
   - `packs` 改用纯静态 `_PACK_SPECS` 描述符 + `importlib` 按需懒加载，`doctor`、`check-origin`、`list-packs` 保持零 `numpy`/`pandas` 依赖，普通 CSV/TSV、`validate`、`compose_figure`、`render_template`、`update_existing` 全链路 `0/6` 学科包加载；由架构门禁 `t1_v92_architecture_gate` 机械校验 0 循环依赖、0 跨模块同名顶层 `def` 与外部兼容接缝。
2. **单一事实来源（SSOT）与原生 / 离线 / 复现保真升级**
   - 统一 `44` 种规范模式与 `39` 条模式/子类型短别名（`GRAMMAR_MODE_ALIASES` 共 `66` 项语法路由键 = `27` 种规范语法模式 + `39` 条别名，合计 `83` 个 CLI `mode` 入口，如 `km`、`volcano`、`radar` 可直接用于 `init-template`、`validate` 与 `run`）；`resolve_style_bundle` 单次解析 `L0–L4` 五层样式层叠，`resolve_theme_file_source` 保证本地自定义主题在 `*_repro_config.json` 跨机重放时准确还原且内置预设裸别名不被同名文件劫持。
   - `compose_axis_title_unit` 统一通用单轴笛卡尔图原生 `XB`/`YL` 与 Matplotlib `mathtext` 离线预览的轴标题 + 单位去重拼接（Windows Arial 离线上下标零缺字告警）；`ensure_compose_oc_loaded` 按会话缓存 Origin C 组图桥避免重复编译。
3. **执行态诚实性、前置预检与防幻觉诊断**
   - `_tracked_origin_session` 跨全部原生入口如实记录 COM 会话进入态，确保正常与异常回执中的 `execution_mode` 与 `native_origin_executed` 绝不虚报。
   - `validate` / `run` 在创建 `output_dir` 前拦截无效配置与未知 `mode`；`aesthetics_hints` 按 `layout_target`（`grammar_layout` / `grammar_no_layout` / `compose`）输出不破坏配置 schema 的 `config_patch_hint`（无 `layout` 块时不注入残缺 `layout` 字典）；`audit_grammar_config_key_typos` 对 `data`、`panels[].*axis`、`panels[].layers[]` 与 `series[]` 四类作用域执行高频错键定点扫描，输出带精确 JSON 路径的 `WARN_CONFIG_UNKNOWN_KEY` 告警；有表头通用 CSV/TSV 在 `inspect` 中直走零学科包 `tabular_core`；全链路启用 `-B` / `PYTHONDONTWRITEBYTECODE=1` 零 `.pyc` 字节码污染。

---

<a id="capabilities"></a>

## 核心能力（v9.3）

<p align="center">
  <img src="assets/compose_and_style.svg" alt="SciOrigin v9.2 5-layer style precedence and cross-OPJU compose_figure architecture" width="100%" />
</p>

1. **普通 CSV 只读 `data` 契约与按需学科包**：[`tabular_core.py`](./skills/origin-sci-pipeline/scripts/tabular_core.py) 与 [`validator.py`](./skills/origin-sci-pipeline/scripts/validator.py) 对输入表只做结构与有限值校验，不对曲线执行静默排序、平滑、插值或填零。普通 CSV、`paper_style`、`render_template`、`update_existing` 与 `compose_figure` 路径均不导入 `packs`、`parsers`、`fitting`、`stat_engine`、`curve_models`、`electrochem_transforms`。
2. **五层样式解析与论文级 `paper_style.json`**：[`origin_theme.py`](./skills/origin-sci-pipeline/scripts/origin_theme.py) 经 `resolve_style_bundle` 按 `UNIFIED_SPEC < preset < paper_style < journal_spec < style_overrides` 单次顺序覆盖并输出字段级 `_provenance`；多张图共享同一份 `paper_style.json` 时自动沿用一致的样品名称、配色、线型与标记样式，单曲线显式参数仍可覆盖。
3. **统一多面板 `layout` 与跨 OPJU 原生组图 `compose_figure`**：[`layout_solver.py`](./skills/origin-sci-pipeline/scripts/layout_solver.py) 与 [`chart_grammar.py`](./skills/origin-sci-pipeline/scripts/chart_grammar.py) 提供纯 Python 多面板 `plot_area` 求解器（支持 `stack`/`grid`、`gap_mm=0` 共享边隐藏碰撞刻度）与 `LayoutPage` 组图求解器（`grid` / 不等列 `rows` / `freeform` + `overlap_pairs`、共享边整数 LU 量化）。跨工程导入前先将源 `.opju` 复制到临时隔离目录并以 `doc -a` 追加至独立 PE 文件夹，源工程文件全程零改写，合成后子图在 Origin 中仍为实时链接（`oc_type_id == 18`），双击可修改数据与坐标轴。
4. **模板复用与副本优先工程更新**：[`native_workflows.py`](./skills/origin-sci-pipeline/scripts/native_workflows.py) 与 [`origin_project_io.py`](./skills/origin-sci-pipeline/scripts/origin_project_io.py) 支持 `render_template` 直接复用已有 `.otpu`/`.otp` 模板与 `.oth` 主题；`update_existing` 先复制目标 `.opju` 更新数据并保护公式列与锁状态，只有通过只读重开校验与全部交付审计后才允许可选回写。
5. **出图后自动视觉审计与受控 L3 扩展**：每次正式导出后自动运行 `audit_rendered_deliverables` 并将结果写入 `quality_audit.json`，核查文件完整性、DPI、24-bit RGB LZW 压缩、印刷页宽、空白/裁切/杂线像素质量以及 OPJU 绑定与布局漂移。需要 Origin 底层样式微调时可显式传 `--allow-origin-extension`，由 [`origin_extension.py`](./skills/origin-sci-pipeline/scripts/origin_extension.py) 强制校验文件 SHA-256、17 项受控 LabTalk 属性白名单或在 `python -I -S` 隔离进程中生成补丁。

---

<a id="gallery"></a>

## 实机出图样例（6 组 `compose_figure` 拼版，共 42 幅子图）

全部 42 幅独立学科合成样图均由无头 OriginPro 2024 渲染，按字体预设分为 **Times New Roman（`(a), (b), ...` 加粗）** 与 **Arial（`A, B, ...` 大写不加粗）** 两组，经 `mode: "compose_figure"` 原生 `LayoutPage` 按行内等宽槽位与同列编号基线严格对齐拼合（统一 `margin/gap = 2.0 mm`，点击任意图片可放大查看 `2200 px` 原图），全部通过 `audit_rendered_deliverables` 检验。

| 拼版 | 预设与标注规范 | 排布与物理尺寸（mm） | 覆盖主题 |
| :--- | :--- | :---: | :--- |
| [拼版 1 · 表征与谱学](#hero) | Times New Roman Bold · `(a)–(i)` | `3×3` · `183.0 × 158.6` | XPS/Raman 分峰、XRD/FTIR 叠谱、BET、粒度、EPR、电导率、模型敏感性（见文首） |
| [拼版 2 · 电化学与原位二维](#plate-2) | Times New Roman Bold · `(a)–(h)` | `[3, 3, 2]` · `183.0 × 151.6` | 倍率充放电、短脉冲、Ragone、Bode、Nyquist、DRT、dQ/dV、原位二维联图 |
| [拼版 3 · 统计、柱线与热图](#plate-3) | Times New Roman Bold · `(a)–(i)` | `3×3` · `183.0 × 155.6` | 渐变柱、堆积柱、双 Y 轴、箱线抖动、回归 95% CI、相关热图、显著性、4PL IC<sub>50</sub> |
| [拼版 4 · 催化、波谱与物理](#plate-4) | Times New Roman Bold · `(a)–(f)` | `2×3` · `183.0 × 107.4` | 催化自由能、<sup>1</sup>H NMR、三元相图、UV-Vis/PL 双 X 轴、二维矢量场、ROC |
| [拼版 5 · 生医、AI4S 与地学](#plate-5) | Arial Regular（不加粗）· `A–F` | `2×3` · `183.0 × 100.4` | Kaplan–Meier 生存+风险表、小提琴、火山图、消融森林图、雷达图、三道深度剖面 |
| [拼版 6 · 物理与双预设对照](#plate-6) | Arial Regular（不加粗）· `A–D` | `2×2` · `183.0 × 144.9` | 断轴瞬态吸收、极坐标辐射图，及 Nyquist / 双 Y 轴与 TNR 同源预设对照 |

### Times New Roman 预设合集（`style_publication_minimal` · `(a), (b), ...` 加粗）

> 拼版 1（表征与谱学 `(a)–(i)`）已在[文首主图](#hero)展示，以下为其余 3 组新罗马拼版。

<a id="plate-2"></a>

#### 拼版 2 · 电化学动力学与原位二维场
<sub>行内等宽排布 <code>[3, 3, 2]</code>（第 1–2 行三等分对齐，第 3 行两等分并排） · <code>183.0 × 151.6 mm</code> · Times New Roman Bold <code>(a)–(h)</code></sub>

<p align="center">
  <img src="assets/gallery/composite_tnr_electrochem.jpg" alt="Times New Roman electrochemistry and operando 2D composite plate (a)-(h)" width="96%" />
</p>
<p align="center">
  <sub><strong>第 1 行</strong>：(a) 0.1C–10C 倍率放电 · (b) 1C–50C 脉冲弛豫对齐与极化拆解 · (c) Ragone 双对数图<br/><strong>第 2 行</strong>：(d) Bode 双层阻抗（|Z| 与 -Phase） · (e) Nyquist 1:1 等比阻抗 + 高频插图 · (f) DRT 二维云图<br/><strong>第 3 行</strong>：(g) 充放电曲线与 dQ/dV 横向耦合 · (h) 原位二维云图与同步电压曲线联动</sub>
</p>

<a id="plate-3"></a>

#### 拼版 3 · 统计语法、柱线组合与矩阵热图
<sub>等宽 <code>3×3</code> 网格 · <code>183.0 × 155.6 mm</code> · Times New Roman Bold <code>(a)–(i)</code></sub>

<p align="center">
  <img src="assets/gallery/composite_tnr_stats_bars.jpg" alt="Times New Roman statistical grammar, bar charts, regression and heatmap composite plate (a)-(i)" width="96%" />
</p>
<p align="center">
  <sub><strong>第 1 行</strong>：(a) 单系列渐变柱状图 + SD 与数值标注 · (b) 绝对值堆积柱 · (c) 100% 归一化堆积柱<br/><strong>第 2 行</strong>：(d) 双 Y 轴堆积柱与趋势线 · (e) 箱线图与对称抖动散点 · (f) 线性回归与 95% 置信带<br/><strong>第 3 行</strong>：(g) Pearson 相关性矩阵热力图 · (h) ANOVA / Tukey 柱点显著性 · (i) 药理 4PL IC<sub>50</sub> 剂量响应</sub>
</p>

<a id="plate-4"></a>

#### 拼版 4 · 化学催化、光学双轴、二维矢量场与 ROC
<sub>等宽 <code>2×3</code> 网格 · <code>183.0 × 107.4 mm</code> · Times New Roman Bold <code>(a)–(f)</code></sub>

<p align="center">
  <img src="assets/gallery/composite_tnr_chem_optics_physics.jpg" alt="Times New Roman chemistry, optics, fluid physics and ROC composite plate (a)-(f)" width="96%" />
</p>
<p align="center">
  <sub><strong>第 1 行</strong>：(a) 催化自由能阶梯图 · (b) <sup>1</sup>H NMR 反向化学位移轴与积分 · (c) 原生三元相图<br/><strong>第 2 行</strong>：(d) UV-Vis/PL 波长–光子能量公式双 X 轴（<code>1239.84/x</code> eV） · (e) 二维涡旋矢量场 + <code>viridis</code> · (f) 多模型 ROC 曲线</sub>
</p>

### Arial 预设合集（`style_arial_clean` · `A, B, ...` 大写不加粗）

<a id="plate-5"></a>

#### 拼版 5 · 临床生存、生物医学、机器学习与多道剖面
<sub>等宽 <code>2×3</code> 网格 · <code>183.0 × 100.4 mm</code> · Arial Regular <code>A–F</code></sub>

<p align="center">
  <img src="assets/gallery/composite_arial_biomed_ml.jpg" alt="Arial biomedical, omics, ML and earth science composite plate A-F" width="96%" />
</p>
<p align="center">
  <sub><strong>第 1 行</strong>：A. Kaplan–Meier 生存曲线与对齐风险表 · B. 小提琴 KDE + Okabe-Ito 显著性 · C. 组学差异表达火山图<br/><strong>第 2 行</strong>：D. 消融实验森林图（95% CI） · E. 六维模型雷达评测图 · F. 三道水柱/测井深度剖面</sub>
</p>

<a id="plate-6"></a>

#### 拼版 6 · 超快光谱、极坐标辐射与 TNR/Arial 双预设对照
<sub>等宽 <code>2×2</code> 网格 · <code>183.0 × 144.9 mm</code> · Arial Regular <code>A–D</code>（其中 C、D 与拼版 2 (e)、拼版 3 (d) 同源数据对照）</sub>

<p align="center">
  <img src="assets/gallery/composite_arial_physics_electrochem.jpg" alt="Arial ultrafast physics, polar optics and electrochemistry composite plate A-D" width="96%" />
</p>
<p align="center">
  <sub><strong>第 1 行</strong>：A. 超快瞬态吸收断轴动力学 · B. 原生 0–360° 极坐标辐射方向图<br/><strong>第 2 行</strong>：C. Nyquist 1:1 等比阻抗 + 高频插图（Arial 预设） · D. 双 Y 轴堆积柱与趋势线（Arial 预设）</sub>
</p>

<details>
<summary><strong>展开：全部 44 种模式索引、6 个可选学科包与 9 种期刊栏宽规格</strong></summary>

### 27 种通用图型语法模式（`chart_grammar`）
- **基础与组合**：`chart_grammar`、`xy_fit_and_band`、`bar_grouped_gradient`、`bar_stacked`、`bar_stacked_100pct`、`dual_y_combo`、`curve_with_inset`、`broken_axis_plot`、`dual_x_optical_spectrum`
- **统计与生信/机器学习**：`stat_distribution`、`stat_bar_dot_sig`、`stat_violin_raincloud`、`volcano_plot`、`dose_response_4pl`、`kaplan_meier_plot`、`roc_pr_curve`、`forest_ablation_plot`
- **二维场与非笛卡尔**：`contour_pseudocolor_2d`、`matrix_heatmap`、`vector_quiver_field`、`ternary_diagram`、`polar_radar_plot`（含别名 `polar_plot` / `radar_plot`）、`multi_track_profile`
- **谱学与物理化学**：`bode_dual_panel`、`electrochem_kinetics`（含子类型 `pulse_align` / `galvanostatic_dqdv` / `ragone`）、`free_energy_diagram`、`nmr_spectrum`

### 17 种原生工程与领域分析模式
- **零学科包原生工作流（3 种）**：`render_template`（模板/主题复用）、`update_existing`（副本优先工程更新）、`compose_figure`（跨 OPJU 原生 `LayoutPage` 组图）
- **可选仪器表征与电化学管线（14 种）**：`raw_preview`、`deconvolve`、`batch_deconvolve`、`replot_deconv`、`model_sensitivity`、`waterfall`、`xy_trend`、`nyquist`、`neware_galvanostatic`、`bet_porosity`、`conductivity`、`particle_size`、`epr_spectrum`、`composite_figure`

### 6 个按需懒加载学科包（`list-packs`）
`materials_electrochem` · `biomed_omics` · `chem_catalysis` · `physics_optics_mech` · `geo_env` · `ml_ai4s`

### 9 种顶刊物理版面规格（[`journal_specs.json`](./skills/origin-sci-pipeline/presets/journal_specs.json)）

> 注：画廊与组图示例中已统一按字体成对规范渲染——**Times New Roman 配小写加括号 `(a), (b), (c)`（加粗）**，**Arial 配大写 `A, B, C`（不加粗）**；下表为 `journal_specs.json` 内置的期刊原始默认字号与预设标记。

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

在 GitHub 独立仓库中可运行 `python .\examples\generate_synthetic_gallery.py --part all` 本地复现全部 43 张 `assets/gallery/demo_*.jpg`（其中 42 幅独立单图由 `--part 6` 拼合为上述 6 张 `compose_figure` 组合板）。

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
├── plugin.json                                     # 插件清单 (v9.3.0)
├── README.md
├── assets/
│   ├── hero_banner.svg                             # README 顶部宽幅门头图
│   ├── logo.svg                                    # 套件矢量徽标
│   ├── workflow_banner.svg                         # v9.2 输入、引擎与 QA 闭环架构图
│   ├── compose_and_style.svg                       # 五层样式解析与跨 OPJU 组图架构图
│   └── gallery/                                    # OriginPro 2024 实机合成展示图
└── skills/origin-sci-pipeline/                     # 独立技能树（30 个 Python 模块 · 4 层无环架构）
    ├── SKILL.md                                    # 跨 Agent 技能入口与防幻觉工作流
    ├── presets/                                    # 双预设、9 种期刊栏宽、图型目录与可选谱学预设
    └── scripts/                                    # 4 层无环架构（L0 基础 -> L1 几何/I/O -> L2 引擎 -> L3 编排）
        ├── invoke_sciorigin.ps1                    # Python >=3.10 + originpro 启动脚本（UTF-8、-B 零字节码、零静默降级）
        ├── run_pipeline.py                         # [L3] CLI 编排入口（doctor/scan/inspect/list-modes/init-template -o/validate/run）
        ├── native_workflows.py                     # [L3] 语法出图、render_template、update_existing 与 compose_figure 编排
        ├── domain_workflows.py                     # [L3] 14 种可选表征/谱学/电化学领域工作流编排
        ├── chart_grammar.py                        # [L2] 27 种声明式图型编译器与 66 项语法路由键（含 39 条短/子类型别名）SSOT
        ├── validator.py                            # [L2] data 契约、视觉/OPJU 交付审计、拼错键诊断与 aesthetics_hints
        ├── plotter.py                              # [L2] 无 Origin 高质量离线预览渲染器（mathtext 零缺字告警）
        ├── origin_extension.py                     # [L2] 受控 L3 扩展沙箱（SHA-256 锁定、17 项白名单、-I -S 隔离）
        ├── origin_builder.py                       # [L2] Origin 会话状态、出版级导出与领域工程构建器
        ├── origin_renderer.py                      # [L2] 声明式图型原生渲染、模板/更新执行与 LayoutPage 合成
        ├── layout_solver.py                        # [L1] 多面板 plot_area 求解器、组图 LU 量化与轴标题单位拼接
        ├── origin_project_io.py                    # [L1] PE 目录隔离导入、公式/锁保护副本更新与只读重开快照
        ├── parsers.py / fitting.py / stat_engine.py / electrochem_transforms.py   # [L1] 可选解析、分峰、统计与电化学变换
        ├── origin_compat.py                        # [L0] 零依赖 9 项 doctor 能力矩阵、版本回退链与缓存 Origin C 桥
        ├── origin_theme.py                         # [L0] 单次 L0–L4 五层样式解析、复现主题选址与独立 export 契约
        ├── tabular_core.py                         # [L0] 零学科表格读取、有表头嗅探、严格布尔与 SHA-256 基础工具
        ├── curve_models.py / excel_exporter.py     # [L0] 9 类回归置信带模型与 Source_Data.xlsx 导出器
        └── packs/                                  # [L0 注册表 + L1 6 个按需懒加载学科子包]
```

GitHub 仓库（`Origin-Sci-pipeline-Skills`）额外包含多宿主原子安装脚本 `install_skill.ps1`、桌面/云端独立打包脚本 `package_skill_zip.py`、合成画廊脚本 `examples/generate_synthetic_gallery.py` 与 `LICENSE`。

---

## License

Released under the MIT License.
