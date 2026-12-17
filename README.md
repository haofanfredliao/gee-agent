# GEE-Agent 助手

基于 **ReAct 架构**的 Google Earth Engine 智能助手，使用 FastAPI + Streamlit + Chroma 构建。

## Earth Engine 地理分析工作台

工作台使用同一个 FastAPI 服务。左侧可以浏览 GEE 项目资产、从公开目录或按 Asset ID 加入数据，并保存 Agent 产物。地图提供底图切换、点位检查和带图层的绘图工具，支持点、多段线、多边形和矩形。聊天框用 `+` 或 `@` 引用资产、图层、单个要素和已有产物。运行详情可回看任务实际使用的几何和参数。图表可展开编辑、下载原表或保存到资产库。Lab 2 的多区 EVI 对照走通用计划，Lab 3 支持分层抽样及课程独立样本验证。

```bash
npm --prefix frontend/lab2 ci
npm --prefix frontend/lab2 run build
UV_NO_CACHE=1 uv run --no-sync uvicorn backend.app.main:app --host 127.0.0.1 --port 8000
```

打开 `http://127.0.0.1:8000/workbench/`。原 `/lab2/` 地址也打开同一个工作台。`.env` 使用 `GEE_PROJECT_ID` 与 `DEEPSEEK_API_KEY`（也接受 `DS_API_KEY`）。项目产物、任务记录和样本点保存在 `data/lab2.sqlite3`，地图瓦片由 Earth Engine 提供。

运行 `UV_NO_CACHE=1 uv run --no-sync python -m unittest discover -s backend/tests` 检查本地回归。[Pitch 前回归归档](docs/regression-coverage.md) 汇总问句、复跑入口和旧 RAG 题型对照。详细记录见 [资产工作台验收](docs/asset-workspace.md)、[工作台评测](docs/workbench-evaluation.md) 和 [Lab 2 验证 memo](docs/lab2-verification-memo.md)。

### 构建云端工作台镜像

启用 Cloud Build 和 Artifact Registry 后，在部署区域创建 Docker 仓库。将下面命令中的项目 ID、仓库和镜像标签换成构建目标。

```bash
gcloud builds submit . --project=PROJECT_ID --region=asia-southeast1 \
  --ignore-file=.gcloudignore --config=cloudbuild.yaml \
  --substitutions=_IMAGE=asia-southeast1-docker.pkg.dev/PROJECT_ID/REPOSITORY/workbench:TAG
```

Cloud Build 会构建前端，在容器中运行后端回归，再检查健康接口、React 静态资源和未登录时的访问限制。镜像从环境变量读取 Google OAuth 配置，默认监听端口 8080，也接受 Cloud Run 注入的 `PORT`。

### 测试站和试用站

使用同一个镜像摘要的发布流程：

1. Cloud Build 通过后，把镜像摘要部署到 `gee-agent-staging`。测试服务使用独立的 OAuth 回调、工作区和令牌加密密钥，空闲时可缩到零实例。
2. 用测试账号在 staging 验证登录选项目、真实瓦片、SRTM 双区域统计和 CSV、以及同景换色。对本次改动触及的链路另选真任务，用实际输出判定通过。
3. 验收后，将同一个镜像摘要部署到 `gee-agent-pilot`，并复查线上健康和登录入口。

测试工作区使用容器内 SQLite，每次都可通过测试账号和资产 ID 重建。OAuth 客户端必须事先允许测试站的完整 `/api/auth/google/callback` 地址。


---

## 旧版 `/chat` 的 ReAct Orchestrator

旧版 `/chat` 通过 **Observe-Think-Act 循环**处理请求。每次对话先由 Router 分类意图，再执行对应分支，Session Store 跨请求保存中间状态。

```mermaid
flowchart TD
    User(["用户输入"]) --> Router["Router\n三路意图分类\nLLM + 关键词 fallback"]

    Router -->|"knowledge"| KB["kb_lookup\nChroma 相似度检索"]
    Router -->|"geo_query"| GEO["geocoder\n地名解析 → 坐标 + zoom"]
    Router -->|"execution"| PLAN["Planner\nLLM 将 query 拆解为\n2-4 个有序子步骤"]

    KB --> LLM_K["LLM\n知识问答回复"]
    GEO --> LLM_G["LLM\n定位确认回复"]

    PLAN --> LOOP{"执行循环\nObserve-Think-Act"}

    LOOP -->|"inspect 步骤\n（Observe）"| INSP["asset_inspector\n读取 Asset 元数据\n字段名 / 要素数 / 波段"]
    INSP -->|"更新 context"| LOOP

    LOOP -->|"execute 步骤\n（Think + Act）"| CODEGEN["LLM 生成代码\nCODE_GEN_PROMPT\n+ session_section"]
    CODEGEN --> SANDBOX["Sandbox Executor\npre-exec 安全扫描\n隔离 exec()"]
    SANDBOX -->|"ok → 输出 / tile_url"| LOOP
    SANDBOX -->|"error → CODE_REPAIR_PROMPT\n最多重试 3 次"| CODEGEN

    LOOP -->|"全部步骤完成"| SUMM["Summarizer\nLLM 汇总所有步骤\n输出为最终回复"]

    LLM_K --> RESP(["ChatResponse\n+ 可选 MapUpdate"])
    LLM_G --> RESP
    SUMM --> RESP

    RESP --> SS[("Session Store\n跨请求上下文\nchat_history / map_context")]
    RESP --> LOG[("log_store\nJSONL 结构化日志")]

    SS -.->|"session_section 注入"| PLAN
    SS -.->|"session_section 注入"| CODEGEN
```

