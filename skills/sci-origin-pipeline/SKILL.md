---
name: sci-origin-pipeline
description: OriginPro-native scientific plotting, template reuse, and cross-OPJU composition pipeline (v9.1). Use for plotting CSV/Excel data, exporting editable OriginPro .opju/.opj or journal TIFF/PDF (Nature/Science/Cell/ACS/IEEE), reusing .otpu/.oth templates, safely updating .opju, composing multi-panel figures across OPJUs, or offline previews on macOS/Linux/cloud agents. 触发词：科研绘图、论文出图、OriginPro、.opju、跨OPJU组图、拼版、模板复用、统计显著性、XPS/Raman/XRD/FTIR/EIS/生存曲线/火山图。
---

# SciOrigin v9.1 · 跨 Agent OriginPro 原生出图与可选科研工具箱

**分工**：Agent 负责数据核对、方法选型与视觉叙事；Skill 负责确定性 Origin 原生出图、五层样式解析、统一 `layout` 与跨 OPJU 组图、模板复用、副本更新、只读契约、离线预览与 `audit_rendered_deliverables` 自动 QA（普通 CSV 零学科包加载）。

## 四张工作卡（按需展开）

| 阶段 | 工作卡 | 解决的问题 |
| :--- | :--- | :--- |
| 1 | [工作卡一 · 核对数据](references/card_01_inspect_data.md) | 确定列结构、单位、分组与重复层级，校验只读 `data` 契约 |
| 2 | [工作卡二 · 选择方法](references/card_02_choose_method.md) | 区分通用 `chart_grammar` 与可选学科分析工具箱（零盲套预设） |
| 3 | [工作卡三 · 审查结论](references/card_03_audit_conclusions.md) | 核查统计口径、自由度、残差/边界与 `validator` 审计结果 |
| 4 | [工作卡四 · 出图与交付](references/card_04_plot_and_deliver.md) | 用样式解析、独立 `export`、Origin/离线导出与双轨 QA 交付 |

## 跨平台入口与 5 步防幻觉 SOP

先定位 `<SKILL_DIR>` = 本 `SKILL.md` 所在目录（WorkBuddy/CodeBuddy 用 `${CODEBUDDY_SKILL_DIR}`，禁硬编码本机路径）：
- **Windows 原生**：`powershell -ExecutionPolicy Bypass -File "<SKILL_DIR>/scripts/invoke_sciorigin.ps1" <subcmd>`（自动启用 `PYTHONUTF8=1`、校验 Python `>=3.10`、锁定 `SCIORIGIN_PYTHON`、**绝不静默降级 `--skip-origin`**，缺 `originpro` 返回 JSON `ERR_ORIGINPRO_MISSING` 并退出 `2`）。
- **macOS / Linux / 云端**：`python3 "<SKILL_DIR>/scripts/run_pipeline.py" <subcmd>`，无 Origin 传 `--skip-origin`（grammar 出 `offline_preview`/PNG/`*_preview.jpg`/`*_repro_config.json`；领域按 `export` 出图；模板/更新 `preflight_only`；`compose_figure` 需 Origin）。

```powershell
# 1. 静态诊断（不启动 Origin；看 ready_for_native_run 与 recommended_execution_mode）
<RUNNER> doctor
# 2. 核对数据或工程（先读真实列名/单位/图页，严禁猜测）
<RUNNER> inspect "<data_file>"           # 或 inspect-opju "<project.opju>"
# 3. 写入 UTF-8 无 BOM 模板（必用 -o，禁在 PS 5.1 用 > 重定向）
<RUNNER> init-template <mode> -o task_config.json
# 4. 零 Origin 预检（校验 JSON/路径/契约/排版，status == "valid" 才运行）
<RUNNER> validate task_config.json [--journal-spec nature_single_89mm] [--paper-style paper_style.json]
# 5. 正式执行（相对路径统一按配置文件目录解析）
<RUNNER> run task_config.json [--journal-spec ...] [--paper-style ...] [--allow-origin-extension] [--skip-origin]
```

