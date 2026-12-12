"""限时预演：把同一段真实内核流量同时交给现行策略和草案策略。

预演只读现行代次与目录覆盖，自己保存待配对半边和交付记录。它不写历史、
不推进代次、不动采集线程的待配对表，因此正式读取和既有等待请求不受影响。
"""
from collections import OrderedDict
from dataclasses import asdict, dataclass
import secrets
import time

from . import kernel_events as masks
from .model import Change, Edge, Rejected
from .options import Policy
from .revisions import Edition
from .visibility import visible

DEFAULT_WINDOW_MS = 4000
MIN_WINDOW_MS = 100
MAX_WINDOW_MS = 60000
QUIET_S = 0.35
SIDE_NAMES = ('current', 'draft')


def edge_dict(edge):
    return None if edge is None else asdict(edge)


def edge_key(edge):
    return None if edge is None else (edge['root'], edge['coverage'], edge['name'])


@dataclass
class SimHalf:
    edge: Edge
    origin: bool
    deadline: float
    at: float
    track: str
    edition: Edition

    def alone(self):
        return Change('moved_out' if self.origin else 'moved_in', self.edition.revision,
                      before=self.edge if self.origin else None,
                      after=None if self.origin else self.edge)


class SimSide:
    """只承接通知的配对器，语义与正式 Pairing 保持一致。"""

    ceiling = 4096

    def __init__(self, name, policy, revision):
        self.name = name
        self.policy = policy
        self.edition = Edition(revision, policy)
        self.pending = OrderedDict()
        self.records = []
        self.suppressed = []
        self.dropped = []

    def emit(self, change, track, now, at, reason):
        if not visible(change, self.edition):
            self.suppressed.append({'side': self.name, 'track': track, 'kind': change.kind,
                                    'before': edge_dict(change.before), 'after': edge_dict(change.after),
                                    'revision': change.revision, 'reason': reason})
            return None
        record = {'side': self.name, 'index': len(self.records) + 1, 'track': track,
                  'kind': change.kind, 'before': edge_dict(change.before), 'after': edge_dict(change.after),
                  'revision': change.revision, 'reason': reason,
                  'settled_ms': None if at is None else round((now - at) * 1000, 3)}
        self.records.append(record)
        return record

    def accept(self, cookie, edge, origin, now, track):
        half = SimHalf(edge, origin, now + self.policy.pair_ms / 1000, now, track, self.edition)
        if not cookie:
            self.emit(half.alone(), track, now, now, 'no_cookie')
            return
        old = self.pending.pop(cookie, None)
        if old is not None:
            if old.origin != origin and old.deadline > now:
                before, after = (old.edge, edge) if old.origin else (edge, old.edge)
                self.emit(Change('move', self.edition.revision, before, after),
                          track, now, old.at, 'paired')
                return
            reason = 'pair_deadline' if old.deadline <= now else 'superseded'
            self.emit(old.alone(), old.track, now, old.at, reason)
        if len(self.pending) >= self.ceiling:
            _, first = self.pending.popitem(last=False)
            self.emit(first.alone(), first.track, now, first.at, 'pair_capacity')
        self.pending[cookie] = half

    def expire(self, now):
        for cookie, half in tuple(self.pending.items()):
            if half.deadline <= now:
                del self.pending[cookie]
                self.emit(half.alone(), half.track, now, half.at, 'pair_deadline')

    def settle_root(self, root, now):
        for cookie, half in tuple(self.pending.items()):
            if half.edge.root == root:
                del self.pending[cookie]
                self.emit(half.alone(), half.track, now, half.at, 'root_lost')

    def discard(self, reason, now):
        for cookie, half in tuple(self.pending.items()):
            self.dropped.append({'side': self.name, 'track': half.track, 'edge': edge_dict(half.edge),
                                 'reason': reason, 'waited_ms': round((now - half.at) * 1000, 3)})
            del self.pending[cookie]


