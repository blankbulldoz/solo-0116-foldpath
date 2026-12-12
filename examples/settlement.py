from concurrent.futures import ThreadPoolExecutor
from threading import Condition
import time

from foldpath.journal import Journal
from foldpath.model import Change, Edge
from foldpath.options import Policy
from foldpath.pairing import Pairing
from foldpath.revisions import Revisions
from foldpath.settlement import Settlement

from .produce import whirl


def settle(session, contrast):
    """旧代收尾：等旧半边真正出现在流里，再给出看全旧版的位置。"""
    first = session.desk()
    session.publish(pair_ms=450)
    old = session.desk()['revision']['revision']
    session.write('transit', '旧边-甲')
    session.move('transit', 'reserve', '旧边-甲')
    session.wait(lambda: session.desk()['capture']['pending'] == 1)
    shortened = session.publish(pair_ms=20)
    assert shortened['settling'] == {'revision': old, 'superseded_by': shortened['revision'],
                                     'settled': False, 'from': 0, 'through': None,
                                     'pending': 1, 'readable': False}
    if contrast:
        return counterpart()
    return expire_then_evict(session, old, shortened, first)


def new_traffic(session, revision, count=3):
    """新代流量不因旧代仍在等待而停摆：先来一笔新代单边，再来普通记录。"""
    session.write('transit', '新边-先')
    session.move('transit', 'reserve', '新边-先')
    early = session.wait(lambda: [item for item in session.changes('moved_in')
                                  if item['change']['revision'] == revision
                                  and item['change']['after']['name'] == '新边-先'])
    for index in range(count):
        session.write('press', f'新代-{index}')
    writes = session.wait(lambda: (batch if len(batch := [item for item in session.changes('write')
                                                         if item['change']['revision'] == revision]) == count
                                  else None))
    return early[-1], writes


def expire_then_evict(session, old, shortened, first):
    early, ordinary = new_traffic(session, shortened['revision'])
    during = session.get('/v1/settlement?revision=%d' % old)
    assert during['settled'] is False and during['through'] is None
    assert during['pending'] == 1 and during['readable'] is False
    tail = session.get(f"/v1/feed?after={ordinary[-1]['sequence'] - 1}&limit=1")
    assert tail['records'][0]['change']['revision'] == shortened['revision']
    assert early['sequence'] < ordinary[0]['sequence']
    with ThreadPoolExecutor(max_workers=1) as pool:
        waiting = pool.submit(session.get, '/v1/settlement', {'revision': old, 'wait': 2})
        seen = session.wait(lambda: [item for item in session.changes('moved_in')
                                     if item['change']['revision'] == old])
        readable_at = time.monotonic()
        view = waiting.result()
        settled_at = time.monotonic()
    assert view['settled'] is True and view['through'] == seen[-1]['sequence']
    # 收尾宣布时旧半边已实际出现在流里；从该记录可读算起 200 毫秒内必须能查到收尾位置。
    assert (settled_at - readable_at) * 1000 <= 200
    assert not [item for item in session.changes('moved_out')
                if item['change']['revision'] == old]
    ahead = session.get(f"/v1/feed?after={view['through']}")
    assert all(item['change']['revision'] != old for item in ahead['records'])
    # 保留缩容淘汰旧位置：收尾本身仍成立，接收方须得知自己已无法读全旧版。
    whirl(session.base, 48, 0, prefix='淘汰')
    session.wait(lambda: session.desk()['head'] >= view['through'] + 48)
    session.publish(retention=16)
    evicted = session.get('/v1/settlement?revision=%d' % old)
    assert evicted['settled'] is True and evicted['through'] == view['through']
    assert evicted['readable'] is False
    bounds = session.get('/v1/settlement')
    assert bounds['first'] > view['through'] and bounds['settled'] is True
    assert bounds['readable'] is False, bounds
    expired = session.get(f"/v1/feed?after={view['through'] - 1}&instance={bounds['instance']}",
                          status=410)
    assert expired['first'] == bounds['first']
    return {'old_revision': old, 'through': view['through'],
            'settle_after_readable_ms': round((settled_at - readable_at) * 1000, 2),
            'new_revision': shortened['revision'], 'new_records': len(ordinary),
            'new_side_first': early['change']['kind'], 'settled_while_pending': during['settled'],
            'late_kind': seen[-1]['change']['kind'],
            'evicted': {'settled': evicted['settled'], 'readable': evicted['readable'],
                        'first': bounds['first'], 'expired_http': 410},
            'same_process': first['process']['pid'] == session.service.pid}


def counterpart():
    """旧半边在到期前等到另一端：配对即结清，through 指向那条移动。

    真实 inotify 的两端总在同一批通知里到达，无法复现“另一端在旧截止前
    才到”的时序，因此用同一 Pairing/Settlement 类在进程内复现该切面。
    """
    return Capture().pair_before_deadline()


class Capture:
    """同一配对器和收尾记录器的进程内切面，用来注入跨读到达的另一端。"""

    def __init__(self):
        self.changed = Condition()
        self.journal = Journal(1024, self.changed)
        self.pairing = Pairing(self.journal.add)
        self.settlement = Settlement(self.journal, self.pairing.pending_count)
        self.journal.on_add = self.settlement.record_added
        self.revisions = Revisions()

    def pair_before_deadline(self):
        with self.changed:
            old = self.revisions.current
            self.pairing.accept(7, Edge('intake', 1, '跨端'), True, time.monotonic(), old)
            new = self.revisions.set(Policy(pair_ms=20))
            self.settlement.retire(old.revision, new['revision'])
            before = self.settlement.view(old.revision)
            self.journal.add(Change('write', new['revision'], after=Edge('press', 1, '新代-对照')))
            self.pairing.accept(7, Edge('press', 1, '跨端'), False, time.monotonic(), self.revisions.current)
            view = self.settlement.view(old.revision)
            self.journal.add(Change('write', new['revision'], after=Edge('press', 1, '收尾之后')))
            after = self.settlement.view(old.revision)
        records = [item for item in self.journal.entries if item.change.revision == old.revision]
        assert before['settled'] is False and before['pending'] == 1
        assert view['settled'] is True and view['through'] == records[-1].sequence
        assert [item.change.kind for item in records] == ['move']
        assert (records[-1].change.before.root, records[-1].change.after.root) == ('intake', 'press')
        assert self.pairing.pending_count(old.revision) == 0
        # 收尾位置已冻结：结清后到来的新代记录不会把 through 再往后推。
        assert after['through'] == view['through'] and self.journal.head > view['through']
        return {'old_revision': old.revision, 'settled': view['settled'], 'through': view['through'],
                'paired': True, 'late_kind': 'move', 'settled_while_waiting': before['settled'],
                'new_records': 2, 'same_pair_edition': records[-1].change.revision,
                'through_frozen': after['through'] == view['through']}
