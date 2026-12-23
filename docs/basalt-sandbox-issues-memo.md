# NADIR Basalt 沙箱实测问题备忘录（Staging）

> 用于集中记录 staging 手测中发现的沙箱、路由、上下文与能力边界问题，积累后按优先级批量修复并补回归测试。

---

## 2026-12-20（Revision `gee-agent-staging-00010-lm2`）

### Issue 1：手绘多边形几何坐标未传入沙箱 `WORKSPACE_ASSETS`
- **触发 Query**：
  1. `这个多边形中心的经纬度坐标是什么？`（输入引用：`草图 / 多边形 1 · ab6a2250`）
  2. `这个多边形中主要有些什么知名地物？`（输入引用：`草图 / 多边形 1 · ab6a2250`）
- **现象**：
  - 两次均触发 4 次模型调用、消耗 37K–41K tokens、耗时 100s–172s，最终均因找不到多边形坐标报错失败（`ValueError: No usable AOI found in the workspace.` / `RuntimeError: Could not resolve polygon geometry or its center.`）。
- **根因**：
  - [workbench.py](file:///Users/fred/Code/gee-agent/backend/app/agents/workbench.py#L926-L935) 传给规划器的 `details["attached_assets"]` 仅包含草图元数据（`id` / `name` / `type`），不含顶点坐标/GeoJSON；执行沙箱时直接复用了该精简摘要，导致沙箱内 `WORKSPACE_ASSETS` 缺失真实几何。
- **修复方向**：
  - 调用 `execute_code_sandbox` 前，从真实 `AssetRecord` 提取完整 GeoJSON / 坐标，注入 `WORKSPACE_GEOMETRIES`（并提供直接获取 `ee.Geometry` 的 helper），同时明确在 prompt 中说明取用方式。
- **状态**：已修复（Batch 1：`load_asset(asset_id)` + 只读输入 sidecar + Asset Card `return_type`）

---

### Issue 2：上下文缺数据时 `deepseek-flash` 长思考吃空 `max_tokens=8192`
- **触发 Query**：同上两题（第 1 轮均耗时 ~30s 后触发 `Empty Python code returned.`）。
- **根因**：
  - 沙箱调用 `deepseek-flash` 开启默认 thinking 且 `max_tokens=8192`；当上下文存在矛盾（引用了草图但无坐标）时，模型把 8192 token 全部耗尽在 `reasoning_content` 中，导致 `content` 为空字符串。
- **修复方向**：
  - 在 [code_sandbox.py](file:///Users/fred/Code/gee-agent/backend/app/services/code_sandbox.py) 中检测 `finish_reason == "length"` 且 `content == ""`，返回明确诊断而非仅报 `Empty Python code returned.`；必要时调整思考预算或提示缺少输入时直接中止而非反复纠结。
- **状态**：已修复（`max_tokens` 提升至 `16384`，并显式识别 `finish_reason == "length"`）

---

### Issue 3：POI / 知名地物查询被误派进 GEE Python 沙箱（能力边界错配）
- **触发 Query**：`这个多边形中主要有些什么知名地物？`（输入引用：`草图 / 多边形 1 · ab6a2250`）
- **现象**：
  - 被路由到 `run_gee_python`，在 GEE 沙箱中空转 3 轮。
- **根因**：
  - Earth Engine 公开目录只包含遥感影像与土地覆盖分类栅格，不包含 POI / 知名地标名称库；规划层缺少对 POI/地标类查询的能力边界约束。
- **修复方向**：
  - 短期：在 `SANDBOX_SYSTEM` 中明确 `run_gee_python` 不具备 POI/地标检索能力，遇到此类问题优先说明只能提供土地覆盖构成，或引导用户明确需求；
  - 中期：如产品需要，可基于多边形中心经纬度接入反向地理编码 / POI 工具（如项目现有 `geocoding` 或 Google Maps Places / Overpass）。
- **状态**：已修复（Batch 3：`SINGLE_TRACK_SYSTEM` 顶层直接拦截 POI/地标查询并给出土地覆盖等替代方案，实测 2.78s 秒回）


---

### Issue 4：通过「从 Asset ID 添加」预览超大矢量表（如 `projects/sat-io/open-datasets/GRIP4/Africa`）时触发 GEE 内存超限失败
- **触发场景**：
  - 在资产栏使用「＋ 从 Asset ID 添加 → 预览」，输入 `USDOS/LSIB_SIMPLE/2017` 及 `projects/ee-hku-geog7310/assets/*` 均正常，但输入 `projects/sat-io/open-datasets/GRIP4/Africa` 报错 `Earth Engine 未能读取该数据，请检查连接或资产。`（实际上 GEE Python 脚本可以正常读取）。
- **实测验证与根因**：
  - `POST /api/workbench/assets`（[workspace_assets.py](file:///Users/fred/Code/gee-agent/backend/app/services/workspace_assets.py#L183-L214) `asset_add`）实际上已成功：`ee.data.getAsset()` 正常返回 `type=TABLE`、`sizeBytes=800275607`（~800 MB）。
  - 紧接着前端 `preview()`（[main.tsx](file:///Users/fred/Code/gee-agent/frontend/lab2/src/main.tsx#L401-L416)）调用 `GET /api/workbench/assets/{id}` → `describe_asset()` → `read_vector()`（[workspace_assets.py](file:///Users/fred/Code/gee-agent/backend/app/services/workspace_assets.py#L384-L391)）：
    - `collection.limit(1).getInfo()` 正常返回字段；
    - `collection.size().getInfo()` 正常返回 `1532578`（153 万条道路要素）；
    - 但 `_bounds(collection.geometry(1))` 试图把全部 153 万条要素合并为一个 `ee.Geometry` 再求外接框，直接触发 `EEException: User memory limit exceeded.`。
  - `gee_read()`（[workspace_assets.py](file:///Users/fred/Code/gee-agent/backend/app/services/workspace_assets.py#L48-L62)）将该异常统一吞掉并包装为通用 502 提示「Earth Engine 未能读取该数据，请检查连接或资产」，误导用户以为资产不存在或无权限。
  - 顺带备注：`catalog(query)`（资产栏关键词搜索）也仅查官方目录，不含第三方 `projects/sat-io/...` 社区资产，两者现象不同。
- **修复方向**：
  - 在 `read_vector()` 中，将 `bounds` 计算与 `fields`/`feature_count` 解耦：
    1. 优先尝试轻量外接框（或先检查要素数/对超大规模表直接跳过全量 `collection.geometry()`，令 `bounds=None`）；
    2. 对 `_bounds(...)` 单独 `try/except ee.EEException`，内存超限时优雅降级返回 `bounds: None`，不再阻塞资产预览和保存到工作台。
  - 并在 `gee_read()` 中对 `User memory limit exceeded` 等可识别错误透出更准确提示，而不是笼统报「请检查连接或资产」。
- **状态**：已修复（Batch 1：`read_vector()` 超 20,000 要素跳过全量 `_bounds()` 并降级容错，`gee_read()` 透出 `gee_memory_limit`）

---

## 2026-12-21（Revision `gee-agent-staging-00018-8gz`）

### Issue 5：多轮追问/点击胶囊时，沙箱代码生成器未拿到对话 `history` 导致盲猜资产 ID
- **触发场景**：第 1 轮跑完莱索托 GRIP4 路网长度后，第 3 轮点击胶囊建议（文案只写了简称“GRIP4”，未重复完整路径 `projects/sat-io/open-datasets/GRIP4/Africa`），沙箱连猜 10 个错误变体仍失败（`run_id = 606972271c244dfc928b6236a721010c`）。
- **根因**：
  - `workbench.py` 将 `history` 传给了 `_dispatch()`，但未透传给 `execute_code_sandbox()`；
  - 沙箱只看到本轮短消息 + `WORKSPACE_ASSETS`（其中只有派生 RGB 图层 `prev_sandbox_layer_*`，不含第 1 轮原始 GEE 资产 ID）。
- **修复方向**：
  - 将最近 2–3 轮精简 `history`（或前序轮次实际使用过的 GEE 资产 ID 摘要）注入 `execute_code_sandbox()`；
  - `SYNTHESIS_SYSTEM_PROMPT` 约定胶囊建议涉及特定第三方数据集时保留完整 ID，且不建议未支持的 GeoTIFF/Shapefile 文件导出；
  - 顺手在 `code_sandbox` 日志中记录截断后的 `code` 字段方便复盘。
- **状态**：已修复（Batch 3：会话级 `recent_gee_assets` 血缘 + 独立 `build_sandbox_context()` 保留 `original_query` 原文 + `code` 日志落盘）

---

### Issue 6：沙箱缺乏显式「中止/澄清出口」，缺关键信息时被迫硬写代码猜 3 轮
- **触发场景**：同 Issue 5（缺 GRIP4 资产 ID 时硬猜 10 个变体）及 Issue 1（此前缺坐标时硬写 `raise ValueError` 连跑 3 轮）。
- **根因**：
  - 沙箱目前的输出契约只有「必须返回可执行的 ` ```python``` ` 代码块」，没有允许 LLM 在执行前或探测失败后体面退出并向用户要信息的机制。
- **修复方向**：
  - 给沙箱增加显式逃生口（如 `request_clarification(question)` 或结构化 `NEED_INPUT` 退出信号），一旦触发直接转 `run.status = "needs_input"` 结束循环，不再消耗剩余重试轮次。
- **状态**：已修复（Batch 3：sidecar `schema_version: 1` + 5 态 `outcome` + 代码前/运行时双通道早停 + 连续 2 轮缺资产止损）
