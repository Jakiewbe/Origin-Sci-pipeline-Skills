<p align="center">
  <img src="assets/hero_banner.jpg" alt="OriginSci v9.7 — OriginPro 原生科研绘图、无 EMF 跨 OPJU 组图与画框对齐引擎" width="100%" />
</p>
<p align="center">
  <img src="https://img.shields.io/badge/version-9.7.5-1D4ED8?style=flat-square" alt="Version 9.7.5" />
  <img src="https://img.shields.io/badge/OriginPro-2021--2026%2B%20(2024%20live--verified)-0F766E?style=flat-square" alt="OriginPro 2021-2026+" />
  <img src="https://img.shields.io/badge/modes-52%20canonical%20%C2%B7%2035%20grammar-334155?style=flat-square" alt="52 canonical modes / 35 grammar modes" />
  <img src="https://img.shields.io/badge/architecture-4--Layer%20DAG%20%C2%B7%2031%20Modules-0369A1?style=flat-square" alt="4-Layer Architecture · 31 Modules" />
  <img src="https://img.shields.io/badge/agents-WorkBuddy%20%2F%20Trae%20%2F%20Doubao-4338CA?style=flat-square" alt="Multi-Agent Ready" />
  <img src="https://img.shields.io/badge/license-MIT-475569?style=flat-square" alt="MIT License" />
</p>

<p align="center">
  <strong>简体中文</strong> &nbsp;|&nbsp; <a href="README_EN.md">English</a>
</p>

<p align="center">
  <a href="#principles"><strong>设计底线</strong></a> &nbsp;·&nbsp;
  <a href="#quickstart"><strong>快速开始</strong></a> &nbsp;·&nbsp;
  <a href="#agents"><strong>多 Agent 部署</strong></a> &nbsp;·&nbsp;
  <a href="#prompts"><strong>开箱 Prompt</strong></a> &nbsp;·&nbsp;
  <a href="#capabilities"><strong>核心能力</strong></a> &nbsp;·&nbsp;
  <a href="#discipline-styles"><strong>学科预设（13 图）</strong></a> &nbsp;·&nbsp;
  <a href="#gallery"><strong>实机拼版（13 组 / 101 图）</strong></a> &nbsp;·&nbsp;
  <a href="#compatibility"><strong>版本支持</strong></a> &nbsp;·&nbsp;
  <a href="#structure"><strong>目录结构</strong></a> &nbsp;·&nbsp;
  <a href="#edit-workspace"><strong>局部编辑与 MCP</strong></a>
</p>

<p align="center">
  数据在仪器或 Python 里算完了，画论文图时还是得回 Origin 一张张改字号、挪图例、调栏宽。<br/>
  OriginSci 直接在后台调用本机 OriginPro，读取 CSV / Excel、旧 <code>.opju</code> 或 <code>.otpu</code> 模板。<br/>
  一次输出双击可改的原生工程、300/600 DPI 印刷图、<code>Source_Data.xlsx</code> 和 <code>quality_audit.json</code>。没装 Origin 也能先出离线预览，带回 Windows 直接复现 <code>.opju</code>。
</p>

---

<a id="principles"></a>

## 设计底线

平时让脚本或 AI 帮画论文图，最怕四件事：导出后双击改不动、图宽和分辨率不合投稿要求、过两周忘了怎么复现、批处理把之前手调好的工程覆盖掉。OriginSci 的功能都围绕这四条底线来写：

| 常见痛点 | 怎么解决 | 守住的边界 |
| :--- | :--- | :--- |
| **导出后双击改不动** | 坐标轴、标题、图例和色标都用 Origin 原生对象，不盖 <code>_Typography_Overlay</code> 伪文字层。 | 重开 <code>.opju</code> 位置不跑偏，随时双击改数据和公式。 |
| **投稿前反复改栏宽和 DPI** | 直接导出 24-bit RGB 无损 LZW 的 300/600 DPI <code>.tif / .pdf / .png</code>，支持 <code>trim_pad_px</code> 匀边裁切。 | 导出后自动核对页宽、DPI、压缩和色彩模式，不达标直接报错。 |
| **过两周忘了原图怎么画的** | 每次出图同步落盘 <code>Source_Data.xlsx</code>、<code>*_repro_config.json</code> 和 <code>_diff_1to1.jpg</code>。 | 无 Origin 时加 <code>--skip-origin</code> 先画预览，带回 Windows 可复现 <code>.opju</code>。 |
| **改坏手调好的旧工程** | 先在临时目录画完再写入目标路径，按 <code>SHA-256</code> 校验文件；出图后自动查图例遮挡和文字重叠。 | 手改过的旧文件直接拦停不覆盖；撞图例自动修或阻断；批量替换后可从 <code>_backups</code> 还原。 |

---

<a id="hero"></a>

<p align="center">
  <img src="assets/gallery/composite_tnr_characterization.jpg" alt="OriginSci v9.4 Times New Roman 9-panel characterization composite plate (a)-(i)" width="96%" />
</p>
<p align="center">
  <sub><strong>拼版 1 · 材料表征与谱学分峰</strong>（<code>mode: "compose_figure"</code> 原生 <code>LayoutPage</code> · 3×3 画框对齐网格 · <code>183.0 × 128.5 mm</code>）。<br/><code>margin = 1.2 mm, gap = 1.6 / 2.0 mm</code> · Times New Roman Bold <code>(a)–(i)</code> · <a href="#gallery">查看全部 11 组拼版</a>。</sub><br/>
  <sub><strong>第 1 行</strong>：(a) XPS C 1s 分峰 · (b) Raman D*/D/D''/G 分峰 · (c) XRD 物相演化瀑布图<br/><strong>第 2 行</strong>：(d) FTIR 红外瀑布图 · (e) BET 吸脱附 + BJH 孔径插图 · (f) Log10 粒径分布双 Y 轴<br/><strong>第 3 行</strong>：(g) EPR 一阶导数谱 · (h) TGA 多样品热重稳定性曲线 · (i) 电导率–压实密度双 Y 轴</sub>
</p>

<p align="center">
  <img src="assets/workflow_banner.svg" alt="OriginSci v9.4 三种画图入口、临时沙箱与出图自动审图流程" width="100%" />
</p>

---

<a id="quickstart"></a>

## 快速开始

### 依赖与安装

- **系统与 Origin**：Windows 10/11 加桌面版 OriginPro。**OriginPro 2021–2026+ 为一等支持**（`2024 / 10.1` 已全量实机验证；其余 2021–2026+ 版本运行一次 `doctor --live` 即可 5 秒完成本机 6 项实测并自动缓存档案；`2018–2020b` 与旧版 `.opj` 仍保留兼容兜底）。macOS、Linux 或云端环境加 `--skip-origin` 可导出 300 DPI 离线预览、`_qa_previews` 和 `Source_Data.xlsx`，同时附带 `*_repro_config.json`，带回 Windows 可直接重建 `.opju`。
- **Python（3.10–3.12）**：把依赖装进同一个 Python 3.10+ 环境，`invoke_sciorigin.ps1` 会自动搜索常见 Conda/venv 与 Origin 内置 Python（也可通过 `SCIORIGIN_PYTHON` 锁定）：
  ```powershell
  pip install originpro numpy scipy pandas openpyxl pillow matplotlib
  ```

<a id="agents"></a>

### 多 Agent 安装与运行方式

克隆仓库后，可用 `install_skill.ps1` 装到对应 Agent 目录（先写临时目录并核对 SHA-256 再替换）。也能用 `package_skill_zip.py` 打成独立压缩包：

| Agent 宿主 | 安装 / 接入方式 | 推荐运行入口 |
| :--- | :--- | :--- |
| **Antigravity / Cursor / Codex / OpenCode / Gemini CLI** | `powershell -ExecutionPolicy Bypass -File .\install_skill.ps1 -Scope Both`（同步工作区 `.agents/skills/` 与全局插件） | Windows 用 `invoke_sciorigin.ps1`；非 Windows 用 `python3 <SKILL_DIR>/scripts/run_pipeline.py` |
| **Claude Code** | `.\install_skill.ps1 -Scope Workspace -Target ClaudeCode`（或 `-Scope Global`，装至 `.claude/skills/`） | 同上，先 `validate` 再 `run` |
| **WorkBuddy / CodeBuddy（腾讯）** | `.\install_skill.ps1 -Scope Both -Target WorkBuddy`（或 `-Target CodeBuddy`），或在桌面端直接上传 `.zip` | 支持 `${CODEBUDDY_SKILL_DIR}` 自动定位脚本目录 |
| **Trae（字节）** | `.\install_skill.ps1 -Scope Workspace -Target Trae`（装至 `.trae/skills/`；全部工作区目录一次装齐可传 `-Target AllWorkspace`） | Windows 本地 Origin 直出 |
| **豆包 Agent / Coze（云端/桌面）** | 运行 `python .\package_skill_zip.py` 生成 `dist/origin-sci-pipeline-v9.7.5-skill.zip` 并拖拽上传 | 云端 Linux 加 `--skip-origin` 出离线预览和 `*_repro_config.json`，带回 Windows 生成 `.opju` |

