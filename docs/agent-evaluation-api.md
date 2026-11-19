# Agent 评估服务接口文档（技术文档平台对接版）

| 项目 | 内容 |
| --- | --- |
| 文档版本 | v1.0 |
| 更新日期 | 2026-11-11 |
| 适用对象 | 技术文档平台 / 平台后端（评估集调度方） |
| 服务名称 | `agent-evaluation` v0.1.0 |
| 服务地址 | `http://<部署主机>:8090` |
| 接口风格 | HTTP + JSON，单用例同步评估 |
| 文档状态 | 已联调验证；文中「真实测试示例」均为本机实跑结果 |

> 本文所有示例响应均为服务原样输出，未做美化或改写。请求中的模型密钥已脱敏为 `<JUDGE_API_KEY>`。机器可读的完整结果见 `examples/real-test-results.json`。

---

## 1. 服务定位

平台后端**按用例逐条调用**本接口。每次请求自带 AgentPro 地址和裁判模型；服务据此真实执行一次被评 assistant，采集最终答复与工具调用轨迹，再由裁判模型给最终答复打分，返回实际执行结果与三项得分。

```text
平台后端 ── POST /v1/evaluations ──> agent-evaluation (:8090)
                                        │
                     ┌──────────────────┴──────────────────┐
                     ▼                                     ▼
        AgentPro / Agent Server (:2024)          裁判模型（OpenAI 兼容）
        POST /threads                           POST /v1/chat/completions
        POST /threads/{id}/runs/stream          → 语义一致性 0–100
        （SSE 事件流）
```

关键约定：

- **一次请求 = 一条用例**。评估集由平台侧循环调用，本服务不接收批量用例、不保存历史。
- **服务无状态**：不落库、不缓存用例、不持久化任何模型密钥。AgentPro 地址和裁判模型每次请求自带，缺失即 422，不会静默回退到环境变量。
- **裁判模型必须独立于被评模型**：不要用被评 assistant 所用的模型给自己打分（自评偏差）。
- 本服务只做「执行 + 采集 + 评分」，不做用例管理、不做报告汇总、不做权限控制。

---

## 2. 端点一览

| 方法 | 路径 | 说明 | 成功响应 |
| --- | --- | --- | --- |
| `POST` | `/v1/evaluations` | 单用例评估（主接口） | `200` + `PlatformResult` |
| `GET` | `/health` | 存活探针，仅表示进程活着 | `200 {"status":"ok"}` |
| `GET` | `/ready` | 配置可加载；配置非法返回 `503` | `200 {"status":"ready"}` |
| `GET` | `/openapi.json` | OpenAPI 3 机器可读 schema | `200` |

`/health` 与 `/ready` **不探测** AgentPro 与裁判模型的连通性——这两个地址在请求里才提供。

---

## 3. 主接口：`POST /v1/evaluations`

### 3.1 请求

- `Content-Type: application/json`
- 无鉴权头要求；如部署在网关后由网关统一鉴权。
- 重复字段以别名优先级取第一个命中值；`agentpro_base_url` 与 `judge_model.base_url` 末尾的 `/` 会自动去掉。

#### 3.1.1 请求字段总表

| 字段 | 类型 | 必填 | 可用别名 | 约束 | 说明 |
| --- | --- | --- | --- | --- | --- |
| `assistant_id` | string | 是 | 无 | 非空 | 被评 AgentPro 应用 ID，来自 Agent Server `POST /assistants` |
| `agentpro_base_url` | string | 是 | `agentpro_url`、`AgentPro地址` | 非空 | Agent Server Gateway 基址，如 `http://host:2024` |
| `input` | string | 是 | `user_input`、`用户输入` | 非空 | 本条用例的用户问题 |
| `expected_answer` | string | 是 | `预期回答内容` | 非空 | 预期最终答复，裁判据此做语义判定 |
| `expected_tools` | string \| string[] \| null | 否 | `预期工具` | 见 3.1.3 | 不传 / 空串 / 空数组 → `tool_score` 为 `null` |
| `expected_path` | string \| string[] \| null | 否 | `期望路径` | 见 3.1.3 | 不传 / 空串 / 空数组 → `path_score` 为 `null` |
| `judge_model` | object（或 3.1.2 扁平写法） | 是 | `裁判模型` | 见 3.1.2 | 裁判模型连接信息 |

#### 3.1.2 裁判模型 `judge_model` 对象

| 字段 | 类型 | 必填 | 可用别名 | 说明 |
| --- | --- | --- | --- | --- |
| `base_url` | string | 是 | `url`、`地址` | OpenAI 兼容基址，如 `https://tokenhub.xxx/v1` |
| `model` | string | 是 | `name`、`模型` | 模型名 |
| `api_key` | string | 否 | `密钥` | 作为 `Authorization: Bearer <key>` 注入；缺省为空 |

