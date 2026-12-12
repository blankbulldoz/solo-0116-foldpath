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
| POST | `/v1/reattach` | `root` 逻辑名与 `coverage` 当前覆盖号；成功回执随附交接凭证 |
| GET | `/v1/voucher?token=…` | 按凭证标识在同一进程复核一次目录交接 |

`pair_ms` 20–2000 毫秒，`retention` 16–8192 条，`hide_dot` 为布尔值。`limit` 1–512，`wait` 0–2 秒。空页会带头部位置。过期页返回 410 与保留线，不能解释为尚无更新。外实例或超前位置返回 409。事件的 `sequence` 表示提交可见顺序，等待中的较早移动允许在较新的普通事件之后交付。普通端点对应逻辑名、覆盖号和原始名字。`coverage_lost`、`coverage_opened` 与 `capture_gap` 单独解释，详见规格。

下载的交接件可用 `python3 -m examples.read_handoff < foldpath-handoff.jsonl` 复核格式和位置连续性。

## Linux 工作流演练

```sh
docker run --rm foldpath-local python -m examples.workflows
```

也可分别运行 `move`、`half`、`hidden`、`feed`、`publish`、`restore`、`reattach`、`voucher`、`handoff`、`observe` 或 `web`。末尾加 `--contrast` 运行同一入口的边界工况。程序创建隔离临时目录，并通过真实 HTTP 读取和施加变更。自动测试套件当前留待后续。

## 重接交接凭证

重接成功时，`/v1/reattach` 回执随附一份可留存的交接凭证 `voucher`，并可凭 `token` 随时经 `GET /v1/voucher` 在同一进程复核。凭证固定记录旧覆盖结束位置（`lost_sequence`）与新覆盖开始位置（`opened_sequence`）、两端各自的覆盖号与设备/inode 身份，以及二者之间的 `uncovered` 未覆盖区间和 `identity_restored` 判定。即使原目录原样移回，离开期间仍照实记为未覆盖；`identity_restored` 仅表示两端 inode 是否相同，接收方据此区分回来的是原目录还是同名替身。凭证独立于事件保留：把流保留缩到 16 条并挤掉两条覆盖记录后，原凭证仍能核对本次交接；被拒绝的旧覆盖重接请求不会签发新凭证。其他根上的旁路记录照常可读，且不属于该凭证的覆盖范围。
