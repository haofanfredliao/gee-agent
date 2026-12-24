# CBGB 测试服逐题验收问题记录（Staging）

> 专门记录按 [eval_set_2025_05_08_ds_flash_layered.csv](file:///Users/fred/Code/gee-agent/data/cbgb/eval_set_2025_05_08_ds_flash_layered.csv) 在 `gee-agent-staging` 上逐题实测（含胶囊追问与多轮交互）时暴露出的代码质量、超时策略与状态同步问题，集中归档后按批次治理。

---

## 1. `EBA_F5.1_A1` — Forest growth calculation by raster extraction and zone summaries

- **测试日期**：2026-12-22（Revision `gee-agent-staging-00019-vjx`）
- **测试链路**：原题（`433b8ca1...`）→ 点击胶囊追问（`dd061732...`）→ 追问解释图层/数据（`90e5d835...`）

### 1.1 原题第 1 轮代码报错（API 记忆错误，第 2 轮自愈）
- **现象**：第 1 轮执行 `6.16s` 报错，第 2 轮 `29.86s` 自动修复通过（产出 3 个图层，总耗时 `49.17s`）。
- **报错代码与异常**：
  ```python
  .reduceColumns(
      reducer=ee.Reducer.sum().combine(ee.Reducer.count(), sharedInputs=True),
      selectors=["sum", "count"],
      groupField="NAME",
  )
  # TypeError: Collection.reduceColumns() got an unexpected keyword argument 'groupField'
  ```
- **归因**：`deepseek-flash` 记混 GEE API，把 `ee.Reducer.group(groupField=...)` 的参数写到了 `reduceColumns()` 上；第 2 轮改为 `stats.select(["NAME", "sum"]).getInfo()` 拉回 6 条记录在 Python 侧聚合后顺利通过。属于常规模型 API 失误，恢复环工作正常。

### 1.2 胶囊追问第 1 轮超 150s（代码写法低效，非任务本身重）
- **触发胶囊**：`请对 Sierra de la Macarena 单独统计森林增长像元数量，并核对换算为公顷后的面积是否与 2,990.69 ha 一致。`
- **现象**：第 1 轮 `150.0s` 硬超时；第 2 轮仅 **`15.48s`** 一次跑通（产出 2 个图层 + 1 张表）。
- **代码对比（证实 100% 是第 1 轮代码质量问题）**：
  - **第 1 轮（超时）**：对全球 30 万+ 要素的 `WCMC/WDPA/current/polygons` 直接做无空间索引、无国家过滤的全表模糊扫描 `wdpd.filter(ee.Filter.stringContains('NAME', 'Macarena'))`，且连续发了 **4 次独立 `.getInfo()`**（`size`、`aggregate_array`、`count_dict`、`area_dict`），相当于把全球 WDPA 全表扫了 4 遍。
  - **第 2 轮（15.48s）**：加上 `filterBounds(aoi)` 空间索引过滤 + `simplify(30)` + 双波段 `stack` 合并为 **1 次 `ee.Dictionary(...).getInfo()`**，耗时暴降 10 倍。
- **针对“真正超重会超时任务”的外层 3 态调整讨论**：
  - **保持外层 3 态（`complete` / `needs_input` / `failed`）不膨胀**，但在内部语义态与恢复策略上区分「代码报错」与「资源/超时受限」：
    1. **首轮紧凑超时**：第 1 轮交互超时可收紧至 `60–90s`（第 2 轮给 `120–150s`），避免像本例“漏加 `filterBounds`”干等 2 分半才触发重写；
    2. **连续 2 轮超时早停转 `needs_input`**：若优化后第 2 轮仍超时，判定为真正超重计算任务，不再烧第 3 轮，直接映射为外层 `needs_input`（而非冷冰冰的 `failed`），向用户明确建议缩小研究区/时间窗或调大统计尺度（如 30m → 100m）。

### 1.3 第 3 轮追问出现“多余重挂图层”且“图层数量对不上（图上 5 层却说这 3 层）”
- **现象**：第 3 轮（`90e5d835...`）仅追问解释已有数据/结果，沙箱却重新 `emit_layer` 挂了 2 个新标题的重复图层，并在回答中称“地图上一共三层”（当时左侧图层栏实际已有 Turn 1 的 3 层 + Turn 2 的 2 层 = 5 层）。
- **根因（两处系统状态与路由缺口）**：
  1. **纯解释性追问误进沙箱 + 沙箱机械重复 `emit_layer`**：追问被派进 `run_gee_python` 后，模型受 `emit_layer` 交付目标影响，把 `prev_sandbox_layer_1` / `prev_sandbox_layer_2` 改名后又重新 `emit_layer` 了一遍，前端按新 URL 累加导致图层栏出现重复层。
  2. **后端与沙箱不知道前端当前真实的 `visible_layers` 清单**：
     - 地图图层栏是跨轮次累加的（Turn 1 的 3 层 + Turn 2 的 2 层 = 5 层）；
     - 但 `WORKSPACE_ASSETS` 的 `last_turn_output` 只注入了紧邻上一轮（Turn 2）的 **2 个图层 + 1 张表**；模型既看不到 Turn 1 留在地图上的 3 层，又把 Turn 2 的“2 图层 + 1 表”强行凑成“地图上一共三层”。
- **后续修复方向（待积累后集中治）**：
  1. 前端发请求时同步透传当前地图图层清单（`map_layers` / `visible_layers`：`title / visible / source_run_id`），作为对话上下文与 `answer_direct` 的真相源；
  2. 纯粹解释已有图层或统计结果的追问优先走 `answer_direct` 秒回，不启动沙箱；即便进沙箱，也明确仅在产生**新计算结果**时调用 `emit_layer`，不重复挂已有图层。

### 1.4 重测原题失败记录（稳定性问题，run `a42ee14b...`，总耗时 `422.7s` FAIL）
- **现象**：同样输入 `EBA_F5.1_A1` 原题，本次 3 轮全败（第 1 轮 `150s` 超时、第 2 轮 `150s` 超时、第 3 轮 `max_tokens=16384` 思考耗尽截断），与此前 29.8s 跑通形成鲜明对比，暴露 `deepseek-flash` 在大表过滤写法上的强随机性。
- **逐轮代码归因（对比成功轮 `433b8ca1...`）**：
  - **成功轮（29.8s）**：用单次精确过滤 `wdpa.filter(ee.Filter.inList("NAME", pa_names))` + 一次 `reduceRegions`。
  - **本次第 1 轮（150s 超时）**：写成客户端 `for` 循环 6 个保护区，每个保护区做 `filter(ee.Filter.stringContains('NAME', kw))` + 3 次 `.getInfo()`（`size`、`aggregate_array`、`reduceRegion`），合计 **18 次串行 `.getInfo()` + 6 次全表模糊扫描**。
  - **本次第 2 轮（150s 超时）**：虽合并为服务端 `map(make_zone)` + `reduceRegions`，但 `make_zone` 内仍嵌套了 6 次 `stringContains` 全表模糊扫描 + `sub.geometry()` 几何合并（Chiribiquete 单区面积即达 420 万公顷），再次打满 150s。
  - **本次第 3 轮（`static_failed`）**：连续两次超时后模型陷入过度思考，吃空 `max_tokens=16384` 未吐出代码（`finish_reason="length"`）。
- **印证的优化方向**：
  - 本例直接印证了“首轮超时收紧 + 连续 2 轮超时早停 / 触发模型分层升级（`WORKBENCH_SANDBOX_MODEL_TIERS`）”的必要性——否则单次失败就会空烧 7 分钟。

### 1.5 连续 3 次复测全败归因（`01145ff9` / `de6305fe` / `146ceee7`，共 3 轮均未产出结果）
- **逐次实况**：
  1. **Run `01145ff9`（`220.1s` FAIL）**：第 1 轮客户端 `for` 循环 6 个保护区做 13 次串行 `.getInfo()` → **`150s` 超时**；第 2 轮 `finish_reason=stop` 自身写出 **`SyntaxError`（line 36）**；第 3 轮对 `ee.Filter.stringContains("NAME", kw, False)` 误传第 3 个参数报错（`Actual value: false`）。
  2. **Run `de6305fe`（`2.24s` `needs_input`）**：第 1 轮直接触发了 Batch 3 新增的代码前 `early_stop`，属于**对公开标准题过度保守误早停**。
  3. **Run `146ceee7`（`212.3s` FAIL）**：第 1 轮自身写出 **`SyntaxError`（line 37）**；第 2 轮又是客户端 `for t in targets:` 循环逐区 `.getInfo()` → **`150s` 超时**；第 3 轮编造不存在的 API **`ee.Filter.stringMatches`**（`AttributeError`）。
- **核心共性结论（为何离线裸测 1 次过，工作台连测 4 次仅过 1 次）**：
  - 离线纯数值评测里 `deepseek-flash` 只写 ~25 行精简脚本（`inList` + 1 次 `reduceRegions`）；进入工作台模式后，模型为追求“表格+图层+模糊匹配+统计对比”把脚本写到 **120–160 行（过度工程化）**；
  - 代码一拉长，`deepseek-flash` 的三个硬短板集中爆发：① 反复写出客户端 `for` 循环逐区 `.getInfo()` 撞 `150s` 超时（4 次重测共撞 5 次超时）；② 频发 GEE API 幻觉（`reduceColumns(groupField=...)`、`stringContains(..., False)`、`Filter.stringMatches`）与 Python `SyntaxError`；③ 偶发过度保守误触发 `early_stop`。
  - **高确定性解药**：这不是再堆 prompt 规则能根治的，而是单模型能力上限问题——建议后续接入已预留的 **`WORKBENCH_SANDBOX_MODEL_TIERS` 分层升级**（第 1 轮用 `deepseek-flash` 控成本，失败后第 2/3 轮升级到 `gpt-6.3-astra-oai` / `gemini-4-hydrogen` 兜底救场），同时收紧 `early_stop` 触发条件避免对公开数据集标准题误早停。


### 1.6 2026-12-23 再次复测（run `3af8727b...`，`533.8s` FAIL）
- 3 轮全部触发 `Execution timed out after 150s.`（此前 `4f9fa39f...` 亦为 2 轮超时 + 第 3 轮 `stringContains` 第 3 参数报错 `383.6s`）。基本坐实 `EBA_F5.1_A1` 在离线 notebook 一次通过有较大偶然性，在工作台模式下单靠 `deepseek-flash` 稳定性极低。

---

## 2. `EBD_F4.1_C1` — 刚果盆地 2023 全年 EVI 30th 百分位合成瓦片加载失败（2026-12-23）

- **现象**：计算任务本身成功完成，但地图上生成的图层 `EVI 30th percentile composite (Congo Basin, 2023)` 瓦片全部加载不出来。
- **日志实锤归因（非缓存空间不足）**：
  - Cloud Logging 显示 `zoom = 4, 5, 6` 下全部 `analysis_tile` 请求均在 **`gee_tile ≈ 22,023 ms`（22 秒）** 处超时并返回 **`HTTP 503`**。
  - 根因：2023 全年刚果盆地（上百万 km²）Sentinel-2 `percentile([30])` EVI 合成计算图极重；计算脚本只做了局部/单点采样所以很快跑完，但 `emit_layer` 挂上地图的是整幅惰性合成影像——在低缩放级别（`zoom 4–6`）单张瓦片覆盖数百公里，GEE 服务端实时渲染单张 PNG 超过后端 `workbench_tiles.py` 的 **22s 上游超时**，全部 503。
- **后续修复方向**：
  1. 对大范围重计算合成图层的瓦片 503 超时，前端给出明确提示（如“该图层在当前低缩放级别计算量过大，请放大至局部区域查看”），避免静默空白；
  2. 评估对高耗时分析瓦片的超时策略与局部裁剪/展示尺度建议。

---

## 3. 通用目录问答基建缺口：「GEE 中有什么单通道影像？」回答不出来（2026-12-23）

- **现象**：询问「GEE 中有什么单通道影像」无法得到准确的目录级回答。
- **根因（Tool / Connector 基建缺口，非沙箱问题）**：
  - 现有 `inspect_assets` 仅查询工作区已保存资产和用户 GEE 项目根目录，不查 GEE 官方公开目录；
  - 现有 `research_gee`（`gee_knowledge.read_references`）仅支持按精确数据集 ID 或固定 Guide Key 拉取文档，**缺少面向 GEE 公开 STAC 目录的开放式检索/筛选 Connector**（例如按波段数=1、分辨率、主题/传感器搜索）；
  - 单轨模式下走 `answer_direct` 也只能靠模型静态记忆泛泛而谈，无法基于真实 GEE Catalog 给出权威列表。
- **后续修复方向**：
  - 补齐轻量只读 **GEE Public Catalog Search Connector**（基于官方 STAC 索引或本地预建轻量目录索引，支持按关键词/波段数/传感器/分辨率检索并带官方链接），补全「数据发现」这一环基建。


---

## 4. `EBD_F4.1_C2`（里斯本）与 `EBA_F2.0_A2`（西雅图）— 单点视觉预览框形态 + 里斯本两次结果分歧（2026-12-24）

### 4.1 单点提取任务的地图预览框（圆形 vs 矩形）体验观察
- **现象**：西雅图（`EBA_F2.0_A2`）与里斯本（`EBD_F4.1_C2`）在地图上有时出现圆形裁剪框、有时出现矩形裁剪框。
- **归因**：两道题均为**精确单点提取**，数值均在 `ee.Geometry.Point([lon, lat])` 上计算；地图上的圆（`point.buffer(5000)`）或矩形（`point.buffer(5000).bounds()`）仅是模型为 `emit_layer` 临时构造的周边预览窗口。
- **体验优化方向**：后续可在回复合成中明确区分「精确点位采样」与「周边预览裁剪范围」，避免用户误以为数值是在圆/矩形内求区域均值。

### 4.2 里斯本（`EBD_F4.1_C2`）两次测试结果不同（`0.118` vs `0.078`）
- **日志对比（两次代码逻辑均正确，差异在 `crs` 口径）**：
  - **第 1 次**：显式传了 `crs='EPSG:32629'`（葡萄牙 Landsat 原生 UTM 29N 投影）在 30m 原生网格取点 → 得 `0.118`（与此前 CBGB 评测中 `gpt-6.3-astra_ec` / `gpt-6.2-sol` 一致）；
  - **第 2 次**（`86c525e5...`）：省略 `crs`，沿用 `collection.median()` 退化后的 `EPSG:4326` 网格取点 → 得 `0.078`（命中 CBGB 静态真值 `0.0776`）。
- **结论**：并非第 1 次算错，而是城市高异质性地表上单点像元在 `EPSG:32629` 与 `EPSG:4326` 间偏移半个像元导致的经典投影分歧（与 [cbgb-evaluation-report.md](file:///Users/fred/Code/gee-agent/docs/cbgb-evaluation-report.md) 保留意见一致）。


---

## 5. `EBA_A1.3_A1`、`EBA_F1.3_A3` 与通用表格/出图体验观察（2026-12-24，测至 `EBA_F1.3_A3`）

### 5.1 `EBA_A1.3_A1` 跑通轮次仍耗时 61.4s（对比离线基线 17.8s）
- **实测日志**（`run_id = 853d33b4`）：第 1 轮 `static_failed`；第 2 轮 `completed`，总耗时 `61.36s`（其中 `ee_init = 4.51s`、`bounds = 0.40s`）。
- **根因**：离线基线脚本全程仅 **1 次 `.getInfo()`**；而本次工作台脚本里模型写了 **7 次独立的 `.getInfo()`**（对 800 MB 的 `GRIP4/Africa` 反复做字段/条数/分组长度统计），导致纯 GEE 服务端耗时拉长到 ~55 秒。属于 `deepseek-flash` 工作台模式“过度加戏 + 多次 `.getInfo()`”的共性问题。

### 5.2 `EBA_F1.3_A3`（Sentinel-2 vs MODIS 景数对比）仅加载一个孤立点（待讨论）
- **实测日志**（`run_id = e45dcdda`）：`11.3s` 一次通过（沙箱 `8.2s`，`layers = 1`，`tables = 1`）。
- **体验问题**：原题是对比 2017 年 Sentinel-2 与 MODIS 覆盖某点的景数，模型只在地图上挂了一个孤立的采样点；既不需要加载全部 100 景影像，但只挂一个孤点又显得信息量太弱。
- **后续讨论方向**：对「影像景数/元数据对比」类任务，约定更合理的可视化证据形态（例如：点位 + 两个传感器各 1 景代表性/最早无云快视图或足迹范围，或者纯元数据统计干脆不出多余空图层）。

### 5.3 Agent 过度偏好输出表格（单值题也强行出表）
- **现象**：从 `FRC_5` 到 `EBA_F1.3_A3` 几乎每题都产出至少 1 张表格，很多单值结果（如单个湖泊 ID、单点数值）并不适合用表格呈现。
- **双层根因**：
  1. [code_sandbox.py](file:///Users/fred/Code/gee-agent/backend/app/services/code_sandbox.py) 宿主层目前有一段遗留兜底逻辑：只要 `not result.tables`，宿主就会强行补造一张 1 行的 `"沙箱计算结果"` 表格（Batch 2 上了 Response Synthesis 后，这个兜底已多余）；
  2. `SANDBOX_SYSTEM_PROMPT` 对 `emit_table` 缺少“仅多行拆解/对比时使用”的克制提示，模型倾向于每题都主动 `emit_table`。
- **后续修复方向**：在 `workbench` 模式下移除宿主强行补造单行 `"沙箱计算结果"` 表的逻辑，并在 Prompt 明确 `emit_table` 仅用于多行明细/分组对比，单值结果直接交由自然语言回复呈现。


---

## 6. `EBA_F2.0_A3`、`EBA_F3.1_A1`、`EBA_F5.0_A4` 与回复 Markdown 渲染需求（2026-12-24）

### 6.1 `EBA_F3.1_A1`（`0b60c962`）与 `EBA_F5.0_A4`（`de4dcc70` / `3484a887`）：把 L2 缩放系数误用到 `T1_TOA` 上，同时导致「算错 + 单一色块」
- **日志实锤根因（一因两果）**：
  - 两题数据集均为 **`LANDSAT/LC08/C02/T1_TOA`**（在 GEE 中**已是 `[0, 1]` 浮点反射率**，不需要乘系数）；
  - 但 `deepseek-flash` 混用了 Level-2（`T1_L2`）的定标公式：
    ```python
    scaled = img.select(["B5", "B4"]).multiply(0.0000275).add(-0.2)
    ```
  - 结果把原本 `0.05–0.40` 的反射率像元全部压缩到了 **`-0.19999`** 附近的一个极窄区间：
    1. **算错**：比值指数（NDVI / NBR）分子分母全部畸变，导致数值偏差或完全算错；
    2. **渲染成单一色块**：整幅图层像元几乎全是 `-0.19999`，套上常规 `min/max` 拉伸直接变成一整块纯色；用户手动切 **2%–98% 拉伸**时把 `[-0.199998, -0.199985]` 重新拉满，纹理才恢复显示。
- **后续防御方向**：`emit_layer` 或后置校验可对单波段影像的真实值域与 `vis_params` 范围做轻量 sanity check（如数值全落在 `[-0.201, -0.199]` 或 `min/max` 严重失配时给恢复环/告警信号）。

### 6.2 `EBA_F2.0_A3`（`ce458471`）与校正值略有差异
- **归因**：单点 NDBI 提取（`COPERNICUS/S2_HARMONIZED`，`B11` 20m + `B8` 10m），脚本在 `reduceRegion(scale=10)` 时未传原生 UTM `crs`，与 `EBD_F4.1_C2` 同属单点跨投影网格偏移分歧。

### 6.3 体验升级需求：聊天回复正文支持 Markdown 渲染
- **现状**：[AgentPane.tsx#L119](file:///Users/fred/Code/gee-agent/frontend/lab2/src/AgentPane.tsx#L119) 目前将 `reply` 直接渲染为纯文本 `<p className="reply">{reply}</p>`，不支持粗体、列表、分级标题、代码块等 Markdown 排版。
- **后续改进**：前端接入轻量安全的 Markdown 渲染组件渲染 `.reply`，并在 `SYNTHESIS_SYSTEM_PROMPT` 中鼓励模型用简洁的 Markdown 排版（加粗核心结论、分点列出数据口径与图层引导）提升可读性。


---

## 7. `EBD_F3.1_C1`、`EBD_F3.2_C2`、`EBD_F4.4_C2`、`EBD_F5.0_C1`（2026-12-24）

### 7.1 `EBD_F3.1_C1`（`9a52d097`）：数值算对，但 `vis_params` 瞎猜 `0–1` 导致单一色块
- **根因**：本题计算完全正确（按题干使用未二次定标的 `T1_TOA`，算出 BAI 均值 `146.667`，参考 `146.681`）。但 BAI 实际值域高达 **`0 ~ 200+`**，模型在 `emit_layer` 里硬写了 `vis_params={"min": 0, "max": 1.0}`，导致几乎整张图都被截断成色带顶端的单一深紫色；手动切 **2%–98% 拉伸**后恢复正常。
- **共性归类**：与 6.1 合并来看，LLM 在 `emit_layer` 中手写 `min/max` 经常与真实像元分布严重失配。后续应在 `emit_layer` 或图层渲染层支持**自适应 2%–98% 百分位拉伸**（或单波段值域 sanity check），避免动辄出现单一色块。

### 7.2 `EBD_F3.2_C2`（`cd13b85a` 第 1 次伪成功 / `821b0c65` 第 2 次一遍过）：模型只写了探测脚本就“提前交卷”
- **第 1 次伪成功根因**：`cd13b85a` 全文仅 11 行，只 `print` 了 NAIP 2006 影像数量、第一景 ID、波段名与属性，**完全没有执行卷积计算，也未调用 `emit_answer` / `emit_table` / `emit_layer`**（典型的交互式 notebook“先探一下再算”习惯）。
- **系统漏洞**：沙箱目前只要 `returncode == 0` 且未触发 `request_clarification`，就直接按 `outcome=completed` 结案（本轮 `layer_count=0, table_count=0`），导致“半成品探测输出”被伪成功交卷。
- **后续修复方向**：
  1. 在 `SANDBOX_SYSTEM_PROMPT` 明确说明沙箱是**单次端到端执行**，不要只写半途探测/打印元数据的脚本就结束；
  2. 宿主层增加轻量完成度护栏：当 `returncode == 0` 但未产生任何有效交付物（无 `emit_answer`、`emit_table`、`emit_layer` 且非 `no_data`/`needs_input`）时，不直接按成功交卷，可触发恢复环提醒模型完成计算并交付结果。

### 7.3 `EBD_F4.4_C2`（`c607e061` 第 1 次算错 / `dbcbce6a` 第 2 次算对）：定标系数笔误 `2.7e-5` vs `2.75e-5`
- **根因**：第 1 次把 Landsat C2 L2 缩放系数写漏了一位（`multiply(2.7e-5).subtract(0.2)` 而非 `0.0000275`），在减 `0.2` 后放大了低反射率森林像元的 NBR 偏差，导致 `dNBR > 0.15` 面积算偏；第 2 次写对了 `0.0000275` 即命中参考答案 `2700`（但单轮耗时 `147.7s`，逼近 `150s` 超时线）。

### 7.4 `EBD_F5.0_C1`（`cd80e148` / `d1fe2b90` / `f398e433`）：三轮均未命中参考答案 `136000`
- **日志对比**：三轮代码每次都在不同实现口径上摇摆：
  1. **第 1 轮（`cd80e148`）**：`geodesic=False` + 逐景 NDVI 后 median，但 `reduceRegion` 传了 `bestEffort=True`（大面积区域可能触发降采样漂移）；
  2. **第 2 轮（`d1fe2b90`）**：默认 `geodesic=True` Polygon + **先对波段求 `median()` 再算 NDVI**（而非逐景 NDVI 再取中位数）；
  3. **第 3 轮（`f398e433`）**：`geodesic=False` + 逐景 NDVI 后 median + 无 `bestEffort`，但额外加了 **`QA_PIXEL` 逐像元云掩膜**（改变了像元有效序列与中位数，且单轮耗时 `102.6s`）。
- **结论**：本题在 notebook 裸测时 `deepseek-flash` 曾 oneshot 命中 `136000`，说明问题不在能力上限，而在模型对 `bestEffort=True` / 先合成再算指数 / 额外加 QA 掩膜等隐性口径的随机漂移。


---

## 8. `FRC_13`、`FRC_3`、`FRC_62`、`EBD_F3.0_C2`、`EBD_F4.6_C1`（2026-12-24）

### 8.1 `FRC_13`（`374bf341` / `02b754e1`）：纯组合数学题，题干 URL 无需联网
- **路由**：两次均正确路由至 `answer_direct`（0 EE 调用）。
- **URL 核查**：题干中的 `https://www.mdpi.com/2504-3900/2/7/364` 是 Filipponi (2018) 提出 BAIS2 的原论文（*Proceedings* 2(7):364），但题干已给出完整公式、5 个候选 VNIR 波段及去重规则（`Z` 位 5 选 1，乘积 `X*Y` 对称从余下 4 个中无序选 2 个，`5 × C(4,2) = 30`）。第 1 次答错是路由侧非思考模型心算组合数失误，与无联网能力无关。

### 8.2 `FRC_3`（`30d132e7` / `cf1a71af`）：第 2 轮算术没错，但因手写 `.style()` 非法参数重修 2 次
- **根因**：`cf1a71af` 计算逻辑一遍写对，但在调用 `emit_layer` 前自己手调 `selected_with_area.style(...)`，连续传了 GEE 不支持的 CSS/Leaflet 参数名：`att=1` 传 `opacity`、`att=2` 传 `fillOpacity`，直到 `att=3` 才去掉非法参数通过。

### 8.3 `FRC_62`（`970df3f8` / `52c89787`）：网格缩放偏差 + 2%–98% 拉伸触发无界影像报错（后端 Bug）
- **数值差异**：第 1 轮硬编码 `MOD_SCALE = 250`（而 MODIS 真实原生分辨率为 `231.656 m`）导致耕地网格重采样偏移；第 2 轮从 `proj_info['transform'][0]` 读取真实 `231.656 m`，得出与 report 中多数前沿模型一致的 `991.5`。
- **2%–98% 拉伸报错根因（实锤后端 Bug）**：
  - [code_sandbox.py#L1258](file:///Users/fred/Code/gee-agent/backend/app/services/code_sandbox.py#L1258) 发布沙箱图层创建 `RasterArtifact` 时硬写了 `regions=[]`；
  - [layer_styles.py#L489](file:///Users/fred/Code/gee-agent/backend/app/services/layer_styles.py#L489) 计算百分位拉伸时回退到 `image.geometry()`；
  - 当脚本向 `emit_layer` 传入未 `.clip(aoi)` 的 `.median()` 合成影像（无界全球图像）时，`reduceRegion` 直接抛出 `Provide 'geometry' parameter when aggregating over an unbounded image.`。
- **修复方向**：`layer_styles.py` 的 `_ranges()` 在 `artifact.regions` 为空时应优先使用图层的 `bounds` 构造 `ee.Geometry.Rectangle(bounds)`（或在 `emit_layer` 发布时将 `bounds` 写入 `RasterArtifact`）。

### 8.4 `EBD_F3.0_C2`（`e87a581b` / `267e4893`）：`0.562` vs `-0.231` 的根因实锤（无截距回归）
- **根因**：GEE 的 `ee.Reducer.linearRegression(numX=1, numY=1)` 默认**不带截距项（强行过原点拟合 `NIR = slope * NDVI`）**，算出的斜率就是 `0.562`；只有显式拼入常数波段 `ee.Image.constant(1)` 配合 `linearRegression(numX=2, numY=1)`（或改用 `ee.Reducer.linearFit()`）才是标准带截距线性回归（`-0.231`）。第 2 轮（`267e4893`）和此前 report 独立 EC 跑次一样，漏加了常数波段导致直接交了 `0.562`。

### 8.5 `EBD_F4.6_C1`（`31d29c90`）：结果无误，但发布了无几何的空矢量图层
- **根因**：脚本用 `ee.Feature(None, {'doy': ..., 'ndvi': ...})` 构造了纯属性时间序列 `FeatureCollection`（所有要素 `geometry=None`），随后又把它传给 `emit_layer("NDVI Time Series Features", ...)`，在前端生成了一个毫无地图要素的空 `mixed` 矢量图层。
- **修复方向**：`emit_layer` 接收 `FeatureCollection` 时，若 `bounds` 不可用且要素无有效几何（如纯属性表），应跳过发图并记录 warning（此类时间序列数据应走 `emit_table`）。


---

## 9. `EBD_F5.1_C1`、`FRC_67`、`FRC_9` 与缩放重加载所有可见图层（`1_oneshot_solved` 收官，2026-12-24）

### 9.1 `EBD_F5.1_C1`（`dd84a196` / `8943f7e3`）：两次均算 `51233`，属于正确结果（上游 WDPA 边界更新）
- **核实**：`WCMC/WDPA/current/polygons` 为动态更新资产，之前 notebook 裸测已确认当前实时真值约 `51217`（而非老版答案 `53447.297`）。两轮均稳定算出 `51233`（与 `51217` 差 `0.03%`，来自 `scale=30` 默认投影 vs GFC 原生网格的微小差异），核心逻辑完全正确。

### 9.2 `FRC_67`（`babf52a8` `26.17` / `aa0313d3` `25.55` vs 参考 `26.048`）
- **第 2 轮（`25.55`）偏差根因**：题干文字误写 `MODIS/061/MOD11A1` 为 `"0.05 Degree"`（实际 `MOD11A1` 是 1 km，0.05° 是 `MOD11C1`），第 2 轮模型被文字误导手写了 `scale=5000`，将 1 km 像元粗采样到 5 km 混入海湾边缘像元导致均温拉低约 `0.5°C`。
- **第 1 轮（`26.17`）**：使用了正确 `scale=1000`，与 `26.048` 仅差 `0.12°C`（`0.46%`），来自 `scale=1000` vs 原生 `926.6 m` 投影及“先月均图再空间均值”的聚合顺序差异。

### 9.3 `FRC_9`（`53024585`）：表格 `Lake Name` 列全显示 `Unnamed`
- **根因**：脚本已动态探测字段名（`pick(["lake_name", "lake_nam", "name"])`），但 `HydroLakes/lake_poly_v10` 原始数据中该区域中小型湖泊的 `Lake_name` 属性本身全为 `null`/空值，模型用 `"Unnamed"` 填充占位。后续输出表格时可避免保留全空/全 Unnamed 的无信息列。

### 9.4 系统体验问题：地图缩放（zoom）会重加载所有已勾选显示的图层
- **现状定位**：[Map.tsx#L395-L398](file:///Users/fred/Code/gee-agent/frontend/lab2/src/Map.tsx#L395-L398) 仅在 `item.bounds` 存在且经度跨度 `< 180°` 时才向 Leaflet `AnalysisTiles` 传入 `bounds`；无 `bounds` 或跨度过大的图层会被视为全球图层，在任何位置缩放都会发起瓦片请求；同时大量跨地区旧图层长期保持 `visible=true` 会争抢 `AnalysisTiles` 的 4 并发瓦片队列。
- **优化方向**：
  1. 强制确保 `emit_layer` 产物带有紧致 `bounds`（缺失时用关联 AOI 兜底），并对不与当前视口（scope）相交的图层跳过瓦片加载；
  2. 新一轮跨区域分析出图时，支持自动隐藏非当前研究区的旧图层（或按“当前视口/当前任务”管理可见性），减少无效瓦片请求。


---

## 10. `2_fixed_by_ec` 收官与前端交互/聊天体验需求（2026-12-24）

### 10.1 题目执行复盘
- **`EBA_A1.2_A1a`（`5497b5be` / `8df514db`）**：两次均一遍过且稳定算出 `221.388`（对比 notebook 裸测实时真值 `193.649`）。原因是两轮脚本都额外加了 `SCL` + `QA60`/`MSK_CLDPRB` 逐像元云掩膜，改变了 2020 中位数合成光谱分布，而本题仅 8 个训练点（4 正 4 负）的 Random Forest 对输入光谱非常敏感。
- **`EBD_F2.2_C2`（`6d404cff` / `ca7f4467`，3904 字）与 `EBD_F3.0_C1`（`94f8a279` / `b7296a8a`，2614 字）**：
  - **截断根因**：后端 `WorkbenchRequest.message` 已支持 `max_length=8000`（[workbench.py#L42](file:///Users/fred/Code/gee-agent/backend/app/models/workbench.py#L42)），但前端输入框 [Composer.tsx#L117](file:///Users/fred/Code/gee-agent/frontend/lab2/src/Composer.tsx#L117) 仍硬限 `maxLength={2400}`，导致两道长题被截断：
    - `EBD_F2.2_C2` 被迫拆两轮发送，上下文割裂导致算错；
    - `EBD_F3.0_C1` 末尾关于“反射率定标”的 Notes 被截掉，第 2 轮（`b7296a8a`）直接拿未缩放的 Landsat 8 L2 整数 DN 算 NDVI，叠加 `qualityMosaic('time')` 升序分歧导致结果偏离较大。
  - **修复方向**：将 `Composer.tsx` 的 `maxLength` 对齐后端提高至 `8000`（或更高）。
- **`FRC_2`（`3abbd60e`）**：重试 1 次成功，结果正确。

### 10.2 前端 UI 与图层面板问题（纳入后续前端优化批次）
1. **折叠箭头太小 & Symbology 调色板命名/排序**：
   - 图层条目（`.layer-caret`）和菜单中的折叠箭头尺寸过小，需要调大点击热区与视觉尺寸；
   - 栅格 Symbology 调色板：把品牌色往后排，优先展示地理从业者习惯的标准色带（如灰度、地形、植被、热力等），同时去掉 [RasterStyleEditor.tsx#L79](file:///Users/fred/Code/gee-agent/frontend/lab2/src/RasterStyleEditor.tsx#L79) 的 `"品牌五色循环"` 和 [ColorRampPopover.tsx#L161](file:///Users/fred/Code/gee-agent/frontend/lab2/src/ui/ColorRampPopover.tsx#L161) 的 `"品牌单色阶"` 等刻意表述。
2. **图层点击无反应（如 `NDWI - Sentinel-2 latest-pixel composite`）定位**：
   - 并非图层数量卡顿所致；核对 [AssetPanel.tsx#L861-L879](file:///Users/fred/Code/gee-agent/frontend/lab2/src/AssetPanel.tsx#L861-L879)，当某个图层没有图例（`hasLegend === false`，例如脚本 `emit_layer` 未传 `palette`/`legend`）时，折叠按钮 `▸` 依然显示但被设为了 `disabled={!hasLegend}`，点击标题也不会展开，给用户的体感就是“点不动/卡死”。
   - **修复方向**：无图例图层要么隐藏折叠箭头（或置灰并给出 tooltip），要么默认生成连续色带图例；同时大量图层加载时的卡顿结合 §9.4 视口裁剪一并优化。

### 10.3 聊天窗口用户体验升级项目（规划）
- 将此前记录的 **回复正文 Markdown 渲染**（§6.3）与主流 AI Agent 聊天交互合并为一个专项：
  - 回复正文支持 Markdown 渲染（标题、粗体、列表、代码块、表格等）；
  - 支持用户 Query 与 Agent 回复的一键复制；
  - 支持撤回 / 重试 / 编辑重发（重新运行或分叉）等常规对话操作；
  - 放开输入框字数上限（对齐后端 `8000`+）。


---

## 11. `3_unsolved` & `4_excluded` 收官（2026-12-24）

### 11.1 题目执行复盘
- **`EBD_F2.1_C1`（`eb585bf7`）**：一遍过（此前 notebook 裸测 oneshot & EC 均未解决）。
- **`EBA_A1.2_A1b`（`b009efb2` / `83dcbe7b`）**：
  - 第 1 轮（`b009efb2`）3 次均耗在 `ee.Classifier.libsvm` 参数踩坑上（`att=1` 误用已废弃 `Classifier.svm` → `att=2` 传 `oneClass=False` 布尔类型错 → `att=3` 非多项式核传 `degree` 报错）；
  - 第 2 轮（`83dcbe7b`）修复 1 次命中校正真值 `44.684`（此前 notebook 裸测未解决）。
- **`EBD_F2.1_C2`（`77c09411`）**：修复 1 次得到结果；但聚类图层默认以连续色带展示，用户手动切「唯一值」样式时报 `图层范围过大，无法在原始分辨率读取唯一值`。
  - **实锤根因（与 §8.3 `FRC_62` 完全同源）**：[layer_styles.py#L529-L535](file:///Users/fred/Code/gee-agent/backend/app/services/layer_styles.py#L529-L535) 的 `_discover_classes()` 在 `source.artifact.regions` 为空时回退到 `image.geometry()`，而沙箱发布图层时硬写了 `regions=[]`（[code_sandbox.py#L1258](file:///Users/fred/Code/gee-agent/backend/app/services/code_sandbox.py#L1258)），导致对全场景/无界影像按原始分辨率做 `frequencyHistogram` 直接撞上 `Too many pixels`。
  - **统一修复方向**：让 `layer_styles.py` 的 `_ranges()` 和 `_discover_classes()` 在 `artifact.regions` 为空时统一回退到图层自带的 `bounds`（`ee.Geometry.Rectangle(bounds)`），一举解决 `FRC_62`（2%–98% 拉伸报 unbounded）和 `EBD_F2.1_C2`（唯一值报范围过大）。
- **`EBD_F4.6_C2`（`c1ed3aa6` / `a869e3de`）**：第 1 次错、第 2 次对（此前 notebook 裸测未解决）。
- **`EBA_F5.1_A2`（`18f2e28b` / `26abd1d3`，GRA 论文排除的高耗时题）**：
  - 第 1 轮（`18f2e28b`）在 `att=2` 用 `WDPAID` 二次过滤 `WDPA` 得到空面积后触发 `request_clarification(..., reason="no_data")`，成功走了 Batch 3 的体面早停通道；
  - 第 2 轮（`26abd1d3`）3 次分别因空列表下标越界 `IndexError`（`att=1, 3`）和静态检查未通过（`att=2`）失败。