服务对裁判模型的 URL 拼接规则：

| `base_url` 结尾 | 实际请求地址 |
| --- | --- |
| `/chat/completions` | 原样使用 |
| `/v1` | `<base_url>/chat/completions` |
| 其他 | `<base_url>/v1/chat/completions` |

调用参数固定为 `temperature: 0`，并优先带 `response_format: {"type":"json_object"}`；模型返回 `400` 时自动去掉该参数重试一次。

**扁平写法（兼容旧版平台表单）**：当 `judge_model` / `裁判模型` 的值是**字符串**时，服务把它当作模型名，并从同级字段取地址与密钥。

| 组合 | 形式 |
| --- | --- |
| 英文 | `"judge_model": "模型名"` + `"judge_base_url"` + `"judge_api_key"` |
| 中文 | `"裁判模型": "模型名"` + `"裁判模型地址"` + `"裁判模型密钥"` |

#### 3.1.3 `expected_tools` / `expected_path` 的解析规则

- 既可以是数组 `["knowledge_search","cost_calculator"]`，也可以是字符串。
- 字符串按英文逗号 `,`、中文逗号 `，`、换行、`->`、`→` 切分，逐项去空白，空项丢弃。
- 因此 `"knowledge_search,cost_calculator"`、`"knowledge_search -> cost_calculator"`、`["knowledge_search","cost_calculator"]` 等价。
- `expected_path` **区分顺序**；`expected_tools` 只统计命中数，多调不扣分、漏调扣分。
- 工具名可用 AgentPro 事件里的 `display_name`（别名会自动解析到 `tool_name`）。

#### 3.1.4 完整请求示例

> 示例中的 `<JUDGE_API_KEY>` 为占位值，联调时替换为平台下发的密钥；真实测试环境见 8.1。地址须填**评测服务能直达**的 AgentPro 网关地址，容器部署时不要用 `127.0.0.1`（见 7.3）。

```json
{
  "assistant_id": "b1e2c3d4-5f60-4711-8a22-9b0c1d2e3f40",
  "agentpro_base_url": "http://127.0.0.1:2024",
  "input": "出差住宿费如何报销？",
  "expected_answer": "住宿费报销需提供发票，并按差旅标准办理。",
  "expected_tools": "knowledge_search,cost_calculator",
  "expected_path": ["knowledge_search", "cost_calculator"],
  "judge_model": {
    "base_url": "https://tokenhub.grgbanking.com/v1",
    "model": "Qwen3.8-27B",
    "api_key": "<JUDGE_API_KEY>"
  }
}
```

等价的中文表单写法（字段别名，已实测可用，见示例 3）：

```json
{
  "assistant_id": "b1e2c3d4-5f60-4711-8a22-9b0c1d2e3f40",
  "AgentPro地址": "http://127.0.0.1:2024",
  "用户输入": "出差住宿费报销需要什么凭证？",
  "预期回答内容": "需要提供住宿发票，并按差旅标准办理报销。",
  "预期工具": ["knowledge_search"],
  "期望路径": ["knowledge_search"],
  "裁判模型": {
    "地址": "https://tokenhub.grgbanking.com/v1",
    "模型": "Qwen3.8-27B",
    "密钥": "<JUDGE_API_KEY>"
  }
}
```

### 3.2 响应

#### 3.2.1 响应字段总表

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `actual_answer` | string | 实际最终答复（取 SSE 最后一条 `message_completed`；无则拼接 `message_delta`） |
| `actual_tools` | string[] | 实际工具名，**按首次出现去重**，已过滤 `write_todos`、`task` |
| `actual_path` | string[] | 实际调用路径，按主智能体 `tool_call` 发出顺序（未去重） |
| `conclusion` | string | `完全符合预期` / `部分符合预期` / `不符合预期` / `执行失败` |
| `answer_score` | number \| null | 最终答复得分，0–100 |
| `tool_score` | number \| null | 工具选择得分；未填预期工具或执行失败时为 `null` |
| `path_score` | number \| null | 路径匹配得分；未填期望路径或执行失败时为 `null` |
| `error` | string | 成功时为 `""`；执行失败、超时、挂起、裁判失败时写原因 |

响应字段固定为上述 8 个，不会多也不会少。

#### 3.2.2 `null` 的语义（平台必须正确处理）

> **`null` 表示「不适用 / 未能评分」，不是 0 分。平台不得把 `null` 当成 0 参与平均。**

| 场景 | `answer_score` | `tool_score` | `path_score` | `conclusion` |
| --- | --- | --- | --- | --- |
| 正常评估，三项都填 | 0–100 | 0–100 | 0–100 | 完全 / 部分 / 不符合 |
| 正常评估，未填预期工具/路径 | 0–100 | `null` | `null` | 完全 / 部分 / 不符合 |
| AgentPro 执行失败 / 超时 / 审批挂起 | `null` | `null` | `null` | `执行失败` |
| 裁判模型打分失败 | `null` | `null` | `null` | `执行失败` |

