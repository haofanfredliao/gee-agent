# Pitch 前回归归档与旧 RAG 对照

归档日期为 2026 年 12 月 13 日。以任务要求、计算方法和可验收输出为对照单位。同一方法换地区或传感器属于泛化验证。面积、时间累计、前后差和突变是不同能力，分别核对。

归档收录旧 RAG 的全部题型，并新增工作台使用、跨来源编排、产物复用和错误恢复。**已通过的分析方法仍有缺口。** 表中「部分」和「待补」保留了具体的下一步验收题，统计通过率时单独处理。

## 验收归档

完整归档包含问句、前提、预期输出、证据来源和重跑入口。[问句与验收目录](../evaluation/regression_archive.json)

归档共 70 条场景，含 50 条可自动真跑、8 条历史或浏览器证据和 12 条待补。53 项本地合同测试另行索引。

| 验收组 | 归档内容 | 复跑条件 |
| --- | --- | --- |
| 冻结分析 | 8 题。地形、多年指数、跨传感器分类、缺参、未支持波段及无影像 | 随机森林题要有历史课程样本产物。冻结文件及 SHA-256 保持原值 |
| 意图、文档和上图 | 16 题。身份、能力、权限询问、官方事实、资产列表、上图与混合交付 | 公开资料、GEE 和 DeepSeek |
| 事件与样式 | 4 条跨影像任务，加 2 条图层追问 | 公开数据。核验原生像元、过境、真实 RGB 瓦片及同景重绘 |
| 后验与独立公开题 | 2 条地形复用、4 条类别分组和标签工作流 | 固定记录种子，可替换种子做新试验 |
| 资产、旧产物迁移和课程 | 3 条资产任务、1 条迁移、4 条 Lab 2 验收 | 依赖课程产物或本地 GEE 项目访问。保留为内部复核 |
| 分析补验 | 1 条双窗口统计、3 条光学合成与指数复用 | 公开数据，覆盖续用上一轮范围 |
| 公开地名与重名选择 | 2 条新题 | 公开地名服务、GEE 和 DeepSeek，含无关上一轮和候选确认 |
| 历史和浏览器验收 | 8 条。Lab 3、混合绘图和对象引用、地图与产物复验 | 按原记录复核；补写的问句明确标注 |
| 本地合同 | 53 项测试 | 本地快速回归。包含 mock、模型约束和故障注入，不计入真数值通过率 |

归档的 `automated_live` 表示有真实评测入口，运行记录按各自日期和环境解释。多轮用例用 `after` 保留前置关系。`recorded` 是能核对的历史原话，`template` 由种子等输入展开，`reconstructed` 是按实测过程补写，`interaction` 是手工操作。课程题与挑出的演示题放在评测目录，用独立的运行入口。

本轮用独立 GEE 表达式复算了新增用例。月度夜光的两窗均值约为 166.6228 与 162.2691，合成影像复用的 NDVI 均值约为 0.22323。隐式范围诊断曾返回 `region_required`，同一影像与显式原坐标的对照通过。隐式问句单独留档，重跑时使用 `--case reuse_implicit_scope`。

8 条冻结题曾通过 8/8。本轮初跑中，随机森林题把明确的训练和交付请求路由到了样本检查，属于真实失败。缺区域题正确询问了位置、`bbox` 或地名，原验收的文字匹配漏掉这些说法。本轮修正评测断言并增加零图层、零栅格和零表格检查，原冻结题与参考数值保持原样。随后整组复跑通过 8/8，随机森林的首次错误仍记作路由波动。48 项本地合同测试通过。

## 旧 RAG 对照

`gee_rag_data/` 的 20 个文件包括 25 个 `FEW_SHOT` 小节，分布在 16 个任务文件里。Sentinel-1 洪水文档另有一个同题概览。其余 4 个文件是两种格式的同一批 1,902 个 API 条目、20 张数据集卡片和一份常用数据 ID 清单。重复文档和产品 ID 用作知识覆盖证据，任务方法独立归类。课程样例和参考代码本身没有逐题运行证明。

