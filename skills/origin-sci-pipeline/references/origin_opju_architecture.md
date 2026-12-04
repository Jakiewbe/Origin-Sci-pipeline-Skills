# OriginPro 全版本（2018–2026+ & 9.0–2017 降级）无头工程与原生直出架构指南

> **架构铁律**：本管线在默认模式下（`skip_origin=False`）由 **OriginPro 全版本自适应引擎**（[origin_compat.py](../scripts/origin_compat.py) 自动探测 `@V` 版本并切换三档能力）构建可编辑 `.opju`（Origin `< 9.5` 自动改存 `.opj`）工程，并在同一无头会话末尾先 `label -r` 清除无用隐藏轴标题，再通过 `expGraph` 边距级联（默认 `tr.Margin:=3` 级联 `1->2->0` 及 `gp.save_fig`+Pillow LZW 兜底）直出 **`300 DPI` RGB LZW 无损 `.tif`** 与 `_qa_previews/*_preview.jpg`。

---

## 0. Origin 版本适配矩阵与实测边界（`origin_compat.py`）

| 版本区间 | `@V` 数值 | 能力档位 (`tier`) | 验证状态 (`verification_status`) | 工程保存 (`opju` / `opj`) | 关键自动适配机制 |
| :--- | :---: | :---: | :---: | :---: | :--- |
| **Origin 2024** | `10.1` | `full_native` | `live_verified`（本机实测） | 仅 `.opju`（`supports_save_opj=False`） | 全功能原生：`tr.Margin:=3`、`Theme.TreeNode` 两步渐变、`ViolinBox`、`Heat_Map_With_Labels`、`layer.unit=7` |
| **Origin 2023 / 2025–2026+** | `>= 10.0`（非 `10.1`） | `full_native` | `docs_inferred`（官方文档推断） | 仅 `.opju`（2023 起移除 `.opj` 保存） | 同 `full_native` 能力矩阵；以目标机 `doctor` 实测为准 |
| **Origin 2021–2022b** | `9.8–9.95` | `full_native` | `docs_inferred`（官方文档推断） | `.opju`（`supports_save_opj=True`） | `originpro` 官方最低要求 2021+；支持 `.opju` 与旧式 `.opj` 保存 |
| **Origin 2018–2020b** | `9.5–9.75` | `compat_native` | `unverified_legacy`（未在本机实测） | `.opju` / `.opj` | 模板降级链（`ViolinBox→BOX+DATA+OVERLAP`、`Heat_Map_With_Labels→HeatMap→CONTOUR`）、`expGraph` `1→0→2` 级联、柱体实色 LabTalk 回退、`layer.unit=7` 转页百分比 `unit=1`（`< 9.6`） |
| **Origin 9.0–2017** | `< 9.5` | `legacy_opj` | `unverified_legacy`（未在本机实测） | 仅 `.opj`（`supports_opju=False`） | 自动改存 `.opj`（`validator` 校验 `CPY` 头）、`page.unit=0` LabTalk 尺寸回退、`gp.save_fig` + Pillow 300 DPI LZW `.tif` 兜底（需经 `OriginExt`/LabTalk 降级） |
| **无 Origin 环境** | `—` | `--skip-origin` | `offline_verified` | `—` | 仅输出 `Source_Data_*.xlsx`、`*_repro_config.json` 与 `plotter` 离线预览 |

- **零弹窗版本诊断（`doctor` / `check-origin` 9 项能力矩阵）**：运行 `invoke_sciorigin.ps1 doctor`（或 `check-origin`）只读检查注册表 `HKCR\Origin.ApplicationSI\CLSID` / `Origin.Application`、`Program Files\OriginLab` 安装目录与 `originpro`/`OriginExt` 元数据，**不会拉起 `Origin64.exe`**。输出保留全部旧键，并附带 `schema_version=1`、`probe_mode="static"`、`ready_for_native_run`、`capability_matrix`（9 键：`native_python`、`legacy_com`、`save_opju`、`save_opj`、`linked_layers`、`tiff_lzw`、`template_otpu`、`theme_oth`、`layout_compose`）与 `diagnostics`（`OriginDiagnostic` + `RemediationHint`）。每个 `CapabilityProbe` 显式区分 `state`（`available|unavailable|unknown`）与 `evidence`（`static|inferred|live|none`）：静态探测绝不将版本号推断冒充 `live`，仅在实际无头会话执行成功后升格为 `live`。常见诊断码：`ERR_ORIGIN_PYTHON_MISSING`、`ERR_ORIGIN_COM_UNREGISTERED`、`ERR_ORIGIN_COM_SERVER_MISSING`、`ERR_ORIGIN_COM_START`、`ERR_ORIGIN_COM_DISCONNECTED`、`ERR_ORIGIN_EXPORT`、`ERR_ORIGIN_SAVE`、`ERR_ORIGIN_SESSION_CLEANUP`、`WARN_ORIGIN_VERSION_MISMATCH`、`WARN_ORIGIN_MULTI_VERSION`、`WARN_ORIGIN_OPJ_SAVE_REMOVED`、`WARN_ORIGIN_LEGACY_FORMAT_ONLY`。
- **多版本切换 COM 绑定**：若本机装有多个 Origin，按提示以管理员运行 `"<目标Origin目录>\Origin64.exe" /regserver` 即可切换主 COM 服务。