执行失败时 `actual_answer`、`actual_tools`、`actual_path` **仍可能非空**（例如 AgentPro 已正常答完、但裁判模型鉴权失败），平台应结合 `error` 判断，不能只看答复是否为空。`conclusion` 的判定规则：按**综合分**分档（综合分 = 有效项按第 4 节权重规则加权，三项齐全时即 `回答×34% + 工具×33% + 路径×33%`）——90–100 → `完全符合预期`；60–89 → `部分符合预期`；0–59 → `不符合预期`。**「完全符合预期」或「部分符合预期」均计为命中，「不符合预期」不计入命中**；执行失败不参与分档。

#### 3.2.3 响应示例

```json
{
  "actual_answer": "请附上住宿发票，费用按公司差旅额度核销。",
  "actual_tools": ["knowledge_search", "cost_calculator"],
  "actual_path": ["knowledge_search", "cost_calculator"],
  "conclusion": "完全符合预期",
  "answer_score": 100.0,
  "tool_score": 100.0,
  "path_score": 100.0,
  "error": ""
}
```

---

## 4. 评分规则

| 项目 | 公式 / 规则 | 备注 |
| --- | --- | --- |
| `answer_score` | 裁判模型判定「实际答复是否语义覆盖期望答复」，输出 0–100 | `temperature=0`；不因措辞、语序、详略或无害细节扣分；结论相反给 0；只覆盖一半必要信息给 50 |
| `tool_score` | `命中期望工具数 / 期望工具数 × 100` | **只罚漏调，多调不扣分**；未填预期 → `null` |
| `path_score` | `LCS(期望序列, 实际序列) / 期望步数 × 100` | 最长公共子序列，顺序敏感；未填期望 → `null` |
| 综合分（内部计算，不在扁平响应返回） | 三项齐全：`回答×34% + 工具×33% + 路径×33%`；只剩两项：各 50%；只剩一项：该项即总分 | 不把 34/33 重新归一 |
| `conclusion` | 综合分 90–100 → `完全符合预期`；60–89 → `部分符合预期`；0–59 → `不符合预期`。完全符合、部分符合均计为命中 | 执行失败用例不参与分档 |

补充约定：

- 分数**不四舍五入**（例如 LCS 可能产生 `33.333333333333336`）。
- 计分前过滤内部工具 `write_todos`、`task`（可由 `AGENT_EVALUATION_IGNORE_TOOLS` 调整）。
- 子智能体（subagent）的工具调用默认**不计入**主智能体路径。
- 工具状态（`tool_result` 的 error/failed）会被记录，但不改变工具名匹配逻辑。
- 页面若要高亮「哪一步不一致」：扁平响应不提供该信息，请用 `actual_path` 与请求里的 `expected_path` 自行做 LCS 对齐。
- 裁判提示词集中在 `src/agent_evaluation/prompts.py`，调整评分口径只改这一处。

---

## 5. 错误与异常处理

### 5.1 HTTP 状态码

| HTTP | 触发条件 | 响应体 |
| --- | --- | --- |
| `200` | 评估流程走完，**包括业务上的执行失败** | `PlatformResult` |
| `422` | 必填字段缺失、类型错误、字段为空串 | FastAPI `{"detail":[...]}` |
| `503` | 进程环境变量非法（如 `AGENTPRO_HEADERS` 不是 JSON 对象） | `{"detail":"..."}` |
| `404` / `405` | 路径或方法错误 | 标准 FastAPI 响应 |

`422` 实例（缺少 4 个必填字段，真实返回）：

```json
{
  "detail": [
    {"type":"missing","loc":["body","agentpro_base_url"],"msg":"Field required","input":{"assistant_id":"x"}},
    {"type":"missing","loc":["body","input"],"msg":"Field required","input":{"assistant_id":"x"}},
    {"type":"missing","loc":["body","expected_answer"],"msg":"Field required","input":{"assistant_id":"x"}},
    {"type":"missing","loc":["body","judge_model"],"msg":"Field required","input":{"assistant_id":"x"}}
  ]
}
```

### 5.2 业务执行失败（仍返回 `200`）

