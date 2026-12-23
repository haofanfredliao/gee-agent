# NADIR Basalt 开发备忘录：多模态空间资产的“数据访问”与“数据认知”架构

- **日期**：2026-12-20
- **适用范围**：NADIR Basalt（单 Agent 工作台架构）
- **触发案例**：
  1. 地图手绘多边形引用进对话后求重心，因仅传元数据未传坐标，沙箱连续 3 轮报错退出；
  2. 非洲全量路网（`GRIP4/Africa`）等大体量矢量无法直接灌入 Prompt 或全量拉取；
  3. 真实分析中存在 `a.geotiff` 等命名与元数据均无语义的盲盒文件，以及“刚才的数据”“这个地区的 slope 影像”等口语指代；
  4. 离散地物栅格（如 Least Cost Path 中的 `Landuse`）需要理解整数编码背后的地物含义。

## 1. 核心架构原则：为什么不能按数据类型“打地鼠”

Coding Agent 处理的是可读文本，随时可以用 `head`/`grep` 读原文；而 GeoAI Agent 处理的是**大体积、非文本、多模态黑盒数据**（手绘几何、百万级矢量、多波段栅格、派生图层）。如果遇到手绘多边形就往 Prompt 里塞坐标、遇到矢量就塞样例行，系统很快会退化成难以维护的特判补丁。

根治方案是将 **“数据访问（手）”** 与 **“数据认知（脑）”** 解耦为两层统一抽象：

- **执行层（手）**：Prompt 永远不塞原始坐标或像素；沙箱统一通过 `load_asset(asset_id)` 按需拿到真实的 `ee` 对象或可读文件句柄。
- **认知层（脑）**：每个进入工作台的资产都维护一张极轻量的 **Asset Card（语义指纹卡）**（入库或产出时计算一次、缓存复用），让 LLM 在不读原始数据的前提下，始终清楚“工作区里有哪些数据、谁是谁、哪一个对应用户口中的指代”。

## 2. 两层核心抽象设计

### 2.1 数据访问层：`load_asset(asset_id)` 统一句柄契约

在沙箱 Runtime 中与 `emit_layer` / `emit_table` / `emit_answer` 对称，新增唯一的数据读取入口 **`load_asset(asset_id)`**，由宿主层在幕后按资产类型分发：

| 资产形态 | `load_asset(asset_id)` 返回对象 | 设计要点 |
| :--- | :--- | :--- |
| 用户手绘 ROI / 标注点集 | `ee.Geometry` 或 `ee.FeatureCollection` | 从工作区资产存储/sidecar 注入，不再拼进 Prompt |
| GEE 目录大表 / 影像集 | 惰性 `ee.FeatureCollection` / `ee.ImageCollection` | 保持 GEE 懒执行，绝不在加载阶段触发全量 `.getInfo()` |
| 历史轮次派生的工作台图层 | 反序列化后的活 `ee.Image` | 直接复用现有序列化资产，支持跨轮次无缝续算 |
| 本地/上传的 GeoTIFF、矢量 | 沙箱可读路径或已挂载对象 | 配合 `rasterio` / `numpy` 支持 GEE 原生不支持的局部算法 |

由此形成沙箱的极薄双向 I/O 闭环：**进只认 `load_asset(asset_id)`，出只认 `emit_*`**，彻底摆脱按模态打补丁。

### 2.2 数据认知层：`Asset Card`（语义指纹卡）三层模型

每张卡片控制在约 150–200 Token，缓存于工作区资产库中，由三层递进信息构成：

1. **身世、血缘与对话指针（解决“刚才的数据”“我引用的那个”）**
   - 资产固有属性：`asset_id`、`source_type`（手绘 / 上传 / GEE 目录 / 派生）、`created_turn`、`parent_run_id`、`derivation_summary`（如“第 2 轮基于 SRTM 计算的坡度图”）。
   - 每轮请求附带的轻量活跃指针：`explicitly_referenced`（本轮 `@` 引用的 ID）、`last_turn_outputs`（上一轮产物 ID）、`visible_layers`（当前地图打开眼睛的图层 ID）。
2. **确定性空间与结构指纹（解决“这个地区的…”与常规元数据辨识）**
   - **空间指纹**：`bbox` + 粗粒度地名标签（如 `"Southern California"` / `"Lesotho"`）。
   - **结构指纹**：几何类型或栅格维度、要素数、投影与分辨率（`crs` / `scale`）。
   - **内容指纹**：矢量提取**属性列名 + 1 条样例值**；栅格提取**波段名 + 值域统计（`min/max/p2/p98/nodata`）**；离散整数栅格额外提取**唯一值列表、RAT 属性表或伴生对照表**（如 `reclasslu`）。
3. **盲盒数据的按需多模态画像（专治 `a.geotiff` 等无名盲盒）**
   - 对无血缘、无属性表、仅靠文件名看不出含义的上传文件，采用**懒加载探查 + 写回卡片**：
     - 触发条件：入库检测为无语义盲盒，或 Agent 在规划/执行前主动调用 `inspect_asset(asset_id)`；
     - 探查手段：生成小缩略图 + 直方图交给轻量 VLM 产出 1 句语义描述，或对离散地物栅格与参考底图（如 ESA WorldCover / OSM）做抽样交叉印证；
     - 持久化与兜底：将推断结果写回卡片的 `semantic_summary`；若仍存在高风险歧义（例如分不清坡度与污染物浓度，或需要确定主观重分类权重），触发轻量 `clarify` 请用户一键确认，确认结果写入 `user_label`，后续轮次永久生效。

#### 最小 `Asset Card` 概念结构示意

