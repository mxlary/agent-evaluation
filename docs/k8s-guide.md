# K8s 部署与运维指南（arm64）

| 项目 | 内容 |
| --- | --- |
| 文档版本 | v2.1（部署指南 + 运维指南合并版；镜像版本 v0.1.1） |
| 更新日期 | 2026-11-23 |
| 适用对象 | 运维 / 后端：负责 `agent-evaluation` 部署到 **arm64 K8s 集群**及日常运行 |
| 部署形态 | 容器镜像（`python:3.12-slim`，arm64）+ Deployment/Service |
| 服务端口 | `8090`（容器内 `0.0.0.0`） |
| 配套文档 | [接口文档](agent-evaluation-api.md)、[裸进程部署（非 Docker）](deployment-testenv.md) |

> 服务无状态、不落库，AgentPro 网关地址与裁判模型均由平台**每次请求**内下发。集群节点必须能出网访问各 AgentPro 网关与裁判模型；平台后端必须能访问 Service 的 `8090`。

---

# 部署篇

## 1. 前置条件

| 项 | 要求 | 检查命令 |
| --- | --- | --- |
| 构建机 | arm64（Apple Silicon / arm 服务器），Docker ≥ 20.10 | `uname -m` → `arm64`；`docker version` |
| K8s 集群 | 节点为 **linux/arm64**；1.24+ | `kubectl get nodes -o wide` 看 ARCH 列 |
| 镜像仓库 | `dockerhub.grgbanking.com:5000`，节点可拉取 | `curl -sk https://dockerhub.grgbanking.com:5000/v2/` |
| kubectl | 与集群版本匹配 | `kubectl version --short` |
| 网络 | 节点 → AgentPro 网关、裁判模型可达 | 起一个 `curlimages/curl` arm64 Pod 测试 |

> 在 amd64 机器上构建 arm64 镜像需要 `docker buildx` + QEMU；**优先直接在 arm64 机器上构建**，无需模拟层。
>
> 基础镜像 `python:3.12-slim-bookworm` 来自 Docker Hub。公司网络若无法直连 `registry-1.docker.io`，先经国内镜像源拉取并改回原 tag，再执行 build（本次实机验证可用）：
>
> ```bash
> docker pull docker.m.daocloud.io/library/python:3.12-slim-bookworm
> docker tag docker.m.daocloud.io/library/python:3.12-slim-bookworm python:3.12-slim-bookworm
> ```

## 2. 构建镜像

镜像标签规范：`dockerhub.grgbanking.com:5000/agent-evaluation:<语义版本>`，当前项目版本 `0.1.1`（见 `pyproject.toml`）。

```bash
cd agent-evaluation

# arm64 构建（arm64 构建机上直接 build 即可，--platform 显式声明更稳）
docker build --platform linux/arm64 \
  -t dockerhub.grgbanking.com:5000/agent-evaluation:v0.1.1 \
  -t dockerhub.grgbanking.com:5000/agent-evaluation:latest .

# 验证镜像架构与入口
docker image inspect dockerhub.grgbanking.com:5000/agent-evaluation:v0.1.1 \
  --format '{{.Os}}/{{.Architecture}} {{.Config.User}} {{.Config.Cmd}}'
# 期望输出：linux/arm64 appuser [agent-evaluation]（appuser 为 uid 10001 的非 root 用户）

# 本机快速冒烟（可选）
docker run --rm -p 8090:8090 dockerhub.grgbanking.com:5000/agent-evaluation:v0.1.1 &
sleep 3 && curl -s http://127.0.0.1:8090/health   # {"status":"ok"}
docker kill $!
```

如需同时支持 amd64（混合集群），用 buildx 多架构推送（不能 `--load` 本地，只能直接 `--push`）：

```bash
docker buildx build --platform linux/arm64,linux/amd64 \
  -t dockerhub.grgbanking.com:5000/agent-evaluation:v0.1.1 --push .
```

## 3. 推送镜像

```bash
# dockerhub.grgbanking.com:5000 为 HTTPS（GlobalSign 签发 *.grgbanking.com 证书），
# Docker 无需 insecure-registries 配置；实测支持匿名推送，未启用认证时跳过 login。
docker login dockerhub.grgbanking.com:5000    # 仅当仓库要求认证时执行
docker push dockerhub.grgbanking.com:5000/agent-evaluation:v0.1.1
docker push dockerhub.grgbanking.com:5000/agent-evaluation:latest

# 验证
curl -sk https://dockerhub.grgbanking.com:5000/v2/agent-evaluation/tags/list
# {"name":"agent-evaluation","tags":["v0.1.1","latest"]}
```

