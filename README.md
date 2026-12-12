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
| GET | `/v1/settlement?revision=2` | 旧代收尾结论：是否结清、`through` 收尾位置、剩余半边和旧版是否仍可读；省略 `revision` 时汇总全部退场代次 |
| POST | `/v1/settlement` | `revision` 退场代次与 `wait` 秒数（0–2），等待该代收尾后返回同一结论 |
| GET | `/v1/handoff` | 当前保留区间的 JSON Lines 文件 |
| GET | `/v1/policies` | 当前策略和保留的历史策略 |
| POST | `/v1/policies` | `expected` 当前代次与 `policy`，后者含 `pair_ms`、`retention`、`hide_dot` |
| POST | `/v1/restore` | `expected` 当前代次与 `revision` 历史代次 |
| POST | `/v1/reattach` | `root` 逻辑名与 `coverage` 当前覆盖号 |

`pair_ms` 20–2000 毫秒，`retention` 16–8192 条，`hide_dot` 为布尔值。`limit` 1–512，`wait` 0–2 秒。空页会带头部位置。过期页返回 410 与保留线，不能解释为尚无更新。外实例或超前位置返回 409。事件的 `sequence` 表示提交可见顺序，等待中的较早移动允许在较新的普通事件之后交付。普通端点对应逻辑名、覆盖号和原始名字。`coverage_lost`、`coverage_opened` 与 `capture_gap` 单独解释，详见规格。

发布或复原返回的 `settling` 是刚刚退场代次的收尾视图。新代次生效只说明后续摄取已换条件，旧代次可能还有待定半边；`settled` 为真时 `through` 是看全旧版必须读到的位置，`from` 是该代第一条记录的位置，接收方从 `from` 读到 `through` 才算看全。`readable` 为假表示这一整段已被保留缩容淘汰，收尾虽已发生但旧版无法再读全；两者须分开判断。

下载的交接件可用 `python3 -m examples.read_handoff < foldpath-handoff.jsonl` 复核格式和位置连续性。

## Linux 工作流演练

```sh
docker run --rm foldpath-local python -m examples.workflows
```

也可分别运行 `move`、`half`、`hidden`、`feed`、`publish`、`restore`、`reattach`、`handoff`、`settle`、`observe` 或 `web`。末尾加 `--contrast` 运行同一入口的边界工况。`settle` 在 450 毫秒等待窗中压入一条单边，在线缩到 20 毫秒后交付新代记录，再核对旧边到期后收尾位置、200 毫秒内可查、早期配对与保留淘汰；对照工况用同一配对与收尾类复现“另一端在旧截止前到达”。程序创建隔离临时目录，并通过真实 HTTP 读取和施加变更。自动测试套件当前留待后续。
