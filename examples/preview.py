"""对照预演：同一段真实内核流量分别按现行策略与草案策略结算。"""
from concurrent.futures import ThreadPoolExecutor
import time

from .produce import whirl


def _quiet(session, gap=0.15):
    head = session.desk()['head']
    session.wait(lambda: session.desk()['head'] == head, timeout=1)
    time.sleep(gap)


def preview(session, contrast):
    """隐藏名预演。返回两侧逐项记录、仅一侧可见的变化与单边结清时间。"""
    current = session.desk()['revision']
    assert current['revision'] == 1 and current['policy']['hide_dot'] is False
    _quiet(session)
    start = session.desk()
    draft = {**current['policy'], 'hide_dot': True, 'pair_ms': 20}
    created = session.get('/v1/preview', {'expected': 1, 'policy': draft, 'window_ms': 3000})
    assert created['approval'] and created['stale'] is False
    assert created['compared_revision'] == 1 and created['current_revision'] == 1

    if contrast:
        session.publish(pair_ms=20, hide_dot=True)
        later = session.desk()['revision']
        during = session.get('/v1/preview', {'expected': later['revision'], 'policy': draft, 'window_ms': 500})
        assert during['compared_revision'] == later['revision']
        stale = session.get(f"/v1/preview/{created['id']}")
        assert stale['stale'] is True and stale['stale_reason'] == 'revision_changed'
        assert stale['compared_revision'] == 1 and stale['current_revision'] == later['revision']
        assert stale['approval'] is None and stale['approval_valid'] is False
        rejected = session.get('/v1/policies', {'expected': 1, 'policy': draft,
                                                'approval': created['approval']}, status=409)
        assert rejected['current'] == later['revision']
        # 即使条件写的是当前代次，旧对比也不能批准：它比较的是上一版。
        mismatch = session.get('/v1/policies', {'expected': later['revision'], 'policy': draft,
                                                'approval': created['approval']}, status=409)
        assert mismatch['compared'] == 1 and mismatch['current'] == later['revision']
        return {'created': created['compared_revision'], 'during': during['compared_revision'],
                'stale': stale['stale'], 'stale_compares': stale['compared_revision'],
                'approval_rejected': rejected['error'], 'old_token_compared': mismatch['compared']}

    # 120 次隐藏名落盘后改名为可见名；期间的在途等待仍须在原进程拿到正式记录。
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending_read = pool.submit(session.get, f"/v1/feed?after={start['head']}&wait=1")
        time.sleep(.02)
        whirl(session.base, 120, .002, prefix='静默')
        observed = pending_read.result()
    assert observed['instance'] == start['instance'] and observed['records']
    session.wait(lambda: len(session.changes('move')) == 120)
    # 另加进出未监听目录 transit 的单边移动：移出 60、移入 60。
    for index in range(60):
        name = f'移出-{index:03d}'
        session.write('intake', name)
        session.move('intake', 'transit', name)
    for index in range(60):
        name = f'移入-{index:03d}'
        session.write('transit', name)
        session.move('transit', 'intake', name)
    finished = time.monotonic()
    result = session.wait(lambda: (record if (record := session.get(f"/v1/preview/{created['id']}"))['done'] else None),
                          timeout=2)
    given_ms = (time.monotonic() - finished) * 1000

    assert result['instance'] == start['instance']
    assert result['baseline_revision'] == 1 and result['current_revision'] == 1
    assert result['stale'] is False and result['interruption'] is None
    # 预演不改变线上代次、历史头与位置；正式读取仍按原进程继续。
    live = session.desk()
    assert live['revision']['revision'] == 1
    assert live['instance'] == start['instance']
    assert live['head'] == start['head'] + 420
    # 最后一笔操作结束后 1 秒内给齐两侧结果。
    assert given_ms <= 1000, given_ms
    assert result['after_last_notice_ms'] is not None and result['after_last_notice_ms'] <= 1000

    # 现行端：静默关闭，120 次隐藏名写完与 60 次可见名写完都交付；
    # 草案端隐藏名写完被抑制，可见名写完保留。
    for name, expected_writes in (('current', 180), ('draft', 60)):
        writes = [r for r in result['records'][name] if r['kind'] == 'write']
        assert len(writes) == expected_writes, (name, len(writes))
        hidden = [w for w in writes if w['after']['name'].startswith('.')]
        assert len(hidden) == (0 if name == 'draft' else 120)
    suppressed = result['suppressed']['draft']
    hidden_writes = [s for s in suppressed if s['kind'] == 'write']
    assert len(hidden_writes) == 120
    assert all(s['after']['name'].startswith('.') for s in hidden_writes)
    # 移入未监听目录只留移入侧，两侧一致；隐藏名改名后的移动在所有端可见，两侧都交付。
    for name in ('current', 'draft'):
        moves = [r for r in result['records'][name] if r['kind'] == 'move']
        assert len(moves) == 120, (name, len(moves))
        inbounds = [r for r in result['records'][name] if r['kind'] == 'moved_in']
        assert len(inbounds) == 60, (name, len(inbounds))
    assert result['only_current'] and not result['only_draft']
    assert all(item['only'] == 'current' for item in result['only_current'])

    settle = result['settle']
    assert settle['current']['policy']['pair_ms'] == current['policy']['pair_ms'] == 180
    assert settle['draft']['policy']['pair_ms'] == 20
    # 草案更短的等待窗让单边在更早的时刻结清，正式捕获仍按现行 180 毫秒。
    current_ms = sorted(u['settled_ms'] for u in settle['current']['unilateral'] if u['kind'] == 'moved_in')[0]
    draft_ms = sorted(u['settled_ms'] for u in settle['draft']['unilateral'] if u['kind'] == 'moved_in')[0]
    assert current_ms >= 175 and draft_ms >= 15 and draft_ms < current_ms
    assert not settle['current']['unilateral'] or all(
        u['settled_ms'] >= settle['current']['policy']['pair_ms'] - 5 for u in settle['current']['unilateral'])

    approved = session.get('/v1/policies', {'expected': 1, 'policy': draft,
                                            'approval': created['approval']})
    final = session.desk()
    assert approved['revision'] == 2 == final['revision']['revision']
    assert final['instance'] == start['instance']
    return {'compared_revision': result['compared_revision'], 'given_after_last_ms': round(given_ms, 1),
            'preview_close_after_last_ms': result['after_last_notice_ms'],
            'current_records': len(result['records']['current']), 'draft_records': len(result['records']['draft']),
            'only_current_tracks': len(result['only_current']), 'only_current_records': result['only_current_records'],
            'only_draft_records': result['only_draft_records'],
            'suppressed_draft': len(suppressed), 'settle_ms': {'current': round(current_ms, 1), 'draft': round(draft_ms, 1)},
            'installed': approved['revision'], 'same_instance': final['instance'] == start['instance']}