### 常用命令

Windows 下优先走 [`invoke_sciorigin.ps1`](./skills/origin-sci-pipeline/scripts/invoke_sciorigin.ps1)。它会自动切 UTF-8、检查 Python `>= 3.10` 并锁定 `SCIORIGIN_PYTHON`。缺 `originpro` 时直接返回 `ERR_ORIGINPRO_MISSING`（退出码 `2`），不会悄悄退回离线模式。

```powershell
# 1. 不启动 Origin64.exe 静态自检（含中文摘要与一行修复建议）；加 --live 可 5 秒实测本机 6 项核心能力并缓存档案
powershell -ExecutionPolicy Bypass -File .\skills\origin-sci-pipeline\scripts\invoke_sciorigin.ps1 doctor
powershell -ExecutionPolicy Bypass -File .\skills\origin-sci-pipeline\scripts\invoke_sciorigin.ps1 doctor --live --report .\origin_compat_report.json
powershell -ExecutionPolicy Bypass -File .\skills\origin-sci-pipeline\scripts\invoke_sciorigin.ps1 list-modes

# 2. 推荐黄金路径（适合 WorkBuddy / DeepSeek / DSH 等文本 Agent）：一键读取 CSV/Excel 直接起草可运行的 UTF-8 配置
powershell -ExecutionPolicy Bypass -File .\skills\origin-sci-pipeline\scripts\invoke_sciorigin.ps1 propose ".\processed_curves.csv" -o .\csv_task.json
# 或只读查看表头与配图建议（兼容旧命令），以及查看旧 .opju 的工作表与图页
powershell -ExecutionPolicy Bypass -File .\skills\origin-sci-pipeline\scripts\invoke_sciorigin.ps1 inspect ".\processed_curves.csv" --suggest
powershell -ExecutionPolicy Bypass -File .\skills\origin-sci-pipeline\scripts\invoke_sciorigin.ps1 inspect-opju "D:\Projects\Figure1.opju"

# 3. 从课题组旧模板或旧工程里提取字体、边距、绘图区占比和线框比
powershell -ExecutionPolicy Bypass -File .\skills\origin-sci-pipeline\scripts\invoke_sciorigin.ps1 extract-style ".\MyStyle.otpu" -o .\style_preset.json --paper-style-out .\paper_style.json

# 4. 扫描目录里的旧 .opju，自动分出哪些能局部更新、哪些该留给人工处理
powershell -ExecutionPolicy Bypass -File .\skills\origin-sci-pipeline\scripts\invoke_sciorigin.ps1 audit-opju "D:\Projects" --strict

# 5. 生成 UTF-8 无 BOM 配置模板（用 -o 避开 PowerShell 5.1 重定向写出的 UTF-16 BOM）并提前校验
powershell -ExecutionPolicy Bypass -File .\skills\origin-sci-pipeline\scripts\invoke_sciorigin.ps1 init-template compose_figure -o .\compose_config.json
powershell -ExecutionPolicy Bypass -File .\skills\origin-sci-pipeline\scripts\invoke_sciorigin.ps1 validate .\csv_task.json --journal-spec nature_single_89mm --paper-style .\paper_style.json

# 6. 正式出图（相对路径按配置文件所在目录解析；默认开启 --auto-heal 2 自动修排版，无 Origin 时加 --skip-origin）
powershell -ExecutionPolicy Bypass -File .\skills\origin-sci-pipeline\scripts\invoke_sciorigin.ps1 run .\csv_task.json --journal-spec nature_single_89mm --paper-style .\paper_style.json

# 7. 多图共享一次 Origin 会话批量出图，或先放暂存区抽查再替换/还原
powershell -ExecutionPolicy Bypass -File .\skills\origin-sci-pipeline\scripts\invoke_sciorigin.ps1 run-batch --manifest .\batch_manifest.json --continue-on-error
powershell -ExecutionPolicy Bypass -File .\skills\origin-sci-pipeline\scripts\invoke_sciorigin.ps1 run .\batch_task.json --stage --batch-id r1
powershell -ExecutionPolicy Bypass -File .\skills\origin-sci-pipeline\scripts\invoke_sciorigin.ps1 deploy .\out_batch --batch-id r1
powershell -ExecutionPolicy Bypass -File .\skills\origin-sci-pipeline\scripts\invoke_sciorigin.ps1 rollback .\out_batch --batch-id r1

# 8. 组图手调后的无损再导出、跨工程严格 1:1 布局同步（支持 --panel-map）与 LayoutPage PPT 导出（v9.7.0 / v9.7.3）
powershell -ExecutionPolicy Bypass -File .\skills\origin-sci-pipeline\scripts\invoke_sciorigin.ps1 export-compose .\Figure1_Composite.opju -o .\Figure1_Composite.tif --dpi 300
powershell -ExecutionPolicy Bypass -File .\skills\origin-sci-pipeline\scripts\invoke_sciorigin.ps1 sync-layout --from .\FigA_Tuned.opju --to .\FigB_Composite.opju -o .\FigB_Synced.opju --panel-map "Panel_B=Panel_B,Panel_C=Panel_A" --export-tif .\FigB_Synced.tif
powershell -ExecutionPolicy Bypass -File .\skills\origin-sci-pipeline\scripts\invoke_sciorigin.ps1 export-ppt .\Figure1_Composite.opju -o .\Talk.pptx --prefer-layout --insert-into .\Deck.pptx --slide 3 --ppt-mode image_300dpi

# 9. Origin 模板库 / UFF 卫生审计、防污染一键清理与三态回滚（v9.7.1，零 COM 只读预览，默认保护个人原生模板）
powershell -ExecutionPolicy Bypass -File .\skills\origin-sci-pipeline\scripts\invoke_sciorigin.ps1 doctor --uff-audit
powershell -ExecutionPolicy Bypass -File .\skills\origin-sci-pipeline\scripts\invoke_sciorigin.ps1 uff-clean --dry-run --prune-stray-exports
powershell -ExecutionPolicy Bypass -File .\skills\origin-sci-pipeline\scripts\invoke_sciorigin.ps1 uff-clean --apply --prune-stray-exports
powershell -ExecutionPolicy Bypass -File .\skills\origin-sci-pipeline\scripts\invoke_sciorigin.ps1 uff-rollback --backup-id <BACKUP_ID> --apply
```

### 最小配置示例

**普通 CSV 画图（直接绑表头列名，不加载多余学科包）：**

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

**跨 OPJU 拼图（`compose_figure`，拼完后每个子图仍可双击修改）：**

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

<a id="prompts"></a>

## 开箱 Prompt 模板（发给 AI 直接套用）

> **给已安装本技能的 AI Agent 与使用者**：执行对应任务时，请直接遵循下方对应场景的 Prompt 规则、命令顺序与自检闭环（不要跳步、不要私自绕过护栏）；使用者只需把 `[...]` 替换为本地路径或需求，复制发给 AI 即可。

### 1. 新数据从零画图（`CSV / XLSX` · `propose` / `extract-style`）