```json
{
  "asset_id": "asset_04",
  "display_name": "a.geotiff",
  "user_label": "南加州研究区坡度图（用户已确认）",
  "source_type": "uploaded_raster",
  "lineage": {
    "created_turn": 1,
    "parent_run_id": null,
    "derivation_summary": "用户手动上传"
  },
  "spatial": {
    "bbox": [-117.12, 32.55, -116.82, 32.78],
    "place_hint": "San Diego / Southern California",
    "crs": "EPSG:32611",
    "scale_m": 30
  },
  "schema": {
    "modality": "raster",
    "bands": ["b1"],
    "dtype": "float32",
    "stats": { "min": 0.0, "max": 61.8, "p2": 0.4, "p98": 38.2, "nodata": -9999 },
    "discrete_classes": null
  },
  "semantic_summary": "单波段连续地形栅格，值域 0–61.8，空间纹理呈山脊与河谷分布"
}
```

## 3. 与 Agent 十要素的拆分映射

将这套“数据访问 + 数据认知”机制逐项落到 NADIR Basalt 的十个核心要素中，明确每个模块的职责边界：

| Agent 要素 | 在“数据访问与认知”中的核心职责 | 关键落地动作 |
| :--- | :--- | :--- |
| **1. Intent Understanding** | 基于语义卡片与活跃指针完成**多模态指代消解** | 结合 `explicitly_referenced`、`last_turn_outputs`、`place_hint` 与 `semantic_summary`，把“刚才的多边形”“这个地区的 slope 图”精准绑定到 `asset_id`；识别真歧义 |
| **2. Planning** | 区分“语义已对齐”与“需要先探查/确认”两类路径 | 若目标资产为未解码的盲盒栅格或缺少主观权重，先插一步 `inspect_asset` 或 `clarify`，不盲目直接进代码计算 |
| **3. Tool Selection** | 保持顶层工具聚焦于**跨边界能力** | 顶层保留元数据检索、资产探查（`inspect_asset`）、工作台 UI 控制、`run_gee_python`、`clarify` 与受控导出；惰性 `ee.*` 计算图拼装全部收敛进沙箱 |
| **4. Tool Interface** | 建立**宽进严出、模态无关**的极薄契约 | 沙箱内只暴露 `load_asset(asset_id)` 与 `emit_layer` / `emit_table` / `emit_answer`；绝不向 LLM 暴露宿主内部源码或底层框架对象 |
| **5. State Management** | 维护地图交互与对话共享的**单一状态真相源** | 统一管理工作区资产表（Asset Card + 血缘）和每轮活跃指针（引用 / 上轮产物 / 可见图层），打通前端画图/选层与后端 `RunContext` 的双向同步 |
| **6. Context Management** | 严控上下文体量与 KV Cache 稳定性 | 仅向 Prompt 注入轻量 Asset Card（~150–200 Token/个），严禁塞入原始几何顶点或大表采样；保持前置环境契约静态稳定，不堆过程性特判规则 |
| **7. Execution** | 在隔离沙箱内实现**惰性加载与混合计算** | 通过 `load_asset` 懒加载大数据集；按需结合 GEE 服务端栅格代数与 Python 本地数组计算（如寻路回溯），通过 sidecar JSON 将新产物交回宿主统一落库与渲染 |
| **8. Verification** | 覆盖**地学语义与交付完整性**校验 | 除退出码外，校验空值/全零输出、空间范围聚焦、离散类别/禁区合规性（如路径体检表），并对 `emit_layer` 的 `bounds` 估算做超时与非致命降级 |
| **9. Recovery** | 将数据/执行异常转化为**结构化反馈自愈** | 遇到字段缺失、空集合、内存超限或语义体检未通过时，把真实信号喂回恢复环触发字段探查/区域过滤重试；预留连续失败后的模型分层升级口子 |
| **10. Memory** | 让盲盒数据的认知成果**跨轮沉淀复用** | 将一次生成的 VLM 语义摘要、空间交叉印证结论以及用户确认过的 `user_label` / 研究区 / 权重口径持久化回工作区资产库，做到“认出一次、永久记住” |

## 4. 分阶段落地路线

### Phase A：近期止痛（彻底告别“按类型打地鼠”）
- 在沙箱 Runtime 实现统一 `load_asset(asset_id)`，优先打通手绘 ROI / 点集、GEE 资产、历史派生图层三类对象；
- 上线基础版 Asset Card：包含 **身世血缘 + 每轮活跃指针 + 确定性空间/结构指纹**（`bbox`、粗地名、几何类型、矢量列名、栅格波段与值域）；
- **验收标准**：“地图手绘多边形 → 引用到对话 → 求重心经纬度”一遍通过，且 Prompt 中不出现原始坐标串。

### Phase B：中期增强（攻克无名文件与离散地物盲盒）
- 资产入库增加离散整数栅格检测，自动提取唯一值、RAT 属性表或伴生对照表；
- 补齐按需工具 `inspect_asset(asset_id)`（缩略图 + 统计摘要 → 轻量 VLM 写回 `semantic_summary`，或与参考底图抽样交叉印证）；
- 接通轻量 `clarify` 确认卡片，支持把用户确认的 `user_label` 和重分类权重持久化写回 Asset Card。

### Phase C：远期北极星验收（复杂多步多模态闭环）
- 以 **Least Cost Path（电力线选址）** 类任务作为端到端回归基准，验证完整链路：
  1. 离散 `Landuse` 编码识别与重分类权重的人机确认；
  2. GEE 栅格代数 + Python 沙箱寻路回溯的混合执行；
  3. 主图层高亮 + 中间栅格默认隐藏的可审计分层交付；
  4. 路径长度、坡度分布与禁区穿透的自动化合规体检。
