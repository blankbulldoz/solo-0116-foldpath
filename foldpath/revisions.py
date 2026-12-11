from collections import OrderedDict
from dataclasses import asdict, dataclass

from .model import Rejected
from .options import Policy

@dataclass(frozen=True)
class Edition:
    revision: int
    policy: Policy
    restored_from: int | None = None

class Revisions:
    def __init__(self):
        self.current = Edition(1, Policy())
        self.history = OrderedDict({1: self.current})

    def check(self, expected):
        if type(expected) is not int:
            raise Rejected(400, '须提供整数策略代次')
        if self.current.revision != expected:
            raise Rejected(409, '策略代次已变', current=self.current.revision)

    def set(self, policy, restored_from=None):
        self.current = Edition(self.current.revision + 1, policy, restored_from)
        self.history[self.current.revision] = self.current
        if len(self.history) > 32:
            self.history.popitem(last=False)
        return asdict(self.current)

    def previous(self, revision):
        if type(revision) is not int:
            raise Rejected(400, '须提供整数历史代次')
        if revision not in self.history:
            raise Rejected(404, '历史策略已不在保留区间')
        return self.history[revision].policy

    def snapshot(self):
        return {'current': asdict(self.current), 'history': [asdict(item) for item in self.history.values()]}