| 旧 RAG 的题型 | 新版已有验收 | 覆盖状态与还需证明的内容 |
| --- | --- | --- |
| API、目录和用法查询 | 官方来源、参数、单位、时相、用法，核查后上图。`intent.api`、`intent.catalog`、`intent.how_to`、`intent.research_map` | **已验代表题型**。目录条目逐项检查另行统计。 |
| 地形参数与多区统计 | 高程极值、坡度、参考格网和 CSV。`frozen.terrain-slope`、`frozen.terrain-two-regions` | **已验** |
| 光谱指数及上一轮影像复用 | NDVI、NDWI、课程 EVI，新增光学反射率合成栅格复用。`frozen.other-sensor-index`、`overlap.reuse_index`、`migration.legacy_evi` | **部分**。已覆盖核心操作。NBR、MNDWI 等扩展公式和部分「同一区域」追问仍需过验。 |
| 以真实矢量边界裁剪或分区统计 | 共享矢量完整几何、绘图多面、单要素和提交版本。`workspace.shared_vector`、`manual.points_and_areas` | **已验** |
| 多年时间序列及多区域统计 | 双区双年 NDVI、时间均值与区域均值顺序。`frozen.annual-vegetation` | **已验均值序列**。累计、突变另见各自题型。 |
| 影像 QA、可用时段、低云整日拼接 | QA 掩膜、可用时段回查、单景覆盖复核。`course.scene_counts`、`intent.modis`、`event.surface_temperature` | **部分**。还缺按同日多景覆盖与云量共同择优的验收。 |
| 分类比例与实际面积 | 分类格网下逐类像元数和均值。`independent.grouped`、`migration.legacy_evi` | **部分**。待补主类别合成、分母语义和面积/占比。 |
| NDWI 或水体频率阈值提取，计算面积 | NDWI 指数数值通过 `frozen.other-sensor-index` 核对 | **待补**。阈值二值栅格、有效区面积和单位单独验收。 |
| 标签、精度与混淆矩阵 | 课程独立样本 OA、PA、UA、Kappa，另有公开点集的留出验证。`manual.course_sampling`、`frozen.different-labels-and-sensor`、`independent.train` | **已验**。数值与证据不足状态均有测试。 |
| 地表温度与单位转换 | 原生 MODIS 温度物理值、QA、同期对照。`event.surface_temperature` | **部分**。Landsat 温度缩放/偏移和摄氏单位输出需独立复算。 |
| 两时间窗变化，如 VIIRS 夜光 | 新增公开影像集两窗区域均值、原单位与 CSV。`overlap.two_windows` | **部分**。绝对差、相对差、零基线和对数变换仍缺。 |
| 按年累计降水或生产力 | 均值序列与连续低降水观测分别通过验证 | **待补**。时间求和、单位转换及不完整周期需单独断言。 |
| 年度森林损失面积 | 年度和区域统计有独立证据 | **待补**。逐年损失分类和面积尚无新版通过证据。 |
| SAR 预处理、去斑与轨道一致性 | 暂无 | **待补**。dB/线性转换、极化、轨道与去斑。 |
| 灾害前后 SAR 变化与面积 | 已有跨传感器同期对照，见 `event.original` | **待补**。分类变化掩膜、新增面积和前后覆盖需另验。 |
| 城乡热岛对照 | 连续高温及分区统计分别有证据 | **待补**。同一时段、城乡样本、摄氏温差与有效像元需合并验收。 |
| NDVI 时间序列突变与归因 | 多年均值与连续高低值搜索分别有证据 | **待补**。用已知突变和无突变样本验证时间、幅度及假阳性。 |

旧题的直接出处包括 `02` 水体、`04` 地形、`06` 地类比例、`08` 水体频率、`10` 年度植被、`11` 森林损失、`12` 夜光、`16` GPP、`17` SAR 洪水、`18` 热岛、`19` 突变，以及 `few_shot_cases_leah.txt`、`few_shot_spectral_indices.txt`、`few_shot_sentinel2_cloudless_mosaic.txt`、`few_shot_sentinel2_ndvi.txt` 和 `few_shot_validation_error_matrix.txt`。[旧 RAG 原文件](../gee_rag_data/)

按这张表的 17 类统计，5 类已有完整的代表题验收，5 类有部分证据，7 类仍待正向验收。待补题在 JSON 中带 `gaps.` 前缀，明确验收输出和独立计算标准。

## 新增的任务类型

| 任务类型 | 证据 |
| --- | --- |
| 直接回答与只读核查，已有任务时避免误执行 | `intent.identity`、`intent.visibility`、`intent.assets` 和 `intent.research_map` |
| 打开项目资产、预览、点查及引用产物 | `workspace.project_raster`、`workspace.shared_vector` 和 `workspace.chart_reuse` |
| 从观测中选地点和时段，再匹配真实跨传感器单景 | `event.original`、`event.dry_period` 和 `event.surface_temperature` |
| 阅读真实渲染参数、调整同一景、保留历史版本 | `event.display_review`、`event.display_false_color`、`manual.old_rgb` |
| 导入标签、复用固定划分、训练和独立质量判断 | `independent.import`、`independent.train` 和 `independent.bad_label` |
| 混合绘图、要素引用、提交时快照、图表与原表关系 | `manual.draw_and_reference`、`manual.points_and_areas` 和 `workspace.chart_reuse` |
| 缺参、无影像、无同期景、参数修正和部分结果保留 | `frozen.missing-region`、`frozen.bad-band`、`frozen.empty-collection`、`event.no_scene` 及本地故障注入 |

Pitch 可以从公开案例里挑两条，分别展示跨影像编排和跨轮产物复用。课程资源用来对照原结果。开放试用时，已通过的用例与候选题各有独立入口，后续登录验证可以沿用同一份目录新增账号和项目权限题。

## 范围解析复验