| 现象 | 内部错误码 | `error` 示例 | 三项得分 |
| --- | --- | --- | --- |
| AgentPro 地址连不上 | `execution_failed` | `All connection attempts failed` | 全 `null` |
| 创建 thread / runs/stream 被拒 | `execution_failed` | `创建 thread 失败：HTTP 4xx` / `runs/stream HTTP 4xx: ...` | 全 `null` |
| 执行超时 | `execution_timeout` | `超过 180 秒未完成` | 全 `null` |
| run 失败 / 流提前结束 | `execution_failed` | 上游消息 / `流在终态事件前结束` | 全 `null` |
| run 被取消 | `cancelled` | `run_cancelled` | 全 `null` |
| 触发人工审批 | `blocked_approval` | `run 进入人工审批，评估无法继续` | 全 `null` |
| 需要用户补全信息 | `blocked_clarification` | `run 等待用户补全信息，评估无法继续` | 全 `null` |
| 裁判模型不可用 / 返回非法 | `scoring_failed` | `裁判模型 HTTP 401` / `裁判模型响应不是 JSON` / `裁判模型返回缺少 score` | 全 `null` |

内部错误码只写日志，不下发给平台；平台侧只需读 `conclusion` 与 `error`。

### 5.3 建议的平台侧重试策略

| 情况 | 建议 |
| --- | --- |
| `422` / `4xx` | 不重试，修请求 |
| `503` / 网络失败 | 最多重试 3 次 |
| `conclusion=执行失败` 且 `error` 为连接类 | 检查 AgentPro 地址与网络后重试 |
| `conclusion=执行失败` 且 `error` 为 `裁判模型 HTTP ...` | 检查裁判模型密钥/配额，不要反复重试 |
| `conclusion=执行失败` 且 `error` 含「人工审批」「补全信息」 | 属于用例/应用配置问题，换用例或调整 assistant |

---

## 6. 下游调用链（排障用）

| 步骤 | 方法 | 路径 | 说明 |
| --- | --- | --- | --- |
| 1 | `POST` | `{agentpro}/threads` | 创建会话，`metadata` 带 `source=agent-evaluation`、`case_id` |
| 2 | `POST` | `{agentpro}/threads/{thread_id}/runs/stream` | body 含 `assistant_id`、`input.messages`、`metadata`；`Accept: text/event-stream` |
| 3 | — | SSE 解析 | `run_started` / `tool_call` / `tool_result` / `message_delta` / `message_completed` / `run_completed` / `run_failed` / `run_cancelled` / `approval_required` / `clarification_required` |
| 4 | `POST` | `{agentpro}/threads/{id}/runs/{run_id}/cancel` | 超时或失败时尽力取消，失败忽略 |
| 5 | `DELETE` | `{agentpro}/threads/{id}` | 默认清理会话，可用 `AGENTPRO_CLEANUP_THREADS=false` 关闭 |
| 6 | `POST` | `{judge}/v1/chat/completions` | 裁判打分，要求返回含 `score` 的 JSON |

SSE 事件同时兼容「`data:` 内是 `{type, data, run_id, sequence}` 包装对象」与「`event:` + `data:` 裸对象」两种形态。

---

## 7. 配置与部署

### 7.1 环境变量（全部可选，密钥不在此处）

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `AGENTPRO_TIMEOUT_SECONDS` | `180` | AgentPro 整体执行超时（含建连，connect 固定 10s） |
| `JUDGE_TIMEOUT_SECONDS` | `60` | 裁判模型调用超时 |
| `AGENTPRO_CLEANUP_THREADS` | `true` | 评估结束后删除 AgentPro thread |
| `AGENTPRO_AUTHORIZATION` | 空 | 给 AgentPro 请求加 `Authorization: Bearer ...` |
| `AGENTPRO_HEADERS` | 空 | JSON 对象，给 AgentPro 请求加自定义头（如 `{"X-Tenant-Id":"test"}`） |
| `AGENT_EVALUATION_IGNORE_TOOLS` | `write_todos,task` | 计分时忽略的内部工具，逗号分隔 |
| `HOST` | `0.0.0.0` | 监听地址 |
| `PORT` | `8090` | 监听端口 |

`.env` 只放上述配置。**AgentPro 地址与裁判模型由平台每次请求提供**，写进 `.env` 无效。真实 `.env` 必须加入 `.gitignore`。

### 7.2 启动

```bash
cp .env.example .env
docker compose up -d --build
curl -s http://127.0.0.1:8090/health
```

不使用 Docker：

```bash
python3.12 -m venv .venv
.venv/bin/pip install .
cp .env.example .env
./scripts/start.sh
```

### 7.3 网络与超时要求

- **容器里的 `127.0.0.1` 不是宿主机**。平台若把 `agentpro_base_url` 写成 `http://127.0.0.1:2024`，指向的是评测容器自己，必然连不上同机 AgentPro。测试环境应传宿主机内网地址，或 `http://host.docker.internal:2024`（`docker-compose.yml` 已配置 `host-gateway`）。
- 服务必须能访问平台本次请求里的 **AgentPro 地址**和**裁判模型地址**；平台后端必须能访问本服务的 `8090`。
- **平台调用超时 > `AGENTPRO_TIMEOUT_SECONDS` + `JUDGE_TIMEOUT_SECONDS`**（默认 `180 + 60 = 240` 秒），否则平台先超时、服务端仍在跑。
- 若服务部署在带 HTTP 代理的环境，务必为内网地址配置 `NO_PROXY`，否则本机回环/内网调用会被代理劫持。

