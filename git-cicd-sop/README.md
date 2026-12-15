# Git 分支与 CICD 上线流程 SOP Demo

一个可直接跑通的发布流水线演示：**Git 分支 / MR 审核 → 上线评审 → CICD 部署 → 大盘监控 → 告警 / 版本回滚**。全部流程可在网页上操作和观察，支持 Windows + Docker Desktop 一键启动，同时内置模拟模式与外部服务适配器。

---

## 1. 功能特性

- 分支模型：`master(main)`、`develop`、`production(deploy)`、`feature/*`
- MR 流程：提交 MR → 审核通过 / 驳回；通过后合并到 `production(deploy)`
- 上线评审：技术负责人、开发、测试、产品经理参会，可评审通过 / 驳回
- CICD 部署：本地环境 → 测试环境 → 生产环境，逐步推进
- 监控观测：CPU、内存、请求错误率、平均响应时间；模拟 1 小时观测窗口（默认 60 个模拟分钟 ≈ 60 秒）
- 告警与回滚：任意指标超过阈值触发告警；支持手动回滚，连续 5 个周期异常也会自动回滚
- 版本管理：每次部署生成新版本与镜像标记、版本快照；回滚后监控对象同步切换
- 前端可视化：Mermaid SOP 流程图（白板 + 红色箭头）、Chart.js 实时曲线、状态面板、日志、历史版本
- 双模式：
  - **模拟模式**：默认开启，不依赖任何外部服务
  - **外部接入**：Git / 监控 / 通知按服务独立切换，预留 GitLab、Gitee、GitHub、Prometheus、企业微信 / 通用 Webhook 对接与连接测试
- Windows 脚本：`start.bat`、`rollback.bat`；同时提供 `start.sh`、`rollback.sh`
- 持久化：`data/version.json`、`data/pipeline.json`、`data/branches.json`；配置存 `config.json`

---

## 2. 工程目录结构

```text
git-cicd-sop/
├─ start.bat                 # Windows 一键启动：构建镜像 + docker compose up + 健康检查
├─ rollback.bat              # Windows 回滚：读取版本记录并切换到上一个稳定版本
├─ start.sh                  # Linux / macOS 一键启动
├─ rollback.sh               # Linux / macOS 回滚
├─ Dockerfile
├─ docker-compose.yml        # 端口 8000，挂载 data 与 config.json
├─ requirements.txt
├─ config.json               # 模式开关、外部服务地址、阈值
├─ README.md
├─ app/
│  ├─ __init__.py
│  ├─ main.py                # FastAPI 路由、静态资源、统一异常处理
│  ├─ pipeline.py            # 状态流转、CICD 部署、监控采集、阈值判断、回滚
│  ├─ branch_store.py        # 模拟分支元数据：创建、重命名、删除
│  ├─ config.py              # 配置加载 / 更新 / 敏感字段脱敏
│  ├─ storage.py             # JSON 持久化
│  ├─ errors.py
│  └─ adapters/
│     ├─ __init__.py
│     ├─ git_adapter.py      # 模拟 Git / GitLab、Gitee、GitHub 开放 API
│     ├─ monitor_adapter.py  # 模拟监控 / Prometheus /api/v1/query
│     └─ notify_adapter.py   # 模拟通知 / 企业微信机器人 / 通用 Webhook
├─ static/
│  ├─ index.html             # 单页前端：Mermaid + Chart.js + 操作面板
│  └─ vendor/
│     ├─ mermaid.min.js      # 已本地化，离线可用
│     └─ chart.umd.min.js    # 已本地化，离线可用
└─ data/
   ├─ version.json           # 版本清单、当前版本、上一稳定版本、镜像标记、快照
   ├─ pipeline.json          # 流水线状态、MR、评审、部署步骤、流程日志
   └─ branches.json          # 模拟分支元数据：类型、base、创建时间、受保护标记
```

> 本 Demo 放在独立目录 `git-cicd-sop/` 中，不会影响工作区里已有的其他文件。