---

## 1. 会话生命周期、命名洁净与 3 条 `OriginExt` 崩溃红线

1. **进程零残留铁律（独立 `OriginExt.Application()` + `op.set_show(False)` + `try ... finally: op.exit()`）**：
   - 在安装有 `originpro` 的 Python 环境（由 `invoke_sciorigin.ps1` 自动探测）中，默认无头路径通过独立 **`OriginExt.Application()`** 拉起隔离的后台 `Origin64.exe` 实例（**不调用 `op.attach()`**；仅显式 `op.attach()` 才会复用桌面 `Origin.ApplicationSI`）。所有建图与导出逻辑必须包裹在 [origin_builder.py](../scripts/origin_builder.py) 的 `origin_session()` 保护块内；启动重试若失败会先调用 `op.exit()` 清理再重试，最终失败记录 `OriginDiagnostic(ERR_ORIGIN_COM_START)`；批量处理在单次会话中通过 `op.new()` 切换，严禁频繁冷启动 COM。
   - 更新已有 `.opju`（`update_existing`）采用副本优先策略：只在副本工作文件上修改、保存、导图与重开验证，并经 `audit_rendered_deliverables` 全部阻断项通过后，才在 `op.exit()` 彻底释放句柄后按哈希锁执行可选回写。
2. **内部短名与元数据规范**：
   - `wks.name`、`ms.name` 与图页 `gp.name` **只允许纯 ASCII 字母数字（禁止含下划线 `_`、空格、括号或连字符，长度 `≤ 24`）**，否则 Origin 会静默截断改名导致 `plotxy` 找不到目标；完整科学名称（含样品代号、化学式、括号说明）一律写入 `lname`（Long Name），列名称与单位通过 `wks.set_label(col_idx, text, 'L')` 与 `'U'` 写入。
3. **3 条致命 `OriginExt` COM 崩溃守卫（实测必避）**：
   - **守卫 A（禁对 `gl.plot_list()[i]` 读属性或调命令）**：在 `OriginExt 1.2.5` 下访问 `gl.plot_list()[i].color` / `.transparency` 或调 `.set_cmd()` 会触发 `OriginExt::OriginObject::GetIndex ==> 灾难性故障 (E_UNEXPECTED)`。`gl.plot_list()` 仅用于 `len(...)` 计数；修改已有曲线一律走 `GLayer` 1-based LabTalk 索引：`gl.set_int(f"plot{k}.color", c_int)`、`gl.lt_exec(f"range rr = !{k}; set rr -w 1400;")`。
   - **守卫 B（`expGraph` / `save_fig` 使 `Plot.obj` 句柄失效）**：调用 `expGraph` 或 `gp.save_fig(...)` 会使此前持有的 `Plot.obj` COM 指针失效，其后再读写 `p.obj.Theme` 必抛灾难性故障。**导图必须在当前图页全部样式与 `Theme` 提交彻底完成后最后执行**。
   - **守卫 C（严禁递归遍历 `TreeNode.Children`）**：`p.obj.Theme` 包含二进制色表节点，递归遍历 `.Children` 会导致 Origin RPC 服务直接崩溃退出；仅按已知路径定向调用 `SetIntValue(val, "Key")` / `SetDoubleValue(val, "Key")` / `SetStrValue(val, "Key")`（注意 SWIG 参数顺序：**值在前、键名在后**）。

---

## 2. 数据容器设计（`WSheet` 与 `MSheet`）

1. **异构多曲线对比：优先 `XYXY` 成对列 + `Raw_Unshifted` 追溯表**：
   - 多样品 XRD、短脉冲瞬态、EIS 或 `dQ/dV` 的横坐标网格往往不完全对齐；采用 `wks.from_list(2*i, x, axis='X')` + `wks.from_list(2*i+1, y, axis='Y')` 保留每条曲线真实采样点，不强行重采样插值，并在附加工作表保存未平移/未归一化的原始数据。