仓库若要求认证，需在集群里配置 `imagePullSecrets`（并补充到 `k8s/agent-evaluation.yaml` 的 `spec.template.spec` 下）：

```bash
kubectl create secret docker-registry agent-evaluation-pull \
  --docker-server=dockerhub.grgbanking.com:5000 --docker-username=<u> --docker-password=<p> \
  -n <namespace>
```

## 4. 部署到集群

### 4.1 修改清单

清单 `k8s/agent-evaluation.yaml` 已指向 `dockerhub.grgbanking.com:5000/agent-evaluation:v0.1.1`，无需改镜像地址；按需调整：

1. `replicas`（默认 2）、资源限额（默认 512Mi 内存上限）；
2. 需要覆盖超时/过滤工具等配置时，在 `env: []` 里补条目（变量表见 §14 环境变量参考）；
3. 升级版本时改镜像 tag，例如 `v0.2.0`。

### 4.2 应用并验证

```bash
kubectl apply -f k8s/agent-evaluation.yaml

# 等待就绪
kubectl rollout status deployment/agent-evaluation

# 检查
kubectl get pods -l app=agent-evaluation -o wide
kubectl get svc agent-evaluation

# 集群内验证
kubectl run curl-test --rm -it --image=curlimages/curl:latest --restart=Never -- \
  curl -s http://agent-evaluation.<namespace>.svc:8090/health
# {"status":"ok"}
```

### 4.3 对外暴露

平台后端在集群外时，按平台规范选择（以下任一）：

```bash
# Ingress（注意：单次评估最长约 240s+，必须调大网关/Ingress 的 proxy_read_timeout）
kubectl apply -f - <<'EOF'
apiVersion: networking.k8s.io/v1
kind: Ingress
metadata:
  name: agent-evaluation
  annotations:
    nginx.ingress.kubernetes.io/proxy-read-timeout: "600"
spec:
  rules:
    - host: agent-evaluation.example.com
      http:
        paths:
          - path: /
            pathType: Prefix
            backend:
              service:
                name: agent-evaluation
                port: { number: 8090 }
EOF

# 或 LoadBalancer / NodePort
kubectl patch svc agent-evaluation -p '{"spec":{"type":"LoadBalancer"}}'
```

## 5. 部署后验证（对接平台前必做）

```bash
# 1. 健康与就绪
curl -s http://<service>/health   # {"status":"ok"}     进程活着
curl -s http://<service>/ready    # {"status":"ready"}  环境变量合法

# 2. 一次真实评估（422 说明契约通、请求缺字段，属预期）
curl -s -X POST http://<service>/v1/evaluations \
  -H 'content-type: application/json' \
  -d '{"assistant_id":"x"}'
# 期望 HTTP 422，返回 FastAPI {"detail":[...]}

# 3. 全链路冒烟：按接口文档 §3.1 构造完整请求，
#    确认返回 8 字段 PlatformResult 且 conclusion 为
#    「完全符合预期 / 部分符合预期 / 不符合预期 / 执行失败」之一。
```

## 6. 常见部署问题

| 现象 | 原因 | 处理 |
| --- | --- | --- |
| Pod `CrashLoopBackOff`，日志 `exec format error` | 用了 amd64 镜像跑在 arm64 节点 | 用 `--platform linux/arm64` 重建镜像（见 §2） |
| Pod `ImagePullBackOff` | 仓库地址/凭证错误、镜像未推送 | `kubectl describe pod` 看具体报错；确认 §3 的 push 与 pullSecret |
| Pod 起来但 `/ready` 503 | 环境变量非法（如 `AGENTPRO_HEADERS` 不是 JSON 对象、`PORT` 非数字） | `kubectl logs` 里有具体变量名，修正 Deployment 的 `env` |
| 平台调用 404 / 连接拒绝 | Service 未暴露到集群外，或平台走了代理 | 检查 §4.3；内网地址需给平台配置 `no_proxy` |
| 平台调用 504 / 超时断开 | Ingress/网关超时小于单次评估时长 | 调大 `proxy_read_timeout`；平台侧 HTTP 超时设 `> 240s` |
| 只填 `expected_answer` 的用例也报缺裁判模型 | 请求必填 `judge_model`（契约如此） | 平台无论如何都要下发裁判模型配置 |

