<p align="center">
  <img src="assets/hero_banner.svg" alt="SciOrigin v9.1 — OriginPro 原生科研绘图、模板复用与跨 OPJU 组图引擎" width="100%" />
</p>

<p align="center">
  <img src="https://img.shields.io/badge/version-9.1.0-1D4ED8?style=flat-square" alt="Version 9.1.0" />
  <img src="https://img.shields.io/badge/OriginPro-2018--2026%2B%20(2024%20live--verified)-0F766E?style=flat-square" alt="OriginPro 2018-2026+" />
  <img src="https://img.shields.io/badge/modes-44%20native%20%2B%20grammar-334155?style=flat-square" alt="44 Modes" />
  <img src="https://img.shields.io/badge/agents-Global%20%2B%20WorkBuddy%20%2F%20Trae%20%2F%20Doubao-4338CA?style=flat-square" alt="Multi-Agent Ready" />
  <img src="https://img.shields.io/badge/license-MIT-475569?style=flat-square" alt="MIT License" />
</p>

<p align="center">
  <a href="#quickstart"><strong>快速开始</strong></a> &nbsp;·&nbsp;
  <a href="#agents"><strong>多 Agent 部署</strong></a> &nbsp;·&nbsp;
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
  <img src="assets/gallery/composite_tnr_characterization.jpg" alt="SciOrigin v9.1 Times New Roman 9-panel characterization composite plate (a)-(i)" width="96%" />
</p>
<p align="center">
  <sub><strong>拼版 1 · 材料表征与谱学分峰</strong>（<code>mode: "compose_figure"</code> 原生 <code>LayoutPage</code> · 3×3 网格 · <code>183.0 × 158.6 mm</code> · <code>margin/gap = 2.0 mm</code> · Times New Roman Bold <code>(a)–(i)</code>；<a href="#gallery">查看全部 6 组拼版</a>）</sub><br/>
  <sub><strong>第 1 行</strong>：(a) XPS C 1s 分峰 · (b) Raman D*/D/D''/G 分峰 · (c) XRD 物相演化瀑布图<br/><strong>第 2 行</strong>：(d) FTIR 红外瀑布图 · (e) BET 吸脱附 + BJH 孔径插图 · (f) Log10 粒径分布双 Y 轴<br/><strong>第 3 行</strong>：(g) EPR 一阶导数谱 · (h) 电导率–压实密度双 Y 轴 · (i) 2×2 多候选模型敏感性审计</sub>
</p>

<p align="center">
  <img src="assets/workflow_banner.svg" alt="SciOrigin v9.1 architecture pipeline" width="100%" />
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
| **豆包 Agent / Coze（云端/桌面）** | 运行 `python .\package_skill_zip.py` 生成干净独立的 `dist/sci-origin-pipeline-v9.1.0-skill.zip` 并拖拽上传 | 云端 Linux 沙箱显式加 `--skip-origin` 生成离线预览与 `*_repro_config.json`，带回 Windows 一键渲染 `.opju` |

### 常用命令（5 步防幻觉闭环）

启动脚本 [`invoke_sciorigin.ps1`](./skills/sci-origin-pipeline/scripts/invoke_sciorigin.ps1) 自动启用 UTF-8、校验 Python `>= 3.10`、锁定 `SCIORIGIN_PYTHON`，且**绝不静默降级为 `--skip-origin`**（缺失 `originpro` 时返回结构化 JSON `ERR_ORIGINPRO_MISSING` 并退出 `2`）：

