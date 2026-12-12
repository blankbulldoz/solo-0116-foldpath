from concurrent.futures import ThreadPoolExecutor
import time

from .produce import whirl


def publish(session, contrast):
    origin = session.desk()
    with ThreadPoolExecutor(max_workers=2) as pool:
        writer = pool.submit(whirl, session.base, 120, .004, '轮换')
        before = session.wait(lambda: session.desk()['head'])
        pending_read = pool.submit(session.get, f'/v1/feed?after={session.desk()["head"]}&wait=1')
        change = session.publish(status=409 if contrast else 200, expected=0 if contrast else 1, hide_dot=True)
        observed = pending_read.result()
        assert not writer.done()
        writer.result()
    session.wait(lambda: len(session.changes('move')) == 120)
    final = session.desk()
    assert origin['process']['start_ticks'] == final['process']['start_ticks']
    assert observed['records'] and observed['instance'] == origin['instance']
    assert final['revision']['revision'] == (1 if contrast else 2)
    return {'first_before_publish': before, 'in_flight_records': len(observed['records']), 'revision': final['revision']['revision'],
            'changes': final['head'], 'moves': 120, 'control_result': change, 'same_instance': True}


def restore(session, contrast):
    session.publish(hide_dot=True, retention=128)
    expected = 2 if not contrast else 1
    result = session.get('/v1/restore', {'expected': expected, 'revision': 1}, status=200 if not contrast else 409)
    whirl(session.base, 20, .001, prefix='复原')
    session.wait(lambda: len(session.changes('move')) == 20)
    writes = len(session.changes('write'))
    assert writes == (0 if contrast else 20)
    return {'visible_writes': writes, 'moves': 20, 'result': result, 'head': session.desk()['head']}


def observe(session, contrast):
    initial = session.desk()
    target = session.base / 'reserve'
    start = time.monotonic()
    with ThreadPoolExecutor(max_workers=2) as pool:
        writer = pool.submit(whirl, session.base, 192, .003, '观测')
        session.wait(lambda: session.desk()['head'] >= 12)
        if contrast:
            target.rename(session.base / 'retired')
            session.wait(lambda: not any(r['attached'] for r in session.desk()['roots'] if r['name'] == 'reserve'))
        readings = []
        while not writer.done():
            begin = time.monotonic()
            desk = session.desk()
            readings.append((time.monotonic() - begin) * 1000)
            time.sleep(.015)
        writer.result()
    session.wait(lambda: session.desk()['head'] == 384 + contrast)
    desk = session.desk()
    process = desk['process']
    assert process['pid'] == initial['process']['pid'] == session.service.pid
    assert process['start_ticks'] == initial['process']['start_ticks']
    assert process['kernel_watches'] == 3 - contrast
    with open(f'/proc/{process["pid"]}/fdinfo/{process["watch_fd"]}') as file:
        external = sum(line.startswith('inotify wd:') for line in file)
    assert external == process['kernel_watches']
    timings = sorted(readings)
    return {'head': desk['head'], 'notices': desk['capture']['notices'], 'reads': desk['capture']['reads'],
            'fd': process['open_fds'], 'kernel_watches': external, 'same_pid_start': True, 'requests': len(timings),
            'p95_desk_ms': round(timings[int(.95 * (len(timings) - 1))], 2),
            'cpu_ms': process['cpu_ms'], 'peak_kib': process['peak_kib'],
            'run_ms': round((time.monotonic() - start) * 1000, 1)}


def web(session, contrast):
    pages = ['/','/desk.css','/desk.js','/client.js','/cover.js','/flow.js','/policies.js','/preview.js']
    lengths = {path: len(session.get(path, raw=True)) for path in pages}
    if contrast:
        session.get('/unavailable', status=404)
    assert all(lengths.values())
    return {'assets': lengths, 'unknown_http': 404 if contrast else None, 'instance': session.desk()['instance']}
