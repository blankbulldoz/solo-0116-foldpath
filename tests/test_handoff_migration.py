"""交接格式迁移验收：双格式同切面、篡改拒收、在线缩容与 500ms 预算。

可独立运行，无需 pytest：
    python3 tests/test_handoff_migration.py
覆盖：
  1. 至少 2048 条保留记录，两版交接件来自同一冻结切面，逐项核对范围、序号和多字节文件名；
  2. 同一原进程 120 次真实写移、在线缩短保留，普通分页与在途读取持续交付；
  3. 已取得的两版交接件在缩容淘汰后仍各自可验证、可重读，原版接收机按原约定处理；
  4. 离线校验入口区分“来源格式未知”和“已知格式内容坏了”；等长改名的新版交接件必须拒收；
  5. 相同负载下，新版交接件从发起请求到离线校验完成不超过 500 毫秒。
"""
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
import json
import subprocess
import sys
import tempfile
import time
from urllib.request import urlopen

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from examples.produce import whirl
from examples.read_handoff import read as read_v1
from examples.session import Session
from examples.migration import split_bundle
from foldpath import handoff
from foldpath.verify import HandoffCorrupt, HandoffUnknown, verify

RETAINED_TARGET = 2200          # > 2048 条保留记录
RETENTION_SHRUNK = 2048         # 在线缩短后的保留条数
WRITE_MOVES = 120               # 原进程写移次数
PERF_BUDGET_MS = 500.0


def fetch(session, query=''):
    with urlopen(session.url + '/v1/handoff' + query, timeout=5) as response:
        return response.read(), response.headers


def assert_raises(exc_type, fn):
    try:
        fn()
    except exc_type:
        return
    raise AssertionError(f'应抛出 {exc_type.__name__}，但未抛出')