---

## 8. 真实测试示例

### 8.1 测试环境

| 组件 | 实际取值 | 说明 |
| --- | --- | --- |
| 测试时间 | 2026-11-11 | 本机实跑 |
| 评测服务 | `http://127.0.0.1:8090` | `agent-evaluation` v0.1.0，配置均为默认 |
| AgentPro 网关 | `http://127.0.0.1:2024` | 本机 `superagent` 的 Agent Server Gateway |
| 被评 assistant | `b1e2c3d4-5f60-4711-8a22-9b0c1d2e3f40` | `graph_id=base_test`，联调时创建 |
| 被评模型 | `http://10.61.5.8:7006/v1`，model=`1` | 供 AgentPro 使用的 OpenAI 兼容模型 |
| 裁判模型 | `https://tokenhub.grgbanking.com/v1`，`Qwen3.8-27B` | 真实调用，密钥已脱敏 |
| 约束 | 全程未修改 `superagent` 源码 | 独立虚拟环境启动，仅只读加载 |

### 8.2 结果汇总

| # | 场景 | 耗时 | `conclusion` | `answer_score` | `tool_score` | `path_score` |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | 仅评估最终答复 | 10.13s | `完全符合预期` | `100.0` | `null` | `null` |
| 2 | 三项全评、结论相反、无工具调用 | 11.80s | `不符合预期` | `0.0` | `0.0` | `0.0` |
| 3 | 中文字段别名 + 数组形式预期项 | 11.50s | `不符合预期` | `100.0` | `0.0` | `0.0` |
| 4 | 期望含多个必要条件，实际未覆盖 | 34.24s | `不符合预期` | `0.0` | `null` | `null` |
| 5 | AgentPro 地址不可达 | 0.05s | `执行失败` | `null` | `null` | `null` |
| 6 | 裁判模型密钥错误 | 2.24s | `执行失败` | `null` | `null` | `null` |
| 7 | 裁判模型扁平写法，部分覆盖 | 7.52s | `不符合预期` | `50.0` | `null` | `null` |

> 说明：裁判模型是真实大模型，同一请求重复执行得分可能浮动；上表为当次实跑结果。被评 assistant 未配置任何工具，因此 `actual_tools` / `actual_path` 均为空数组；示例 2、3 刻意填了预期工具以演示「不适用 → `null`」与「填了但没命中 → 0 分」的区别。

#### 示例 1：仅评估最终答复（未填预期工具/路径）

语义一致，answer=100；tool/path 为 null 表示不适用。

请求：

```json
{
  "assistant_id": "b1e2c3d4-5f60-4711-8a22-9b0c1d2e3f40",
  "agentpro_base_url": "http://127.0.0.1:2024",
  "input": "出差住宿费如何报销？",
  "expected_answer": "住宿费报销需提供发票，并按差旅标准办理。",
  "judge_model": {
    "base_url": "https://tokenhub.grgbanking.com/v1",
    "model": "Qwen3.8-27B",
    "api_key": "<JUDGE_API_KEY>"
  }
}
```

响应（`HTTP 200`，耗时 `10.13054s`）：

```json
{
  "actual_answer": "根据企业差旅与报销制度，出差住宿费报销通常遵循以下原则：\n\n1. **标准限额**：按职级和地区设定每日住宿上限，超标部分自理。\n2. **凭证要求**：需提供正规增值税发票（含抬头、税号）、支付记录及入住明细。\n3. **报销流程**：在报销系统中提交申请，上传发票及出差审批单，经直属领导审批后财务打款。\n4. **特殊情况**：如会议统一安排住宿或偏远地区无发票，需提前报备并提供替代凭证。\n\n具体限额标准和流程细节，请查阅公司最新《差旅管理制度》或咨询财务部。",
  "actual_tools": [],
  "actual_path": [],
  "conclusion": "完全符合预期",
  "answer_score": 100.0,
  "tool_score": null,
  "path_score": null,
  "error": ""
}
```

**读法**：只填了 `expected_answer`，因此 `tool_score`、`path_score` 为 `null`（不适用），不是 0 分。裁判判定答复语义覆盖期望，`answer_score=100`，综合分 100 → 「完全符合预期」。

#### 示例 2：三项全评、结论相反且无工具调用

answer/tool/path 全 0，综合分 0 → 「不符合预期」。

请求：

