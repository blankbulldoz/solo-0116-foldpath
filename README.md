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
| GET | `/v1/handoff` | 当前保留区间的 JSON Lines 交接件，默认 `foldpath-lines/1`；`format=2` 取带散列链的新版，`format=both` 取同一冻结切面的 multipart 双格式包 |
| GET | `/v1/policies` | 当前策略和保留的历史策略 |
| POST | `/v1/policies` | `expected` 当前代次与 `policy`，后者含 `pair_ms`、`retention`、`hide_dot` |
| POST | `/v1/restore` | `expected` 当前代次与 `revision` 历史代次 |
| POST | `/v1/reattach` | `root` 逻辑名与 `coverage` 当前覆盖号 |

`pair_ms` 20–2000 毫秒，`retention` 16–8192 条，`hide_dot` 为布尔值。`limit` 1–512，`wait` 0–2 秒。空页会带头部位置。过期页返回 410 与保留线，不能解释为尚无更新。外实例或超前位置返回 409。事件的 `sequence` 表示提交可见顺序，等待中的较早移动允许在较新的普通事件之后交付。普通端点对应逻辑名、覆盖号和原始名字。`coverage_lost`、`coverage_opened` 与 `capture_gap` 单独解释，详见规格。

下载的交接件可用 `python3 -m examples.read_handoff < foldpath-handoff.jsonl` 复核格式和位置连续性。

## 双格式交接迁移

过渡期内同一服务同时服务两批离线机器：`/v1/handoff` 默认仍返回 `foldpath-lines/1`（ASCII 转义、字节约定与旧版完全一致），旧接收机无需改动；`?format=2` 返回 `foldpath-lines/2`，多字节文件名按原始 UTF-8 落盘，并带 SHA-256 散列链——每条记录的摘要绑定上一条摘要、自身序号和规范化负载，头部摘要再绑定区间元数据（实例、首尾序号、发布代次、条数）与链根。内容被改、记录被换序、条目缺失或头部被换都会离线拒收。`?format=both` 从同一次冻结捕获产生 `multipart/mixed` 包，两个部件与每次响应的 `X-Foldpath-Cut` 头给出同一链根，可证明两版取自同一切面。

新版离线校验入口：

```sh
python3 -m foldpath.verify 交接件.jsonl     # 或从标准输入读取
```

退出码分三类：`0` 校验通过并打印区间摘要；`2` 来源格式未知（空件、首行不是 JSON、`format` 不可识别），应按未知来源隔离而不是按损坏处理；`3` 来源是已知的 foldpath 格式但内容坏了（序号不连续、换序、摘要不符、截断、条数与头部不符），必须拒收。一份长度相同、序号仍连续但文件名被改过的交接件会因摘要不符在 `3` 下拒收。校验只依赖标准库，可在离线机器上直接运行。迁移演练见 `python -m examples.workflows migration`（含 `--contrast` 对照工况），完整验收（2048 条以上保留、120 次写移中在线缩容、篡改矩阵与 500 毫秒预算）见 `python3 tests/test_handoff_migration.py`。

## Linux 工作流演练

```sh
docker run --rm foldpath-local python -m examples.workflows
```

也可分别运行 `move`、`half`、`hidden`、`feed`、`publish`、`restore`、`reattach`、`handoff`、`observe` 或 `web`。末尾加 `--contrast` 运行同一入口的边界工况。程序创建隔离临时目录，并通过真实 HTTP 读取和施加变更。自动测试套件当前留待后续。
