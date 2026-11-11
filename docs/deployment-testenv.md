# 测试环境部署指南（非 Docker）

| 项目 | 内容 |
| --- | --- |
| 文档版本 | v1.0 |
| 更新日期 | 2026-11-11 |
| 适用对象 | 运维 / 后端，负责把 `agent-evaluation` 部署到服务器测试环境 |
| 部署形态 | 裸进程（venv + systemd），不使用 Docker |
| 服务端口 | `8090`（可用 `PORT` 修改） |
| 配套文档 | [接口文档](agent-evaluation-api.md) |

> 部署机器必须能访问平台每次请求里下发的 **AgentPro 网关地址**和**裁判模型地址**；平台后端必须能访问本机的 `8090`。服务本身不落库、无状态，重启即恢复。

---

## 1. 前置条件

| 项 | 要求 | 检查命令 |
| --- | --- | --- |
| Python | `>= 3.11`，建议 3.12（与开发/联调版本一致） | `python3.12 --version` |
| git | 拉取代码 | `git --version` |
| 网络 | 可达 AgentPro 网关（如 `:2024`）与裁判模型（如 `tokenhub`） | `curl -s -m 3 http://<agentpro-host>:2024/agent-catalog` |
| 端口 | `8090` 未被占用，且对平台后端网段开放 | `ss -lntp \| grep 8090` |
| 系统用户 | 建议专用低权限用户，如 `appeval` | `id appeval` |

Python 3.12 的获取（任选其一）：

```bash
# 方式 A：系统包管理器（Ubuntu/Debian 示例）
sudo apt-get install -y python3.12 python3.12-venv

# 方式 B：公司内已有 uv 时
uv python install 3.12
```

> 注意：服务器若配了全局 `HTTP_PROXY/HTTPS_PROXY`，安装依赖与运行时访问内网地址都要按第 4.3、8 节处理代理放行，否则内网/回环调用会被代理劫持成 502（联调实测踩坑）。

---

## 2. 获取代码

```bash
sudo mkdir -p /opt/agent-evaluation
sudo chown appeval:appeval /opt/agent-evaluation
su - appeval

cd /opt/agent-evaluation
git clone <仓库地址> .
# 或已有目录则 git pull
```

以下均假设部署目录为 `/opt/agent-evaluation`，实际路径按环境替换。

---

## 3. 创建虚拟环境并安装

```bash
cd /opt/agent-evaluation
python3.12 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install .
```

安装完成后验证入口存在：

```bash
.venv/bin/agent-evaluation --help   # 或直接看文件存在
ls -l .venv/bin/agent-evaluation
```

依赖只有 4 个（fastapi、httpx、pydantic、uvicorn，见 `pyproject.toml`），离线环境可先在有网机器 `pip download -d wheels/ .` 再 `pip install --no-index --find-links=wheels/ .`。

---

## 4. 配置

### 4.1 生成 `.env`

```bash
cd /opt/agent-evaluation
cp .env.example .env
```

`.env` 可用变量（全部可选，缺省即默认值）：

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `AGENTPRO_TIMEOUT_SECONDS` | `180` | AgentPro 单次执行总超时 |
| `JUDGE_TIMEOUT_SECONDS` | `60` | 裁判模型调用超时 |
| `AGENTPRO_CLEANUP_THREADS` | `true` | 评估结束删除 AgentPro thread |
| `AGENTPRO_AUTHORIZATION` | 空 | 给 AgentPro 请求加 `Authorization: Bearer ...` |
| `AGENTPRO_HEADERS` | 空 | JSON 对象，如 `{"X-Tenant-Id":"test"}`；格式错会导致启动 503 |
| `AGENT_EVALUATION_IGNORE_TOOLS` | `write_todos,task` | 计分忽略的内部工具 |
| `HOST` | `0.0.0.0` | 监听地址 |
| `PORT` | `8090` | 监听端口 |

**不要**把 AgentPro 地址、裁判模型或密钥写进 `.env`——它们由平台每次请求下发，写了也不生效；缺了只会 422。真实 `.env` 加入 `.gitignore`，不要提交。

### 4.2 防火墙

```bash
# 按实际防火墙执行，仅对平台后端网段开放
sudo firewall-cmd --permanent --add-rich-rule='rule family=ipv4 source address=<平台网段> port port=8090 protocol=tcp accept'
sudo firewall-cmd --reload
```

### 4.3 代理放行（有全局代理的机器必做）

```bash
# /opt/agent-evaluation/.env 或 systemd 单元中追加（.env 不被服务读取此项，写在 systemd 里更可靠）
NO_PROXY=127.0.0.1,localhost,10.0.0.0/8,*.grgbanking.com
no_proxy=127.0.0.1,localhost,10.0.0.0/8,*.grgbanking.com
```

