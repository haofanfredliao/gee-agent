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
