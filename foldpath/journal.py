from collections import OrderedDict, deque
from dataclasses import dataclass
import uuid

from .model import Change, Rejected

@dataclass(frozen=True)
class Record:
    sequence: int
    change: Change

class Journal:
    def __init__(self, retention, changed):
        self.instance = uuid.uuid4().hex
        self.head = 0
        self.retention = retention
        self.entries = deque()
        self.changed = changed
        self.on_add = None
        self.last_revision = OrderedDict()
        self.first_revision = OrderedDict()

    @property
    def first(self):
        return self.head - len(self.entries) + 1

    def bounds(self):
        return {'instance': self.instance, 'first': self.first, 'head': self.head}

    def trim(self):
        while len(self.entries) > self.retention:
            self.entries.popleft()

    def resize(self, retention):
        self.retention = retention
        self.trim()
        self.notify()

    def notify(self):
        try:
            self.changed.notify_all()
        except RuntimeError:
            pass

    def add(self, change):
        self.head += 1
        self.entries.append(Record(self.head, change))
        self.trim()
        self.last_revision[change.revision] = self.head
        self.first_revision.setdefault(change.revision, self.head)
        while len(self.last_revision) > 64:
            stale = next(iter(self.last_revision))
            del self.last_revision[stale]
            self.first_revision.pop(stale, None)
        if self.on_add is not None:
            self.on_add(change.revision, self.head)
        self.notify()
        return self.head

    def last_position(self, revision):
        return self.last_revision.get(revision, 0)

    def first_position(self, revision):
        return self.first_revision.get(revision, 0)

    def check_position(self, after, instance):
        bounds = self.bounds()
        if instance is not None and instance != self.instance:
            raise Rejected(409, '游标属于不同的服务实例', **bounds)
        if after > self.head:
            raise Rejected(409, '位置已超出观测线', **bounds)
        if after < self.first - 1:
            raise Rejected(410, '该位置之前的记录已不在保留区间', **bounds)