---

## 5. 启动

### 5.1 前台冒烟（首次部署先用这个）

```bash
cd /opt/agent-evaluation
./scripts/start.sh
# 预期输出 uvicorn 启动日志："Uvicorn running on http://0.0.0.0:8090"
```

`scripts/start.sh` 会自动加载 `.env` 并使用 `.venv/bin/agent-evaluation`。Ctrl+C 即停止。

### 5.2 systemd 常驻（测试环境推荐）

`/etc/systemd/system/agent-evaluation.service`：

```ini
[Unit]
Description=Agent Evaluation Service
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=appeval
Group=appeval
WorkingDirectory=/opt/agent-evaluation
EnvironmentFile=/opt/agent-evaluation/.env
# 服务器有全局代理时，必须放行内网与回环，避免请求被代理劫持
Environment=NO_PROXY=127.0.0.1,localhost,10.0.0.0/8
Environment=no_proxy=127.0.0.1,localhost,10.0.0.0/8
ExecStart=/opt/agent-evaluation/.venv/bin/agent-evaluation
Restart=always
RestartSec=3
# 日志进 journald；如需落盘文件改用 StandardOutput=append:/opt/agent-evaluation/logs/service.log

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now agent-evaluation
sudo systemctl status agent-evaluation
```

> 两种方式二选一，避免端口冲突。systemd 方式下 `.env` 通过 `EnvironmentFile` 生效，`HOST/PORT` 等同样可配。

---

## 6. 部署验证

按顺序执行，全部通过才算部署成功：

```bash
# 1) 进程存活
curl -s http://127.0.0.1:8090/health
# 期望 {"status":"ok"}

# 2) 配置合法
curl -s http://127.0.0.1:8090/ready
# 期望 {"status":"ready"}；若 503，读 detail 修复 .env（常见：AGENTPRO_HEADERS 不是 JSON）

# 3) 平台侧可达（在平台后端机器上执行）
curl -s http://<本服务主机>:8090/health

# 4) 真实评估冒烟（在平台后端或同网段机器执行，替换为真实值）
curl -s -m 300 -X POST http://<本服务主机>:8090/v1/evaluations \
  -H 'content-type: application/json' \
  -d '{
    "assistant_id": "<assistant_id>",
    "agentpro_base_url": "http://<agentpro-host>:2024",
    "input": "出差住宿费如何报销？",
    "expected_answer": "住宿费报销需提供发票，并按差旅标准办理。",
    "judge_model": {"base_url": "<裁判模型 base_url>", "model": "<裁判模型名>", "api_key": "<密钥>"}
  }'
# 期望 HTTP 200 且 conclusion 非「执行失败」
```

判定参考：`conclusion=执行失败` 且 `error=All connection attempts failed` → 部署机到 AgentPro 网络不通；`error=裁判模型 HTTP 401` → 裁判模型密钥问题；两者都说明服务本身正常。

---

## 7. 升级与回滚

```bash
# 升级（配置在 .env，不受影响）
cd /opt/agent-evaluation
git pull
.venv/bin/pip install -U .
sudo systemctl restart agent-evaluation
curl -s http://127.0.0.1:8090/health

# 回滚
git log --oneline -5
git checkout <上一个可用 commit>
.venv/bin/pip install -U .
sudo systemctl restart agent-evaluation
```

无数据库、无迁移，回滚即恢复。

---

## 8. 常见问题排查

| 现象 | 原因 | 处理 |
| --- | --- | --- |
| `/health` 200，评估请求里内网地址连接失败 / 502 | 服务器全局代理劫持 | 按 4.3 配 `NO_PROXY` 后重启 |
| 启动即退出，日志 `缺少环境变量` 或 `AGENTPRO_HEADERS 必须是 JSON 对象` | `.env` 非法 | 修正后 `systemctl restart`；`/ready` 会返回 503 detail |
| 平台调不通 8090 | 防火墙 / 监听地址 | `ss -lntp \| grep 8090` 确认监听 `0.0.0.0` 或平台可达地址；开放防火墙 |
| 平台先超时，服务还在跑 | 平台超时 < 240s | 平台侧超时设为 `AGENTPRO_TIMEOUT_SECONDS + JUDGE_TIMEOUT_SECONDS + 余量` |
| 大量 `执行失败`，`error=超过 180 秒未完成` | AgentPro 执行慢 | 调大 `AGENTPRO_TIMEOUT_SECONDS` 并同步调大平台超时 |
| 日志查看 | — | `journalctl -u agent-evaluation -f`（systemd）或前台直接看 |
| `python: No module named agent_evaluation` | venv 未安装 / 用错解释器 | 确认用 `.venv/bin/agent-evaluation` 或已 `.venv/bin/pip install .` |
