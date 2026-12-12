"""接收方在并发写删改下在线校准名单，从接续位置追平并核对实查；对照组识别失效校准。"""
import os
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Event

from .produce import whirl

PREFIX = '旁路'
INITIAL = 180
BYPASS = 192
ROUNDS = 24
GHOSTS = 12


def collect(session, stop, records, started):
    after = None
    while True:
        query = '/v1/feed?limit=512&wait=0.5'
        if after is not None:
            query += f'&after={after}'
        page = session.get(query)
        started.set()
        records.extend(page['records'])
        after = page['next']
        if stop() and not page['records'] and page['head'] == after:
            return


def churn(session):
    reserve = session.base / 'reserve'
    for i in range(ROUNDS):
        session.write('reserve', f'新增-{i:02d}')
        (reserve / f'初始-{i:03d}').unlink()
        (reserve / f'初始-{100 + i:03d}').rename(reserve / f'改名-{i:02d}')
        if i < GHOSTS:
            ghost = reserve / f'闪现-{i:02d}'
            ghost.write_bytes(b'foldpath example')
            ghost.unlink()
        time.sleep(.004)


def apply(records, position, coverage, state):
    applied = 0
    for record in records:
        if record['sequence'] <= position:
            continue
        change = record['change']
        assert change['kind'] not in ('coverage_lost', 'coverage_opened', 'capture_gap')
        for edge, add in ((change['before'], False), (change['after'], True)):
            if edge is None or edge['root'] != 'reserve':
                continue
            assert edge['coverage'] == coverage
            if add:
                state.add(edge['name'])
            else:
                state.discard(edge['name'])
        applied += 1
    return applied


def actual_names(base):
    with os.scandir(base / 'reserve') as entries:
        return {entry.name for entry in entries if not entry.is_dir(follow_symlinks=False)}


def calibrate(session, contrast):
    if contrast:
        return invalid(session)
    session.publish(retention=32)
    desk = session.desk()
    for i in range(INITIAL):
        session.write('reserve', f'初始-{i:03d}')
    session.wait(lambda: session.desk()['head'] == INITIAL)
    records, done, started = [], [], Event()
    with ThreadPoolExecutor(max_workers=3) as pool:
        reader = pool.submit(collect, session, lambda: len(done) == 2, records, started)
        if not started.wait(5):
            raise RuntimeError('接收线程未能启动')
        bypass = pool.submit(whirl, session.base, BYPASS, .004, PREFIX)
        churning = pool.submit(churn, session)
        begin = time.monotonic()
        result = session.get('/v1/calibrate?root=reserve')
        elapsed = (time.monotonic() - begin) * 1000
        bypass.result()
        churning.result()
        done.extend(('bypass', 'churn'))
        reader.result()
    assert elapsed < 1000
    assert result['instance'] == desk['instance'] and result['coverage'] == 1
    assert result['first'] - 1 <= result['position'] <= result['head']
    assert result['names'] == sorted(result['names'])
    state = set(result['names'])
    applied = apply(records, result['position'], result['coverage'], state)
    assert state == actual_names(session.base)
    assert not any(name.startswith('闪现') for name in state)
    moves = [item for item in records if item['change']['kind'] == 'move'
             and item['change']['after'] and item['change']['after']['root'] == 'press'
             and item['change']['after']['name'].startswith(PREFIX)]
    writes = [item for item in records if item['change']['kind'] == 'write'
              and item['change']['after']['root'] == 'intake'
              and item['change']['after']['name'].startswith('.' + PREFIX)]
    assert len(moves) == len(writes) == BYPASS
    final = session.desk()
    root_info = next(item for item in final['roots'] if item['name'] == 'reserve')
    assert (result['device'], result['inode']) == (root_info['device'], root_info['inode'])
    assert final['process']['pid'] == desk['process']['pid'] == session.service.pid
    assert final['process']['start_ticks'] == desk['process']['start_ticks']
    assert final['capture']['failure'] is None
    expected_head = INITIAL + BYPASS * 2 + ROUNDS * 3 + GHOSTS * 2
    assert final['head'] == expected_head
    sequences = [item['sequence'] for item in records]
    assert sequences == list(range(INITIAL - 32 + 1, expected_head + 1))
    return {'position': result['position'], 'names_at_scan': len(result['names']),
            'applied': applied, 'final_names': len(state), 'http_ms': round(elapsed, 2),
            'bypass_moves': len(moves), 'bypass_writes': len(writes), 'head': final['head'],
            'records_read': len(records), 'consistent': True, 'ghost_absent': True,
            'same_process': True}


def invalid(session):
    session.publish(retention=32)
    desk = session.desk()
    reserve = session.base / 'reserve'
    for i in range(20):
        session.write('reserve', f'对照-{i:02d}')
    session.wait(lambda: session.desk()['head'] == 20)
    first = session.get('/v1/calibrate?root=reserve')
    assert first['coverage'] == 1 and len(first['names']) == 20
    reserve.rename(session.base / 'reserve-退役')
    reserve.mkdir()
    session.wait(lambda: not any(item['attached'] for item in session.desk()['roots']
                                 if item['name'] == 'reserve'))
    lost = [item for item in session.changes('coverage_lost') if item['change']['root'] == 'reserve']
    assert lost and lost[0]['change']['coverage'] == 1
    detached = session.get('/v1/calibrate?root=reserve', status=409)
    assert detached['root']['attached'] is False
    session.get('/v1/reattach', {'root': 'reserve', 'coverage': 1})
    for i in range(6):
        session.write('reserve', f'重连-{i:02d}')
    second = session.get('/v1/calibrate?root=reserve')
    assert second['coverage'] == 2 and second['inode'] != first['inode']
    assert len(second['names']) == 6
    for i in range(40):
        session.write('intake', f'潮涌-{i:02d}')
    session.wait(lambda: session.desk()['head'] >= second['position'] + 33)
    expired = session.get(f"/v1/feed?after={second['position']}&instance={second['instance']}", status=410)
    assert expired['first'] > second['position'] + 1
    third = session.get('/v1/calibrate?root=reserve')
    assert third['coverage'] == 2 and third['position'] > second['position']
    session.write('reserve', '校准后-甲')
    (reserve / '重连-00').unlink()
    session.wait(lambda: session.desk()['head'] == third['position'] + 2)
    page = session.get(f"/v1/feed?after={third['position']}&instance={third['instance']}")
    state = set(third['names'])
    applied = apply(page['records'], third['position'], third['coverage'], state)
    assert applied == 2
    assert state == actual_names(session.base)
    final = session.desk()
    assert final['process']['pid'] == desk['process']['pid'] == session.service.pid
    assert final['process']['start_ticks'] == desk['process']['start_ticks']
    assert final['capture']['failure'] is None
    return {'detached_http': 409, 'coverage_lost_seen': True, 'recoverage': second['coverage'],
            'inode_changed': True, 'expired_http': 410, 'expired_first': expired['first'],
            'recalibrated_position': third['position'], 'applied_after_recalibrate': applied,
            'final_names': len(state), 'consistent': True, 'same_process': True}
