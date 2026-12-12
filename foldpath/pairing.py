from collections import OrderedDict
from dataclasses import dataclass, replace

from .model import Change, Edge
from .revisions import Edition
from .visibility import visible

@dataclass(frozen=True)
class Half:
    edge: Edge
    origin: bool
    deadline: float
    edition: Edition

    def alone(self):
        return Change('moved_out' if self.origin else 'moved_in', self.edition.revision,
                      before=self.edge if self.origin else None,
                      after=None if self.origin else self.edge)

class Pairing:
    ceiling = 4096

    def __init__(self, deliver):
        self.pending = OrderedDict()
        self.counts = {}
        self.deliver = deliver

    def emit(self, change, edition):
        if visible(change, edition):
            self.deliver(change)

    def hold(self, cookie, half):
        self.pending[cookie] = half
        self.counts[half.edition.revision] = self.counts.get(half.edition.revision, 0) + 1

    def release(self, cookie):
        half = self.pending.pop(cookie)
        revision = half.edition.revision
        self.counts[revision] -= 1
        if not self.counts[revision]:
            del self.counts[revision]
        return half

    def expire(self, now):
        for cookie, half in tuple(self.pending.items()):
            if half.deadline <= now:
                self.release(cookie)
                self.emit(half.alone(), half.edition)

    def settle_root(self, root):
        for cookie, half in tuple(self.pending.items()):
            if half.edge.root == root:
                self.release(cookie)
                self.emit(half.alone(), half.edition)

    def discard(self):
        self.pending.clear()
        self.counts.clear()

    def pending_count(self, revision):
        return self.counts.get(revision, 0)

    def accept(self, cookie, edge, origin, now, edition):
        half = Half(edge, origin, now + edition.policy.pair_ms / 1000, edition)
        if not cookie:
            self.emit(half.alone(), edition)
            return
        old = self.release(cookie) if cookie in self.pending else None
        if old is not None:
            if old.origin != origin and old.deadline > now:
                before, after = (old.edge, edge) if old.origin else (edge, old.edge)
                self.emit(Change('move', old.edition.revision, before, after), old.edition)
                return
            self.emit(old.alone(), old.edition)
        if len(self.pending) >= self.ceiling:
            cookie, first = next(iter(self.pending.items()))
            self.release(cookie)
            self.emit(replace(first.alone(), reason='pair_capacity'), first.edition)
        self.hold(cookie, half)
