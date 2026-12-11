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
        self.deliver = deliver

    def emit(self, change, edition):
        if visible(change, edition):
            self.deliver(change)

    def expire(self, now):
        for cookie, half in tuple(self.pending.items()):
            if half.deadline <= now:
                del self.pending[cookie]
                self.emit(half.alone(), half.edition)

    def settle_root(self, root):
        for cookie, half in tuple(self.pending.items()):
            if half.edge.root == root:
                del self.pending[cookie]
                self.emit(half.alone(), half.edition)

    def discard(self):
        self.pending.clear()

    def accept(self, cookie, edge, origin, now, edition):
        half = Half(edge, origin, now + edition.policy.pair_ms / 1000, edition)
        if not cookie:
            self.emit(half.alone(), edition)
            return
        old = self.pending.pop(cookie, None)
        if old is not None:
            if old.origin != origin and old.deadline > now:
                before, after = (old.edge, edge) if old.origin else (edge, old.edge)
                self.emit(Change('move', old.edition.revision, before, after), old.edition)
                return
            self.emit(old.alone(), old.edition)
        if len(self.pending) >= self.ceiling:
            _, first = self.pending.popitem(last=False)
            self.emit(replace(first.alone(), reason='pair_capacity'), first.edition)
        self.pending[cookie] = half
