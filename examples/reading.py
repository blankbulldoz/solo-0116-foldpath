from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import time

from .produce import whirl
from .read_handoff import read


def feed(session, contrast):
    session.publish(retention=32 if contrast else 200)
    start = session.desk()
    for i in range(80):
        session.write('press' if i != 5 else 'reserve', f'位置-{i:02d}')
    session.wait(lambda: session.desk()['head'] == 80)
    expected = 410 if contrast else 200
    page = session.get(f"/v1/feed?after=0&instance={start['instance']}", status=expected)
    bounds = session.get('/v1/feed?limit=5')
    assert bounds['records'][0]['sequence'] == (49 if contrast else 1)
    ahead = session.get('/v1/feed?after=81', status=409)
    waiting = session.get('/v1/feed?after=80&wait=.025')
    assert not waiting['records'] and waiting['next'] == 80 and ahead['head'] == 80
    return {'from_zero_http': expected, 'first': page['first'], 'head': page['head'],
            'first_page_next': bounds['next'], 'quiet_empty': True, 'writes': 80}


def handoff(session, contrast):
    for i in range(72):
        session.write('reserve', f'接件-{i:02d}')
    session.wait(lambda: session.desk()['head'] == 72)
    start = time.monotonic()
    raw = session.get('/v1/handoff', raw=True)
    elapsed = (time.monotonic() - start) * 1000
    if contrast:
        session.publish(retention=16)
        session.write('reserve', '捕获后出现')
        session.wait(lambda: session.desk()['head'] == 73)
    header, records = read(BytesIO(raw))
    assert [r['sequence'] for r in records] == list(range(1, 73))
    assert records[-1]['change']['after']['name'] == '接件-71'
    live = session.desk()
    return {'format': header['format'], 'old_interval': [header['first'], header['head']],
            'live_interval': [live['first'], live['head']], 'size': len(raw), 'http_ms': round(elapsed, 2)}


def scoped(session, contrast):
    # 对照：全局保留窗缩到目录承诺之下时，另一根先失去移动两端，目录读者仍凭承诺保留；
    # 非对照：在线只改目录承诺，既有全局读者仍按原游标继续。
    promise = 32
    session.publish(root_retention={'reserve': promise})
    for i in range(24):
        session.write('reserve', f'承诺-{i:02d}')
    session.wait(lambda: session.desk()['head'] == 24)
    opening = session.get('/v1/feed?root=reserve&limit=512')
    assert [r['sequence'] for r in opening['records']] == list(range(1, 25))
    timings = []
    with ThreadPoolExecutor(max_workers=1) as pool:
        writer = pool.submit(whirl, session.base, 192, .002, '旁路')
        while not writer.done():
            begin = time.monotonic()
            session.get('/v1/feed?root=reserve&limit=512')
            timings.append((time.monotonic() - begin) * 1000)
        writer.result()
    session.wait(lambda: session.desk()['head'] == 408)
    timings.sort()
    p95 = round(timings[int(.95 * (len(timings) - 1))], 2)
    assert p95 <= 25, p95
    kept = session.get('/v1/feed?root=reserve&after=0&limit=512')
    assert [r['sequence'] for r in kept['records']] == list(range(1, 25))
    assert kept['first'] == 1 and kept['head'] == 408
    for i in range(40):
        session.write('reserve', f'越界-{i:02d}')
    session.wait(lambda: session.desk()['head'] == 448)
    expired = session.get('/v1/feed?root=reserve&after=0&limit=512', status=410)
    assert expired['root'] == 'reserve' and expired['first'] == 417 and expired['head'] == 448
    resumed = session.get(f"/v1/feed?root=reserve&after={expired['first'] - 1}&limit=512")
    assert len(resumed['records']) == promise and resumed['next'] == 448
    session.write('reserve', '往返-甲')
    session.move('reserve', 'intake', '往返-甲', '往返-乙')
    session.move('intake', 'reserve', '往返-乙', '往返-甲')
    pair = session.wait(lambda: (batch if len(batch := [
        item for item in session.get('/v1/feed?root=reserve&limit=512')['records']
        if item['change']['kind'] == 'move']) >= 2 else None))
    assert all(item['change']['before'] and item['change']['after'] for item in pair)
    for side in ('reserve', 'intake'):
        seen = [item for item in session.get(f'/v1/feed?root={side}&limit=512')['records']
                if item['change']['kind'] == 'move'
                and 'reserve' in (item['change']['before']['root'], item['change']['after']['root'])]
        assert [(item['change']['before']['root'], item['change']['after']['root']) for item in seen] == [
            ('reserve', 'intake'), ('intake', 'reserve')]
    for i in range(40):
        session.write('intake', f'挤占-{i:02d}')
        session.write('press', f'挤占-{i:02d}')
    session.wait(lambda: session.desk()['head'] == 531)
    cursor_after = opening['next']
    if contrast:
        session.publish(retention=16)
        session.wait(lambda: session.desk()['first'] == 516)
        intake = session.get('/v1/feed?root=intake&limit=512')
        assert not [item for item in intake['records'] if item['change']['kind'] == 'move']
    else:
        session.publish(root_retention={'reserve': 48})
    after_evict = session.get('/v1/feed?root=reserve&limit=512')
    survivors = [item for item in after_evict['records'] if item['change']['kind'] == 'move']
    assert [(item['change']['before']['root'], item['change']['after']['root']) for item in survivors] == [
        ('reserve', 'intake'), ('intake', 'reserve')]
    page = session.get(f'/v1/feed?after={cursor_after}&instance={opening["instance"]}&limit=512',
                       status=410 if contrast else 200)
    if contrast:
        assert page['first'] > cursor_after
    else:
        assert page['first'] == 1 and page['records'][0]['sequence'] == cursor_after + 1
    follow = session.get(f"/v1/feed?root=reserve&after={after_evict['first'] - 1}&limit=512")
    assert follow['records'] and follow['records'][0]['sequence'] <= after_evict['head']
    return {'promise': promise, 'opened': len(opening['records']), 'kept_after_busy': len(kept['records']),
            'scoped_line': expired['first'], 'resumed': len(resumed['records']),
            'round_trip_ends': [len(pair), True], 'survived_eviction': len(survivors),
            'scoped_reads': len(timings), 'p95_scoped_ms': p95,
            'cursor_http': 410 if contrast else 200,
            'declared': session.desk()['retention']['roots'].get('reserve')}