## 数据到模式速查（44 种模式；`list-modes` / `list-packs`）

| 科研任务 | 推荐模式 | 学科包 |
| :--- | :--- | :---: |
| 普通 CSV/Excel 折线/散点/误差棒/多面板 | `chart_grammar` + 只读 `data` 契约 | 0/6 |
| 柱状/堆积/双 Y 轴/回归置信带/分布显著性 | `bar_grouped_gradient` / `bar_stacked*` / `dual_y_combo` / `xy_fit_and_band` / `stat_*` | 0/6 或按需 |
| 生医/AI4S/二维场/非笛卡尔/波谱 | `kaplan_meier_plot` / `roc_pr_curve` / `volcano_plot` / `dose_response_4pl` / `forest_ablation_plot` / `contour_pseudocolor_2d` / `matrix_heatmap` / `nmr_spectrum` / `polar_radar_plot` | 懒加载 |
| 模板复用 / 副本更新 / 跨 OPJU 组图 | `render_template` / `update_existing` / `compose_figure`（TNR `(a)` 加粗、Arial `A` 不加粗） | 0/6 |
| XPS/Raman/XRD/FTIR/EIS/循环/BET | `raw_preview` / `deconvolve` / `waterfall` / `nyquist` / `bode_dual_panel` / `electrochem_kinetics` | 懒加载 |

## 核心通用契约（Zero Optional Imports）

1. **只读 `data` 契约**（禁静默排序/平滑/插值/归一/填零；非数值或空 `group` 行输出 1-based 行号告警 `WARN_CONTRACT_DROPPED_*`，全空抛 `ERR_CONTRACT_EMPTY_DATA`）：
```json
{"title": "Charge_Curve", "output_dir": "./out", "data": {"source": "processed_data.csv", "x": "capacity", "y": "voltage", "group": "sample_id", "x_unit": "mAh/g", "y_unit": "V", "y_error": null, "mark": "line_scatter"}}
```
2. **五层样式**（`default < preset < paper_style < journal_spec < style_overrides`，输出 `_provenance`）：双预设 `style_publication_minimal`（TNR Bold）/`style_arial_clean`（Arial Regular）；9 种栏宽（`presentation_4_3`、`nature/science/cell_single/double_*`、`acs_single_3.25in`、`ieee_single_3.5in`）；`style_overrides` 覆写 `typography`/`axes`(`open_l`/`box`)/`colors`/`plots`。
3. **独立 `export` 契约**：`{"formats":["tif","png","pdf"],"dpi":300,"compression":"lzw","crop":"tight_in_page","target_width_mm":null,"build_opju":true}`（`crop`: `tight_in_page=3`/`tight=1`/`page=2`/`border=0`）。受控 L3 `origin_extension` 需显式 `--allow-origin-extension`，详见 [Origin 架构](references/origin_opju_architecture.md) 与 [出版排版工艺](references/publication_visual_and_origin_craft.md)。

## 交付与 QA 门禁（多模态 & 纯文本双轨）

1. **执行态诚实核验**：核对输出 JSON 与 `quality_audit.json` 的 `execution_mode` 和 `native_origin_executed`。仅当 `status == "success"`、`execution_mode == "origin_native"` 且 `opju` 非空时才可声明 Origin `.opju` 已交付；`offline_preview`/`preflight_only` 必须说明未跑 Origin；grammar `--skip-origin` 预览附 `*_repro_config.json`。
2. **多模态 Agent**：查看 `_qa_previews/*_preview.jpg` 确认无裁切、重叠或杂线，核对 `rendered_audit`/`offline_preview_audit` 与 `aesthetics_hints`。
3. **纯文本 Agent**：必读 `quality_audit.json` 的 `rendered_audit`/`offline_preview_audit`、`aesthetics_hints`（含 `config_patch_hint`）与全部 `WARN_*`，修复结构问题后如实声明未执行视觉审图。
