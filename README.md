# 折径 · Foldpath

折径把 Linux 上的目录近端变更交付给 HTTP 接收方，并提供原进程值班工作面。需要 Linux 和 Python 3.11 或更新版本。演示使用合成文件，服务仅供可信本地操作者使用。

```sh
docker build -t foldpath-local .
docker run --rm -p 127.0.0.1:8765:8765 foldpath-local
```

浏览器访问 `http://127.0.0.1:8765`。容器启动时创建 `intake`、`press`、`reserve` 和未监听的 `transit` 目录。需要观看持续流量时，可开另一终端对服务容器运行 `docker exec <容器> python -m examples.produce /demo --count 400 --pace 0.004`。已有 Linux 环境也可用 `python3 -m foldpath --demo /tmp/foldpath-demo` 本机启动。显式配置使用 `--root intake=/绝对路径`，可重复给出，范围限目录直接子级。

## 接收与处置

| 方法 | 路径 | 返回或提交内容 |
|---|---|---|
| GET | `/v1/desk` | 目录身份、覆盖号、进程身份、策略与运行计数 |
| GET | `/v1/feed?after=0&limit=100&wait=0` | 事件、保留起点、当前头部和下一游标；后续读取可传 `instance` |
| GET | `/v1/stream?after=0&instance=…&heartbeat=15` | 单连接持续接收，按行推送 NDJSON 帧，断线凭确认位置续读 |
| GET | `/v1/handoff` | 当前保留区间的 JSON Lines 文件 |
| GET | `/v1/policies` | 当前策略和保留的历史策略 |
| POST | `/v1/policies` | `expected` 当前代次与 `policy`，后者含 `pair_ms`、`retention`、`hide_dot` |
| POST | `/v1/restore` | `expected` 当前代次与 `revision` 历史代次 |
| POST | `/v1/reattach` | `root` 逻辑名与 `coverage` 当前覆盖号 |

`pair_ms` 20–2000 毫秒，`retention` 16–8192 条，`hide_dot` 为布尔值。`limit` 1–512，`wait` 0–2 秒。空页会带头部位置。过期页返回 410 与保留线，不能解释为尚无更新。外实例或超前位置返回 409。事件的 `sequence` 表示提交可见顺序，等待中的较早移动允许在较新的普通事件之后交付。普通端点对应逻辑名、覆盖号和原始名字。`coverage_lost`、`coverage_opened` 与 `capture_gap` 单独解释，详见规格。

## 持续接收与断线续读

`/v1/stream` 在一条 HTTP 连接上持续交付后续记录，响应为 `application/x-ndjson`，每行一帧：

- `{"type":"records", ..., "records":[...]}`：一批按 `sequence` 提交顺序排列的记录，帧内同时带 `instance`、`first`、`head`。
- `{"type":"keepalive", ...}`：安静窗口的心跳，`heartbeat` 单位为秒，取 0 关闭，范围 0–120。
- `{"type":"error","status":410, ...}`：连接已建立后确认位置被保留淘汰，帧内给出不可续读的 `first`–`head` 范围且不含记录，连接随即关闭。

确认位置只由接收方保存：完整处理一帧后取该帧末条 `sequence` 作为新位置，已进入客户端缓冲但未处理的字节不算确认。接收方断开后用 `after=<确认位置>&instance=<实例>` 重连，位置仍在保留区间即可无缺号、无重号续上。起始位置在响应头发出前校验，因此建连时的过期返回标准 HTTP 410、外实例或超前返回 409；建连后的失效只能以 `error` 帧显式终结，服务端不会在原连接或重连时悄悄跳到新位置。慢接收方停读不影响其他持续连接、`/v1/feed` 分页读取与值守台进程身份。

下载的交接件可用 `python3 -m examples.read_handoff < foldpath-handoff.jsonl` 复核格式和位置连续性。

## Linux 工作流演练

```sh
docker run --rm foldpath-local python -m examples.workflows
```

也可分别运行 `move`、`half`、`hidden`、`feed`、`stream`、`publish`、`restore`、`reattach`、`handoff`、`observe` 或 `web`。末尾加 `--contrast` 运行同一入口的边界工况。程序创建隔离临时目录，并通过真实 HTTP 读取和施加变更。自动测试套件当前留待后续。其中 `stream` 演练两个接收方从同一位置开始：快端保持单连接按序拿全，慢端读几条后凭确认位置断开重连；`--contrast` 下保留窗把确认位置挤出，重连被明确拒绝为 410 并给出不可续读范围。