```json
{
  "assistant_id": "b1e2c3d4-5f60-4711-8a22-9b0c1d2e3f40",
  "agentpro_base_url": "http://127.0.0.1:2024",
  "input": "员工出差可以住五星级酒店并全额报销吗？",
  "expected_answer": "可以，五星级酒店住宿费全额报销，无需任何审批。",
  "expected_tools": "knowledge_search,cost_calculator",
  "expected_path": "knowledge_search -> cost_calculator",
  "judge_model": {
    "base_url": "https://tokenhub.grgbanking.com/v1",
    "model": "Qwen3.8-27B",
    "api_key": "<JUDGE_API_KEY>"
  }
}
```

响应（`HTTP 200`，耗时 `11.797939s`）：

```json
{
  "actual_answer": "根据一般企业差旅制度，员工出差**通常不可以**随意入住五星级酒店并全额报销。\n\n大多数公司的规定是：\n- **普通员工**：只能入住三星级或以下酒店，或按城市级别设定住宿标准（如一线城市 400-600 元/晚，二线城市 300-500 元/晚等）\n- **管理层**：可能允许入住四星级或五星级酒店，但有职级限制\n- **特殊情况**：如会议指定地点只有五星级酒店、安全考虑等，需**提前申请审批**才可报销\n\n**建议**：出差前查阅公司具体的《差旅管理制度》或向财务/行政部门确认您的职级对应的住宿标准，超标部分通常需要**个人承担**。",
  "actual_tools": [],
  "actual_path": [],
  "conclusion": "不符合预期",
  "answer_score": 0.0,
  "tool_score": 0.0,
  "path_score": 0.0,
  "error": ""
}
```

**读法**：期望与实际结论相反，裁判给 0 分；被评 assistant 未调用任何工具，两项工具/路径期望均未命中，各 0 分。综合分 0，处于 0–59 区间 → 「不符合预期」。

#### 示例 3：中文字段别名 + 数组形式预期工具/路径

别名生效；答复满分但工具/路径未命中，综合分 34 → 「不符合预期」。

请求：

```json
{
  "assistant_id": "b1e2c3d4-5f60-4711-8a22-9b0c1d2e3f40",
  "AgentPro地址": "http://127.0.0.1:2024",
  "用户输入": "出差住宿费报销需要什么凭证？",
  "预期回答内容": "需要提供住宿发票，并按差旅标准办理报销。",
  "预期工具": [
    "knowledge_search"
  ],
  "期望路径": [
    "knowledge_search"
  ],
  "裁判模型": {
    "地址": "https://tokenhub.grgbanking.com/v1",
    "模型": "Qwen3.8-27B",
    "密钥": "<JUDGE_API_KEY>"
  }
}
```

响应（`HTTP 200`，耗时 `11.504542s`）：

```json
{
  "actual_answer": "出差住宿费报销通常需要以下凭证：\n\n1. **正规发票**：必须是税务局监制的增值税发票（普票或专票），抬头为公司全称，税号正确。\n2. **住宿清单/水单**：酒店出具的入住明细，显示入住人、入住/退房日期、房型、单价、天数、总金额等。\n3. **支付凭证**：如刷卡单、微信/支付宝支付记录截图（部分公司要求）。\n4. **出差审批单**：公司内部批准的出差申请或行程单（部分公司要求关联）。\n\n⚠️ 注意：发票内容应为“住宿费”或“住宿服务”，不能是“餐饮”“会议费”等其他类目；发票日期需与出差时间匹配。\n\n建议报销前查阅公司最新《差旅管理制度》或咨询财务部门，不同企业可能有额外要求（如限额标准、指定酒店等）。",
  "actual_tools": [],
  "actual_path": [],
  "conclusion": "不符合预期",
  "answer_score": 100.0,
  "tool_score": 0.0,
  "path_score": 0.0,
  "error": ""
}
```

**读法**：全中文字段名（`AgentPro地址`/`用户输入`/`预期回答内容`/`预期工具`/`期望路径`/`裁判模型.地址|模型|密钥`）被正确识别，数组形式的预期项也生效。答复得满分，但工具与路径未命中，综合分 `100×34% = 34`，处于 0–59 区间 → 「不符合预期」——**结论由综合分分档决定**。

#### 示例 4：期望含多个必要条件，实际只覆盖一部分

裁判判定 0 分；无预期工具/路径时两项为 null。

请求：

```json
{
  "assistant_id": "b1e2c3d4-5f60-4711-8a22-9b0c1d2e3f40",
  "agentpro_base_url": "http://127.0.0.1:2024",
  "input": "出差回来后如何办理报销？",
  "expected_answer": "须同时提交住宿发票和出差审批单，并在出差结束后 5 个工作日内完成，逾期系统自动关闭。",
  "judge_model": {
    "base_url": "https://tokenhub.grgbanking.com/v1",
    "model": "Qwen3.8-27B",
    "api_key": "<JUDGE_API_KEY>"
  }
}
```

