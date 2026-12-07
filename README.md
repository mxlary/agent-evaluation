# Agent 评估服务

给平台后端的单用例评估接口。评估集由平台按用例多次调用。每次请求带上 AgentPro 地址和裁判模型。本服务调用该地址上的 assistant，再返回实际执行结果和三项得分。

## 接口

`POST /v1/evaluations`

请求：

| 字段 | 含义 | 必填 |
| --- | --- | --- |
| `assistant_id` | AgentPro 应用 ID | 是 |
| `agentpro_base_url` | AgentPro 地址。也可传 `AgentPro地址` | 是 |
| `input` | 用户输入。也可传 `用户输入` | 是 |
| `expected_answer` | 预期回答内容。也可传 `预期回答内容` | 是 |
| `expected_tools` | 预期工具。字符串或数组，逗号分隔。不传则该项不适用 | 否 |
| `expected_path` | 期望路径。字符串或数组。不传则该项不适用 | 否 |
| `judge_model` | 裁判模型。对象含 `base_url`、`model`、`api_key`。也可传 `裁判模型` | 是 |

响应：

| 字段 | 含义 |
| --- | --- |
| `actual_answer` | 实际最终答复 |
| `actual_tools` | 实际工具。按首次出现去重，已去掉 `write_todos`、`task` |
| `actual_path` | 实际路径。按主智能体 `tool_call` 发出顺序 |
| `conclusion` | `完全符合预期`、`部分符合预期`、`不符合预期` 或 `执行失败` |
| `answer_score` | 最终答复得分，0–100 |
| `tool_score` | 工具选择得分。未填预期工具时为 `null` |
| `path_score` | 路径匹配得分。未填期望路径时为 `null` |
| `error` | 成功时为空。执行失败、超时、审批挂起、裁判失败时写原因 |

`null` 表示不适用或未能评分，不是 0 分。平台不要把 `null` 当成 0 再平均。执行失败时三项得分都是 `null`，`conclusion` 为 `执行失败`。结论按综合分分档：90–100 → `完全符合预期`；60–89 → `部分符合预期`；0–59 → `不符合预期`。`完全符合预期` 或 `部分符合预期` 均计为命中，`不符合预期` 不计入命中。

分数不四舍五入。工具分只罚漏调。路径分是 LCS / 期望步数 × 100，不一致位置不在这份扁平响应里；页面若要高亮，用 `actual_path` 和请求里的期望路径自行对齐。

```bash
curl -s http://127.0.0.1:8090/v1/evaluations \
  -H 'content-type: application/json' \
  -d @examples/request.json
```

`GET /health` 和 `GET /ready` 只表示进程活着。AgentPro 地址或裁判模型缺失时，评估请求返回 422。

## 测试环境部署

服务必须能访问平台本次请求里的 AgentPro 地址和裁判模型。平台后端必须能访问本服务的 `8090`。

K8s（arm64）部署与运维见 [docs/k8s-guide.md](docs/k8s-guide.md)；裸进程部署见 [docs/deployment-testenv.md](docs/deployment-testenv.md)。

```bash
cp .env.example .env
docker compose up -d --build
curl -s http://127.0.0.1:8090/health
```

`.env` 只放超时、监听地址和可选的 AgentPro 请求头。地址和裁判模型由平台每次请求提供，缺了会 422，不会静默用环境变量。

容器里的 `127.0.0.1` 不是宿主机。平台如果把 AgentPro 写成 `http://127.0.0.1:2024`，那是容器自己，连不到同机的 AgentPro。测试环境应传宿主机内网地址，或 `http://host.docker.internal:2024`。

不用 Docker 时：

```bash
python3.12 -m venv .venv
.venv/bin/pip install .
cp .env.example .env
./scripts/start.sh
```

进程监听 `HOST` 和 `PORT`，默认 `0.0.0.0:8090`。不需要配置 AgentPro 地址或裁判模型也能启动。

平台调用本接口的超时要大于 `AGENTPRO_TIMEOUT_SECONDS` 加 `JUDGE_TIMEOUT_SECONDS`。默认分别是 180 秒和 60 秒。

裁判提示词在 [src/agent_evaluation/prompts.py](src/agent_evaluation/prompts.py)。不要用被评 assistant 的模型给自己打分。