2. **单指标多样品不同语义色渐变柱：`1 + 2N` 对角稀疏工作表**：
   - 列轴设为 `wks.cols_axis("X" + "YE" * N)`（第 `0` 列存语义样品名，后接 `N` 对 `Y_i, SD_i`，第 `i` 行仅填第 `i` 对数值，其余填 `""`），逐对 `gl.add_plot(wks, coly=1+2*i, colx=0, colyerr=2+2*i, type='c')` 且**不调用 `gl.group()`**，即可让每根柱子居中于对应类目并拥有独立的双色渐变、误差棒与柱顶同色标签。
3. **二维连续场与热力图：矩阵簿 `MBook / MSheet`**：
   - `mb = op.new_book("m")` → `ms = mb[0]` → `ms.from_np(z_matrix)`：输入数组必须满足 **`z_matrix.shape == (ny, nx)`**（列数 `nx` 对应横轴 `[x1, x2]`，行数 `ny` 对应纵轴 `[y1, y2]`），随后赋 `ms.xymap = (x1, x2, y1, y2)` 并通过 `ms.set_label('x'/'y', text, 'L')` 写入物理轴标签。
4. **统计分布（箱线/抖动散点/小提琴）**：
   - 各组平行样写入多 `Y` 列（`wks.cols_axis("Y" * K)`，列 Long Name 即分类名），用 `op.make_DataRange("Y", (wks, 0), "S", "Y", (wks, 1), ...)` 打包范围。

---

## 3. 原生图型码（`IDM_PLOT_*`）与页面/图层物理单位体系

### 3.1 `gl.add_plot` / `gl.add_mplot` 整数图型码速查
`originpro` 除支持简写（`"l": 200`, `"s": 201`, `"y": 202`, `"c": 203`, `"contour": 226`）外，原生支持直接传入 `oPlotIDs.h` 中的任意整数 `IDM_PLOT_*`：
- `200` / `201` / `202`：折线（光谱包络/瀑布/脉冲）/ 散点（XPS `Raw` `-k 20`）/ 点线（EIS、Ragone、双 Y 前景元素线）
- `203` + 模板 `"COLUMN"`：簇状并排分组柱状图（`IDM_PLOT_COLUMN`）
- **`213` + 模板 `"STACKCOLUMN"` / `"StackColP"`**：**绝对值堆积柱 / 100% 百分比堆积柱（`IDM_PLOT_COLUMN_STACK`）**——**严禁误传 `203` 或调用 `layer -g`**！
- `206` + 模板 `"BOX+DATA+OVERLAP"` / `"ViolinBox"`：箱线+抖动散点 / 小提琴图（添加后调 `gl.group(False)` 解组逐列赋语义色）
- `226` + 模板 `"CONTOUR"`：矩阵连续伪彩等高线云图（原位 DRT $\gamma(\tau)$、原位 XRD/Raman）
- `105` + 模板 `"Heat_Map_With_Labels"`（或 `"HeatMap"`）：带单元格数值标注的离散矩阵热力图
- `243` + 模板 `"TriContour"`：非规则散点 `XYZ` 三角剖分等高线图

### 3.2 `GraphPage` 与 `GLayer` 单位枚举严格区分（高频踩坑点）
- **`GraphPage` 页面尺寸（设物理英寸必须用 `Units = 0`）**：
  ```python
  gp.obj.Units = 0   # 0 = Inch（严禁执行 page.unit=2，Page 的 unit=2 是 Pixel，会把整页缩成 7x5 px！）
  gp.obj.Width = 10.40   # 4:3 单图族为 10.40 x 7.80 in；1:1 正方单图族为 9.00 x 7.80 in
  gp.obj.Height = 7.80
  ```
- **`GLayer` 图层定位单位（`layer.unit`）**：
  - `layer.unit = 2`：`Inch`（全系单面板主图统一采用物理英寸精确定位：`4:3` 矩形内框 `(2.15, 0.95, 6.40, 4.80) in`，`1:1` 正方形内框 `(2.15, 0.95, 4.80, 4.80) in`，保证跨图高度与上下边沿像素零误差）；
  - `layer.unit = 1`：`% of Page`（页面百分比定位；所有新建 `.opju` 均采用 100% 原生坐标轴、`XB`/`YL`/`YR`/`XT`/`ZF` 轴标题、`\l(lay.plot)` 原生 `Legend` 与原生 `SPECTRUM1`，零 `_Typography_Overlay`/`Anchors` 伪覆盖层）；
  - `layer.unit = 7`：`% of Linked Parent Layer`（专用于 `gp.add_layer(6)` 内插放大图，随主图框自动等比锚定）。