def settle(session, contrast):
    """单边结清预演：移入未监听目录的单边与跨两个监听根的成对移动。"""
    _quiet(session)
    start = session.desk()
    draft = {'pair_ms': 450 if contrast else 20, 'retention': 1024, 'hide_dot': False}
    created = session.get('/v1/preview', {'expected': 1, 'policy': draft, 'window_ms': 3000})
    assert created['compared_revision'] == 1

    # 60 次移出到未监听目录（单边）与 120 次跨根移动（成对）。
    for index in range(60):
        name = f'单边-{index:03d}'
        session.write('intake', name)
        session.move('intake', 'transit', name)
    for index in range(120):
        name = f'成对-{index:03d}'
        session.write('intake', name)
        session.move('intake', 'press', name)
    finished = time.monotonic()
    result = session.wait(lambda: (record if (record := session.get(f"/v1/preview/{created['id']}"))['done'] else None),
                          timeout=2)
    given_ms = (time.monotonic() - finished) * 1000

    assert result['baseline_revision'] == 1 and result['stale'] is False
    assert given_ms <= 1000, given_ms
    settle_report = result['settle']
    current_ms, draft_ms = settle_report['current']['policy']['pair_ms'], settle_report['draft']['policy']['pair_ms']
    assert current_ms == 180 and draft_ms == (450 if contrast else 20)
    assert settle_report['current']['revision'] == 1 and settle_report['draft']['revision'] == 2
    for name in ('current', 'draft'):
        unilateral = settle_report[name]['unilateral']
        paired = settle_report[name]['paired']
        assert len(unilateral) == 60 == len([u for u in unilateral if u['kind'] == 'moved_out'])
        assert len(paired) == 120
        assert all(u['settled_ms'] is not None for u in unilateral)

    def median(values):
        ordered = sorted(values)
        return ordered[len(ordered) // 2]

    returns = {name: median([u['settled_ms'] for u in settle_report[name]['unilateral']])
               for name in ('current', 'draft')}
    earliest = {name: min(u['settled_ms'] for u in settle_report[name]['unilateral']) for name in ('current', 'draft')}
    assert earliest['current'] >= current_ms - 5 and earliest['draft'] >= draft_ms - 5
    # 草案缩短窗口时单边更早结清，放宽时更晚；正式交付不受草案影响。
    if contrast:
        assert returns['draft'] > returns['current']
    else:
        assert returns['draft'] < returns['current']
    assert not result['only_draft_tracks']
    return {'compared_revision': result['compared_revision'], 'current_pair_ms': current_ms,
            'draft_pair_ms': draft_ms, 'unilateral_each': 60, 'paired_each': 120,
            'settle_ms': {k: round(v, 1) for k, v in returns.items()},
            'earliest_ms': {k: round(v, 1) for k, v in earliest.items()},
            'given_after_last_ms': round(given_ms, 1),
            'same_instance': start['instance'] == result['instance']}