def main():
    report = {}
    with Session() as session, tempfile.TemporaryDirectory(prefix='foldpath-accept-') as vault:
        vault = Path(vault)

        # ---- 阶段 A：建立超过 2048 条的保留区间，含多字节文件名 ----------------
        session.publish(retention=2560)
        multibyte = {f'折径-接件 甲-{i:05d}.log' for i in range(0, RETAINED_TARGET, 7)}
        for i in range(RETAINED_TARGET):
            name = f'折径-接件 甲-{i:05d}.log' if i % 7 == 0 else f'plain-{i:05d}.log'
            session.write('reserve', name)
        desk = session.wait(lambda: d if (d := session.desk())['head'] == RETAINED_TARGET else None)
        retained = desk['head'] - desk['first'] + 1
        assert retained >= 2048, retained
        report['retained_records'] = retained
        report['multibyte_names'] = len(multibyte)

        v1_raw, v1_headers = fetch(session)
        v2_raw, v2_headers = fetch(session, '?format=2')
        bundle_raw, bundle_headers = fetch(session, '?format=both')
        parts, bundle_cut = split_bundle(bundle_raw, bundle_headers)

        # ---- 两版各自离线可验证、可重读，逐项核对范围/序号/多字节文件名 --------
        version, v1_header, v1_records = verify(v1_raw)
        assert version == handoff.V1
        v2_version, v2_header, v2_records = verify(v2_raw)
        assert v2_version == handoff.V2 and v2_header['count'] == RETAINED_TARGET
        legacy_header, legacy_records = read_v1(BytesIO(v1_raw))  # 原版接收机原约定
        assert legacy_header['format'] == handoff.V1
        assert [r['sequence'] for r in v1_records] == list(range(1, RETAINED_TARGET + 1))
        assert [r['sequence'] for r in v2_records] == list(range(1, RETAINED_TARGET + 1))
        assert v1_records == v2_records == legacy_records
        assert v1_header['first'] == v2_header['first'] == 1
        assert v1_header['head'] == v2_header['head'] == RETAINED_TARGET
        assert all(r['change']['after']['name'].startswith(('折径-', 'plain-')) for r in v2_records)
        assert '折径'.encode('utf-8') in v2_raw                      # v2 多字节原样
        assert '折径'.encode('utf-8') not in v1_raw and b'\\u6298' in v1_raw  # v1 维持转义
        cuts = {v1_headers['X-Foldpath-Cut'], v2_headers['X-Foldpath-Cut'], bundle_cut}
        assert cuts == {v2_header['root']}, '两版未取自同一冻结切面'
        assert verify(parts[handoff.V1])[2] == verify(parts[handoff.V2])[2]
        assert parts[handoff.V1] == v1_raw
        (vault / 'checkpoint-v1.jsonl').write_bytes(v1_raw)
        (vault / 'checkpoint-v2.jsonl').write_bytes(v2_raw)
        report['frozen_cut'] = v2_header['root']
        report['v2_size_bytes'] = len(v2_raw)

        # ---- 篡改矩阵：未知来源 vs 已知格式损坏；等长改名必须拒收 --------------
        lines = v2_raw.splitlines(keepends=True)
        equal_rename = v2_raw.replace('折径-接件 甲-00007.log'.encode('utf-8'),
                                      '折径-接件 乙-00007.log'.encode('utf-8'), 1)
        assert len(equal_rename) == len(v2_raw), '改名样本必须长度相同、序号仍连续'
        swapped = b''.join([lines[0], lines[2], lines[1], *lines[3:]])
        missing_middle = b''.join([lines[0], *lines[1:100], *lines[101:]])
        truncated = v2_raw[:-2]
        header_changed = lines[0].replace(f'"head":{RETAINED_TARGET}'.encode(),
                                          f'"head":{RETAINED_TARGET + 1}'.encode()) + b''.join(lines[1:])
        for label, damaged in (('等长改名', equal_rename), ('换序', swapped),
                               ('缺件', missing_middle), ('截断', truncated),
                               ('头部被改', header_changed)):
            assert_raises(HandoffCorrupt, lambda d=damaged: verify(d))
        assert_raises(HandoffUnknown, lambda: verify(b''))
        assert_raises(HandoffUnknown, lambda: verify(b'not json at all\n'))
        unknown = lines[0].replace(handoff.V2.encode(), b'foldpath-lines/9') + b''.join(lines[1:])
        assert_raises(HandoffUnknown, lambda: verify(unknown))
        report['tamper_cases_rejected'] = 8

        # ---- 性能：请求到离线校验完成，5 次取最差值 ---------------------------
        timings = []
        for _ in range(5):
            start = time.monotonic()
            raw, _ = fetch(session, '?format=2')
            verify(raw)
            timings.append((time.monotonic() - start) * 1000)
        report['verify_ms'] = {'max': round(max(timings), 2), 'avg': round(sum(timings) / len(timings), 2)}
        assert max(timings) < PERF_BUDGET_MS, timings

        # ---- 阶段 B：120 次真实写移，在线缩短保留，分页与在途读取并行 ----------
        start_head = session.desk()['head']
        with ThreadPoolExecutor(max_workers=3) as pool:
            in_flight = pool.submit(session.get, f'/v1/feed?after={start_head}&wait=2')
            writer = pool.submit(whirl, session.base, WRITE_MOVES, 0.002, '写移')
            session.wait(lambda: session.desk()['head'] >= start_head + 40)
            shrunk = session.publish(retention=RETENTION_SHRUNK)      # 在线缩短保留
            assert shrunk['policy']['retention'] == RETENTION_SHRUNK
            live = session.desk()
            assert live['head'] - live['first'] + 1 <= RETENTION_SHRUNK  # 缩容即时生效
            writer.result()
            delivered = in_flight.result()
        assert delivered['records'], '在途读取未继续交付'
        session.wait(lambda: session.desk()['head'] == start_head + WRITE_MOVES * 2)
        report['write_moves'] = WRITE_MOVES
        report['inflight_records'] = len(delivered['records'])

        # 普通分页持续交付：按 512 条分页读完整段在线保留区间，序号必须连续。
        desk = session.desk()
        pages, cursor = [], desk['first'] - 1
        while True:
            page = session.get(f'/v1/feed?after={cursor}&instance={desk["instance"]}&limit=512')
            pages.extend(page['records'])
            cursor = page['next']
            if cursor >= desk['head']:
                break
        assert [r['sequence'] for r in pages] == list(range(desk['first'], desk['head'] + 1))
        report['paged_records'] = len(pages)
        stale = session.get(f'/v1/feed?after=0&instance={desk["instance"]}', status=410)
        assert stale['first'] == desk['first']

        # ---- 冻结切面不受后续淘汰影响：两版仍可验证、重读，范围仍是旧区间 ------
        saved_v1 = (vault / 'checkpoint-v1.jsonl').read_bytes()
        saved_v2 = (vault / 'checkpoint-v2.jsonl').read_bytes()
        _, old_v1_header, old_v1_records = verify(saved_v1)
        _, old_v2_header, old_v2_records = verify(saved_v2)
        assert (old_v1_header['first'], old_v1_header['head']) == (1, RETAINED_TARGET)
        assert (old_v2_header['first'], old_v2_header['head']) == (1, RETAINED_TARGET)
        assert len(old_v1_records) == len(old_v2_records) == RETAINED_TARGET
        assert read_v1(BytesIO(saved_v1))[0]['format'] == handoff.V1
        assert session.desk()['first'] > 1, '在线保留应已发生淘汰'
        report['live_interval_after_eviction'] = [desk['first'], session.desk()['head']]

        # ---- 命令行离线入口：退出码 0/2/3 三类处置 ----------------------------
        good = subprocess.run([sys.executable, '-m', 'foldpath.verify', str(vault / 'checkpoint-v2.jsonl')],
                              capture_output=True, text=True, cwd=Path(__file__).resolve().parent.parent)
        assert good.returncode == 0, good.stderr
        (vault / 'corrupt.jsonl').write_bytes(equal_rename)
        bad = subprocess.run([sys.executable, '-m', 'foldpath.verify', str(vault / 'corrupt.jsonl')],
                             capture_output=True, text=True, cwd=Path(__file__).resolve().parent.parent)
        assert bad.returncode == 3 and json.loads(bad.stdout)['verdict'] == 'corrupt'
        (vault / 'unknown.jsonl').write_bytes(b'handed off by something else\n')
        mystery = subprocess.run([sys.executable, '-m', 'foldpath.verify', str(vault / 'unknown.jsonl')],
                                 capture_output=True, text=True, cwd=Path(__file__).resolve().parent.parent)
        assert mystery.returncode == 2 and json.loads(mystery.stdout)['verdict'] == 'unknown_format'
        report['cli_exit_codes'] = {'ok': good.returncode, 'corrupt': bad.returncode,
                                    'unknown': mystery.returncode}

    print(json.dumps({'verdict': 'accepted', **report}, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