---

## 4. 六类核心图型的 OriginPro 原生构建范式

1. **竖向柔白渐变柱 + 原生柱顶同色标签（`bar_grouped_gradient`）**：
   - 两步提交 `p.obj.Theme`：第一步设 `tr.Pattern.Fill.SetIntValue(c_top, "FillColor")` 与 `SetIntValue(2, "ShadingMode")` 并赋回 `p.obj.Theme = tr` 物化渐变子节点；第二步重取 `Theme` 写入 `SetIntValue(0, "GradDirection")`、`SetIntValue(c_bottom, "GradColor")`（多序列并排柱在 `gl.group()` + 离散 RIFF `.pal` 之后对组长设 `ShadingMode=1, GradLightness=90`）以及 `tr.Label`（`Enable=1, PosColumn=3, Bold=1, Color=c_lbl, FrameType=0, YOffset=18`），最后设 `-pbc -4` 与误差棒 `set re -w 600;`（注意 `-w` 为 `1/500 pt`，严禁传 `-ew 1200`）。
2. **堆积柱与三明治 RIFF 色板（`bar_stacked` / `bar_stacked_100pct`）**：
   - `gp = op.new_graph(template="STACKCOLUMN" | "StackColP")` → `op.lt_exec(f"plotxy iy:={wks.lt_range(False)}!(1,2:{1+K}) plot:=213 ogl:=[{gp.name}]1!;")` → 调用 `origin_theme.write_discrete_riff_pal` 写出 1052B 三明治语义 `.pal`，设置 `gl.set_str("plot1.colorlist", pal_path); gl.set_int("plot1.cmap.stretchpal", 0); gl.set_int("plot1.colorinc", 1);`，并将柱段边框设为纯白 `#FFFFFF`、`0.8 pt` 分隔线。
3. **双 Y 轴全高同底复合图（`dual_y_combo`）**：
   - `gl1 = gp[0]` 设 `layer.x.showAxes=3; layer.y.showAxes=1;`（仅左黑轴，防右侧黑线叠压右轴）；`gl2 = gp.add_layer(2)` 设相同百分比 `rect` 与 `layer.x.link=1; layer.x.showAxes=0; layer.y2.showAxes=2;`，将 `layer.y2.color`、`layer.y2.label.color` 与原生 `YR.color` 统一绑定右轴主色，两块无框自定义图例（`background=0; frame=0;`）置于图框内上方净空区。
4. **局部放大 / 子图内插层（`curve_with_inset`）**：
   - `gl_in = gp.add_layer(6)` → `layer.unit=7; layer.left=...; layer.top=...; layer.width=...; layer.height=...; layer.color=white_int;`（不透明纯白背景）+ `1.6 pt` 闭合框 + 稀疏朝内主刻度。
5. **均值±SD 半透明阴影误差带**：
   - 依次向图层添加 `Upper (!1, type="l")`、`Lower (!2, type="l")`、`Mean (!3, type="l")`；对 `p_up` 执行 `p_up.set_fill_area(above=c_int, type=9, below=c_int)`（必须同时传 `above` 与 `below`）、`p_up.transparency=72`、`p_lo.transparency=100`，边线设 `set r1 -w 100; set r2 -w 100;`（严禁设 `-l 0`），图例仅绑定 `\l(3)`。
6. **二维伪彩等高线云图（`contour_pseudocolor_2d`）**：
   - `gp = op.new_graph(template="CONTOUR")` → `p = gl.add_mplot(ms, 0, type=226)` → 赋 1052B 零本底纯白蓝红连续 RIFF `.pal`（`p.colormap = pal_path`）→ `tr = p.obj.Theme; tr.ColorMap.SetIntValue(0, "LineShow"); p.obj.Theme = tr` 关闭全部等高黑线 → 精修 `SPECTRUM1` 色标尺；若配 `side_panel`，在同页并排双 `GLayer` 对齐状态/时间纵轴。

---

## 5. 图例/文本洁净控制与无头 `expGraph` 出版直出规范