```text
请使用 origin-sci-pipeline 从我的实验数据表直接生成出版级可编辑 Origin 工程（.opju）与高分辨率印刷图。
- 数据文件：[CSV / XLSX 路径及 X/Y/误差列/分组说明]
- 风格参考：[可选：课题组 .otpu/.oth/.opju 路径，或填 style_preset 如 style_arial_clean / style_electrochem]
- 期刊栏宽：[如 nature_single_89mm / nature_double_183mm / acs_single_3.25in / presentation_4_3]
- 输出目录：[新输出目录]

先用 doctor 确认环境（首次）并用 propose <数据文件> -o task.json 探查数据结构，列出「出图方案清单」（图型、X/Y 与误差列配对、单位与轴尺度、配色字体、画幅栏宽）后再微调 task.json 并出图，严格遵守以下 5 条规则：
1. 忠实数据、零私改原值：直接读取原始表头，不修改原始数值、不擅自强切对数轴、不把 *_SD / *_SE / 误差列误画成独立曲线；不脑补数据中不存在的峰位、显著性星号或结论标注。
2. 风格复用、比例与线宽一致：若提供了课题组模板或旧工程，先跑 extract-style 导出 style_preset.json / paper_style.json 复刻 plot_area_ratio、margins_pct 与 stroke_ratios；无模板时按选定 style_preset 与 journal_spec 统一字体、字号和线宽，不加载无关学科包。
3. 轴型准确、排版清爽不挤：数值轴显式使用 axis_kind="quantitative"（避免误用 categorical 导致刻度倾斜），同类文字保持水平对齐；设 export.crop="page"（或 tight_in_page + trim_pad_px=24）并开启 fixed_layer_scale=true、lock_legend_pt=true，防止窄图或图例自动缩字。
4. 防误覆盖、先校后跑：目标目录必须为新目录或安全路径，严禁未经授权使用 --overwrite 覆盖手改过的旧文件；先跑 validate task.json，全部字段校验通过后再跑 run task.json --auto-heal 2。
5. 视觉自检、真机核验交付：逐项检查 _qa_previews/*_preview.jpg 与 quality_audit.json 中的 visual_report（纯文本模型读 visual_report.spatial_digest），确认无图例遮挡、文字重叠/越框、刻度拥挤；不符则改 task.json 重跑（最多 2–3 轮），仅在 execution_mode=="origin_native" 且核验通过后交付最终 .opju、300/600 DPI TIFF/PDF 与 Source_Data.xlsx。
```

### 2. 严格 1:1 复刻参考图（看图画同款）

```text
请使用 origin-sci-pipeline 严格 1:1 复刻我提供的参考图。
- 参考图：[参考图路径]
- 数据文件：[数据文件路径及各曲线/分组对应关系]
- 输出目录：[新输出目录]

先读参考图并列出「可见元素清单」（图型、轴范围与刻度、配色、文字内容、排版比例），再写 task.json 并出图，严格遵守以下 5 条规则：
1. 零脑补、禁私加标注：只画参考图里实际可见的元素。原图没有的文字标注、峰位/晶面、辅助虚线、箭头、标题、(a)/(b) 编号、图例框一律不加，并删掉模板自带的示例标注。
2. 元素贴合、绝不悬空：柱图、标准棒图/PDF 卡片、阴影填充和上下拼接子图必须紧贴基线或坐标轴——显式锁死坐标轴 limits（避免自动留白把基线抬空），多面板无缝拼接设 gap_mm=0 并共享坐标轴，避免使用会悬空留缝的默认悬浮带。
3. 文本端正、统一对齐：数值轴强制 axis_kind="quantitative"（禁止误用 categorical 导致刻度倾斜）；图内文字除纵轴标题外默认 0° 水平，同类标签对齐同一基线或同一垂直列；不加斜向引线箭头，并留出足够间距避免自动避让把文字推歪。
4. 字号与画幅物理一致：按参考图宽高比锁定 journal_spec 或 width_mm/height_mm，设 export.crop="page"；在 style_overrides 中显式写全 font_family、font_weight 及 axis_title_pt / tick_label_pt / legend_pt / callout_pt（callout_pt 不小于图内最大标注字号），并开启 fixed_layer_scale=true 和 lock_legend_pt=true，防止窄子图或图例自动缩字。
5. 图对图自检闭环：先 validate 再 run，将生成的 _qa_previews/*_preview.jpg 与参考图逐项核对（①元素是否贴底不悬空 ②文字是否横平竖直对齐 ③有无私加多余标注 ④字号与线宽比例是否一致）。任一项不符直接改 task.json 重跑（最多 2–3 轮），核验一致后再交付最终 .opju 与高分辨率图。
```

### 3. 旧工程先查再改（`audit-opju` · `update_existing` / D1–D6 局部精修）

```text
请使用 origin-sci-pipeline 安全检查并修改我现有的 Origin 工程（.opju / .opj）。
- 原工程路径：[.opju / .opj 路径；若读取当前已保存的 Origin 窗口请注明]
- 修改目标：[路径 A：换新数据（附 CSV/XLSX 路径及目标 Book/Sheet/列映射）；或路径 B：局部改曲线/实色柱/图例/双Y双X轴样式，或跨图抄样式]
- 输出目录 / 工作区：[新输出目录或 --workspace 隔离目录]

先做只读体检并列出「工程状态与改动方案清单」，明确走「换数据（update_existing）」还是「局部精修（D1–D6 工作区）」后再动手，严格遵守以下 5 条规则：
1. 先扫再分流、禁盲目重画：先跑 audit-opju <原工程或目录>（并视情况跑 inspect-opju）确认 5 类状态（native_clean / manual_preserve / surgical_update / safe_redraw / open_error）。命中 manual_preserve 或 open_error 时立即停手汇报，严禁私自推倒重画或覆盖原工程。
2. 副本优先、原文件零破坏：所有修改一律在新输出目录或 --workspace 隔离副本执行，源 .opju 全程只读；读取当前打开窗口必须用 inspect-project --from-active-origin（未保存先提示保存）。换数据默认保持 writeback.enabled=false，未经我明确确认并校验 expected_sha256 绝不回写原文件。
3. 换数据护栏、守住公式与锁：换数据走 init-template update_existing --from <旧.opju> --data <新表> -o task.json，锁定 formula_policy="protect" 与 recalc.policy="auto_only" 自动避开公式列与锁定列；默认 rescale="preserve" 与 clipping="warn"（开启回写须切 clipping="error"），若新数据越界先报告是否改用 fit_affected，不静默截断。
4. 局部精修走规划与预期校验（D1–D6）：改曲线颜色/线宽/线型、实色柱填充/边框、图例位置/字号、主副轴（XB/YL/YR/XT）范围与标题，或跨图抄样式（--copy-from-ref）时，严格按 inspect-project → preview-graph → plan-edit（绑定 --base-revision 与 expected 值）→ apply-edit 执行；纯黑颜色用 #010101 不用 #000000，遇渐变柱（ERR_PLOT_GRADIENT_FILL）等边界报错直接停手汇报。
5. 重开复验与可回退交付：改完必须核对磁盘重开后的结构 diff、公式/锁完整性和前后高亮预览图（或 _qa_previews）；任一项不符立即用 undo-edit 切回上一版本，确认原工程 SHA-256 未变且 execution_mode=="origin_native" 后再交付新 .opju 与高分辨率图。
```

### 4. 模板套用、跨 OPJU 组图与 PPT 导出（`render_template` · `compose_figure` · 手调回环）

```text
请使用 origin-sci-pipeline 套用我的 Origin 模板或将多个工程/图片拼成出版级组合图。
- 模板或子图来源：[.otpu / .oth 模板路径；或各源 .opju（含 Graph 名称/索引）及图片路径]
- 数据文件（套模板时填写）：[CSV / XLSX 路径及列映射；纯跨 OPJU 组图可留空]
- 版面与汇报要求：[如 nature_double_183mm、2×2/3×3 网格、Times New Roman (a)–(d) 或 Arial A–D、是否导出 PPT]
- 输出目录：[新输出目录]

先只读探查本地模板或源 .opju 的图页结构（list-templates / inspect / inspect-opju），列出「子图槽位、尺寸与对齐清单」后再生成配置并执行，严格遵守以下 5 条规则：
1. 只读复用、禁污染模板库：套模板走 init-template render_template --from <模板/主题> --data <数据> -o task.json，保持 preserve_template_style=true 与 verify_reopen=true；组图先把源 .opju 复制到临时沙箱再拼进原生 LayoutPage，源工程零修改，严禁运行 template_saveas 或 changeUFF 污染 Origin UFF。
2. 保持活链、默认无 EMF 合图：compose_figure 中每个 .opju 子图保持原生实时链接（双击可编辑），export.layout_backend 保持 "auto"（走 EMF-Free 直出光栅合图，规避 Origin LayoutPage EMF 回放造成的斜线纹、图例漂移与 X 轴下移）。
3. 画框等高、编号与物理尺寸锁死：按目标期刊锁定 journal_spec 与 canvas（width_mm / height_mm / margin_mm / gap_mm），异构子图开启 layout.align_mode="plot_frame" 对齐坐标轴框高与列左框；统一 panel_tags 字体、字号与编号样式，不混用两套字形。
4. 手调回环、一次精修跨图同步：若我在 Origin GUI 中手调了组图版面，先用 export-compose <手调.opju> -o <成图.tif> --dpi 300 只读 1:1 无损再导出；需将同套版式复制到另一组图时，用 sync-layout --from <标杆.opju> --to <目标.opju> -o <新.opju> --export-tif auto（子图名不一致时传 --panel-map）。
5. 审图闭环与 PPT 直出：先 validate 再 run，核验 _qa_previews 与导出 TIFF/PDF 的物理宽度、300/600 DPI、24-bit RGB LZW 及画框对齐无遮挡；需要做组会/答辩 PPT 时，用 export-ppt <成图.opju> -o <slides.pptx> --prefer-layout（默认 origin_ole 双击可改，或 --ppt-mode image_300dpi，支持 --insert-into <模板.pptx> --slide <N>）。
```

