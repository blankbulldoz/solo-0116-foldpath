"""目录重接交接凭证：失联、重接、凭证复核与缩容挤掉覆盖记录后的再核对。"""
import time
from concurrent.futures import ThreadPoolExecutor

from .produce import whirl

SIDELINE = 192


def voucher(session, contrast):
    root = session.base / 'reserve'
    retired = session.base / 'retired-reserve'
    # 在另外两根（intake、press）之间持续跑 192 次写移，作为旁路记录。
    with ThreadPoolExecutor(max_workers=2) as pool:
        writer = pool.submit(whirl, session.base, SIDELINE, .002, '旁路')
        session.wait(lambda: session.desk()['head'] >= 1)

        # 1) 旧覆盖结束：移走 reserve，等 coverage_lost 落账。
        root.rename(retired)
        session.wait(lambda: len(session.changes('coverage_lost')) == 1)
        before_tokens = session.desk()['vouchers']
        assert before_tokens == []

        # 2) 路径缺失时的重接必须拒绝，且不得签发凭证。
        missing = session.get('/v1/reattach', {'root': 'reserve', 'coverage': 1}, status=409)
        assert session.desk()['vouchers'] == before_tokens

        # 3) 原目录原样移回，或新建同名目录。
        if contrast:
            retired.rename(root)
        else:
            root.mkdir()

        # 4) 重接成功即随回执签发凭证，重接成功后 500 毫秒内必能领到。
        call_started = time.monotonic()
        receipt = session.get('/v1/reattach', {'root': 'reserve', 'coverage': 1})
        elapsed_ms = (time.monotonic() - call_started) * 1000
        handed = receipt['voucher']
        assert elapsed_ms < 500, elapsed_ms
        writer.result()

    # 旁路 192 次写移在同一进程持续可读，且不属于本次 reserve 交接范围。
    session.wait(lambda: len(session.changes('move')) == SIDELINE)
    assert len(session.desk()['vouchers']) == 1
    token = handed['token']

    # 5) 迟到的旧覆盖请求（覆盖号 1）只能被拒绝，不能添出第二份成功凭证。
    session.get('/v1/reattach', {'root': 'reserve', 'coverage': 1}, status=409)
    desk = session.desk()
    assert desk['vouchers'] == [token]

    # 6) 用凭证定位旧覆盖结束与新覆盖开始的位置，并判断回来的是不是原目录。
    lost = next(item for item in session.changes('coverage_lost')
                if item['change']['root'] == 'reserve')
    opened = next(item for item in session.changes('coverage_opened')
                  if item['change']['root'] == 'reserve')
    assert handed['lost_sequence'] == lost['sequence']
    assert handed['opened_sequence'] == opened['sequence']
    assert handed['old']['coverage'] == lost['change']['coverage'] == 1
    assert handed['new']['coverage'] == opened['change']['coverage'] == 2
    assert handed['old']['at'] == lost['sequence']
    assert handed['new']['at'] == opened['sequence']
    same_inode = handed['old']['inode'] == handed['new']['inode']
    assert same_inode is contrast
    assert handed['identity_restored'] is contrast

    # 离开的这段照实记为未覆盖：即便原目录原样移回，也是两个位置之间的缺口。
    assert handed['uncovered'] == [lost['sequence'], opened['sequence']]
    assert opened['sequence'] > lost['sequence']

    # 7) 按原凭证独立复核一次，内容须与重接回执完全一致。
    again = session.get(f'/v1/voucher?token={token}')
    assert again == handed
    assert again['root'] == 'reserve' and again['instance'] == desk['instance']
    session.get('/v1/voucher?token=not-a-real-token', status=404)

    # 8) 把保留缩到 16 条，挤掉两条覆盖记录后，仍按原凭证核对这次交接。
    session.publish(retention=16)
    session.wait(lambda: session.desk()['first'] > handed['opened_sequence'])
    gone = session.get(f"/v1/feed?after={handed['lost_sequence'] - 1}&instance={desk['instance']}",
                       status=410)
    assert gone['first'] > handed['opened_sequence']
    survivor = session.get(f'/v1/voucher?token={token}')
    assert survivor == handed
    assert survivor['uncovered'] == [lost['sequence'], opened['sequence']]

    # 旁路记录仍在同进程可读（保留窗内存活的全是 intake/press 上的写移，无一条属于 reserve 交接）。
    live = session.get('/v1/feed?limit=512')['records']

    def edge_roots(item):
        change = item['change']
        return tuple(edge['root'] for edge in (change['before'], change['after']) if edge)

    assert live and all(edge_roots(item) and set(edge_roots(item)) <= {'intake', 'press'}
                        for item in live)
    assert all(item['change']['kind'] in {'write', 'move'} for item in live)

    return {'mode': 'original_moved_back' if contrast else 'same_name_recreated',
            'voucher_ms': round(elapsed_ms, 2), 'token': token,
            'identity_restored': handed['identity_restored'],
            'old_inode': handed['old']['inode'], 'new_inode': handed['new']['inode'],
            'uncovered': handed['uncovered'], 'missing_errno': missing['errno'],
            'late_request': 409, 'vouchers_after_late': len(desk['vouchers']),
            'sideline_moves': SIDELINE, 'evicted_position': gone['first'],
            'voucher_survives_retention': True}