- **删除默认图例与根除 `Light Grids` 顶部假横线**：
  - 删除或隐藏默认图例一律执行 **`label -r Legend;`** 或 **`Legend.show=0;`**（**严禁调用 `legend -r;`**，`legend -r` 是重建图例！）；
  - 为防止默认主题给文本对象加框线，所有建图页统一对原生轴标题与图例执行 **`XB.box=0; XB.background=0; YL.box=0; YL.background=0; Legend.box=0; Legend.background=0;`**（注意 LabTalk 中 `.frame` 属性无效返回 `nan`，必须用 `.box=0; .background=0;`）。
  - 先清理无用隐藏反轴对象防 `Tight` 裁边爆框：`if (exist(XT, 16) && XT.show==0) { label -r XT; }; if (exist(YR, 16) && YR.show==0) { label -r YR; };`（注意 `exist(obj, 16)` 必传类型码 `16` 检查 `GraphObject`）。
  - **导出方式与瞬态护盾**：流水线新建或合成 `.opju` 在保存前保留 100% 原生 `XB`/`YL`/`YR`/`XT`/`ZF`/`Legend` 对象；无头 COM `export_origin_publication_figures` 在 `expGraph` 期间通过 `try...finally` 瞬态护盾消除 Origin 2024 外部 COM 的 `GROBJ_TN_TEXT` 假顶线，并在 `finally` 中无条件销毁临时层、恢复全部原生 `GraphObject` 的 `show=1`。
- **标准无头 `expGraph` 导出命令（`export_origin_publication_figures`）**：
  ```python
  op.lt_exec(f'win -a "{gp.name}";')
  size_clause = f"tr1.Unit:=0 tr1.Width:={float(width_in)} " if width_in > 0 else ""

  # 默认：300 DPI 24-bit 无损 RGB LZW .tif + 页面内紧凑裁边 (tr.Margin:=3; GUI 脚本常用 tr.Margin:=1)
  op.po.LT_set_str("__LASTEXP", "")
  op.lt_exec(
      f'expGraph type:=tif filename:="{stem}" path:="{out_dir}" overwrite:=replace '
      f'tr.Margin:=3 {size_clause}'
      f'tr2.TIF.dotsperinch:=300 tr2.TIF.compression:=LZW -sw;'
  )
  tif_path = op.po.LT_get_str("__LASTEXP") or str(out_dir / f"{stem}.tif")
  # 校验 PIL 像素 max(w, h) <= 12000，随后直接由 tif_path 等比缩放 <=960 px 生成 _qa_previews/{stem}_preview.jpg
  ```
  完整实战避坑速查表见 [publication_visual_and_origin_craft.md](./publication_visual_and_origin_craft.md)。


---

## 六、`bode_dual_panel` 双 Layer 架构（模式 21）

Bode 图使用单 `GraphPage` 内两个独立 `GraphLayer`，通过 `layer.unit=1`（% 页面）定位，共享逻辑 X 轴（频率）。

### Layer 映射

| Layer | 变量 | `rect` (left, top, width, height %) | X 轴 | Y 轴 |
| :--- | :--- | :--- | :--- | :--- |
| L1（上层）| `\|Z\|` (Ω) | `[17.5, 8.0, 74.0, 37.5]` | log，`x.showLabels=0`（隐藏刻度数字但保留朝内对数主次刻度） | log 或线性 |
| L2（下层）| `-Phase` (°) | `[17.5, 49.5, 74.0, 37.5]` | log，共享 X 轴标（`log(Freq/Hz)`） | 线性 |

### 关键 LabTalk

```labtalk
# 上层：隐藏 X 刻度标签，保留朝内刻度线
layer.x.type=2;         # log10
layer.x.showAxes=3;     # 四周显示刻度
layer.x.showLabels=0;   # 隐藏刻度数字
layer.x.showMinorTicks=1;

# 下层：显示 X 刻度数字与轴标（共享频率轴）
layer.x.type=2;
layer.x.showAxes=3;
layer.x.showLabels=1;   # 显示刻度数字
layer.x.showMinorTicks=1;
```

### 页面与图例

```python
page_w, page_h = 8.6, 7.2   # in
# 添加第二层：gp.add_layer(0)（从父页插入）
# 共享图例：horizontal=True, pos_mode="above_frame"，锚定 L1 顶框正上方
ob.configure_custom_legend(
    gl_top, all_leg, fontsize=18.5, horizontal=True,
    pos_mode="above_frame", layer_rect_pct=(17.5, 8.0, 74.0, 37.5),
    op=op, gp=gp, layer_num_1based=1,
)
```

### 单页两层物理正方性说明

Bode 双层使用 `layer.unit=1`（% 页面）定位，不用 `layer.unit=2`（物理英寸），因两层各自占页面高度的约 37.5%，宽高比约 2:1，这是 Bode 图的标准宽屏版式（非正方形）。正方形锁定（`layer.unit=2; width=height`）仅用于 Nyquist / DRT 等需要物理 1:1 的图型。

