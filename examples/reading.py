from io import BytesIO
import time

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
