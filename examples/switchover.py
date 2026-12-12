"""在线换接演练：原目录、新目录与旁路三处同时写入，核对覆盖边界。"""
from concurrent.futures import ThreadPoolExecutor
import time

from .produce import whirl


def writes_named(session, prefix):
    return [item for item in session.changes('write')
            if item['change']['after']['root'] == 'reserve'
            and item['change']['after']['name'].startswith(prefix)]


def moved_in_named(session, name):
    return next((item for item in session.changes('moved_in')
                 if item['change']['after']['name'] == name), None)


def switch(session, contrast):
    if contrast:
        return rejected(session)
    session.publish(pair_ms=2000)
    desk = session.desk()
    before = next(root for root in desk['roots'] if root['name'] == 'reserve')
    candidate = session.base / 'reserve-next'
    candidate.mkdir()
    session.write('transit', '旧半边')
    session.move('transit', 'reserve', '旧半边')
    session.wait(lambda: session.desk()['capture']['pending'] == 1)
    with ThreadPoolExecutor(max_workers=1) as pool:
        bypass = pool.submit(whirl, session.base, 192, .003, '旁路')
        for i in range(6):
            session.write('reserve', f'原址-前-{i}')
        session.wait(lambda: len(writes_named(session, '原址-前-')) == 6)
        result = session.get('/v1/switch', {'root': 'reserve', 'coverage': before['coverage'],
                                            'path': str(candidate)})
        started = time.monotonic()
        session.write('reserve-next', '新址-首批')
        session.wait(lambda: writes_named(session, '新址-首批'), timeout=.3)
        first_read_ms = (time.monotonic() - started) * 1000
        for i in range(6):
            session.write('reserve', f'原址-后-{i}')
        for i in range(6):
            session.write('reserve-next', f'新址-{i}')
        bypass.result()
    settled = session.wait(lambda: moved_in_named(session, '旧半边'), timeout=5)
    records = session.changes()
    boundary = [item for item in records if item['change']['kind'] == 'coverage_switched']
    assert len(boundary) == 1
    line = boundary[0]['sequence']
    assert boundary[0]['change']['root'] == 'reserve'
    assert boundary[0]['change']['coverage'] == before['coverage'] + 1
    assert settled['sequence'] > line
    assert settled['change']['after'] == {'root': 'reserve', 'coverage': before['coverage'],
                                          'name': '旧半边'}
    names = {edge['name'] for item in records
             for edge in (item['change']['before'], item['change']['after']) if edge}
    assert not any(name.startswith('原址-后-') for name in names)
    later = [item['change']['after'] for item in records
             if item['change']['kind'] == 'write' and item['sequence'] > line
             and item['change']['after']['root'] == 'reserve']
    assert len(later) == 7
    assert all(edge['coverage'] == before['coverage'] + 1 and edge['name'].startswith('新址-')
               for edge in later)
    moves = [item['change'] for item in records if item['change']['kind'] == 'move']
    assert len(moves) == 192
    assert all(change['before']['root'] == 'intake' and change['after']['root'] == 'press'
               and change['before']['coverage'] == 1 and change['after']['coverage'] == 1
               for change in moves)
    assert not any(edge['root'] == 'reserve' or edge['coverage'] != 1
                   for item in records for edge in (item['change']['before'], item['change']['after'])
                   if edge and '旁路-' in edge['name'])
    final = session.desk()
    current = next(root for root in final['roots'] if root['name'] == 'reserve')
    assert current['attached'] and current['path'] == str(candidate)
    assert current['coverage'] == before['coverage'] + 1 == result['coverage']
    assert final['process']['pid'] == desk['process']['pid']
    assert final['process']['kernel_watches'] == 3
    assert first_read_ms <= 250
    return {'boundary': line, 'coverage': [before['coverage'], current['coverage']],
            'settled_half_coverage': settled['change']['after']['coverage'],
            'first_read_ms': round(first_read_ms, 1), 'new_writes': len(later),
            'bypass_moves': len(moves), 'same_process': True,
            'kernel_watches': final['process']['kernel_watches']}


def rejected(session):
    desk = session.desk()
    before = next(root for root in desk['roots'] if root['name'] == 'reserve')
    candidate = session.base / 'reserve-next'
    candidate.mkdir()
    gone = session.get('/v1/switch', {'root': 'reserve', 'coverage': before['coverage'],
                                      'path': str(session.base / 'reserve-gone')}, status=409)
    stale = session.get('/v1/switch', {'root': 'reserve', 'coverage': before['coverage'] + 1,
                                       'path': str(candidate)}, status=409)
    whirl(session.base, 12, .002, '旁路')
    session.write('reserve', '原覆盖-仍接')
    record = session.wait(lambda: next((item for item in session.changes('write')
                                        if item['change']['after']['name'] == '原覆盖-仍接'), None))
    final = session.desk()
    root = next(item for item in final['roots'] if item['name'] == 'reserve')
    assert root['attached'] and root['path'] == before['path']
    assert root['coverage'] == before['coverage']
    assert record['change']['after']['coverage'] == before['coverage']
    assert not session.changes('coverage_switched')
    moves = session.changes('move')
    assert len(moves) == 12
    assert final['process']['pid'] == desk['process']['pid']
    assert final['process']['kernel_watches'] == 3
    return {'vanished': gone['error'], 'stale': stale['error'], 'coverage_held': root['coverage'],
            'original_coverage_reads': 1, 'bypass_moves': len(moves),
            'kernel_watches': final['process']['kernel_watches']}
