# 工作卡四 · 出图与交付

**核心回答**：**怎么用 Origin 原生能力精准美观出图并自检交付？**

1. **样式与版面分层（`origin_theme.py` L0-L3）**
   - 通过 `style_preset`（TNR Bold / Arial Regular）+ `journal_spec`（9 种柱宽规格）+ `style_overrides`（`typography` / `axes` / `colors` / `plots`）组合目标外观，`frame: "open_l"` / `"box"`、`mirror_ticks`、`minor_ticks_linear` 与自定义配色无需改渲染器；检查 `style_provenance` 溯源。
   - 组合图由 `chart_grammar` 声明 `nrows`/`ncols`/`share_x_with`/`share_y_with`；更多版面与图例防重叠规范见 [出版级视觉与排版工艺](publication_visual_and_origin_craft.md)。

2. **独立导出与版本边界（`resolve_export_spec` & `origin_compat.py`）**
   - 通过 `export` 块控制 `formats`（`tif`/`png`/`pdf`）、`dpi`（300/600）、`compression`（`lzw`）、`crop`（`tight_in_page`/`tight`/`page`/`border`）、`target_width_mm` 与 `build_opju`；所有旧版顶层键继续兼容。
   - Origin 2024（`10.1`）为本机 `live_verified` 基线，2023+ 仅保存 `.opju`（`supports_save_opj=False`），早期版本按 `origin_compat.verification_status` 降级，细节见 [Origin 架构指南](origin_opju_architecture.md)。

3. **出图后必检闭环**
   - 查看 `_qa_previews/*_preview.jpg`，核对文字不重叠、曲线在框内、图注与 `Source_Data_*.xlsx` 口径一致、后台无新增残留 `Origin64.exe`。