```powershell
# 1. 只读静态诊断本机 Origin 版本、COM 绑定与 9 项能力矩阵（不会启动 Origin64.exe）
powershell -ExecutionPolicy Bypass -File .\skills\sci-origin-pipeline\scripts\invoke_sciorigin.ps1 doctor

# 2. 核对数据列名/单位，或只读检视已有 .opju 的工作表与图页结构
powershell -ExecutionPolicy Bypass -File .\skills\sci-origin-pipeline\scripts\invoke_sciorigin.ps1 inspect ".\processed_curves.csv"
powershell -ExecutionPolicy Bypass -File .\skills\sci-origin-pipeline\scripts\invoke_sciorigin.ps1 inspect-opju "D:\Projects\Figure1.opju"

# 3. 写入 UTF-8 无 BOM 任务配置模板（使用 -o 避免 PowerShell 5.1 的 UTF-16 BOM 陷阱）
powershell -ExecutionPolicy Bypass -File .\skills\sci-origin-pipeline\scripts\invoke_sciorigin.ps1 init-template compose_figure -o .\compose_config.json

# 4. 零 Origin 启动干跑预检（校验 JSON、相对路径、数据契约、排版与扩展白名单）
powershell -ExecutionPolicy Bypass -File .\skills\sci-origin-pipeline\scripts\invoke_sciorigin.ps1 validate .\csv_task.json --journal-spec nature_single_89mm --paper-style .\paper_style.json

# 5. 正式执行出图（所有相对路径统一相对配置文件所在目录解析；无 Origin 时显式加 --skip-origin）
powershell -ExecutionPolicy Bypass -File .\skills\sci-origin-pipeline\scripts\invoke_sciorigin.ps1 run .\csv_task.json --journal-spec nature_single_89mm --paper-style .\paper_style.json
powershell -ExecutionPolicy Bypass -File .\skills\sci-origin-pipeline\scripts\invoke_sciorigin.ps1 run .\compose_config.json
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

## 核心能力（v9.1）

<p align="center">
  <img src="assets/compose_and_style.svg" alt="SciOrigin v9.1 5-layer style precedence and cross-OPJU compose_figure architecture" width="100%" />
</p>

1. **普通 CSV 只读 `data` 契约与按需学科包**：[`validator.py`](./skills/sci-origin-pipeline/scripts/validator.py) 对输入表只做结构与有限值校验，不对曲线执行静默排序、平滑、插值或填零。普通 CSV、`paper_style`、`render_template`、`update_existing` 与 `compose_figure` 路径均不导入 `packs`、`parsers`、`fitting`、`stat_engine`、`curve_models`、`electrochem_transforms`。
2. **五层样式解析与论文级 `paper_style.json`**：[`origin_theme.py`](./skills/sci-origin-pipeline/scripts/origin_theme.py) 按 `UNIFIED_SPEC < preset < paper_style < journal_spec < style_overrides` 顺序覆盖并输出字段级 `_provenance`；多张图共享同一份 `paper_style.json` 时自动沿用一致的样品名称、配色、线型与标记样式，单曲线显式参数仍可覆盖。
3. **统一多面板 `layout` 与跨 OPJU 原生组图 `compose_figure`**：[`chart_grammar.py`](./skills/sci-origin-pipeline/scripts/chart_grammar.py) 提供纯 Python 多面板 `plot_area` 求解器（支持 `stack`/`grid`、`gap_mm=0` 共享边隐藏碰撞刻度）与 `LayoutPage` 组图求解器（`grid` / 不等列 `rows` / `freeform` + `overlap_pairs`、共享边整数 LU 量化）。跨工程导入前先将源 `.opju` 复制到临时隔离目录并以 `doc -a` 追加至独立 PE 文件夹，源工程文件全程零改写，合成后子图在 Origin 中仍为实时链接（`oc_type_id == 18`），双击可修改数据与坐标轴。
4. **模板复用与副本优先工程更新**：`render_template` 直接复用已有 `.otpu`/`.otp` 模板与 `.oth` 主题；`update_existing` 先复制目标 `.opju` 更新数据并保护公式列与锁状态，只有通过只读重开校验与全部交付审计后才允许可选回写。
5. **出图后自动视觉审计与受控 L3 扩展**：每次正式导出后自动运行 `audit_rendered_deliverables` 并将结果写入 `quality_audit.json`，核查文件完整性、DPI、24-bit RGB LZW 压缩、印刷页宽、空白/裁切/杂线像素质量以及 OPJU 绑定与布局漂移。需要 Origin 底层样式微调时可显式传 `--allow-origin-extension`，强制校验文件 SHA-256、17 项受控 LabTalk 属性白名单或在 `python -I -S` 隔离进程中生成补丁。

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

### 9 种顶刊物理版面规格（[`journal_specs.json`](./skills/sci-origin-pipeline/presets/journal_specs.json)）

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

详细能力探测与回退链见 [`origin_opju_architecture.md`](./skills/sci-origin-pipeline/references/origin_opju_architecture.md)。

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
sci-origin-pipeline/
├── plugin.json                                     # 插件清单 (v9.1.0)
├── README.md
├── assets/
│   ├── hero_banner.svg                             # README 顶部宽幅门头图
│   ├── logo.svg                                    # 套件矢量徽标
│   ├── workflow_banner.svg                         # v9.1 输入、引擎与 QA 闭环架构图
│   ├── compose_and_style.svg                       # 五层样式解析与跨 OPJU 组图架构图
│   └── gallery/                                    # OriginPro 2024 实机合成展示图
└── skills/sci-origin-pipeline/
    ├── SKILL.md                                    # 跨 Agent 技能入口、5 步 SOP 与四卡契约（<= 13.5 KB 静态提示预算）
    ├── presets/                                    # 双预设、9 种期刊栏宽、图型目录与可选谱学预设
    ├── references/                                 # 四张工作卡、Origin 架构与出版排版工艺手册
    └── scripts/
        ├── invoke_sciorigin.ps1                    # Python >=3.10 + originpro 启动脚本（UTF-8、锁定环境、零静默降级）
        ├── run_pipeline.py                         # CLI 入口（doctor/scan/inspect/inspect-opju/list-modes/init-template -o/validate/run）
        ├── origin_theme.py                         # 五层样式解析器、paper_style.json 与独立 export 契约
        ├── chart_grammar.py                        # 27 种图型编译器、统一 layout 求解器与 compose_figure 几何求解器
        ├── origin_compat.py                        # 9 项 doctor 能力矩阵、版本回退链与 Origin C LayoutPage 桥接
        ├── origin_builder.py                       # 工程构建、PE 隔离导入、副本更新与只读重开快照
        ├── origin_renderer.py                      # 图型渲染、render_template、update_existing 与 compose_figure_origin
        ├── plotter.py                              # 无 Origin 离线高质量预览渲染器（chart_grammar + 领域离线回退）
        ├── validator.py                            # data 契约、视觉/OPJU 交付审计、aesthetics_hints 与 LayoutPage 审计
        └── packs/                                  # 6 个按需懒加载学科包
```

GitHub 仓库（`Origin-Sci-pipeline-Skills`）额外包含多宿主原子安装脚本 `install_skill.ps1`、桌面/云端独立打包脚本 `package_skill_zip.py`、合成画廊脚本 `examples/generate_synthetic_gallery.py` 与 `LICENSE`。

---

## License

Released under the MIT License.