### 5. 批量出图先抽查与整篇一致性审计（`run-batch` · `--stage` · `deploy` / `rollback` · `audit-paper`）

```text
请使用 origin-sci-pipeline 对这批数据/配置执行批量出图，并严格遵守“先抽查、再替换、可回滚、整篇终审”流程。
- 批量输入：[数据目录、多个 task.json 路径或 batch_manifest.json 路径]
- 统一规范：[journal_spec 及可选 paper_style.json / paper_manifest.json 路径]
- 交付目录与批次号：[目标 output_dir 与 batch_id，如 r1]

先汇总「全批任务与样式单源清单」，全部过 validate 后先抽跑 3 张代表样图进暂存区，严禁未经抽查直接覆盖正式目录，严格遵守以下 5 条规则：
1. 样式单源、全量先校验：整批共用同一份 journal_spec 与 paper_style.json（若有课题组模板先跑 extract-style --paper-style-out paper_style.json）；所有配置先跑 validate，确认列名、路径与样式字段零报错后再启动 Origin 会话。
2. 共享会话暂存、零触碰正式目录：先抽选 3 张代表图或用 run-batch --manifest <manifest.json> --stage --batch-id <r1> --continue-on-error 在单次共享 Origin 会话中输出到 _staging/<batch_id>/，正式交付目录全程不动。
3. 1:1 差异抽查、遇保护拦停即汇报：逐张检查暂存区 _qa_previews/*_preview.jpg、_diff_1to1.jpg 与 visual_report（纯文本模型读 spatial_digest）；若正式目录含手改旧文件触发 ERR_TARGET_EXISTS_PROTECTED，立即停手汇报由我决策，严禁擅自加 --overwrite。
4. 确认后原子发布、异常秒级回滚：仅在我或抽查确认暂存区全部达标后，才运行 deploy <output_dir> --batch-id <r1> 原子替换正式目录（自动留存 _backups/<batch_id>/）；发现任何异常立即运行 rollback <output_dir> --batch-id <r1> 无损还原。
5. 整篇论文终审闭环：全部图正式交付后，更新 paper_manifest.json 并运行只读 audit-paper paper_manifest.json，核查全篇栏宽、字号、线宽、同一样品跨图颜色/线型/标记一致性及数据 SHA-256 哈希，输出审定摘要后收尾。
```

---

<a id="capabilities"></a>

## 核心能力（v9.7.0）

<p align="center">
  <img src="assets/compose_and_style.svg" alt="OriginSci v9.4 五层样式覆盖顺序与跨 OPJU 原生拼图流程" width="100%" />
</p>

### 1. 三种常见画图方式与防误覆盖

- **新数据从零画**：直接读 `CSV / XLSX`，普通表格不加载 6 个学科包。课题组有现成风格时，先跑 `extract-style` 导出 JSON。它会把旧模板的 `plot_area_ratio`、`margins_pct` 和 `stroke_ratios` 一并抄过来。
- **旧工程先查再改**：先跑 `audit-opju` 扫描目录里的 `.opju`。脚本会按状态分成 `native_clean`、`manual_preserve`、`surgical_update`、`safe_redraw` 和 `open_error` 五类。确认可更新后，再用 `update_existing` 在副本里换数据，自动避开带公式和带锁的列。
- **套模板与跨工程拼图**：`render_template` 复用 `.otpu` / `.oth`。`compose_figure` 会先把源 `.opju` 复制到临时目录，再用 `doc -a` 拼进原生 `LayoutPage`。源工程全程不改一个字节，合成后的子图依然是实时链接（`oc_type_id == 18`）。v9.7.0 起，实机 COM 导出默认启用 **EMF-Free 直出光栅合图**（`export.layout_backend: "auto"`，避开 Origin 2024 `LayoutPage` EMF 回放造成的斜线纹填充、图例漂移与 X 轴下移），并新增 **画框等高与列对齐求解**（`layout.align_mode: "plot_frame"`，自动对齐异构子图坐标轴框高与列左框）、`fixed_layer_scale` / `lock_legend_pt` / `legend_grid_align` / `baseline_ref` 多基线分峰、`--clean-delivery` 纯净交付，以及手调 `.opju` 后的 **`export-compose` 只读 1:1 再导出**与 **`sync-layout` 跨工程布局同步**。
- **防覆盖与批量抽查**：[`origin_project_io.py`](./skills/origin-sci-pipeline/scripts/origin_project_io.py) 用文件 `SHA-256` 和系统文件锁管交付目录。新目录或未被人工改过的目录直接输出；一旦检测到文件被手改过，立刻报 `ERR_TARGET_EXISTS_PROTECTED` 拦停。批量出图建议先用 `run --stage --batch-id` 抽跑 3 张样图。核对 `_diff_1to1.jpg` 没问题再 `deploy` 替换，不满意可用 `rollback` 从 `_backups` 还原。

### 2. 样式优先级、自动排版与整篇论文一致性审计

- **五层样式顺序覆盖**：[`origin_theme.py`](./skills/origin-sci-pipeline/scripts/origin_theme.py) 按 `UNIFIED_SPEC < preset < paper_style < journal_spec < style_overrides` 顺序合并样式，并在输出里记下每个字段来自哪一层（`_provenance`），排查字号或颜色来源不用翻代码。
- **自动避让图例与原生原语**：[`layout_solver.py`](./skills/origin-sci-pipeline/scripts/layout_solver.py) 按曲线实际分布给图例挑最空的角落，四个角都挤时自动切到顶部横排（`interior_top`）。多面板共享边按整数逻辑单位对齐，OriginPro 2024 已实测通过两步原生数据标签、XPS 半透明面积填充指峰、原生单层 3D 饼图和 EIS 等效电路矢量宏。
- **整篇论文一致性审计（`audit-paper`）**：把整篇论文的多张图登记到 `paper_manifest.json` 后，不用启动 Origin、也不会修改任何工程，直接运行：
  ```powershell
  python -B skills/origin-sci-pipeline/scripts/run_pipeline.py audit-paper paper_manifest.json
  ```
  脚本会集中核对期刊栏宽、字体字号、线宽、共享样品的颜色/线型/标记，以及配置和数据文件的 `SHA-256`，把来源漂移、重名歧义和对应图号写成结构化 JSON。配置来源需声明数据哈希；二进制 `.opju` 需提供同哈希绑定的只读页面快照，这一步不能替代 Origin 原生重开核验。样板复现同样走 `run --stage --batch-id` → `deploy` / `rollback`，手改目标照常受保护。

### 3. 智能起草（`propose`）、空间摘要（`spatial_digest`）、自动审图与同会话自愈