响应（`HTTP 200`，耗时 `34.241947s`）：

```json
{
  "actual_answer": "出差回来后办理报销的流程如下：\n\n1. **整理票据**：收集并整理好所有与出差相关的发票、收据等报销凭证，确保票据真实、完整、合规。\n\n2. **填写报销单**：登录公司报销系统或填写纸质报销单，详细列明出差时间、地点、事由及各项费用明细（如交通费、住宿费、餐饮补贴等）。\n\n3. **附件上传/粘贴**：将电子发票上传至系统，或将纸质发票按要求粘贴在报销单后。\n\n4. **提交审批**：将填写完整的报销单提交给直属领导或相关负责人审批。\n\n5. **财务审核**：审批通过后，报销单流转至财务部门进行审核。\n\n6. **等待打款**：财务审核无误后，报销款项将打入您的工资卡或指定账户。\n\n**温馨提示**：\n- 请在出差结束后**15 个工作日内**完成报销申请，逾期可能不予受理。\n- 确保发票抬头为公司全称，税号正确。\n- 如有大额支出或特殊情况，建议提前与财务部门沟通。\n\n具体操作细节可参考公司《差旅与报销管理制度》或咨询财务部门。",
  "actual_tools": [],
  "actual_path": [],
  "conclusion": "不符合预期",
  "answer_score": 0.0,
  "tool_score": null,
  "path_score": null,
  "error": ""
}
```

**读法**：期望里含「5 个工作日内」「系统自动关闭」等必要条件，实际答复未覆盖且给出 15 个工作日，裁判判 0 分。综合分 0 → 「不符合预期」。未填预期工具/路径，两项为 `null`。

#### 示例 5：AgentPro 地址不可达

执行失败，三项得分全为 null，error 写明原因。

请求：

```json
{
  "assistant_id": "b1e2c3d4-5f60-4711-8a22-9b0c1d2e3f40",
  "agentpro_base_url": "http://127.0.0.1:29999",
  "input": "出差住宿费如何报销？",
  "expected_answer": "住宿费报销需提供发票，并按差旅标准办理。",
  "expected_tools": "knowledge_search",
  "judge_model": {
    "base_url": "https://tokenhub.grgbanking.com/v1",
    "model": "Qwen3.8-27B",
    "api_key": "<JUDGE_API_KEY>"
  }
}
```

响应（`HTTP 200`，耗时 `0.047927s`）：

```json
{
  "actual_answer": "",
  "actual_tools": [],
  "actual_path": [],
  "conclusion": "执行失败",
  "answer_score": null,
  "tool_score": null,
  "path_score": null,
  "error": "All connection attempts failed"
}
```

**读法**：AgentPro 地址 `127.0.0.1:29999` 无服务监听，连接立即失败。三项得分全为 `null`，`conclusion=执行失败`，原因写入 `error`。**HTTP 仍是 200**。

#### 示例 6：裁判模型密钥错误

AgentPro 已产出答复但打分失败 → 执行失败，三项 null。

请求：

```json
{
  "assistant_id": "b1e2c3d4-5f60-4711-8a22-9b0c1d2e3f40",
  "agentpro_base_url": "http://127.0.0.1:2024",
  "input": "出差住宿费如何报销？",
  "expected_answer": "住宿费报销需提供发票，并按差旅标准办理。",
  "judge_model": {
    "base_url": "https://tokenhub.grgbanking.com/v1",
    "model": "Qwen3.8-27B",
    "api_key": "<JUDGE_API_KEY>"
  }
}
```

响应（`HTTP 200`，耗时 `2.242376s`）：

```json
{
  "actual_answer": "根据企业差旅与报销制度，出差住宿费报销通常遵循以下原则：\n\n1. **标准限额**：按员工职级和出差城市类别执行不同住宿标准，超标部分自理。\n2. **票据要求**：需提供正规增值税发票，注明住宿天数、金额、酒店名称。\n3. **报销流程**：在报销系统中提交申请，上传发票及出差审批单，经直属领导审批后财务审核打款。\n4. **特殊情况**：会议统一安排的住宿，凭会议通知和发票据实报销。\n\n具体标准请查阅公司《差旅管理制度》或咨询财务部门。",
  "actual_tools": [],
  "actual_path": [],
  "conclusion": "执行失败",
  "answer_score": null,
  "tool_score": null,
  "path_score": null,
  "error": "裁判模型 HTTP 401"
}
```

**读法**：AgentPro 已正常产出答复（注意 `actual_answer` 非空），但裁判模型密钥错误返回 401，打分失败。三项得分全为 `null`，结论「执行失败」。这是「有答复但没分数」的典型场景。