---

## 七、出图后 QA 闭环（`opju_snapshot` & `audit_rendered_deliverables`）

### 7.1 统一 `opju_snapshot` 与 `ExportReceipt`
三大原生渲染入口（`render_figure_spec_origin`、`render_template_origin`、`update_existing_origin`）均在现有 `origin_session()` 末尾零额外会话开销捕获并返回 `opju_snapshot`：
- **每图层增强绑定（`snapshot_graph_bindings`）**：保留原有 `xlim`/`ylim`/`rect_in` 等旧键，新增可空 `axes`（`x`/`x2`/`y`/`y2` 的 `from`/`to`/`scale`/`invert`，读回异常记 `null` 绝不伪造 `"linear"`）、`rect_verified`、`is_typography_overlay`，以及每曲线 `data_kind`（`worksheet|matrix|generated|unknown`）与 `binding_status`（`ok|broken|unknown`，彻底消除 2D 矩阵等高线/热图 `broken` 误报）。
- **图页元数据**：`panel_layers`（1-based 主层 / `y2` 层 / `geometry_target_in`）、`axis_targets`（声明的方向、尺度与显式限值）与 `exports`（`ExportReceipt[]`：`graph_name`、`format`、`path`、`requested`、`backend`、`requested_margin`/`effective_margin`、`requested_width_in`、`requested_dpi`）。

### 7.2 零依赖交付审计（`validator.audit_rendered_deliverables`）
仅依赖标准库 + Pillow + numpy（零学科包导入、零 COM），结果原样写入返回 JSON 与 `quality_audit.json["rendered_audit"]`（阻断项触发 `status="error"` 及 CLI 退出码 `2`；警告项保持 `status="success"`；`--skip-origin` 记 `status="skipped"`）：
1. **文件与二进制完整性**：路径去重 + `verify_deliverable_files` + `PIL.Image.verify()` 后重开 `im.load()`（捕获截断 TIFF）+ PDF 头/`startxref`/`%%EOF` 校验 + 核对每个 `requested=true` 回执（`ERR_DELIVERABLE_MISSING`、`ERR_DELIVERABLE_EMPTY`、`ERR_DELIVERABLE_CORRUPT`、`ERR_EXPORT_FORMAT_MISSING`）。
2. **元数据与预览分离**：`_qa_previews/*_preview.jpg` 仅验解码与 `max(w,h) <= 960`（超 `180 KB` 或 `960 px` 报 `WARN_PREVIEW_LARGE`），**跳过出版 DPI / 压缩 / 页宽检查**；正式 TIFF/PNG 核对 DPI（容差 `max(1, 0.5%)` -> `ERR_EXPORT_DPI`，无 DPI 标签的 PNG 报 `WARN_EXPORT_DPI_UNVERIFIED`）、TIFF 压缩（`lzw->5`/`packbits->32773`/`none->1` -> `ERR_EXPORT_COMPRESSION`）与 `RGB`/`RGBA`/RGB-palette `P` 模式（`ERR_EXPORT_COLOR_MODE`）；仅在正式栅格 + `crop="page"` + 指定正宽度时验 `25.4 * width_px / dpi_x`（容差 `max(0.25 mm, 1%, 2 px)` -> `ERR_EXPORT_PAGE_WIDTH`）。
3. **校准像素级视觉 QA（`<= 1024 px` 分析图）**：
   - **尺寸防爆**：原始 `max(w,h) > 12000` 或已知页尺寸偏离 `> 2x` 且 `>= 512 px` 报 `ERR_VISUAL_DIMENSIONS`；无预期页尺寸时短边 `< 32 px` 或长宽比 `> 20` 报 `WARN_VISUAL_ASPECT`。
   - **空白 vs 近空白**：仅全图 RGB 各通道极差均 `<= 2` 时阻断 `ERR_VISUAL_BLANK`（PDF-only 时检查其预览）；边缘主色一致率 `>= 70%` 下主色占比 `>= 99.9%` 且前景（`max_rgb_diff > 20`）`< 0.03%` 仅发 `WARN_VISUAL_NEAR_BLANK`（不误杀稀疏散点图）。
   - **留白、贴边与孤立杂线**：`crop="page"` 下单边空白 `> 45%`、对边 `< 8%` 且前景包围盒 `< 25%` 报 `WARN_VISUAL_WHITESPACE`；外缘 `2 px` 连续前景覆盖 `>= 15%` 且内伸过 `6 px`（排除满幅热图）报 `WARN_VISUAL_EDGE_CLIP`；跨度 `>= 90%`、连续度 `>= 98%`、宽 `1–4 px` 且与主体隔开 `>= max(6 px, 2% 短边)` 的孤立暗线报 `WARN_VISUAL_STRAY_LINE`。