- **一键起草可运行配置（`propose` 黄金路径）**：面对真实仪器导出的宽表或带误差列数据，直接跑 `propose table.csv -o task.json`（完全兼容 `inspect table.csv --suggest` 与 MCP `inspect_data(suggest=True)`）。它会自动配对 `*_SD` / `*_SE` / `误差` 等误差列、识别单位冲突时拆成双 Y 轴或双面板、按中英文关键词匹配 13 套学科预设、在点数密集时改用纯线并给长分类名加旋转，并把每条推断透明写进 `assumptions` 和 `alternatives`，不改原始数据、也不擅自强切对数轴。WorkBuddy、DSH、DeepSeek 等纯文本/国内模型只要走 `doctor` → `propose data.csv -o task.json` → `run task.json` 三步就能直接出图。
- **同会话草稿自愈（`--auto-heal 2`）**：`run task.json --auto-heal 2` 会在同一次 Origin 会话里先导出 120 DPI PNG 草稿跑视觉检查，发现排版缺陷后最多自动试改 2 轮白名单补丁，收敛后再一次性保存 `.opju` 和最终印刷文件。配置文件里的 `auto_heal` 可被命令行参数覆盖，默认 `2`，填 `0` 跳过草稿。该机制仅作用于声明式语法及其别名，扩展脚本、存量工程更新和模板工作流不重放；离线模式只检查 Matplotlib 预览。MCP 客户端对应 `render_plot(auto_heal=2)`。
- **五维评分卡、`spatial_digest` 盲看摘要与硬阻断**：每次导出后自动跑 `audit_rendered_deliverables`，结果写入 `quality_audit.json` 的 `visual_report`（含 `layout`、`legend`、`typography`、`data_utilization`、`palette` 五项分值、**12 行以内的纯文本 `spatial_digest` 空间摘要**和前三条修复建议）。`spatial_digest` 直接汇报画框占比、四边留白、图例落点与最空角落、刻度拥挤比和可直接粘贴的 JSON 补丁，纯文本模型不用看图也能精准微调排版。各项满分 100，每个视觉错误扣 40、警告扣 15、最低 0，总分取均值。
  - **硬阻断项**：透明或带框图例遮挡曲线（`ERR_VISUAL_LEGEND_COLLISION`）、文字内框重叠超过 20%（`ERR_VISUAL_TEXT_OVERLAP`）、文字越框（`ERR_VISUAL_TEXT_OVERFLOW`）、画框占比过小（`ERR_VISUAL_PLOT_AREA_TOO_SMALL`）以及严重刻度重叠（`ERR_VISUAL_TICK_OVERLAP`）。
  - **提醒与人工复核项**：白底对比度低于 `1.8` 或同面板系列色距 $\Delta E_{76} < 12$ 时给配色提醒；刻度按物理尺寸估算会拥挤时给排版提醒；数据跨度不足轴范围 20%，或正值在线性轴上跨三个数量级时，只建议人工复核轴范围或尺度，绝不擅自改数据或轴刻度。
  - **只进不退保护**：`auto_heal_history` 记录每轮试改，依次比较视觉阻断数、警告数和总分。只有严格变好才采纳，持平或变差立即回退，再尝试下一条可用建议。最终交付文件会重新审计；`export.trim_pad_px: 24` 用于给 `tight_in_page` 留出均匀白边。评分只反映已检查的视觉证据，交稿前仍需核对交付状态、科学审计和最终预览。