---

## 功能概览

| 意图         | 触发条件                     | 执行路径                                      |
|------------|--------------------------|-------------------------------------------|
| `knowledge`  | GEE 概念 / API 文档问题          | Chroma 检索 → KNOWLEDGE_PROMPT → LLM          |
| `geo_query`  | 地名 / 定位 / 导航请求            | geocoder tool → GEO_REPLY_PROMPT → LLM + MapUpdate |
| `execution`  | 数据分析 / 可视化 / 代码生成         | Planner → inspect* → execute loop → Summarizer |

---

## 目录结构

```
gee-agent/
├── backend/app/
│   ├── main.py                  # FastAPI 入口（仅挂载 /chat）
│   ├── api/
│   │   └── routes_chat.py       # POST /chat, POST /chat/stream,
│   │                            #   GET /chat/basemap,
│   │                            #   POST /chat/history, GET /chat/history/{id}
│   ├── core/
│   │   └── config.py            # 读取 .env + settings.yaml，暴露 GEE_PROJECT_ID、ALLOWED_ORIGINS 等
│   ├── models/
│   │   └── chat.py              # ChatRequest/Response, MapContext/Update, WorkflowStatus
│   ├── agents/
│   │   ├── orchestrator.py      # ReAct 状态机主逻辑
│   │   ├── router.py            # 三路意图分类 (execution/knowledge/geo_query)
│   │   ├── prompts.py           # 所有 LLM prompt 模板（引用 SANDBOX_CONSTRAINTS_BLOCK）
│   │   ├── state.py             # WorkflowState TypedDict
│   │   └── session_store.py     # 跨请求 Session 内存持久化
│   ├── sandbox/
│   │   ├── env_rules.py         # SANDBOX_UNSAFE_PATTERNS + SANDBOX_CONSTRAINTS_BLOCK
│   │   └── executor.py          # MockMap + pre-exec 安全扫描 + 隔离 exec()
│   ├── tools/
│   │   ├── execution/
│   │   │   ├── gee_executor.py  # execute_gee_snippet()（委托 sandbox）
│   │   │   └── gee_tasks.py     # load_simple_asset(), run_ndvi_example()
│   │   ├── explanation/
│   │   │   ├── asset_inspector.py
│   │   │   └── kb_lookup.py     # 直接调用 chroma_store
│   │   └── geo/
│   │       └── geocoder.py      # resolve_place() → 坐标 + zoom 计算
│   └── services/
│       ├── llm_client.py        # Poe API (OpenAI 兼容)；模型由 models.yaml 决定
│       ├── embeddings.py        # sentence-transformers all-MiniLM-L6-v2
│       ├── chroma_store.py      # Chroma 向量库读写
│       ├── geocoding.py         # 底层地理编码 API 调用
│       ├── gee_client.py        # GEE 连接初始化 + 底图配置
│       ├── log_store.py         # JSONL 结构化对话日志
│       └── db.py                # SQLite 连接预留（sessions + chat_history 表）
├── frontend/
│   ├── app.py                   # Streamlit 多页入口
│   ├── pages/
│   │   ├── 0_Setup.py           # ⚙️ 初始配置页：填写 API Key → 写入 .env
│   │   ├── 1_Chat_Assistant.py  # 聊天界面 + Folium 地图
│   │   └── 2_Code_Editor.py     # GEE 代码编辑器
│   ├── components/
│   │   ├── chat_ui.py
│   │   └── map_view.py
│   └── services/
│       └── api_client.py        # chat(), chat_stream(), get_basemap_config(), save_history()
├── configs/
│   ├── settings.example.yaml    # 地图中心、CORS allowed_origins 等后端配置模板
│   ├── models.yaml              # LLM 模型配置（实际生效的模型在此定义）
│   └── gee_tasks.yaml
├── data/
│   ├── chroma/                  # Chroma 向量库持久化
│   └── logs/                    # JSONL 对话日志（运行后生成）
├── scripts/
│   ├── build_chroma_index.py
│   ├── test_gee_connection.py
│   └── test_geocoding.py
└── gee_rag_data/
    └── gee_api_docs_for_rag.txt # 知识库原始文档
```

