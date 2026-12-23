# NADIR Basalt 开发备忘录：对话回复合成（Response Synthesis）与协作者体验升级

- **日期**：2026-12-20
- **适用范围**：NADIR Basalt（对话回复层 + 前端消息呈现）
- **关联文档**：`basalt-multimodal-asset-memo.md`（多模态空间资产的“数据访问”与“数据认知”架构）

## 1. 问题现象与根因诊断

当前工作台聊天框的回复停留在“埋头苦干的老黄牛”形态：执行完沙箱脚本后，直接把原始 `stdout`（例如 `total GRIP4 road length within Lesotho: 3300.914 km`）连同大块运行详情与单行表格一起丢给用户，缺乏 AI 协作者应有的问题理解、口径佐证、地图引导与下一步探索建议。

根因只有两个：
1. **缺少 `Observation → Response Synthesis` 最后一跳**：工具/沙箱的原始输出直接充当了最终聊天回复，Agent 脑层没有机会基于执行结果组织面向用户的表达；
2. **缺少结构化的运行态佐证（Evidence）**：即使强行加一层回复润色，如果模型只拿到一个孤立数字而不知道“用了哪份资产、在哪个区域、地图挂了什么图层”，也只能产出空洞的客套话。

## 2. 与「多模态资产访问与认知」开发项的关联

这份备忘录与 `basalt-multimodal-asset-memo.md` 并非两条孤立需求，而是**上下游数据飞轮**：

| 关联环节 | `basalt-multimodal-asset-memo.md` 提供什么 | 本项（Response Synthesis）如何消费与反哺 |
| :--- | :--- | :--- |
| **有据可依的解读** | `Asset Card`（资产身世、地名、波段/字段、语义摘要）与血缘信息 | Synthesizer 据此说明“用了哪两份数据、空间范围在哪、有哪些数据口径特点”，确保每句佐证都 grounded，不靠瞎编 |
| **图话联动** | 沙箱 `emit_layer` 产出的图层清单与 `visible` 状态 | Synthesizer 在回复中自然引导用户查看左侧地图上的对应图层（例如“已叠加莱索托国界与裁剪后的路网供核查”） |
| **多轮探索闭环** | 统一句柄 `load_asset(asset_id)` + 活跃指针 | Synthesizer 基于当前工作区已有资产生成的 `suggested_next_steps`（下一步 Hook），用户点一下就能直接复用已有资产进入下一轮深挖 |

**给 Agy 的并行落地建议**：两项可以通过一份极薄的 `Execution Evidence` 契约解耦——可以先落 Response Synthesis（初期消费现有 run 的产出、表格、图层与资产摘要），待完整 `Asset Card` 与 `load_asset` 上线后，自动注入更丰富的资产上下文，无需推倒重做。

## 3. 核心开发拆解

### 3.1 架构层：补齐 `Observation → Response Synthesis` 最后一跳

- **职责分离**：执行层（算子或 `code_sandbox`）只向宿主返回结构化 **Observation**，不再直接拼接面向用户的最终话术；由独立的 **Response Synthesizer** 统一生成对话回复。
- **模式开关**：
  - `workbench` 默认模式：启用 Synthesizer（建议支持流式输出，降低体感延迟）；
  - `eval` 纯数值评测模式：直接跳过 Synthesizer，保持低延迟与纯数值输出，不影响跑分。
- **模型选择**：Synthesizer 不需要重型推理模型，默认使用轻量低延迟模型（如 `deepseek-flash`）即可兼顾流畅度、速度与极低成本。

### 3.2 数据层：定义 `Execution Evidence` 轻量输入契约

宿主层在调用 Synthesizer 前，从本次 `WorkbenchRun` 与工作区资产中组装一份紧凑的证据包：

```json
{
  "user_query": "计算莱索托境内的 GRIP4 道路总长度",
  "used_assets": [
    { "asset_id": "lsib_2017", "label": "USDOS/LSIB_SIMPLE/2017", "place_hint": "Lesotho" },
    { "asset_id": "grip4_africa", "label": "GRIP4 Africa Roads", "modality": "vector" }
  ],
  "outputs": {
    "primary_result": "3300.914 km",
    "tables": [{ "title": "沙箱计算结果", "row_count": 1, "preview": [["Lesotho road length (km)", 3300.914]] }],
    "layers": [
      { "title": "莱索托国界", "visible": true },
      { "title": "莱索托 GRIP4 路网", "visible": true }
    ]
  },
  "execution_notes": {
    "method_summary": "按 Lesotho 国界筛选并空间裁剪路网后按测地线累加",
    "warnings": []
  }
}
```

### 3.3 表达层：克制的「地学协作者」回复原则（Response Policy）

不为 Synthesizer 写死板长模板，而是约定 4 个随任务复杂度自适应伸缩的要素：

1. **直接结论**：首句给出带单位、清晰可读的核心结果；
2. **口径与地图视觉引导**：1–2 句话交代数据来源、裁剪范围、关键假设，并点出刚刚挂到地图上的可视化图层；
3. **专业洞察 / 局限提示（宁缺毋滥）**：仅在存在真实的数据口径差异或分析注意点时提示（例如 GRIP4 偏重干线道路、对乡村小路覆盖偏保守），没有就不硬凑；
4. **基于当前资产的 Next-Step Hook**：产出 1–2 个与当前研究区和已有图层强相关、且系统确实能立刻执行的下一步建议。

#### 目标体感对照（以莱索托路网长度为例）

- **改造前（原始 `stdout` 直出）**：
  `total GRIP4 road length within Lesotho: 3300.914 km`
- **改造后（Response Synthesis 输出）**：
  > 莱索托境内的 GRIP4 道路总长度约为 **3,300.91 km**。
  >
  > 本次计算基于 `USDOS/LSIB_SIMPLE/2017` 提取莱索托国界，对 `GRIP4/Africa` 路网做空间裁剪后按测地线累加得出；我已将国界和裁剪后的路网同步叠加到左侧地图中供你核查。需要注意的是，GRIP4 偏重全球汇总干线，若涉及偏远乡村小路，实际里程通常会高于该值。
  >
  > 如果要继续深挖，我可以帮你：① 按道路等级拆解莱索托的里程占比并出统计图；② 叠加高程或人口数据，评估各区域的路网密度。

### 3.4 前端交互层：日志降噪与可点击 Hook

- **视觉分层**：聊天消息气泡中，自然语言解读居于主位；将“沙箱计算结果表 / 运行详情 / CSV 导出”收进视觉权重更轻的折叠卡片或附属产物区，消除命令行日志感。
- **可点击 Follow-up Chips**：Synthesizer 在结构化输出中附带 `suggested_next_steps: list[str]`（1–2 条），前端渲染在消息底部作为可点击胶囊按钮；用户点击后直接触发下一轮请求，把单次查询自然转化为多轮空间探索。

## 4. 验收标准

1. **去 `stdout` 直出**：`workbench` 模式下，任何沙箱或算子执行完成后均由 Synthesizer 生成自然语言回复，不再直接裸露英文脚本打印行；
2. **佐证零编造**：回复中提到的数据集、图层名称与口径说明均严格来自 `Execution Evidence` 与 `Asset Card`；
3. **多轮丝滑衔接**：每轮常规分析在气泡底部提供 1–2 个上下文相关的可点击建议按钮，点击后能顺畅承接当前工作区资产继续分析；
4. **评测零回归**：切换到 `eval` 模式时自动旁路 Synthesizer，不增加额外 Token 消耗与耗时。