- 冻结分析 8/8。原冻结问句和参考值保持原样。
- 意图、文档和上图 16/16。九龙用公开地名目录解析，并核查了原历史矩形之外的覆盖范围。一次复跑中，深圳无透明区域的瓦片返回 JPEG，工作台接口声明为 PNG。地图瓦片明确请求 PNG 后，重新通过实际瓦片字节和有效像元检查。[Earth Engine 瓦片图像格式](https://developers.google.com/earth-engine/reference/rest/v1/ImageFileFormat)
- 地形复用以种子 7055831 跑通两轮。标签分组、导入、随机森林与无效标签以种子 6128391 跑通四条。省略原坐标的 NDVI 复用得到约 0.22323，与独立 GEE 结果一致。
- 旧年度 EVI 继续使用已授权的课程行政区边界。对两区独立复算，原验收区保留 25 类，两区共导出 48 行。年度 EVI 均值最大绝对误差约为 5.2 × 10⁻¹⁵。
- 公开地名盲测验证了无关历史之后的新地点上图，以及三个重名候选中选择一项后按指定范围上图。上下文对照使用种子 6503817，保留了对话历史，两轮仍执行相同的新坐标。
- 连续低降水与无同期对照景各复验一次。53 项本地合同测试和前端构建通过。
- 通用地名查询使用公开目录的多语主名称与地点类型辨别同名候选。通用模型审计检查计划与修正请求，范围来源以运行记录为准。

## 上一轮整合自查

本轮 47 条自动验收中，43 条至少通过一次，4 条未通过。有两条意图题首轮失败、定向重跑通过，保留为波动记录。12 条待补题与 1 条已知故障单独统计。49 项本地合同和前端构建通过。

| 组别 | 本轮结果 |
| --- | --- |
| 冻结分析 | 8/8 |
| 意图、文档和上图 | 首轮 13/16。官方用法、查资料后上图复跑通过。指定时窗的公开影像集上图两次因 `region_required` 未通过 |
| 事件与同景显示 | 6/6，含无同期景的预期错误、图层真彩色核查和伪彩色重绘 |
| 后验地形复用 | 新种子 7055831。第一轮独立数值通过，下一轮没有成功沿用保存范围，1/2 |
| 独立公开数据 | 新种子 6128391。分组统计、导入标签、无效标签回归通过。后续训练因范围解析中断，3/4 |
| 项目资产、图表及公开补验 | 6/6。项目资产首轮遇到 Google 授权服务的 TLS 连接错误，安全重跑三题通过 |
| Lab 2 课程验收 | 4/4，与当前独立课程计算一致。提交时保存的旧数值表仍有记录中的差异 |
| 旧 EVI 产物迁移 | 能打开旧产物、图层和导出。本轮用地名解析的近似范围计算，未得到课程行政边界参考的 25 类。0/1 |

已知故障「沿用上一轮同一区域」再次复现。历史旧图层真彩色追问本轮通过。Lab 3 历史原话因缺少显式课程工作流引用而获得澄清，后续分类未继续。本轮浏览器接入不可用，绘图和交互项保留既有实测证据。

### 模型输入与泛化

首批检查了 76 次实际模型请求。通用规划共 61 次。其余请求来自明确的课程入口、用户连接的旧课程产物、事件的公开目录元数据和知识核查。通用系统提示和工具定义未出现检查范围内的课程或验收案例标记，所有系统消息均未命中归档问句、参考答案和评测专用字段。评测时拦截旧 RAG 调用，当前工作台的回归仍能执行。官方元数据和显式引用的项目产物按各自阶段传入。

源码检查发现 `map_district` 原先会把地图选中的行政区传给普通任务，即使问句没有引用选区。现在只在明确引用地图选区时提供并允许使用它。对照试验在干净工作区和带有无关上一轮、错误视野和选区的工作区执行同一条新题。实际发出的请求省去了未引用的选区，之前的对话只在历史消息中出现。两轮均按新题给出的同一矩形执行，最高、最低和平均海拔均与独立 GEE 计算一致。该试验覆盖这条上下文链路，仍需用不同题型继续验证上下文干扰和模型稳定性。

```bash
UV_NO_CACHE=1 uv run --no-sync python -m evaluation.audit_model_inputs evaluation.run_workbench
UV_NO_CACHE=1 uv run --no-sync python -m evaluation.audit_model_inputs evaluation.verify_context_isolation --seed 3097489
UV_NO_CACHE=1 uv run --no-sync python -m evaluation.audit_model_inputs evaluation.verify_named_regions
```

## 重跑

从仓库根目录运行。各组的账户与资产条件见 JSON 归档，接口测试使用临时工作区。

```bash
UV_NO_CACHE=1 uv run --no-sync python -m unittest discover -s backend/tests
UV_NO_CACHE=1 uv run --no-sync python -m evaluation.run_workbench
UV_NO_CACHE=1 uv run --no-sync python -m evaluation.verify_workbench_intent
UV_NO_CACHE=1 uv run --no-sync python -m evaluation.verify_event_search --check-display
UV_NO_CACHE=1 uv run --no-sync python -m evaluation.verify_legacy_overlap
```

本机 GEE 连接、课程授权、旧模型 API 与地理编码的探针用于定位环境问题。可从 [Earth Engine 连接](../scripts/test_gee_connection.py)、[课程服务](../scripts/check_lab2_services.py)、[旧 API](../scripts/verify_apis.py) 和 [地理编码](../scripts/test_geocoding.py) 找到入口，结果单独记录为环境状态。