---

## 环境配置与运行

### 1. 安装依赖

```bash
pip install -e .
```

### 2. 配置 API Key（推荐：Setup 页面）

启动服务后，在浏览器打开前端的 **⚙️ Setup** 页面（`0_Setup.py`），可通过图形界面：

- 填写并验证 **Poe API Key**（必填，用于 LLM 对话）
- 填写并验证 **Google Geocoding API Key**（推荐，用于地名定位）
- 填写并验证 **GEE Project ID**（推荐，用于卫星图像分析）

保存后配置自动写入项目根目录的 `.env` 文件。

**手动配置（可选）：** 也可直接在项目根目录创建 `.env` 文件：

```dotenv
POE_API_KEY=your-poe-api-key
GEE_PROJECT_ID=your-gcp-project-id
GEOCODING_API_KEY=your-geocoding-api-key
BACKEND_URL=http://127.0.0.1:8000
DEFAULT_MODEL=default
```

**后端行为相关配置（`configs/settings.yaml`）：**

```bash
cp configs/settings.example.yaml configs/settings.yaml
```

`settings.yaml` 中需要关注的配置项（`llm.default_model` 字段在此文件中不生效，见下方说明）：

```yaml
# 生产环境改为实际前端域名
security:
  allowed_origins:
    - "http://localhost:8501"
```

**LLM 模型配置（`configs/models.yaml`）：**

实际生效的 LLM 模型由 `configs/models.yaml` 决定，而非 `settings.yaml`。`llm_client.py` 直接读取此文件和环境变量 `DEFAULT_MODEL` 来解析模型 ID。`.env` 中的 `DEFAULT_MODEL=default` 对应 `models.yaml` 里 `name: "default"` 的条目，当前为 `gemini-3.1-flash-lite`（通过 Poe API 调用）：

```yaml
llm:
  default_model: "gemini-3.1-flash-lite"
  models:
    - name: "default"
      provider: "poe"
      model_id: "gemini-3.1-flash-lite"
```

> ⚠️ `settings.yaml` 中的 `llm.default_model` 字段目前未被 `llm_client.py` 读取，修改它不会改变实际使用的模型，请在 `models.yaml` 中修改。

### 3. 构建知识库（首次）

```bash
PYTHONPATH=. python scripts/build_chroma_index.py
```

### 4. 启动后端

```bash
PYTHONPATH=. uvicorn backend.app.main:app --reload --port 8000
```

### 5. 启动前端

```bash
PYTHONPATH=. streamlit run frontend/app.py
```

---

## API 端点

| 方法   | 路径                          | 说明                         |
|--------|-------------------------------|------------------------------|
| GET    | `/health`                     | 健康检查                     |
| GET    | `/chat/basemap`               | 获取默认底图配置             |
| POST   | `/chat`                       | 一次性请求，返回 ChatResponse |
| POST   | `/chat/stream`                | SSE 流式推送工作流事件        |
| POST   | `/chat/history`               | 保存对话历史到 Session Store |
| GET    | `/chat/history/{session_id}`  | 读取指定 Session 对话历史    |

流式事件类型（`/chat/stream`）：

```
routing → planning → step_start → step_done → summarizing → done
```

---

## 安全设计

- **Sandbox 隔离**：LLM 生成的代码在 `sandbox/executor.py` 执行，命名空间仅含 `ee` 和 `Map`，与应用全局完全隔离。
- **Pre-exec 扫描**：执行前静态检测 `import os / subprocess / open() / eval()` 等危险模式，命中则拒绝执行。
- **CORS 收紧**：`allow_origins` 从 `settings.yaml` 读取，不再硬编码为 `*`。
- **约束单一来源**：所有 prompt 的沙箱规则统一引用 `sandbox/env_rules.SANDBOX_CONSTRAINTS_BLOCK`，避免多处维护。

---

## 验证脚本

```bash
PYTHONPATH=. python scripts/test_gee_connection.py
PYTHONPATH=. python scripts/test_geocoding.py "Hong Kong"
```

---

## 依赖说明

| 组件                    | 说明                                           |
|-------------------------|------------------------------------------------|
| Poe API (`POE_API_KEY`) | 未配置时聊天返回占位回复                       |
| earthengine-api         | 未认证时 execution 步骤返回占位/错误           |
| Chroma                  | 首次运行前执行 `build_chroma_index.py`         |
| sentence-transformers   | 首次调用时自动下载 `all-MiniLM-L6-v2`（≈90MB）|

