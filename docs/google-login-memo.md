# Google 登录与 GEE 项目验收

点击「使用 Google 连接 Earth Engine」，在同一次 Google 跳转中确认账号并授予 Earth Engine 只读权限和云项目查找权限。首次连接后自动加载项目列表，已连接的账号会恢复上次使用的项目。授权可刷新时由后端处理。只授予 Earth Engine 权限时，可以直接粘贴 Project ID，也可以之后补授权。连接时使用当前账号和所选项目实际执行最小计算，并请求一张 GEE 瓦片。只具备计算权限的项目会标注其能力。[Earth Engine 授权范围](https://developers.google.com/earth-engine/guides/auth#details_on_scopes) · [Google 项目发现](https://docs.cloud.google.com/resource-manager/reference/rest/v3/projects/search)

## 需在 Google Cloud Console 完成

1. 在用于这个 Web 应用的 Cloud 项目创建 **Web application** 类型的 OAuth client。把应用 Audience 设置为 **External / Testing**，把用于测试的两个 Google 账号加入 **Test users**。开启 Cloud Resource Manager API 供「查找我的项目」使用。[Google OAuth 应用设置](https://developers.google.com/identity/protocols/oauth2/production-readiness/overview)
2. 本机联调时，把 `http://127.0.0.1:8000/api/auth/google/callback` 加到 OAuth client 的 **Authorized redirect URIs**。部署试用站时，用其 HTTPS 地址添加同一路径，并将服务端的回调设置改成完全一致的地址。[Web OAuth 回调](https://developers.google.com/identity/protocols/oauth2/web-server)
3. 在服务端的 `.env` 填入下面三个变量。当前本机已生成 `WORKBENCH_TOKEN_KEY`，并填好本机回调。部署环境单独保存长期使用的加密密钥和 OAuth 密钥。

```dotenv
WORKBENCH_AUTH_MODE=google
WORKBENCH_GOOGLE_CLIENT_ID=<Web OAuth client ID>
WORKBENCH_GOOGLE_CLIENT_SECRET=<Web OAuth client secret>
```

```bash
npm --prefix frontend/lab2 run build
UV_NO_CACHE=1 uv run --no-sync uvicorn backend.app.main:app --host 127.0.0.1 --port 8000 --no-access-log
```

本机打开 `http://127.0.0.1:8000/workbench/`。试用者只用浏览器。服务端自行运行 Python、前端构建产物和 GEE 请求。在对外提供的环境设置 `WORKBENCH_AUTH_MODE=google`，由 HTTPS 代理提供页面及 API。Google 测试模式的额外 API 授权七天后需重新同意。[外部测试模式](https://support.google.com/cloud/answer/15549945)

本机课程历史仍在原 SQLite 数据库。登录后的工作区数据在 `data/accounts/workspaces/`。账号、会话、工作区映射及加密授权在 `data/accounts/identity.sqlite3`。保留账户数据时一并保留加密密钥。

右上角头像打开账号菜单。通过「账号与设置」查看 Google 账号和 Earth Engine 连接状态。「管理 GEE 项目」打开项目选择页，可切换项目、查找其他项目或直接粘贴 ID。

Cloud Resource Manager API 在承载应用 OAuth Client 的 Cloud 项目启用一次。项目列表按每个试用者自己的 Google 权限读取。用于分析的项目仍需要注册 Earth Engine、启用 Earth Engine API，并授予该用户运行相应操作的权限。[项目搜索](https://docs.cloud.google.com/resource-manager/reference/rest/v3/projects/search) · [Earth Engine 项目要求](https://developers.google.com/earth-engine/guides/access)

## 联调验收

| 条件 | 核对 |
| --- | --- |
| 账号 A 是已注册 GEE 项目的 Owner | 在一次 Google 往返中登录并授权 Earth Engine，回来直接选项目。读项目资产，跑一次公开数据上图和统计。 |
| 账号 B 无项目 | 登录后可进入项目选择页。查找返回空时仍可粘贴 ID，未授权项目在验证阶段给出指引。 |
| 账号 B 随后被共享项目 | 同一个项目分别检查计算和地图能力。账号 B 只能看到自己的工作台记录及 Google 对其开放的云资产。 |
| 同一账号有两个可用项目 | 切换保留各自草稿、历史和资产。切换中的任务使用提交时项目。刷新恢复上次选择。 |
| Earth Engine 授权过期 | 已保存的对话与表格可打开。新增云端操作可从页面重新连接。 |

本地回归用两个模拟账号验证回调状态、不同账号和项目的数据隔离，以及 Earth Engine 线程上下文。Chrome 使用模拟 Google 授权走通项目列表、手填 ID、两个项目之间的切换和草稿恢复。已用本机现有 GEE 授权验证真实项目探针，并完成一次已登录工作区的 DeepSeek 请求和 GEE 瓦片读取。实际 Google 网页同意流程需要上面的 Web OAuth client 配置才能联调。
