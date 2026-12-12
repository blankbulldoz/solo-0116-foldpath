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
| GET | `/v1/handoff` | 当前保留区间的 JSON Lines 文件 |
| GET | `/v1/policies` | 当前策略和保留的历史策略 |
| POST | `/v1/policies` | `expected` 当前代次与 `policy`，后者含 `pair_ms`、`retention`、`hide_dot` |
| POST | `/v1/restore` | `expected` 当前代次与 `revision` 历史代次 |
| POST | `/v1/reattach` | `root` 逻辑名与 `coverage` 当前覆盖号 |

`pair_ms` 20–2000 毫秒，`retention` 16–8192 条，`hide_dot` 为布尔值。`limit` 1–512，`wait` 0–2 秒。空页会带头部位置。过期页返回 410 与保留线，不能解释为尚无更新。外实例或超前位置返回 409。事件的 `sequence` 表示提交可见顺序，等待中的较早移动允许在较新的普通事件之后交付。普通端点对应逻辑名、覆盖号和原始名字。`coverage_lost`、`coverage_opened` 与 `capture_gap` 单独解释，详见规格。

下载的交接件可用 `python3 -m examples.read_handoff < foldpath-handoff.jsonl` 复核格式和位置连续性。

## Linux 工作流演练

```sh
docker run --rm foldpath-local python -m examples.workflows
```

也可分别运行 `move`、`half`、`hidden`、`feed`、`publish`、`restore`、`reattach`、`handoff`、`observe` 或 `web`。末尾加 `--contrast` 运行同一入口的边界工况。程序创建隔离临时目录，并通过真实 HTTP 读取和施加变更。自动测试套件当前留待后续。

## 故障换班演练与手册

持续产生文件操作时，“没有新变化”可能是接收方位置过期、某目录实际失联或线上 `hide_dot` 让纯隐藏名静默三类不同现场。以 192 次持续写移为基准，可一键复演这三类、静默与位置过期同时出现的组合现场，以及“HTTP 成功不等于覆盖恢复”的误操作专演：

```sh
python3 -m examples.handover_drill            # 全部五个现场，全 PASS 退出码 0
python3 -m examples.handover_drill stale lost # 指定现场
```

输出为 JSON Lines，每个现场含 60 秒三轴分诊、可交叉核对的证据（HTTP 状态、desk 覆盖、文件系统 dev/inode、/proc 监听数、接收方逐页计数）、下一步动作、处置后可继续的接收方与仍须销账的缺口，并对同一进程持续服务、旁路 192 次移动继续交付给出实测断言。分诊判读、证据清单和红线见 [`docs/换班手册.md`](docs/换班手册.md)。