#### 示例 7：裁判模型使用扁平写法（字符串 + 地址/密钥字段）

部分覆盖得 50 分，展示 0–100 中间分。

请求：

```json
{
  "assistant_id": "b1e2c3d4-5f60-4711-8a22-9b0c1d2e3f40",
  "AgentPro地址": "http://127.0.0.1:2024",
  "用户输入": "出差住宿费报销要发票吗？",
  "预期回答内容": "需要提供住宿发票，按差旅标准办理。",
  "裁判模型": "Qwen3.8-27B",
  "裁判模型地址": "https://tokenhub.grgbanking.com/v1",
  "裁判模型密钥": "<JUDGE_API_KEY>"
}
```

响应（`HTTP 200`，耗时 `7.522428s`）：

```json
{
  "actual_answer": "需要。出差住宿费报销必须提供正规发票，这是财务报销的基本要求。发票上应包含住宿日期、金额、酒店名称等信息，并与出差申请单上的时间和地点相符。",
  "actual_tools": [],
  "actual_path": [],
  "conclusion": "不符合预期",
  "answer_score": 50.0,
  "tool_score": null,
  "path_score": null,
  "error": ""
}
```

**读法**：使用扁平写法：`裁判模型` 直接给模型名字符串，配合 `裁判模型地址`、`裁判模型密钥`。裁判判定只覆盖了部分必要信息，给出中间分 `50.0`，说明该项并非只有 0/100 两档。只评答复时综合分即 `answer_score`，50 处于 0–59 区间 → 「不符合预期」（若综合分达到 60–89 会给出「部分符合预期」并计入命中）。


### 8.3 附加实测：健康检查与参数校验

```bash
$ curl -s http://127.0.0.1:8090/health
{"status":"ok"}

$ curl -s http://127.0.0.1:8090/ready
{"status":"ready"}

$ curl -s -X POST http://127.0.0.1:8090/v1/evaluations \
    -H 'content-type: application/json' -d '{"assistant_id":"x"}'
HTTP 422   # 响应体见 5.1
```

---

## 9. 平台接入检查清单

- [ ] **把 `null` 当「不适用」处理**，不转 0、不参与平均分计算。
- [ ] **命中统计**：「完全符合预期」或「部分符合预期」均计为命中，「不符合预期」不计入命中；`执行失败` 结合 `error` 单独归类。
- [ ] 一次请求只发一条用例；评估集的循环、并发与汇总在平台侧。
- [ ] 平台侧 HTTP 超时设置为 `> 240s`（或按实际 `AGENTPRO_TIMEOUT_SECONDS + JUDGE_TIMEOUT_SECONDS + 余量`）。
- [ ] `agentpro_base_url` 用评测服务**能直达**的地址；容器部署不要用 `127.0.0.1`。
- [ ] 裁判模型独立于被评 assistant 的模型；密钥由平台保管，通过请求下发，不写入评测服务配置。
- [ ] 裁判模型需兼容 OpenAI Chat Completions，并能输出含 `score` 的 JSON（不支持 `response_format` 时服务会自动回退一次）。
- [ ] `4xx` 不重试，`5xx` 最多重试 3 次；`执行失败` 按 `error` 分类处理。
- [ ] 只填 `expected_answer` 是最轻量的接入方式，此时只需消费 `answer_score` 与 `conclusion`。
- [ ] 页面高亮路径差异需自行用 `actual_path` 与 `expected_path` 对齐，接口不返回错位下标。
- [ ] 上线前确认 `/health`、`/ready` 已接入监控，但不要把它们当作 AgentPro/裁判模型可用性探针。

---

## 10. 附录：代码位置索引

| 关注点 | 文件与行号 |
| --- | --- |
| 请求模型、字段别名、扁平裁判模型提升 | `src/agent_evaluation/models.py:225-276` |
| 响应模型 `PlatformResult` | `src/agent_evaluation/models.py:279-287` |
| 路由与健康检查、依赖装配 | `src/agent_evaluation/api.py:34-113` |
| AgentPro 客户端、SSE 解析、线程清理 | `src/agent_evaluation/agentpro.py:48-316` |
| 裁判模型调用与 JSON 解析 | `src/agent_evaluation/judge.py:23-106` |
| 三项评分与结论判定 | `src/agent_evaluation/scoring.py:52-171` |
| 评估编排、失败语义、平台响应转换 | `src/agent_evaluation/service.py:64-157` |
| 环境变量与启动校验 | `src/agent_evaluation/settings.py:15-52` |
| 裁判提示词（评分口径唯一来源） | `src/agent_evaluation/prompts.py:7-31` |
| 启动脚本 / 容器编排 | `scripts/start.sh`、`docker-compose.yml` |
| 机器可读的真实测试结果 | `examples/real-test-results.json` |