- **批量共享会话出图（`run-batch`）**：`run-batch cfg1.json cfg2.json` 或 `run-batch --manifest batch.json` 会复用单次 Origin 会话连续画完多张图，省掉每张图重复冷启动的耗时。支持 `--continue-on-error` 与 `--stage --batch-id`，汇总返回每张图的 `visual_report` 和会话复用统计。
- **可选外挂 VLM 视觉审图（`--visual-critic`）**：默认完全关闭，零外网调用。需要多模态复核时，支持一行预设开启 `doubao`、`qwen`、`glm`、`gemini`、`openai_compat` 或本地 `cmd:<脚本>`（端点、模型与 API 密钥只从环境变量读取，日志与审计自动脱敏），只发送压缩 JPEG 预览与 `visual_report`。返回补丁同样走白名单过滤和非退化回退保护。
- **受控底层微调、PPT 嵌入式 OLE 与局部编辑**：需要直接改 Origin 底层属性时，加 `--allow-origin-extension` 由 [`origin_extension.py`](./skills/origin-sci-pipeline/scripts/origin_extension.py) 校验文件 SHA-256、限制 17 项 LabTalk 白名单或在 `python -I -S` 隔离进程中生成补丁。汇报与答辩场景可直接跑 `export-ppt <file.opju> -o <slides.pptx>`（或 MCP `export_ppt`），将原生图页以双击可编辑的 `Origin95.Graph` OLE 对象嵌入 PowerPoint 幻灯片。后台 COM 会话自带 Win32 归属进程模态弹窗守护，避免授权或提示框无限卡死且不触碰已有 Origin 窗口。想在已有 `.opju` 或当前打开的 Origin 窗口上做局部精修，可用 [`origin_edit_engine.py`](./skills/origin-sci-pipeline/scripts/origin_edit_engine.py) 工作区（D1–D6）或可选 MCP 适配器（详见[局部编辑与 MCP](#edit-workspace)）。

### 4. 内置模式与模块分层

原始 v9.4.0 安装包提供 44 种模式，当前源码新增 8 种（含原生能带与 Band+PDOS `band_structure`），可运行 `list-modes` 核对本机支持的图型。

- **模式入口**：`35` 种通用语法模式 + `63` 条简写别名 = `98` 个语法路由键；加上 `17` 种原生工作流与领域分析模式，共 `52` 种规范模式、 `115` 个 CLI `mode` 入口（如 `band`、`km`、`volcano`、`radar` 可直接传给 `init-template`、`validate` 和 `run`）。
- **4 层无环代码结构**：底层拆出零学科表格底座 [`tabular_core.py`](./skills/origin-sci-pipeline/scripts/tabular_core.py)、排版求解器 [`layout_solver.py`](./skills/origin-sci-pipeline/scripts/layout_solver.py)、工程读写层 [`origin_project_io.py`](./skills/origin-sci-pipeline/scripts/origin_project_io.py)、受控扩展层 [`origin_extension.py`](./skills/origin-sci-pipeline/scripts/origin_extension.py)，以及 [`native_workflows.py`](./skills/origin-sci-pipeline/scripts/native_workflows.py) / [`domain_workflows.py`](./skills/origin-sci-pipeline/scripts/domain_workflows.py) 编排层。跑 `doctor`、`validate`、`compose_figure`、`render_template` 和 `update_existing` 时，6 个学科包完全不加载。

---

<a id="discipline-styles"></a>

## 按学科选预设

在配置里填 `"style_preset": "style_electrochem"` 即可换用电化学配色、字体和线宽。图型由 `mode` 决定，例如双横轴光谱用 `dual_x_optical_spectrum`。运行 `list-modes` 可查看全部 `style_presets`。

下图由 OriginPro 2024 用合成数据绘制，点开图片可放大查看。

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

在仓库根目录用装有项目依赖的 Python 3.10+ 运行 [示例脚本](./examples/discipline_gallery.py)，每次传一个新目录。第一条命令只生成并校验 13 份配置，第二条需要 Windows、OriginPro 和 `originpro`，会导出两份可编辑工程和 TIFF：

```powershell
python -B examples/discipline_gallery.py --out ./demo_configs
python -B examples/discipline_gallery.py --out ./demo_native --only electrochem geoscience --render
```

去掉 `--only electrochem geoscience` 可生成全部 13 张图。渲染完成后，用下面命令核对示例配置和 README 预览是否一致：

```powershell
python -B examples/discipline_gallery.py --out ./demo_native --only electrochem geoscience --check-previews
```

---

<a id="gallery"></a>

## 实机出图样例（13 组展示拼版，共 101 幅子图）

下面 13 组样图全部由无头 OriginPro 2024 用合成数据渲染。按字体分成两组：**Times New Roman（加粗小写 `(a), (b), ...`，拼版 1–5、8–9）** 和 **Arial（加粗大写 `A, B, ...`，拼版 6–7、10–13）**。

其中 12 组由 `compose_figure` 在 Origin `LayoutPage` 里按画框四边对齐拼合（`margin = 1.2 mm`、`gap = 1.6 / 2.0 mm`；展示图采用子图高分辨率栅格拼版以控制仓库体积，各子图设 `build_opju: true` 即可输出曲线级可双击编辑的原生 `.opju`）。另有 1 组为 `model_sensitivity` 2×2 原生共享图例审计拼版。拼版 8–11 共 36 幅子图（含 4D 曲面与 L 型联动等 7 个新增图型），由 OpenCode（`opencode-go/deepseek-v4.1-flash`）通过 OriginSci MCP（`v0.2.0`）直接调 `validate_plot_config` 和 `render_plot` 生成；拼版 12–13 共 18 幅为面向 CS / LLM / 系统与算法的现代无衬线极简风示范（开放 L 轴 + 淡灰虚线网格 + 无粗黑边现代柱 + 5 随机种子合成 Student-*t* 95% CI 阴影带 + 增益阴影 ROC + 雷达真半透明面）。全部通过视觉检查。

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
| [拼版 10 · AI4S 开放 L 轴、流场与归因](#plate-10) | Arial Bold · A–I | `3×3` · `183.0 × 137.4` | PDE 矢量流场、4D Pareto 气泡、强扩展残差、多晶型混淆矩阵、PR 增益阴影曲线、SHAP 棒棒糖、消融森林图、半透明雷达、无边堆叠柱 |
| [拼版 11 · 生医与气候开放 L 轴合集](#plate-11) | Arial Bold · A–I | `3×3` · `183.0 × 130.9` | 三臂生存曲线+风险表、4PL IC<sub>50</sub>、单细胞小提琴、显著性柱点、基因火山图、Bland-Altman、三道 CTD 剖面、季风极坐标、SSP 温升置信带 |
| [拼版 12 · CS / LLM 顶会现代无衬线风](#plate-12) | Arial Bold · A–I | `3×3` · `183.0 × 141.7` | LLM 预训练损失带、Scaling Law 拟合、多基准无边分组柱、增益阴影 ROC、层级 CKA 热图、超参 2D 等高面、推理延迟小提琴、量化哑铃、六维能力雷达 |
| [拼版 13 · 系统、强化学习与算法现代风](#plate-13) | Arial Bold · A–I | `3×3` · `183.0 × 143.2` | 吞吐–P99 膝点插图、分布式 100% 无边堆叠柱、多算法 RL 置信带、ANN 4D Pareto 气泡、编译优化森林图、嵌入 L 型 KDE、跨 GPU 箱线抖动、RPC 断轴长尾、层激活山脊 |
| [专题示范 · 原生能带与耦合 PDOS](#demo-band-pdos) | Arial · `1×2` 联动 | `1×2` · `183.0 × 96.0` | `band_structure` 非均匀 `Γ–X–W–K\|U–L–Γ` 刻度、`K\|U` 断线、自旋极化、`E_g = 1.52 eV` 直接带隙与共享能量轴轨道 PDOS |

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
  <sub><strong>第 1 行</strong>：(a) 单系列渐变柱状图 + SD 与数值标注 · (b) 原始值堆积柱 · (c) 100% 归一化堆积柱<br/><strong>第 2 行</strong>：(d) 箱线图与对称抖动散点（Okabe-Ito） · (e) 线性回归与 95% 置信带 · (f) 双 Y 轴堆积柱与趋势线<br/><strong>第 3 行</strong>：(g) Pearson 相关性矩阵热力图 · (h) ANOVA / Tukey 柱点显著性 · (i) 药理 4PL IC<sub>50</sub> 剂量响应</sub>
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

#### 拼版 10 · AI4S 开放 L 轴、流场与多维归因（现代无衬线精修版）
<sub>画框对齐 <code>3×3</code> 网格 · <code>183.0 × 137.4 mm</code> · Arial Bold <code>A–I</code>（开放 L 轴 + 淡灰虚线网格 + 无粗黑边现代堆叠柱）</sub>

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

<a id="plate-12"></a>

#### 拼版 12 · CS / LLM / 深度学习现代顶会风（NeurIPS / ICLR 审美 · OriginPro 2024 实机渲染）
<sub>画框对齐 <code>3×3</code> 网格 · <code>183.0 × 141.7 mm</code> · Arial Bold <code>A–I</code>（开放 L 轴 + 淡灰虚线网格 + 无粗黑边现代扁平柱 + 95% CI 与增益阴影；展示版为单图栅格拼版以控制仓库体积，各子图设 <code>build_opju: true</code> 即可输出曲线级可编辑 `.opju`）</sub>

<p align="center">
  <img src="assets/gallery/composite_arial_cs_neurips.jpg" alt="Arial modern NeurIPS/ICLR CS and LLM 9-panel composite plate A-I" width="96%" />
</p>
<p align="center">
  <sub><strong>第 1 行</strong>：A. LLM 预训练收敛曲线与 95% CI 带（<code>chart_grammar</code>） · B. Scaling Law 对数计算量线性拟合与 95% CI（<code>xy_fit_and_band</code>） · C. 多基准无边现代分组柱（<code>bar_grouped_gradient</code>）<br/><strong>第 2 行</strong>：D. 幻觉检测 ROC + 增益阴影与最优阈值（<code>roc_pr_curve</code>） · E. 层级 CKA 表征相似度热图（<code>matrix_heatmap</code>） · F. 超参数 2D 灵敏度等高面（<code>contour_pseudocolor_2d</code>）<br/><strong>第 3 行</strong>：G. 推理引擎延迟分布小提琴与显著性（<code>stat_violin_raincloud</code>） · H. 量化前后精度变化哑铃图（<code>dumbbell_slope_plot</code>） · I. 大模型六维能力半透明雷达（<code>polar_radar_plot</code>）</sub>
</p>

<a id="plate-13"></a>

#### 拼版 13 · 系统架构、强化学习与算法现代顶会风（OSDI / SIGCOMM / ICML 审美 · OriginPro 2024 实机渲染）
<sub>画框对齐 <code>3×3</code> 网格 · <code>183.0 × 143.2 mm</code> · Arial Bold <code>A–I</code>（开放 L 轴 + 淡灰虚线网格 + 无粗黑边 100% 堆叠柱 + 膝点插图与 L 型 KDE；各子图设 <code>build_opju: true</code> 即可输出曲线级可编辑 `.opju`）</sub>

<p align="center">
  <img src="assets/gallery/composite_arial_cs_systems.jpg" alt="Arial modern OSDI/SIGCOMM systems, RL and algorithms 9-panel composite plate A-I" width="96%" />
</p>
<p align="center">
  <sub><strong>第 1 行</strong>：A. 推理吞吐–P99 尾延迟膝点与放大插图（<code>curve_with_inset</code>） · B. 分布式训练 100% 无边耗时拆解（<code>bar_stacked_100pct</code>） · C. 多算法 RL 回报与 95% CI 阴影带（<code>chart_grammar</code>）<br/><strong>第 2 行</strong>：D. 向量检索 ANN 4D Pareto 气泡前沿（<code>bubble_4d_scatter</code>） · E. 算子与编译优化加速比森林图（<code>forest_ablation_plot</code>） · F. 语义嵌入空间 L 型联合边缘 KDE（<code>marginal_joint_lshape</code>）<br/><strong>第 3 行</strong>：G. 跨 GPU 解码吞吐箱线抖动分布（<code>stat_distribution</code>） · H. RPC 尾延迟断轴衰减曲线（<code>broken_axis_plot</code>） · I. Transformer 层激活分布山脊图（<code>ridge_joyplot</code>）</sub>
</p>

<a id="demo-band-pdos"></a>

#### 专题示范 · 原生电子能带结构与耦合轨道 PDOS（`band_structure` · OriginPro 2024 实机原生 `.opju` 渲染）
<sub><code>1×2</code> 共享能量轴（<code>width_ratios: [2.05, 1.0]</code> · <code>183.0 × 96.0 mm</code> · Arial · 复现脚本 <a href="./examples/demo_band_structure_pdos.py"><code>examples/demo_band_structure_pdos.py</code></a>）</sub>

<p align="center">
  <img src="assets/gallery/demo_band_structure_pdos.jpg" alt="OriginPro 2024 native band_structure spin-polarized electronic bands with K|U break, direct bandgap Eg = 1.52 eV, and coupled orbital PDOS" width="88%" />
</p>
<p align="center">
  <sub><strong>左面板（能带）</strong>：非均匀高对称 k 路径 <code>Γ–X–W–K|U–L–Γ</code> 与竖向分隔线 · <code>K|U</code> 无连桥路径断点（<code>break_before_rows</code>） · <code>Spin ↑ / ↓</code> 自旋极化分组 · <code>L</code> 点显式 VBM/CBM 与直接带隙 <code>E<sub>g</sub> = 1.52 eV</code> · <code>E − E<sub>F</sub> = 0 eV</code> 费米虚线<br/><strong>右面板（耦合 PDOS）</strong>：与能带共享 <code>E − E<sub>F</sub> (eV)</code> 纵轴 · <code>Total / d / p / s</code> 轨道半透明填充与带隙严格零态密度对齐 · 全部曲线与文本均可直接在 <code>.opju</code> 中双击编辑</sub>
</p>

<details>
<summary><strong>展开：全部 52 种模式索引、6 个可选学科包与 9 种期刊栏宽规格</strong></summary>

### 35 种通用图型语法模式（`chart_grammar`）
- **基础与组合**：`chart_grammar`、`xy_fit_and_band`、`bar_grouped_gradient`、`bar_stacked`、`bar_stacked_100pct`、`dual_y_combo`、`curve_with_inset`、`broken_axis_plot`、`dual_x_optical_spectrum`、`parity_residual_plot`
- **统计与生信/机器学习**：`stat_distribution`、`stat_bar_dot_sig`、`stat_violin_raincloud`、`volcano_plot`、`dose_response_4pl`、`kaplan_meier_plot`、`roc_pr_curve`、`forest_ablation_plot`、`dumbbell_slope_plot`
- **多维 4D、L 型与非笛卡尔**：`surface_4d_colormap`、`marginal_joint_lshape`、`lshape_operando_triple`、`ridge_joyplot`、`bubble_4d_scatter`、`contour_pseudocolor_2d`、`matrix_heatmap`、`vector_quiver_field`、`ternary_diagram`、`polar_radar_plot`（含别名 `polar_plot` / `radar_plot`）、`multi_track_profile`
- **谱学、凝聚态与物理化学**：`band_structure`（含别名 `band` / `bands` / `band_dos` / `band_pdos`，支持原生非均匀高对称 k 点刻度、自旋极化、`X|U` 断线、显式带隙与耦合右置 PDOS）、`bode_dual_panel`、`electrochem_kinetics`（含子类型 `pulse_align` / `galvanostatic_dqdv` / `ragone`）、`free_energy_diagram`、`nmr_spectrum`

### 17 种原生工程与领域分析模式
- **零学科包原生工作流（3 种）**：`render_template`（模板/主题复用）、`update_existing`（副本优先工程更新）、`compose_figure`（跨 OPJU 原生 `LayoutPage` 组图）
- **可选仪器表征与电化学管线（14 种）**：`raw_preview`、`deconvolve`、`batch_deconvolve`、`replot_deconv`、`model_sensitivity`、`waterfall`、`xy_trend`、`nyquist`、`neware_galvanostatic`、`bet_porosity`、`conductivity`、`particle_size`、`epr_spectrum`、`composite_figure`

### 6 个按需懒加载学科包（`list-packs`）
`materials_electrochem` · `biomed_omics` · `chem_catalysis` · `physics_optics_mech` · `geo_env` · `ml_ai4s`

### 9 种顶刊物理版面规格（[`journal_specs.json`](./skills/origin-sci-pipeline/presets/journal_specs.json)）

> 注：画廊与组图示例按字体成对规范渲染——**Times New Roman 配加粗小写括号 `(a), (b), (c)`**，**Arial 配加粗大写 `A, B, C`**；下表为 `journal_specs.json` 内置的期刊原始默认字号与预设标记。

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

在仓库里运行 `python .\examples\generate_synthetic_gallery.py --part all` 可在本地复现拼版 1–7。运行 `python .\examples\gallery_part7_v95_new_modes.py --reuse-session` 可复现拼版 8–11 的 36 幅子图，运行 `python .\examples\gallery_part8_cs_modern.py --reuse-session` 可复现拼版 12–13 的 18 幅 CS/系统现代风子图。再跑 `python .\examples\gallery_part6_v90_composites.py --reuse-session` 即可拼齐全部 13 组展示拼版（共 101 幅）。

</details>

---

<a id="compatibility"></a>

## OriginPro 版本支持（2021–2026+ 一等支持）

不用纠结手头的 Origin 是 2021、2022b、2024 还是 2025/2026：[`origin_compat.py`](./skills/origin-sci-pipeline/scripts/origin_compat.py) 已把 **OriginPro 2021–2026+** 设为默认一等支持档位，并自带 5 秒本机 6 项实测自检（`.opju` 保存、Origin C 桥、COM 文本防横线探针、渐变主题、LayoutPage 拼图、LZW TIFF/PDF 导出）。跑一次就会自动把本机实测档案缓存到 `%LOCALAPPDATA%\OriginSci\live_profile_v1.json`，后续出图直接按本机实测结果启用或跳过防横线保护：

```powershell
# 5 秒本机实测（自动缓存档案，不关闭你已打开的 Origin64.exe；--report 输出脱敏 JSON，不含任何用户名或路径）
powershell -ExecutionPolicy Bypass -File .\skills\origin-sci-pipeline\scripts\invoke_sciorigin.ps1 doctor --live --report .\origin_compat_report.json
```

| OriginPro 版本 | 支持等级 | 工程格式 | 说明 |
| :--- | :--- | :---: | :--- |
| **OriginPro 2021–2026+（`9.8–10.3+`）** | **一等支持（`full_native`）** | `.opju` | `2024 (10.1)` 已全量实机验证；其余 2021–2026+ 跑一次 `doctor --live` 即可升级为本机 `live_verified`（2023+ 起写 `.opj` 自动转存 `.opju`） |
| **无 Origin（`--skip-origin`）** | **全平台离线模式** | 无（附复现配置） | macOS / Linux / 云端直接导出 300 DPI PNG 预览、`_qa_previews`、`Source_Data.xlsx` 和 `*_repro_config.json`，带回 Windows 一键重建 `.opju` |

<details>
<summary><strong>旧版 Origin 兼容说明（2018–2020b / 9.0–2017，保留兼容兜底）</strong></summary>

- **OriginPro 2018–2020b（`9.5–9.75` · `compat_native`）**：保留 `OriginExt` COM 适配，支持 `.opju`/`.opj` 保存，模板自动回退 `.otp`（未做逐版实机全测，属于旧版兼容兜底）。
- **Origin 9.0–2017（`9.0–9.4` · `legacy_opj`）**：保留 `win32com` 旧接口导出 `.opj` 与 Pillow 导出兜底；不支持 `.opju` / `.otpu` / 原生 `compose_figure`。

</details>

---

<a id="structure"></a>

## 目录结构

```text
origin-sci-pipeline/
├── plugin.json                                     # 插件清单 (v9.7.5)
├── pyproject.toml                                  # 可选 MCP CLI 打包清单（uvx originsci-mcp serve|init|doctor）
├── README.md                                       # 中文文档（默认首页）
├── README_EN.md                                    # English documentation
├── integrations/originsci_mcp/                     # 可选 MCP 适配器（v0.4.0 · 18 工具 · stdio & Streamable HTTP · 默认常驻 Worker）
├── assets/
│   ├── hero_banner.jpg                             # README 顶部宽幅门头图（v9.7 瑞士学术期刊极简实体风）
│   ├── hero_banner.svg                             # 顶部门头图纯矢量版本（v9.4）
│   ├── logo.svg                                    # 套件矢量徽标
│   ├── workflow_banner.svg                         # 三种画图入口、临时沙箱与自动审图流程图
│   ├── compose_and_style.svg                       # 五层样式覆盖顺序与跨 OPJU 拼图流程图
│   └── gallery/                                    # OriginPro 2024 实机合成展示图（11 组拼版 + disciplines/ 13 张学科预设图）
└── skills/origin-sci-pipeline/                     # 独立技能树（31 个 Python 模块 · 4 层无环架构）
    ├── SKILL.md                                    # 跨 Agent 技能入口与固定 5 步工作流
    ├── presets/                                    # 通用样式、13 种学科样式、期刊栏宽与图型目录
    └── scripts/                                    # 4 层无环架构（L0 基础 -> L1 几何/I-O -> L2 引擎 -> L3 编排）
        ├── invoke_sciorigin.ps1                    # Python >=3.10 + originpro 启动脚本（支持 Conda/Origin 内置 Python、doctor --live、propose、UTF-8/-B）
        ├── run_pipeline.py                         # [L3] CLI 编排入口（doctor/propose/inspect/extract-style/audit-opju/audit-paper/validate/run/run-batch/deploy/rollback）
        ├── native_workflows.py                     # [L3] 语法出图、render_template、update_existing 与 compose_figure 编排
        ├── domain_workflows.py                     # [L3] 14 种可选表征/谱学/电化学领域工作流编排
        ├── chart_grammar.py                        # [L2] 35 种声明式图型编译器与多维/L 型/能带语法路由
        ├── validator.py                            # [L2] data 契约、audit_rendered_deliverables 视觉/OPJU 审计、visual_report 与 audit-paper
        ├── plotter.py                              # [L2] 无 Origin 高质量离线预览渲染器（mathtext 零缺字告警）
        ├── origin_extension.py                     # [L2] 受控 L3 扩展沙箱（SHA-256 锁定、17 项白名单、-I -S 隔离）
        ├── origin_builder.py                       # [L2] Origin 会话状态（含共享会话）、出版级导出与原生绘图原语
        ├── origin_edit_engine.py                   # [L2] 局部编辑工作区引擎（D1–D6 曲线/柱状图/图例/双Y双X轴编辑、活动窗口只读快照与跨图样式复制）
        ├── origin_domain_builders.py               # [L2] 12 个过程式表征/电化学工程构建器
        ├── origin_native_ops.py                    # [L2] render_template、update_existing、compose_figure、export_ppt OLE 与 L3 扩展应用
        ├── origin_renderer.py                      # [L2] 声明式图型原生渲染引擎与面板图例/布局绑定
        ├── layout_solver.py                        # [L1] 多面板 plot_area 求解器、组图 LU 量化与轴标题单位拼接
        ├── origin_project_io.py                    # [L1] PE 文件夹隔离导入、公式/锁保护副本更新与只读重开快照
        ├── parsers.py / fitting.py / stat_engine.py / electrochem_transforms.py   # [L1] 可选解析、分峰、统计与电化学变换
        ├── origin_compat.py                        # [L0] 零依赖 doctor / 6 项 live 探针、本地能力档案缓存、版本回退链与 Origin C 桥
        ├── origin_theme.py                         # [L0] L0–L4 五层样式合并、复现主题选址、色距对比度与独立 export 契约
        ├── tabular_core.py                         # [L0] 零学科表格读取、表头嗅探、严格布尔与 SHA-256 基础工具
        ├── curve_models.py / excel_exporter.py     # [L0] 9 类回归置信带模型与 Source_Data.xlsx 导出器
        └── packs/                                  # [L0 注册表 + L1 6 个按需懒加载学科子包]
```

仓库根目录还附带 `install_skill.ps1`、`package_skill_zip.py` 和 `LICENSE`。画廊与审计示例见 `examples/discipline_gallery.py`、`examples/generate_synthetic_gallery.py` 和 `examples/paper_gallery.py`。套件矢量徽标见 [assets/logo.svg](assets/logo.svg)。

---

<a id="edit-workspace"></a>

## 已有 .opju 局部编辑工作区（D1–D6）、PPT OLE 与可选 MCP 适配器

如果手头已经有画好的 `.opju`（或 Origin 窗口里正开着已保存的工程），只想改曲线颜色、柱子填充、双 Y/双 X 轴或把某张图的风格抄到另一张图上，可以直接用局部编辑工作区。导入 `--workspace` 时会先复制为初始版本 `r0`，源工程与打开的 Origin 窗口全程只读。每次 `apply-edit` 在暂存副本里跑完修改后，会重开磁盘工程核对每一页的结构、数据绑定、公式与锁，再生成前后局部高亮预览。改错了用 `undo-edit` 直接切回上一版。

- **D1 曲线样式**（2D 非分组、实色、未锁定列 `line` / `scatter` / `line_symbol`）：`line_color`（`#RRGGBB`，拒绝纯黑 `#000000` 并提示改用 `#010101`，避免 Origin 把索引 0 重映射）、`line_width_pt`（0.25–20 pt）、`line_style`（`solid|dash|dot|dash_dot`）、`symbol_color`（`#RRGGBB`）、`symbol_size_pt`（1–48 pt）。
- **D2 图例编辑**（单层活动、未旋转、左/上对齐且无内联字体覆盖的 2D 图例，引用后缀 `-legend`）：`position_preset`（`top_right|top_left|bottom_right|bottom_left`）、`anchor_page_pct`（`[x_pct, y_pct]`）、`font_size_pt`（4–72 pt）。
- **D3 & D6 坐标轴与标题（含双 Y `YR` / 双 X `XT`）**（非联动线性 / `log10` 2D 轴，引用后缀 `-axis-x` / `-axis-y`）：支持主轴 `XB`/`YL` 与右侧/顶部独立副轴 `YR`/`XT` 的 `limits`（`[lo, hi]`）、`title_text`、`title_font_size_pt`（4–72 pt）。
- **D4 跨图 / 跨工程样式复制**（`plan-edit --copy-from-ref` / MCP `plan_edit(..., copy_from=...)`）：把同工程跨页或同工作区根下另一张图的曲线、柱状图、图例或轴标题字号抄过来，明确不复制数据、`limits` 和 `title_text`。
- **D5 实色柱状图编辑**（非渐变实色 2D `bar` / `column`）：支持 `fill_color`、`border_color`、`border_width_pt` 与跨柱样式复制；遇到渐变填充自动返回 `ERR_PLOT_GRADIENT_FILL` 拦停。
- **活动 Origin 窗口只读快照与 PPT 嵌入式 OLE**：`inspect-project --from-active-origin`（MCP `inspect_project(from_active_origin=True)`）可通过 COM 读取当前已保存的 Origin 窗口路径并复制到隔离工作区，未保存工程返回 `ERR_ACTIVE_ORIGIN_UNSAVED`；`export-ppt <file.opju> -o <slides.pptx>`（MCP `export_ppt`）将图页以可双击编辑的原生 `Origin95.Graph` OLE 嵌入 PowerPoint。

```powershell
# 1. 导入工程到工作区 r0（或加 --from-active-origin 读取当前已保存的 Origin 窗口）
python -B skills\origin-sci-pipeline\scripts\run_pipeline.py inspect-project "D:\Data\Figure.opju" --workspace "D:\Work\ws1"
# 2. 导出单页预览（ref 来自上一步输出）
python -B skills\origin-sci-pipeline\scripts\run_pipeline.py preview-graph --workspace "D:\Work\ws1" --revision r0 --page w<8hex>-r0-g1
# 3. 生成绑定版本的修改计划（支持 D1–D6 与跨图样式复制 --copy-from-ref）
python -B skills\origin-sci-pipeline\scripts\run_pipeline.py plan-edit --workspace "D:\Work\ws1" --base-revision r0 --target w<8hex>-r0-g1-l1-p2 --changes '[{\"property\":\"line_color\",\"expected\":\"#FF0000\",\"value\":\"#174A83\"}]'
# 4. 执行修改（暂存副本改完后重开磁盘工程做 diff 和视觉核对，通过才提交 r1）
python -B skills\origin-sci-pipeline\scripts\run_pipeline.py apply-edit --workspace "D:\Work\ws1" --plan-id pl-<16 hex> --request-id req-001
# 5. 撤销修改（切回已校验的父版本，历史修订全部保留）
python -B skills\origin-sci-pipeline\scripts\run_pipeline.py undo-edit --workspace "D:\Work\ws1" --expect-current r1 --request-id undo-001
# 6. 将 .opju 图页以原生可编辑 OLE 对象导出至 PowerPoint（支持 --pages 指定子集、--aspect 16:9|4:3）
python -B skills\origin-sci-pipeline\scripts\run_pipeline.py export-ppt "D:\Data\Figure.opju" -o "D:\Work\Slides.pptx"
```

需要对接 MCP 客户端（Claude Desktop / Cursor / VS Code / Cline 等）时，支持直接用 `uvx --from . originsci-mcp init` / `doctor` / `serve` 零配置接入，详见 [`integrations/originsci_mcp/README.md`](integrations/originsci_mcp/README.md)（`v0.4.0`）。它暴露 18 个受限工具：绘图、批量出图、拼版重导与审计 13 个（`list_plot_catalog`、`inspect_data`、`propose_plot`、`extract_style`、`scaffold_plot_config`、`validate_plot_config`、`render_plot`、`render_batch`、`audit_opju`、`audit_paper`、`export_ppt`、`export_compose`、`sync_layout`）以及 `.opju` 局部编辑 5 个（`inspect_project`、`preview_graph`、`plan_edit`、`apply_edit`、`undo_edit`）。

`v0.3.0` 默认懒启动空闲自动退出的常驻原生 Worker（`ORIGINSCI_MCP_PERSISTENT_WORKER=1`），并在空闲时通过跨进程让锁信号在 0.25 秒内自动让出 Origin COM 锁，避免阻塞 CLI 或多实例；支持 `--transport streamable-http`（非本机绑定强制 Bearer Token 鉴权）。平时只用 CLI 不需要安装 `mcp`。样例生成脚本见 `examples\build_edit_samples.py`，回归测试见 `tests/originsci_edit/run_edit_tests.py` 与 `tests/test_v96_phase1.py` / `tests/test_v96_phase2.py`。

---

## License

Released under the MIT License.
