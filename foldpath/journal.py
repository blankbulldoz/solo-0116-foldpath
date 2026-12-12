from collections import deque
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
        self.changed.notify_all()

    def add(self, change):
        self.head += 1
        self.entries.append(Record(self.head, change))
        self.trim()
        self.changed.notify_all()
        return self.head

    def check_position(self, after, instance):
        bounds = self.bounds()
        if instance is not None and instance != self.instance:
            raise Rejected(409, '游标属于不同的服务实例', **bounds)
        if after > self.head:
            raise Rejected(409, '位置已超出观测线', **bounds)
        if after < self.first - 1:
            raise Rejected(410, '该位置之前的记录已不在保留区间', **bounds)
