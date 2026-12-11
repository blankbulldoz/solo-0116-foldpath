
def reattach(session, contrast):
    original = session.desk()
    root = session.base / 'reserve'
    saved = session.base / 'old-reserve'
    session.publish(pair_ms=900)
    session.write('transit', '边内')
    session.move('transit', 'reserve', '边内')
    session.wait(lambda: session.desk()['capture']['pending'] == 1)
    root.rename(saved)
    session.wait(lambda: len(session.changes('coverage_lost')) == 1)
    missing = session.get('/v1/reattach', {'root': 'reserve', 'coverage': 1}, status=409)
    if contrast:
        saved.rename(root)
    else:
        root.mkdir()
    new = session.get('/v1/reattach', {'root': 'reserve', 'coverage': 1})
    session.write('reserve', '新覆盖')
    session.write('intake', '旁路持续')
    session.wait(lambda: len(session.changes('write')) == 2)
    desk = session.desk()
    assert original['process']['pid'] == desk['process']['pid'] == session.service.pid
    assert original['process']['start_ticks'] == desk['process']['start_ticks']
    old = next(item for item in original['roots'] if item['name'] == 'reserve')
    assert (old['inode'] == new['inode']) == contrast
    order = [(item['change']['kind'], item['change']['coverage']) for item in session.changes()]
    assert order[:3] == [('moved_in', None), ('coverage_lost', 1), ('coverage_opened', 2)]
    return {'old_inode': old['inode'], 'new_inode': new['inode'], 'same_in_process': True,
            'order': order, 'absent_errno': missing['errno'], 'kernel_watches': desk['process']['kernel_watches']}
