import time

from .produce import whirl


def move(session, contrast):
    target = 'transit' if contrast else 'press'
    for i in range(40):
        name = f'折片-{i:02d}'
        session.write('intake', name)
        session.move('intake', target, name)
    started = time.monotonic()
    kind = 'moved_out' if contrast else 'move'
    records = session.wait(lambda: (batch if len(batch := session.changes(kind)) == 40 else None))
    assert all(item['change']['before']['root'] == 'intake' for item in records)
    assert all((item['change']['after'] is None) == contrast for item in records)
    return {'kind': kind, 'items': len(records), 'target': target,
            'settled_ms': round((time.monotonic() - started) * 1000, 1), 'head': session.desk()['head']}


def half(session, contrast):
    revision = session.publish(pair_ms=450)['revision']
    session.write('transit', '单边-甲')
    session.move('transit', 'reserve', '单边-甲')
    pending = session.wait(lambda: session.desk()['capture']['pending'])
    if contrast:
        session.publish(pair_ms=20)
        session.write('transit', '单边-乙')
        session.move('transit', 'reserve', '单边-乙')
    records = session.wait(lambda: (batch if len(batch := session.changes('moved_in')) == 1 + contrast else None))
    order = [[r['change']['after']['name'], r['change']['revision']] for r in records]
    assert order[-1] == ['单边-甲', revision]
    return {'pending_before': pending, 'order': order, 'policy_now': session.desk()['revision']['revision']}


def hidden(session, contrast):
    session.publish(hide_dot=contrast)
    whirl(session.base, 48, .001, prefix='影子')
    session.wait(lambda: len(session.changes('move')) == 48)
    writes = session.changes('write')
    assert len(writes) == (0 if contrast else 48)
    return {'hidden_mutations': len(writes), 'visible_moves': 48, 'head': session.desk()['head']}