---

# 运维篇

## 7. 服务特性（运维心智模型）

- **无状态、不落库**：重启即恢复；AgentPro 地址与裁判模型由平台**每次请求内下发**，本服务不保存任何凭证/连接。
- **单用例同步接口**：`POST /v1/evaluations` 一条用例一次调用，耗时 ≈ AgentPro 执行（≤180s）+ 裁判打分（≤60s）+ 余量，**按 240s+ 规划所有超时**。
- **业务失败也返回 200**：执行失败/裁判失败统称 `执行失败`，靠响应里的 `error` 与日志排查，不等于服务故障。
- 容器以非 root（uid 10001）、只读根文件系统运行，无任意代码执行入口，安全面小。

## 8. 健康检查与监控

| 端点 | 语义 | 用途 |
| --- | --- | --- |
| `/health` | 进程活着 | livenessProbe、存活告警 |
| `/ready` | 进程活着**且**环境变量合法 | readinessProbe；503 = 配置坏了，进程其实还活着 |

接入建议：

- **就绪率告警**：`kube_deployment_status_replicas_ready < 期望副本` 持续 2 分钟 → 告警（通常是配置错误或镜像问题）。
- **重启告警**：`kube_pod_container_status_restarts_total` 增长 → OOM 或探针失败。
- **可用性拨测**：每分钟 `GET /ready`，连续 3 次失败告警。注意：`/health`、`/ready` **只代表进程本身**，不要当作 AgentPro/裁判模型的可用性探针。
- 暂无 Prometheus 指标端点；吞吐与结论分布从日志统计（见 §9）。

## 9. 日志

```bash
kubectl logs -l app=agent-evaluation --tail=200 -f          # 实时跟踪
kubectl logs -l app=agent-evaluation --since=1h | grep conclusion   # 按结论过滤
kubectl logs -l app=agent-evaluation --since=1h | grep -E "执行失败|scoring_failed|execution_failed|blocked|timeout"  # 失败面
```

每条评估完成打印一行结构化日志，关键字段：

```
INFO assistant <assistant_id> conclusion <结论> error_code <内部错误码>
```

- `conclusion`：`完全符合预期 / 部分符合预期 / 不符合预期 / 执行失败`。命中统计口径：前两者计为命中，`不符合预期` 不计入命中，`执行失败` 结合 `error` 单独归类。
- `error_code`（仅失败时）：`execution_failed` / `execution_timeout` / `cancelled` / `blocked_approval` / `blocked_clarification` / `scoring_failed`。

日志量评估：每用例约 1–3 行，无大响应体落日志，可按平台评估集规模估算采集成本。

## 10. 扩缩容

```bash
kubectl scale deployment/agent-evaluation --replicas=4
```

容量估算：单实例 uvicorn 单进程、并发受 `AGENTPRO_TIMEOUT_SECONDS + JUDGE_TIMEOUT_SECONDS` 内的连接占用影响（每请求 1 条 AgentPro SSE 长连接 + 1 条裁判短连接）。**每副本建议按 5–10 个并发长评估估**；平台并发量 ÷ 8 ≈ 副本数，再留 1.5 倍余量。

HPA（CPU 意义不大，按平台排期手工扩容为主；若评估任务有明显波峰可按 CPU 加 HPA）：

```bash
kubectl autoscale deployment/agent-evaluation --min=2 --max=8 --cpu-percent=60
```

服务无粘性、无状态，`replicas` 可任意水平扩；缩容直接减副本即可，正在执行的评估会随 Pod 终止而失败（平台重发即可）。

## 11. 升级与回滚

镜像 tag 与项目版本对齐（如 `v0.1.1`），**禁止复用旧 tag**。

```bash
# 升级：改 k8s/agent-evaluation.yaml 中镜像 tag（或直接 set）
kubectl set image deployment/agent-evaluation \
  agent-evaluation=dockerhub.grgbanking.com:5000/agent-evaluation:v0.2.0
kubectl rollout status deployment/agent-evaluation

# 回滚
kubectl rollout history deployment/agent-evaluation
kubectl rollout undo deployment/agent-evaluation            # 回上一版
kubectl rollout undo deployment/agent-evaluation --to-revision=3
```

