# 工作卡四 · 出图与交付

**核心回答**：**怎么用 Origin 原生能力精准美观出图并自检交付？**

1. **样式与版面分层（`origin_theme.py` L0-L3 & `layout`）**
   - 通过 `style_preset` + `paper_style.json`（跨图样品视觉一致）+ `journal_spec`（9 种柱宽规格）+ `style_overrides`（`typography` / `axes` / `colors` / `plots`）组合外观；检查 `style_provenance` 溯源。
   - 多面板优先用统一 `layout`（`stack`/`grid`、`share_x`/`share_y`、`gap_mm`、`align="plot_area"`）；复用模板、更新工程与跨 `.opju`/图像原生 `LayoutPage` 组图分别用 `render_template`、副本优先 `update_existing` 与 `compose_figure`。版面细节见 [出版级视觉与排版工艺](publication_visual_and_origin_craft.md)。

2. **独立导出与版本边界（`resolve_export_spec` & `origin_compat.py`）**
   - 通过 `export` 块控制 `formats`（`tif`/`png`/`pdf`）、`dpi`（300/600）、`compression`（`lzw`）、`crop`（`tight_in_page`/`tight`/`page`/`border`）、`target_width_mm`（或 `target_width_in`）与 `build_opju`；所有旧版顶层键继续兼容。
   - 运行 `doctor` 查看 9 项能力矩阵与诊断建议；Origin 2024（`10.1`）为本机 `live_verified` 基线，2023+ 仅保存 `.opju`，早期版本按 `origin_compat.verification_status` 降级，细节见 [Origin 架构指南](origin_opju_architecture.md)。

3. **出图后必检闭环（`audit_rendered_deliverables`）**
   - 正式导出后自动运行 `audit_rendered_deliverables` 核验文件完整性、DPI/压缩/页宽、像素质量与原生图层忠实度，结果写入 `quality_audit.json`（`_qa_previews/*_preview.jpg` 跳过出版 DPI 与页宽检查）。
   - `update_existing` 先审计副本通过后才放行可选回写；复核 `_qa_previews/*_preview.jpg` 与 `Source_Data_*.xlsx` 且确认无残留 `Origin64.exe`。受控 L3 `origin_extension` 协议见 [Origin 架构指南](origin_opju_architecture.md)。