---

## 3. 环境依赖

### Windows（推荐）

1. Windows 10 / 11
2. 安装 [Docker Desktop for Windows](https://www.docker.com/products/docker-desktop/)
3. 启动 Docker Desktop，托盘图标变为运行状态
4. Docker Desktop 使用默认的 **Linux 容器引擎**即可，不需要进入 WSL 命令行；如果之前切换成了 Windows 容器模式，请在托盘菜单中切回 **Switch to Linux containers**
5. 无需安装 Python / Node.js，全部依赖在镜像内

### Linux / macOS

- Docker Engine 或 Docker Desktop
- Docker Compose v2（`docker compose version` 可用）
- `curl`

端口：**8000**（FastAPI + 静态页面共用）。

---

## 4. 快速启动

### Windows 一键启动

在资源管理器中双击 `start.bat`，或在项目目录的 CMD / PowerShell 中执行：

```bat
start.bat
```

脚本会依次：

1. 检查 Docker 与 Docker Desktop 是否运行
2. 执行 `docker compose up -d --build` 构建并启动
3. 轮询 `http://127.0.0.1:8000/api/health`
4. 自动打开 `http://localhost:8000`

### Linux / macOS 一键启动

```bash
chmod +x start.sh rollback.sh
./start.sh
```

### 手动启动（两种系统通用）

```bash
docker compose up -d --build
docker compose ps
```

打开浏览器访问：<http://localhost:8000>

### 停止服务

```bash
docker compose down
```

数据文件通过 `./data:/app/data` 挂载，停止容器不会丢失版本记录。

---

## 5. 模拟模式演示流程

默认配置 `"mode": "mock"`，不需要任何外部账号。

### 5.1 分支管理：切换 / 创建 / 编辑 / 删除

流水线状态卡片内提供「分支管理」：

- **源分支**：下拉切换本次 MR 的源分支
- **目标分支**：固定 `production(deploy)`
- **刷新分支**：重新拉取分支列表
- **新建分支**：填写新分支名称、选择基础分支后创建
- **管理分支**：展开表格，支持搜索、切换、编辑、删除

分支表格显示分支名、类型、基于分支、创建时间、状态和操作。

规则：

- 受保护分支（默认 `master(main)`、`develop`、`production(deploy)`）不能编辑、删除
- 当前选中的源分支不能删除，需要先切换
- MR 待审核、评审中、部署中、监控中、告警中不能重命名、删除分支
- 删除需要二次确认
- 重命名会同步更新当前选中分支、默认源分支，以及其他分支的 base 引用
- 模拟模式数据保存在 `data/branches.json`；`config.git.mock_branches` 只作为首次迁移种子
- 外部模式调用真实 Git API；由于多数平台没有重命名接口，采用“创建新分支 + 删除旧分支”

创建成功后会自动切换到新分支，可直接提交 MR。

### 5.2 正常发布

1. 在「分支选择」中选择源分支（如 `feature/PROD_003`），目标分支固定为 `production(deploy)`；点击 **提交 MR**：状态变为「待MR审核」，流程日志显示 MR 已提交。模拟模式的源分支来自内置列表，外部模式来自真实 Git 平台；「刷新分支」可重新拉取。
2. 点击 **审核通过**：MR 合并，状态变为「评审中」，评审会 4 类参会人出现。
3. 点击 **评审通过**：进入「部署中」，依次部署本地环境 → 测试环境 → 生产环境（每步约 1.2 秒）。
4. 部署完成后自动进入「监控观测中」：
   - 4 个指标卡片每秒刷新
   - 4 条 Chart.js 曲线持续绘制
   - 观测窗口默认 60 个模拟分钟，约 60 秒结束
5. 监控窗口结束且指标正常：状态变为「发布成功」，版本标记为稳定，记录发布时间，并模拟发送上线报告通知。

### 5.3 告警与回滚

在监控观测中：

1. 点击 **模拟监控异常**：未来 12 个周期会注入超阈值指标（CPU、错误率、响应时间明显升高）。
2. 指标卡片变红、曲线变红、监控日志出现「告警」记录，流水线状态变为「告警异常」。
3. 回滚方式二选一：
   - **手动**：立即点击 **手动触发回滚**，切换到上一稳定版本
   - **自动**：连续 5 个周期指标异常后自动回滚
4. 回滚后：
   - 当前版本切回上一稳定版本
   - 原版本状态变为「已回滚」
   - 监控观测对象同步切换
   - 流程日志 / 监控日志记录回滚原因与版本变化

### 5.4 驳回流程

- **审核驳回**：MR 状态变为「MR审核驳回」，流程终止，不合并
- **评审驳回**：上线评审状态变为「评审驳回」，流程终止
- 终止后可再次点击 **提交 MR** 开始新一轮演示

### 5.5 使用回滚脚本

Windows：

```bat
rollback.bat
```

Linux / macOS：

```bash
./rollback.sh
```

脚本会先读取 `data/version.json`，打印当前版本与上一稳定版本，然后调用回滚接口，最后输出最新版本清单。回滚仅在「监控中 / 告警 / 发布成功」阶段可用。

---

## 6. 外部服务接入（按服务独立切换）

页面提供三张独立卡片：**Git 接入、监控接入、通知接入**。

- 每个服务可以单独选择模拟 / 外部，互不影响
- 外部配置保存后，可以分别点击「测试连接」「测试查询」「发送测试消息」
- Git 外部模式配置不完整时明确报错，不会静默回退；监控 / 通知外部失败时回退模拟，并在卡片上标注
- 配置保存在 `config.json`，`token` / `webhook` 不回显
- 模式记录在 `config.json` 的 `adapters` 节点：

```json
{
  "adapters": {
    "git": { "mode": "mock" },
    "monitor": { "mode": "mock" },
    "notify": { "mode": "mock" }
  }
}
```

### 6.1 Git：GitLab / Gitee / GitHub

配置位置：页面「Git 接入」卡片，或 `config.json` 的 `git` 节点。

| 字段 | 说明 |
| --- | --- |
| `provider` | `gitlab` / `gitee` / `github`，切换平台会自动带出推荐地址 |
| `base_url` | GitLab 填实例地址，如 `https://gitlab.com`；Gitee 填 `https://gitee.com`；GitHub 填 `https://api.github.com` |
| `project_id` | GitLab 填项目 ID 或 `group/project`；Gitee / GitHub 填 `owner/repo` |
| `token` | 访问 Token，需要 MR / 分支读写权限 |
| `source_branch` | 源分支，默认 `feature/PROD_013` |
| `target_branch` | 目标分支，默认 `production` |
| `protected_branches` | 受保护分支列表，默认主干三分支，不允许编辑/删除 |

外部模式会调用的公开 API：

- GitLab：`POST /api/v4/projects/{id}/merge_requests`、`GET .../merge_requests/{iid}`、`PUT .../merge_requests/{iid}/merge`、`GET/POST .../repository/branches`
- Gitee：`POST /api/v5/repos/{owner}/{repo}/pulls`、`GET .../pulls/{number}`、`PUT .../pulls/{number}/merge`、`GET/POST .../branches`
- GitHub：`POST /repos/{owner}/{repo}/pulls`、`GET /repos/{owner}/{repo}/pulls/{number}`、`PUT .../merge`、`GET .../branches`、`POST /repos/{owner}/{repo}/git/refs`（创建分支时先取 base 分支 sha）

行为说明：

- 提交 MR 时会真实创建 MR，记录 `iid/number` 与链接
- 点击「审核通过」前会先查询真实 MR 状态；已关闭的 MR 不允许通过
- 审核通过后会调用合并接口；审核驳回会尝试关闭 MR
- 新建、重命名、删除分支会调用真实 Git 平台接口；模拟模式写入 `data/branches.json`
- `GET /api/git/branches` 可查看分支列表与详情；`POST` 创建、`PATCH` 重命名、`DELETE` 删除
- `GET /api/mr/status` 可查看本地 MR 与真实 Git 平台状态

Token 权限参考：GitLab Personal Access Token 勾选 `api`；GitHub Classic Token 勾选 `repo`；Gitee 令牌勾选项目读写权限。建议使用测试仓库和临时 Token。

### 6.2 监控：Prometheus（Grafana 可直接复用）

配置位置：页面「监控接入」卡片，或 `config.json` 的 `prometheus` 节点。

- `base_url`：Prometheus 地址。若 Prometheus 跑在 Windows 宿主机上，容器内请填 `http://host.docker.internal:9090`；若在 Compose 同一网络，可填服务名
- `query_cpu` / `query_memory` / `query_error_rate` / `query_latency`：4 条 PromQL

默认 PromQL 是常见示例：

- CPU：`100 - (avg(rate(node_cpu_seconds_total{mode="idle"}[5m])) * 100)`（需要 node_exporter）
- 内存：`(1 - node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes) * 100`
- 错误率：`sum(rate(http_requests_total{status=~"5.."}[5m])) / sum(rate(http_requests_total[5m])) * 100`
- P95 响应时间：`histogram_quantile(0.95, ... ) * 1000`

请按自己的业务指标调整 PromQL。拉取失败或无数据时，会自动回退模拟指标，并在监控日志中提示。

Grafana 可以连接同一个 Prometheus 做看板展示；本 Demo 的曲线由后端调用 Prometheus HTTP API 后通过 Chart.js 绘制。

### 6.3 通知：企业微信 / 通用 Webhook

配置位置：页面「通知接入」卡片，或 `config.json` 的 `notify` 节点。

- `provider`：`wecom` 时发送企业微信机器人 `text` 消息；其他值按通用 JSON Webhook 发送
- `webhook_url`：企业微信机器人地址或其他公开 Webhook 地址

触发时机：

- 发布成功
- 监控告警
- 回滚完成

通知失败不会阻断流水线，只会在流程日志中记录失败原因。邮件通知可以通过邮件网关 / 通用 Webhook 转发，或参考 `notify_adapter.py` 增加 SMTP 实现。

### 6.4 配置更新方式

页面配置面板支持：

- 切换模拟 / 外部模式
- 填写 Git 平台、服务地址、项目 ID、Token
- 填写 Prometheus 地址
- 填写通知 Webhook

也可以直接调用接口：

```bash
curl -X POST http://localhost:8000/api/config \
  -H "Content-Type: application/json" \
  -d '{
    "git": {"provider": "gitlab", "base_url": "https://gitlab.com", "project_id": "group/project", "token": "xxxx"},
    "prometheus": {"base_url": "http://host.docker.internal:9090"},
    "notify": {"provider": "wecom", "webhook_url": "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=xxx"}
  }'
```

切换单个服务模式：

```bash
# Git：必须先保存项目 ID 与 Token
curl -X POST http://localhost:8000/api/adapters/git/mode \
  -H "Content-Type: application/json" -d '{"mode": "external"}'

# Prometheus
curl -X POST http://localhost:8000/api/adapters/monitor/mode \
  -H "Content-Type: application/json" -d '{"mode": "external"}'

# 通知（provider 可选 wecom / webhook）
curl -X POST http://localhost:8000/api/adapters/notify/mode \
  -H "Content-Type: application/json" -d '{"mode": "external", "provider": "wecom"}'
```

测试连接：

```bash
curl -X POST http://localhost:8000/api/adapters/git/test
curl -X POST http://localhost:8000/api/adapters/monitor/test
curl -X POST http://localhost:8000/api/adapters/notify/test
curl http://localhost:8000/api/adapters/status
```

旧接口 `POST /api/mode` 仍保留，可一次性切换三个服务。

---

## 7. API 一览

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/health` | 健康检查 |
| GET | `/api/status` | 流水线状态、当前版本、适配器信息、`adapter_status` |
| GET | `/api/adapters/status` | 三个服务的模式、配置完整性、最近测试结果 |
| POST | `/api/adapters/{git\|monitor\|notify}/mode` | 按服务切换模式，body：`{"mode": "external"}` |
| POST | `/api/adapters/git/test` | 测试 Git 连接并拉取分支 |
| POST | `/api/adapters/monitor/test` | 测试 Prometheus 查询 |
| POST | `/api/adapters/notify/test` | 发送测试通知 |
| GET | `/api/monitor` | 监控指标、历史曲线数据、监控日志 |
| GET | `/api/versions` | 版本清单 |
| GET | `/api/git/branches` | 分支列表 + 详情（类型、base、创建时间、受保护、当前） |
| POST | `/api/git/branches` | 创建分支，body：`{"name": "feature/PROD_014", "base_branch": "develop"}` |
| PATCH | `/api/git/branches` | 重命名分支，body：`{"old_name": "feature/PROD_014", "new_name": "feature/PROD_015"}` |
| DELETE | `/api/git/branches?name=feature%2FPROD_015` | 删除分支 |
| GET | `/api/mr/status` | 当前 MR 状态（外部模式会实时拉取） |
| POST | `/api/mr/submit` | 提交 MR，body 可选：`{"source_branch": "feature/PROD_003", "target_branch": "production"}` |
| POST | `/api/mr/review` | 审核 MR，body：`{"approved": true}` |
| POST | `/api/review/start` | 发起上线评审 |
| POST | `/api/review/decision` | 评审结论，body：`{"approved": true}` |
| POST | `/api/deploy` | 触发部署（评审通过后） |
| POST | `/api/rollback` | 手动回滚到上一稳定版本 |
| POST | `/api/monitor/spike` | 注入模拟异常（仅模拟监控） |
| GET | `/api/config` | 读取配置（敏感字段脱敏） |
| POST | `/api/config` | 更新配置，支持 `git` / `prometheus` / `notify` / `adapters` |
| POST | `/api/mode` | 兼容旧接口：一次切换三个服务 |

示例：

```bash
curl -X POST http://localhost:8000/api/mr/submit \
  -H "Content-Type: application/json" \
  -d '{"source_branch": "feature/PROD_003", "target_branch": "production"}'
curl -X POST http://localhost:8000/api/mr/review -H "Content-Type: application/json" -d '{"approved": true}'
curl -X POST http://localhost:8000/api/review/decision -H "Content-Type: application/json" -d '{"approved": true}'
curl http://localhost:8000/api/status
curl http://localhost:8000/api/monitor
curl -X POST http://localhost:8000/api/monitor/spike
curl -X POST http://localhost:8000/api/rollback
```

Windows PowerShell 5 建议使用 `curl.exe`，或使用 `Invoke-RestMethod`。

---

## 8. 状态与数据说明

### 流水线状态

`data/pipeline.json` 中的 `stage`：

| stage | 页面状态 |
| --- | --- |
| `idle` | 待MR审核 |
| `mr_submitted` | 待MR审核 |
| `mr_rejected` | MR审核驳回 |
| `review` | 评审中 |
| `review_rejected` | 评审驳回 |
| `deploying` | 部署中 |
| `monitoring` | 监控观测中 |
| `alert` | 告警异常 |
| `success` | 发布成功 |
| `rolled_back` | 已回滚 |

### 版本记录

`data/version.json` 包含：

- `current_version`：当前生产版本
- `previous_stable`：上一稳定版本（回滚目标）
- `versions[]`：版本号、镜像标记、发布时间、状态、环境、commit、版本快照

每次部署创建新版本（如 `v1.3.0`），成功后标记 `stable`；回滚后该版本标记 `rolled_back`，当前版本指针切到上一个稳定版本。

> 镜像标记目前是模拟值。若要与镜像仓库联动，可在 `app/pipeline.py` 的回滚逻辑中调用 `docker pull` 或镜像仓库 API（代码中已标注扩展点）。

### 分支数据

`data/branches.json` 保存模拟模式的分支元数据：

- `name`：分支名
- `type`：`mainline` / `feature` / `hotfix` / `release`
- `base`：创建时基于的分支
- `created_at`：创建时间
- `protected`：是否受保护

受保护分支列表在 `config.json` 的 `git.protected_branches` 中配置。旧版本只有 `git.mock_branches` 时，后端会自动迁移到 `branches.json`。

### 重置演示数据

停止容器后，将 `data/version.json`、`data/pipeline.json` 恢复为初始内容即可；分支数据可通过 `data/branches.json` 管理。删除这些文件后重启，后端会自动生成默认数据。`config.json` 可直接编辑，或通过页面配置面板修改。

---

## 9. 监控时长配置

默认模拟 1 小时：`config.json` 的 `monitor_total_minutes: 60`，程序每 1 秒推进 1 个模拟分钟，因此约 60 秒演示完。

测试时可以临时使用环境变量缩短（Compose 已预留这两个变量）：

```bash
# Linux / macOS
MONITOR_TOTAL_MINUTES=10 MONITOR_TICK_SECONDS=0.5 docker compose up -d

# Windows PowerShell
$env:MONITOR_TOTAL_MINUTES="10"; $env:MONITOR_TICK_SECONDS="0.5"; docker compose up -d
```

也可以直接修改 `docker-compose.yml` 的 `environment`：

```yaml
- MONITOR_TOTAL_MINUTES=10
- MONITOR_TICK_SECONDS=0.5
```

---

## 10. 常见问题

**Docker 未运行**

启动 Docker Desktop，等待托盘图标变为运行状态后再执行脚本。

**端口 8000 被占用**

修改 `docker-compose.yml`：

```yaml
ports:
  - "8001:8000"
```

同时把 `start.bat`、`rollback.bat`、`start.sh`、`rollback.sh` 里的 `8000` 改为 `8001`。

**Docker 拉取基础镜像失败**

Dockerfile 默认使用 `docker.m.daocloud.io/library/python:3.11-slim` 作为公共镜像代理，适配无法直连 Docker Hub 的网络。若该代理不可用，可改用其他镜像源或直连：

```bash
docker compose build --build-arg PYTHON_IMAGE=python:3.11-slim
# 或
docker compose build --build-arg PYTHON_IMAGE=dockerproxy.net/library/python:3.11-slim
```

**Docker 构建时 pip 下载失败**

Dockerfile 默认使用阿里云镜像并带官方 PyPI 回退。如仍失败，可手动指定：

```bash
docker compose build --build-arg PIP_INDEX_URL=https://pypi.org/simple
```

**外部模式请求超时 / Prometheus 无法访问**

Windows 宿主机上的服务，容器内地址使用 `http://host.docker.internal:9090`。确认防火墙允许 Docker Desktop 访问。

**页面中文或 JSON 在 PowerShell 中显示乱码**

浏览器页面为 UTF-8，不受影响；后端 JSON 已显式返回 `charset=utf-8`。旧版 PowerShell 控制台可使用 Windows Terminal 或 `chcp 65001`。

**回滚提示“仅监控中、告警或发布成功后支持回滚”**

回滚只在监控、告警或发布成功后可用；流转到其他阶段时请等待监控开始，或先完成一次发布。

**修改 config.json 后没生效**

后端在启动时加载配置，页面修改会立即生效并落盘；如果手动编辑文件，建议重启容器：

```bash
docker compose restart
```

---

## 11. 说明与限制

- 全部为演示逻辑：部署步骤、镜像标记、MR 合并动作按流程模拟，不实际构建业务镜像
- 外部服务对接使用公开标准 API；不同实例的权限、字段可能有差异，请按实际平台调整
- `config.json` 中的 Token / Webhook 为明文存储，仅用于本地演示，请勿使用生产密钥
- 前端 Mermaid、Chart.js 已本地化到 `static/vendor`，无网络也可渲染；文件缺失时会回退到公开 CDN
