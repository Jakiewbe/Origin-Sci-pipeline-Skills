# 工作卡二 · 选择方法

**核心回答**：**用通用图型语法直接出图，还是按需调用可选计算工具？**

1. **默认通用路线（`chart_grammar` / `data` 契约）**
   - 当 Agent 已完成预处理，优先使用通用图型（`line_scatter`, `bar_grouped_gradient`, `bar_stacked`, `bar_stacked_100pct`, `dual_y_combo`, `contour_pseudocolor_2d`, `broken_axis_plot`, `dual_x_optical_spectrum`, `ternary_diagram`, `polar_radar_plot`, `multi_track_profile`, `vector_quiver_field` 等共 44 种模式）直接出图。
   - 坐标轴与图例语义按科学表达需要显式设置（例如允许实验散点与拟合线共享样品图例名，配合 `role: "experimental"` / `"fit"`；允许显式 `scale: "log10", invert: true`）。

2. **可选计算工具（Optional Lazy Toolbox，仅明确需要时启用）**
   - **统计检验（`stat_engine`）**：正态/方差齐性检查后在 Student `t` / Welch / ANOVA / Mann-Whitney / Kruskal-Wallis 间路由，多组比较默认 `fdr_bh` / `holm` 校正；支持 `kaplan_meier_plot` 与 `roc_pr_curve`。
   - **曲线拟合（`curve_models`）**：9 类模型（`linear`, `poly2`, `poly3`, `power`, `exp_decay`, `arrhenius`, `michaelis_menten`, `dose_response_4pl`, `langmuir`）输出 Delta-Method 95% 置信带与 AIC/BIC。
   - **谱学/电化学预设（`fitting` / `electrochem_transforms`）**：`xps_deconvolution_presets.json` 仅作通用 C/O/N 1s 参考，`raman_carbon_presets.json` 仅用于含碳一阶 D/G 带；陌生材料先跑 `raw_preview` 或自定义 `regions_config`，参数来源逐项标注。

**输出**：选定图型 `mode`、可选统计/模型参数及来源标注。