回滚不影响进行中的请求（滚动替换），失败仅体现为该用例 `执行失败`，平台侧重试即可。升级后验证：`/ready` 200 + 一次冒烟评估。

## 12. 超时与资源调优

| 参数 | 默认 | 建议 |
| --- | --- | --- |
| `AGENTPRO_TIMEOUT_SECONDS` | 180 | 被评 Agent 普遍慢时调大，同时**同步调大**平台侧超时与网关 `proxy_read_timeout` |
| `JUDGE_TIMEOUT_SECONDS` | 60 | 裁判模型慢（大提示词）时调大 |
| 内存 limit | 512Mi | 常规用例足够；若见 OOMKill（`reason: OOMKilled`）先加倍观察 |
| CPU | 100m 起 | 瓶颈在网络 IO，不在 CPU，一般无需动 |

注意：环境变量在**进程启动时**读取一次，改了 `env` 必须 `kubectl rollout restart` 才生效（readinessProbe 的 `/ready` 会校验合法性，改错会立刻 503，不会带病上线）。

## 13. 故障排查速查

| 现象 | 第一步排查 | 处理 |
| --- | --- | --- |
| Pod 反复重启 | `kubectl describe pod` 看 `Last State`（OOMKilled？探针失败？） | OOM → 调大内存；探针失败 → `kubectl logs` 看启动错误 |
| `/ready` 503 但 `/health` 200 | `kubectl logs` 有「缺少环境变量」或「必须是 JSON 对象」 | 修正 Deployment `env` 后 `rollout restart` |
| 大量 `执行失败` + `error=All connection attempts failed` | 节点到 AgentPro 网络不通（常见：节点代理劫持内网地址） | 修节点 `no_proxy`；这是**上游问题，不要重启服务** |
| 大量 `执行失败` + `error=裁判模型 HTTP 401/429` | 平台下发的裁判密钥/配额问题 | 通知平台检查密钥与配额，不要反复重试 |
| `执行失败` + error 含「人工审批」「补全信息」 | 用例/被评 assistant 配置问题 | 换用例或调整 assistant，非服务故障 |
| 单条用例 >180s 被判 `execution_timeout` | 被评 Agent 确实慢 | 调大 `AGENTPRO_TIMEOUT_SECONDS` 并同步平台超时 |
| `exec format error` | 集群里混入了 amd64 镜像/节点 | 确认节点 ARCH 与镜像平台（见 §2） |
| Ingress 504 但服务正常 | 网关超时 < 评估时长 | `proxy-read-timeout` 调到 600s |

## 14. 环境变量参考

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `PORT` | 8090 | 监听端口；一般不动，改 Service/Ingress 即可 |
| `HOST` | 0.0.0.0 | 监听地址，容器内保持默认 |
| `AGENTPRO_TIMEOUT_SECONDS` | 180 | 单次执行上限 |
| `JUDGE_TIMEOUT_SECONDS` | 60 | 裁判模型调用上限 |
| `AGENTPRO_CLEANUP_THREADS` | true | 评估后是否清理 AgentPro 线程，保持 true |
| `AGENTPRO_HEADERS` | 空 | 附加请求头（JSON 对象）；含凭证时建议走 Secret |
| `AGENTPRO_AUTHORIZATION` | 空 | 自动转成 `Authorization: Bearer ...`；同上走 Secret |
| `AGENT_EVALUATION_IGNORE_TOOLS` | `write_todos,task` | 计分前过滤的内部工具，逗号分隔 |

以上变量均来自 `src/agent_evaluation/settings.py`，启动时一次性读取；无数据库、无配置文件、无卷依赖。

## 15. 应急预案

| 场景 | 动作 |
| --- | --- |
| 新版本异常 | `kubectl rollout undo deployment/agent-evaluation`（1 分钟内完成） |
| 配置改错导致全量 503 | `kubectl rollout undo` 回滚到上一个 env 正确的 revision |
| 流量高峰堆积 | 先扩容 `--replicas`，同时让平台侧降低评估并发 |
| 单节点故障 | K8s 自动漂移；确认副本数与 PDB（可按需给 Deployment 加 `podDisruptionBudget: minAvailable: 1`） |
| 怀疑镜像被污染 | 直接回滚到上一个版本 tag；本服务无状态，重建 Pod 无数据风险 |