4. **OPJU 忠实度与回写门禁**：忽略 `is_typography_overlay` 后校验破损曲线（`ERR_RENDER_BROKEN_PLOT`）、缺层（`ERR_RENDER_LAYER_MISSING`）、轴方向/尺度/显式限值（`ERR_RENDER_AXIS_DIRECTION`/`SCALE`/`LIMITS`，缺读回记 `WARN_RENDER_UNVERIFIED`）及布局漂移（单边 `max(0.002 in, 0.05%)`、共享边 `<= 1e-4 in` -> `ERR_RENDER_LAYOUT_DRIFT`）。`update_existing_origin` 在 `execute_safe_opju_writeback` **之前**执行本审计；任意阻断项直接拒绝回写（`ERR_WRITEBACK_AUDIT_FAILED`）并保持 `source_opju` SHA-256 不变。

---

## 八、受控 L3 `origin_extension` 扩展协议（v1）

仅适用于 Chart Grammar、`render_template` 与 `update_existing`，默认关闭；开启需同时满足配置声明与 CLI `--allow-origin-extension`。结果与 `quality_audit.json` 均记录完整回执 `{schema_version, kind, path, sha256, stage, graphs, status, applied_count, error_code, details}`。

```json
"origin_extension": {
  "schema_version": 1,
  "kind": "labtalk",
  "path": "hooks/fine_tune.ogs",
  "sha256": "<64 lowercase hex>",
  "stage": "before_export",
  "graphs": "primary"
}
```

- **强制安全门禁**：
  1. 未传 `--allow-origin-extension` -> `ERR_EXTENSION_OPT_IN_REQUIRED`；
  2. 与 `--skip-origin` 共用 -> `ERR_EXTENSION_ORIGIN_REQUIRED`；
  3. 与 `update_existing` `writeback.enabled=true` 互斥 -> `ERR_EXTENSION_WRITEBACK_CONFLICT`；
  4. `path` 须为配置目录内普通 UTF-8 文件（`<= 64 KiB`，`.ogs`/`.lt` 或 `.py`），严禁 `..` 越界、符号链接/目录联接、核心技能目录 `skills/origin-sci-pipeline/` 内路径或与 `source_opju` 别名 -> `ERR_EXTENSION_PATH`；单次读取字节并校验 `sha256` -> `ERR_EXTENSION_HASH`。
- **17 项受控样式白名单**（由宿主解析校验并重建安全 LabTalk，严禁变量展开、`%()`、`$`、函数调用、`run`/`save`/`doc`/`exit`/`pe_`/`win` 或文件 I/O，违反报 `ERR_EXTENSION_COMMAND`）：
  - 轴属性（`layer.{x|x2|y|y2}.*`）：`thickness` (`0.25–12.0`)、`showAxes` (`0–3`)、`ticks` (`0–5`)、`minorTicks` (`0–19`)、`showMinorTicks` (`0|1`)、`showLabels` (`0–3`)、`color` (`0–16777215` 或 `#RRGGBB`)、`grid.show`/`grid.minorShow` (`0|1`)、`grid.majorStyle` (`0–8`)、`grid.majorWidth` (`0.25–6.0`)、`label.rotate` (`-90–90`)、`label.pt` (`4–48`)、`label.bold` (`0|1`)、`label.color` (`0–16777215` 或 `#RRGGBB`)；
  - 图层属性：`layer.frame` (`0|1`)、`layer.color` (`0–16777215` 或 `#RRGGBB`)。
- **LabTalk 与隔离 Python 钩子**：
  - `kind: "labtalk"`：最多 128 条单行赋值，宿主逐行正则解析重建后于 `before_export` 阶段作用于选中图页非覆盖数据层并读回验证。
  - `kind: "python"`：实现 `customize(context) -> list[dict]`，返回 `{graph, layer, property, value}` 列表。脚本在独立 `python -I -S` 子进程运行（仅含标准库、无 `numpy`/`scipy`，空临时 `cwd`、最小化 `env`、禁用 `os`/`pathlib`/写打开/COM/网络/子进程模块并安装 `sys.addaudithook`、`timeout=10s`、增量截断 `<= 64 KiB` JSON 输出，作为用户显式 opt-in 钩子的纵深防御），所有补丁经宿主白名单校验后再由宿主 COM 会话统一施加（`ERR_EXTENSION_TIMEOUT`、`ERR_EXTENSION_EXECUTION`、`ERR_EXTENSION_COMMAND`）。