class Preview:
    def __init__(self, engine, candidate, window_ms, baseline):
        self.engine = engine
        self.id = 'pv_' + secrets.token_hex(8)
        self.approval = 'pa_' + secrets.token_hex(16)
        self.instance = engine.journal.instance
        self.baseline_revision = baseline.revision
        self.baseline_policy = baseline.policy
        self.candidate = candidate
        self.window_ms = window_ms
        self.started = time.monotonic()
        self.closes_at = self.started + window_ms / 1000
        self.observing = True
        self.closed_at = None
        self.close_reason = None
        self.last_at = None
        self.observed = 0
        self.interruption = None
        self.fault = None
        self.sides = {'current': SimSide('current', baseline.policy, baseline.revision),
                      'draft': SimSide('draft', candidate, baseline.revision + 1)}
        self.order = OrderedDict()
        self.events = 0

    # -- 流量 ------------------------------------------------------------
    def track(self, notice, moved):
        self.events += 1
        if moved and notice.cookie:
            return f'c{notice.cookie}'
        return f'e{self.events}'

    def observe(self, notice, now):
        if not self.observing or now >= self.closes_at:
            return
        self.observed += 1
        self.last_at = now
        if notice.mask & masks.OVERFLOW:
            self.interruption = self.interruption or 'kernel_overflow'
            for side in self.sides.values():
                side.discard('kernel_overflow', now)
            return
        root = self.engine.roots.by_watch.get(notice.watch)
        if root is None:
            return
        if notice.mask & masks.LOSS:
            for side in self.sides.values():
                side.settle_root(root.name, now)
            return
        if notice.mask & masks.ISDIR or not notice.name:
            return
        edge = Edge(root.name, root.coverage, notice.name)
        moved = bool(notice.mask & (masks.MOVED_FROM | masks.MOVED_TO))
        track = self.track(notice, moved)
        self.order.setdefault(track, len(self.order))
        if moved:
            origin = bool(notice.mask & masks.MOVED_FROM)
            for side in self.sides.values():
                side.accept(notice.cookie, edge, origin, now, track)
        elif notice.mask & masks.CLOSE_WRITE:
            for side in self.sides.values():
                side.emit(Change('write', side.edition.revision, after=edge), track, now, now, 'observed')
        elif notice.mask & masks.DELETE:
            for side in self.sides.values():
                side.emit(Change('remove', side.edition.revision, before=edge), track, now, now, 'observed')

    def tick(self, now):
        for side in self.sides.values():
            side.expire(now)
        if self.observing and now >= self.closes_at:
            self.observing = False
            self.closed_at = now
            self.close_reason = 'window'
        if self.observing and self.observed and self.last_at is not None:
            quiet = now - self.last_at >= QUIET_S
            settled = all(not side.pending for side in self.sides.values())
            if quiet and settled:
                self.observing = False
                self.closed_at = now
                self.close_reason = 'quiet'
        if not self.observing:
            for side in self.sides.values():
                side.discard('window_closed', now)

    def close(self, now):
        if self.observing:
            self.observing = False
            self.closed_at = now
            self.close_reason = self.close_reason or 'operator'
        self.tick(now)

    # -- 对比 ------------------------------------------------------------
    def stale(self):
        return self.engine.revisions.current.revision != self.baseline_revision

    def _items(self):
        groups = OrderedDict((track, {'track': track, 'current': [], 'draft': []})
                             for track in self.order)
        for name in SIDE_NAMES:
            for record in self.sides[name].records:
                groups.setdefault(record['track'], {'track': record['track'],
                                                    'current': [], 'draft': []})[name].append(record)

        def signature(record):
            return (record['kind'], edge_key(record['before']), edge_key(record['after']))

        items = []
        for group in groups.values():
            current, draft = group['current'], group['draft']
            item = {'track': group['track'], 'current': current, 'draft': draft,
                    'only': None, 'same': bool(current) == bool(draft),
                    'same_delivery': False}
            if bool(current) != bool(draft):
                item['only'] = 'current' if current else 'draft'
                item['same'] = False
            elif current:
                item['same_delivery'] = (len(current) == len(draft)
                                         and all(signature(a) == signature(b)
                                                 for a, b in zip(current, draft)))
                item['same'] = item['same_delivery']
            items.append(item)

        def brief(item):
            return {'track': item['track'], 'only': item['only'], 'same': item['same'],
                    'current': item['current'], 'draft': item['draft']}

        only_current = [brief(item) for item in items if item['only'] == 'current']
        only_draft = [brief(item) for item in items if item['only'] == 'draft']
        differences = [brief(item) for item in items
                       if item['only'] is None and item['current'] and not item['same_delivery']]
        return items, only_current, only_draft, differences

    def _settle(self):
        report = {}
        for name in SIDE_NAMES:
            side = self.sides[name]
            report[name] = {
                'policy': asdict(side.policy),
                'revision': side.edition.revision,
                'unilateral': [
                    {'track': record['track'], 'kind': record['kind'],
                     'settled_ms': record['settled_ms'], 'reason': record['reason'],
                     'deadline_ms': side.policy.pair_ms,
                     'before': record['before'], 'after': record['after']}
                    for record in side.records
                    if record['kind'] in ('moved_in', 'moved_out')
                ],
                'paired': [
                    {'track': record['track'], 'settled_ms': record['settled_ms'],
                     'before': record['before'], 'after': record['after']}
                    for record in side.records if record['kind'] == 'move'
                ],
            }
        return report

    def result(self):
        now = time.monotonic()
        self.tick(now)
        items, only_current, only_draft, differences = self._items()
        stale = self.stale()
        current_revision = self.engine.revisions.current.revision
        pending = {name: len(self.sides[name].pending) for name in SIDE_NAMES}
        done = not self.observing and pending['current'] == 0 and pending['draft'] == 0
        approval_valid = not stale and self.instance == self.engine.journal.instance
        record = {
            'id': self.id, 'preview': self.id, 'instance': self.instance,
            'state': ('observing' if self.observing else 'closed'),
            'closed': not self.observing,
            'close_reason': self.close_reason,
            'done': done, 'complete': done,
            'stale': stale, 'superseded': stale,
            'stale_reason': ('instance_changed' if self.instance != self.engine.journal.instance
                             else 'revision_changed' if stale else None),
            'compared_revision': self.baseline_revision,
            'baseline_revision': self.baseline_revision,
            'current_revision': current_revision,
            'projected_revision': self.baseline_revision + 1,
            'comparison_label': (f'代次 {self.baseline_revision} 的现行策略'
                                 f' 对 草案 pair_ms={self.candidate.pair_ms}'
                                 f' hide_dot={str(self.candidate.hide_dot).lower()}'),
            'comparison': {'current': {'revision': self.baseline_revision,
                                       'policy': asdict(self.baseline_policy)},
                           'draft': {'revision': self.baseline_revision + 1,
                                     'policy': asdict(self.candidate)}},
            'current_policy': asdict(self.baseline_policy),
            'candidate_policy': asdict(self.candidate),
            'draft_policy': asdict(self.candidate),
            'window_ms': self.window_ms,
            'elapsed_ms': round((now - self.started) * 1000, 3),
            'after_last_notice_ms': (None if self.closed_at is None or self.last_at is None
                                     else round((self.closed_at - self.last_at) * 1000, 3)),
            'observed_notices': self.observed,
            'interruption': self.interruption,
            'fault': self.fault,
            'pending': pending,
            'records': {name: list(self.sides[name].records) for name in SIDE_NAMES},
            'suppressed': {name: list(self.sides[name].suppressed) for name in SIDE_NAMES},
            'dropped': {name: list(self.sides[name].dropped) for name in SIDE_NAMES},
            'items': items,
            'only_current': only_current,
            'only_draft': only_draft,
            'only_current_tracks': [item['track'] for item in only_current],
            'only_draft_tracks': [item['track'] for item in only_draft],
            'only_current_records': sum(len(item['current']) for item in only_current),
            'only_draft_records': sum(len(item['draft']) for item in only_draft),
            'differences': differences,
            'settle': self._settle(),
            'approval': self.approval if approval_valid else None,
            'approval_valid': approval_valid,
        }
        return record

    def created(self):
        data = self.result()
        return {key: data[key] for key in (
            'id', 'preview', 'instance', 'state', 'close_reason', 'done',
            'compared_revision', 'baseline_revision', 'current_revision', 'projected_revision',
            'stale', 'stale_reason', 'comparison', 'comparison_label',
            'current_policy', 'candidate_policy', 'draft_policy', 'window_ms',
            'elapsed_ms', 'approval', 'approval_valid')} | {
            'url': f'/v1/preview/{self.id}'}


