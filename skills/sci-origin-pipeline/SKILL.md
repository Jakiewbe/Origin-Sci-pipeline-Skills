---
name: sci-origin-pipeline
description: Universal OriginPro-native scientific visualization and optional analytics pipeline (v9.0). Composable L0-L3 style resolver (`paper_style`, `journal_spec`, `style_overrides`), unified `layout` solver, `render_template`/copy-first `update_existing`/cross-OPJU `compose_figure`, read-only `data` contract, independent `export` contract, post-render visual/OPJU QA (`audit_rendered_deliverables`), audited opt-in L3 `origin_extension`, 44 modes, and lazy optional 6-pack analytics toolbox.
---

# SciOrigin v9.0 · 可组合 Origin 原生出图与可选科研工具箱

**架构分工**：Agent 负责开放式数据清洗、统计/模型选型与视觉叙事决策；Skill 负责确定性 Origin 原生出图、样式解析、统一多面板排版、模板复用与副本安全更新、只读数据与导出契约、出图后自动 QA 闭环，以及按需懒加载的可选分析模块（普通 CSV 出图零学科依赖加载）。

## 四张工作卡（按需展开）

| 阶段 | 工作卡 | 解决的问题 |
| :--- | :--- | :--- |
| 1 | [工作卡一 · 核对数据](references/card_01_inspect_data.md) | 确定数据结构、单位、分组与重复层级，校验只读 `data` 契约 |
| 2 | [工作卡二 · 选择方法](references/card_02_choose_method.md) | 区分通用 `chart_grammar` 与可选学科分析工具箱（零盲套预设） |
| 3 | [工作卡三 · 审查结论](references/card_03_audit_conclusions.md) | 核查统计口径、自由度、残差/边界与 `validator` 审计结果 |
| 4 | [工作卡四 · 出图与交付](references/card_04_plot_and_deliver.md) | 用 L0-L3 样式解析、独立 `export` 契约与 Origin COM/LabTalk 交付并自检 |

---

## 核心通用契约（Zero Optional Imports）

### 1. 轻量只读 `data` 契约（禁止渲染器静默排序/平滑/插值/归一/删点）
```json
{
  "title": "Charge Curve",
  "output_dir": "./out",
  "data": {
    "source": "processed_data.csv",
    "x": "capacity",
    "y": "voltage",
    "group": "sample_id",
    "x_unit": "mAh/g",
    "y_unit": "V",
    "y_error": null,
    "error_type": null,
    "mark": "line_scatter"
  }
}
```
由 `validator.validate_plot_data_contract` 执行只读、Mark 感知契约检查（缺失 `y_error` 保留 `NaN` 不做静默填 `0`：`FigureSpec` 编译校验直接抛出有限值 `ValueError`；单独预编译调用 `validate_plot_data_contract` 时标记 `WARN_CONTRACT_NONFINITE`）；普通 CSV/Excel 路径不导入 `packs`、`parsers`、`fitting`、`electrochem_transforms`、`stat_engine`、`curve_models`。

### 2. 四层样式解析（`L0 default < L1 preset < L2 journal_spec < L3 style_overrides`）
- **L0/L1**：默认 `style_publication_minimal`（Times New Roman Bold `28/24/22/22 pt`，`3.0 pt` 全框线）或 `style_arial_clean`（Arial Regular）。
- **L2**：9 种物理版面规范（`presentation_4_3`、`nature_single_89mm`、`nature_double_183mm`、`science_single_55mm`、`science_double_184mm`、`cell_single_85mm`、`cell_double_174mm`、`acs_single_3.25in`、`ieee_single_3.5in`）。
- **L3**：`style_overrides` 直接覆盖字体、配色、轴框（`open_l` / `box`）、镜像刻度与次刻度，无需改渲染器并输出 `_provenance`：
```json
"style_overrides": {
  "typography": {"font_family": "Arial", "bold": false, "axis_title_pt": 11},
  "axes": {"frame": "open_l", "mirror_ticks": false, "minor_ticks_linear": 0, "box_lw_pt": 1.25},
  "colors": {"palette": ["#E64B35", "#4DBBD5"], "ink_color": "#222222"},
  "plots": {"curve_lw_pt": 1.8, "marker_size_pt": 4.2}
}
```

### 3. 独立 `export` 导出契约（完全兼容旧版 `export_pdf` / `export_png` / `build_opju` / `tif_dpi` / `margin_mode`）
```json
"export": {
  "formats": ["tif", "png", "pdf"],
  "dpi": 300,
  "compression": "lzw",
  "crop": "tight_in_page",
  "target_width_mm": null,
  "build_opju": true,
  "make_qa_preview": true
}
```
`crop` 映射：`tight_in_page` (`3`, 默认)、`tight` (`1`)、`page` (`0`)、`border` (`2`)。指定 `target_width_mm` 且使用 tight 裁剪时自动提示切 `crop: "page"`。

---

## 命令入口（`scripts/invoke_sciorigin.ps1`）

```powershell
powershell -ExecutionPolicy Bypass -File scripts/invoke_sciorigin.ps1 doctor
powershell -ExecutionPolicy Bypass -File scripts/invoke_sciorigin.ps1 list-modes
powershell -ExecutionPolicy Bypass -File scripts/invoke_sciorigin.ps1 init-template <mode> > task_config.json
powershell -ExecutionPolicy Bypass -File scripts/invoke_sciorigin.ps1 run task_config.json [--journal-spec nature_single_89mm] [--paper-style paper_style.json] [--allow-origin-extension] [--skip-origin]
powershell -ExecutionPolicy Bypass -File scripts/invoke_sciorigin.ps1 list-packs   # 按需懒加载可选学科包
powershell -ExecutionPolicy Bypass -File scripts/invoke_sciorigin.ps1 scan "<data_dir>"
powershell -ExecutionPolicy Bypass -File scripts/invoke_sciorigin.ps1 inspect "<file>"
```

**跨图一致性、原生复用、跨 OPJU 组图与受控扩展（v9.0）**：用 `paper_style.json` 跨图统一配色、线型与样品名；用 `render_template` 复用 `.otpu`/`.oth`，用 `update_existing` 副本优先更新已有 `.opju`，用 `compose_figure` 在原生 `LayoutPage` 拼合多 `.opju` 子图与外部图像，用 `layout`（`stack`/`grid`）按 `plot_area` 对齐多面板。运行前可用 `doctor` 检查 9 项 Origin 能力矩阵，导出后自动执行 `audit_rendered_deliverables` 并写入 `quality_audit.json`；受控 L3 `origin_extension` 需显式传 `--allow-origin-extension`，完整协议见 [Origin 架构与版本矩阵](references/origin_opju_architecture.md)。

**可选工具箱（Lazy Optional）**：6 个学科包（材料/电化学、波谱、射频/光学、生信/临床、机器学习、通用 CSV）与 44 种模式仅在显式调用时懒加载；物理与工程细节见 [Origin 架构与版本矩阵](references/origin_opju_architecture.md) 与 [出版级视觉与排版工艺](references/publication_visual_and_origin_craft.md)。

---

## 交付与问答门禁（QA Gate）

1. 默认 `skip_origin=False` 必须同时产出可编辑 `.opju`（Origin `< 9.5` 改存 `.opj`，2023+ 仅支持 `.opju`）、`.tif` 与 `Source_Data_*.xlsx`（含 `quality_audit.json`）。
2. 检查 `_qa_previews/*_preview.jpg` 确认无溢出、遮挡或重叠后再总结交付；保留所有质量与统计审计标记，不将技术重复夸大为独立样本。