---

## 九、跨 OPJU 原生组图架构（`compose_figure` / `LayoutPage`）

`mode == "compose_figure"`（第 44 种模式，零学科包导入）将多个已有 `.opju`/`.opj` 图页、外部图像（`.png`/`.tif`/`.jpg`/`.svg`）及可选行内 Chart Grammar 子图无损拼合为单一可编辑 Origin 工程与出版级整版大图。

- **唯一引擎与物理坐标系**：强制使用 Origin 原生 `LayoutPage`（`page.unit = 1`，即 `1/1000 in` 逻辑单位 LU；禁用扁平化拷贝的 `merge_graph`）。画布与槽位采用共享边整数 LU 量化（`Q(mm) = round_half_up(mm * 1000 / 25.4)`，由量化左右/上下边相减得宽/高），支持 `grid`（含跨行/跨列与自动流式排布）、结构化 `rows`（不等列数/权重如 4+4+3+4）与 `freeform`（显式 `rect_mm` + 可选 `overlap_pairs` 叠放许可），并以 `contain` / `fill` 适配子图固有宽高比。
- **跨工程隔离导入（绝不修改源文件）**：
  - 预检阶段校验所有源 `.opju`/`.opj` 存在性及物理路径唯一性，若同一目录存在 `.opj`/`.opju` 同名别名或源路径与目标 `output_opju_name` 冲突，直接阻断（`ERR_COMPOSE_SOURCE_ALIAS`）；
  - 同一源工程被多个面板引用时仅按物理文件复制一次至隔离临时目录，在新建会话中通过 `doc -a` 追加并利用导入前后 `GraphPages` 差集（BFS 遍历目录树）定位新增图页与工作表；支持按 `graph_name`（忽略大小写唯一匹配）或 0-based `graph_index` 选图，以及可选 `prune_unselected_graphs` 裁剪未引用图页（同一源文件的多面板若该开关冲突则预检拒收）。
- **原生对象挂载与标注锚定**：
  - `opju_graph` 与 `inline_chart_grammar` 面板通过 Origin C `Layout::InsertGraph` 挂载为实时链接图对象（`oc_type_id == 18`、`linked_graph` 指向工程内真实 `GraphPage`），在 Origin 中双击子图即可直接修改曲线、坐标轴与源数据；
  - `image` 面板通过 `insertImg2g` 嵌入布局并同步校正固有宽高比（支持 PNG/TIFF/JPEG 像素头及 SVG `viewBox`/物理尺寸解析，损坏文件报 `ERR_COMPOSE_IMAGE`）；
  - 子图标注（`a`, `b`, `c` / `(a)` / `A` 等，支持按 `journal_spec` 继承默认字号与风格）通过 `label -s` 创建并强制 `attach = 1`（`ATTACH_TO_PAGE`），确保随画布精确定位。
- **24-bit RGB 导出与布局审计闭环**：
  - 默认导出 `formats: ["tif"]`、`dpi: 300`、`compression: "lzw"`、`crop: "page"`、`target_width_mm: canvas.width_mm`；`LayoutPage` 导出的 TIFF 强制验证 24-bit RGB 色彩模式与 LZW 压缩；
  - 重开保存后的合成 `.opju` 捕获 `opju_snapshot["layouts"]`（`page_unit`、逻辑宽高、全部 `objects[]` 的 `oc_type_id`/`linked_graph`/`rect_lu`/`attach`/`text`/`bold`），由 `validator.audit_compose_layout` 与 `audit_rendered_deliverables` 统一核验画布尺寸、对象类型、位置容差、零非预期重叠、标签绑定及全部关联 `GraphPage` 零破损曲线。
- **关键错误码**：`ERR_COMPOSE_ORIGIN_REQUIRED`（`--skip-origin` 禁跑）、`ERR_COMPOSE_CONFIG`、`ERR_COMPOSE_LAYOUT`、`ERR_COMPOSE_SOURCE`、`ERR_COMPOSE_SOURCE_ALIAS`、`ERR_COMPOSE_SOURCE_MUTATED`、`ERR_COMPOSE_GRAPH_SELECT`、`ERR_COMPOSE_IMPORT`、`ERR_COMPOSE_IMAGE`、`ERR_COMPOSE_INLINE`、`ERR_COMPOSE_CAPABILITY`、`ERR_COMPOSE_REOPEN`、`ERR_COMPOSE_EXPORT`。