class Previews:
    limit = 32

    def __init__(self, engine):
        self.engine = engine
        self.sessions = OrderedDict()
        self.tokens = {}
        self.used = set()

    def create(self, candidate, expected, window_ms):
        with self.engine.changed:
            self.engine.require_running()
            self.engine.revisions.check(expected)
            session = Preview(self.engine, candidate, window_ms, self.engine.revisions.current)
            self.sessions[session.id] = session
            self.tokens[session.approval] = session.id
            while len(self.sessions) > self.limit:
                old_id, _ = self.sessions.popitem(last=False)
                for token, ident in tuple(self.tokens.items()):
                    if ident == old_id:
                        del self.tokens[token]
            return session

    def find(self, ident):
        if not isinstance(ident, str) or not ident:
            raise Rejected(404, '预演不存在')
        session_id = self.tokens.get(ident, ident)
        session = self.sessions.get(session_id)
        if session is None or session.instance != self.engine.journal.instance:
            raise Rejected(404, '预演不存在或已淘汰')
        return session

    def tick(self, now):
        for session in self.sessions.values():
            if session.observing:
                self._guard(session, session.tick, now)

    def observe(self, notice, now):
        for session in tuple(self.sessions.values()):
            if session.observing:
                self._guard(session, session.observe, notice, now)

    @staticmethod
    def _guard(session, action, *args):
        try:
            action(*args)
        except Exception as error:  # 预演故障不得拖停正式采集线程
            session.interruption = session.interruption or 'preview_fault'
            session.fault = str(error)
            session.observing = False
            session.closed_at = time.monotonic()
            session.close_reason = 'fault'

    def abort(self, reason):
        for session in self.sessions.values():
            if session.observing:
                session.interruption = session.interruption or reason
                session.observing = False
                session.closed_at = time.monotonic()
                session.close_reason = 'capture_stopped'

    def result(self, ident):
        with self.engine.changed:
            return self.find(ident).result()

    def listing(self):
        with self.engine.changed:
            return {'instance': self.engine.journal.instance,
                    'previews': [{'id': session.id, 'state': 'observing' if session.observing else 'closed',
                                  'compared_revision': session.baseline_revision,
                                  'stale': session.stale()}
                                 for session in self.sessions.values()]}

    def approve(self, approval, policy, expected):
        """在已持有 engine.changed 时核对预演凭证；旧对比不能批准新代次。"""
        session_id = self.tokens.get(approval, approval) if isinstance(approval, str) else None
        session = self.sessions.get(session_id)
        current = self.engine.revisions.current.revision
        if session is None or approval in self.used:
            raise Rejected(409, '预演凭证无法核对，请重新预演', current=current)
        if session.instance != self.engine.journal.instance:
            raise Rejected(409, '预演属于其他服务实例，请重新预演', current=current)
        if session.baseline_revision != current or current != expected:
            raise Rejected(409, '预演比较的代次已不是当前代次，须重新预演',
                           current=current, compared=session.baseline_revision)
        if policy != session.candidate:
            raise Rejected(409, '提交策略与预演比较的草案不一致，须重新预演',
                           current=current, compared=session.baseline_revision)
        self.used.add(approval)
        return session.id
