# 工作卡四 · 出图与交付

**核心回答**：**怎么用 Origin 原生（或离线预览）精准美观出图，并通过双轨 QA 交付？**

1. **样式与版面（`origin_theme.py` L0–L4 & `layout`）**
   - 组合 `style_preset` + `paper_style.json`（跨图样品一致）+ `journal_spec`（9 种柱宽）+ `style_overrides`（`typography`/`axes`/`colors`/`plots`），核查 `_provenance`。
   - 多面板用统一 `layout`（`stack`/`grid`、`gap_mm`、`align="plot_area"`）；模板复用、副本更新与跨 OPJU 组图分别用 `render_template`、`update_existing` 与 `compose_figure`（成对默认标号：TNR `(a)` 加粗、Arial `A` 不加粗）。详参 [出版级视觉与排版工艺](publication_visual_and_origin_craft.md)。

2. **预检、导出与版本边界（`validate` / `resolve_export_spec` / `origin_compat.py`）**
   - 必须用 `init-template <mode> -o task_config.json`（UTF-8 无 BOM）且先跑 `validate task_config.json`；相对路径统一相对配置文件目录解析。
   - `export` 控制 `formats`、`dpi`（300/600）、`compression`（`lzw`）、`crop`（`tight_in_page`/`tight`/`page`/`border`）、`target_width_mm` 与 `build_opju`。
   - `doctor` 静态诊断（`live_session_executed: false`），看 `ready_for_native_run`。`--skip-origin`：grammar 出 `offline_preview`/PNG/`*_repro_config.json`；领域按 `export` 出图；模板/更新 `preflight_only`；`compose_figure` 需 Origin。

3. **双轨 QA 闭环（`audit_rendered_deliverables` & `aesthetics_hints`）**
   - 核实 `execution_mode` 与 `native_origin_executed`，须 `status == "success"` 且 `opju` 非空，严禁把 `offline_preview`/`preflight_only` 汇报为 `.opju` 成功。
   - 多模态 Agent 查 `_qa_previews/*_preview.jpg` 与 `quality_audit.json`；纯文本 Agent 必读 `aesthetics_hints`（含 `config_patch_hint`）与全部 `WARN_*` 并如实声明未视觉审图。
   - **防空转与排版**：期刊投稿必传 `journal_spec`（勿裸用 `10.4×7.8 in`）；XRD 卡片用 `waterfall.reference_sticks`（禁手写 `attach=0`）。管线已内置 Unicode 上下标转富文本、RGB LZW TIFF 与 PDF 嵌字体；视觉微调限 **1–2 轮**，禁私自 `pip install` 或改 `expGraph`；Windows 沙箱（如 DSH）需放开 COM 权限。
   - `update_existing` 先审计副本通过才允许回写；确认无残留 `Origin64.exe`。L3 `origin_extension` 见 [Origin 架构指南](origin_opju_architecture.md)。
