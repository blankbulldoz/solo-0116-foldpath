from collections import deque
from dataclasses import dataclass, field
import uuid

from .model import Change, Rejected


def roots_of(change):
    names = []
    if change.before is not None:
        names.append(change.before.root)
    if change.after is not None and change.after.root not in names:
        names.append(change.after.root)
    if change.root is not None and change.root not in names:
        names.append(change.root)
    return names


@dataclass(frozen=True)
class Record:
    sequence: int
    change: Change


@dataclass
class Overlay:
    promise: int
    records: deque = field(default_factory=deque)


class Journal:
    def __init__(self, policy, changed, roots):
        self.instance = uuid.uuid4().hex
        self.head = 0
        self.retention = policy.retention
        self.entries = deque()
        self.changed = changed
        self.root_names = tuple(roots)
        self.dropped = {name: 0 for name in self.root_names}
        self.overlays = {}
        self.set_promises(getattr(policy, 'root_retention', None) or {}, notify=False)

    @property
    def first(self):
        return self.head - len(self.entries) + 1

    @property
    def promises(self):
        return {name: overlay.promise for name, overlay in self.overlays.items()}

    def bounds(self):
        return {'instance': self.instance, 'first': self.first, 'head': self.head}

    def trim(self):
        while len(self.entries) > self.retention:
            record = self.entries.popleft()
            for name in roots_of(record.change):
                if name in self.overlays:
                    continue
                if record.sequence > self.dropped.get(name, 0):
                    self.dropped[name] = record.sequence

    def resize(self, retention):
        self.retention = retention
        self.trim()
        self.changed.notify_all()

    def set_promises(self, mapping, notify=True):
        for name in self.root_names:
            target = mapping.get(name)
            overlay = self.overlays.get(name)
            if target is None:
                if overlay is not None:
                    self.retire(name, overlay)
                continue
            if overlay is None:
                overlay = Overlay(target)
                self.overlays[name] = overlay
                self.dropped[name] = max(self.dropped.get(name, 0), self.first - 1)
            overlay.promise = target
            threshold = overlay.records[-1].sequence if overlay.records else self.dropped.get(name, 0)
            for record in self.entries:
                if record.sequence > threshold and name in roots_of(record.change):
                    overlay.records.append(record)
            self.trim_overlay(name, overlay)
        if notify:
            self.changed.notify_all()

    def retire(self, name, overlay):
        self.dropped[name] = max(self.dropped.get(name, 0), self.first - 1)
        del self.overlays[name]

    def trim_overlay(self, name, overlay):
        while len(overlay.records) > overlay.promise:
            record = overlay.records.popleft()
            if record.sequence > self.dropped.get(name, 0):
                self.dropped[name] = record.sequence

    def add(self, change):
        self.head += 1
        record = Record(self.head, change)
        self.entries.append(record)
        for name in roots_of(change):
            overlay = self.overlays.get(name)
            if overlay is not None:
                overlay.records.append(record)
                self.trim_overlay(name, overlay)
        self.trim()
        self.changed.notify_all()

    def check_position(self, after, instance):
        bounds = self.bounds()
        if instance is not None and instance != self.instance:
            raise Rejected(409, '游标属于不同的服务实例', **bounds)
        if after > self.head:
            raise Rejected(409, '位置已超出观测线', **bounds)
        if after < self.first - 1:
            raise Rejected(410, '该位置之前的记录已不在保留区间', **bounds)

    def floor(self, name):
        if name in self.overlays:
            return self.dropped.get(name, 0)
        return max(self.dropped.get(name, 0), self.first - 1)

    def scope_line(self, name):
        overlay = self.overlays.get(name)
        if overlay is not None and overlay.records:
            return overlay.records[0].sequence
        return self.floor(name) + 1

    def check_scope(self, after, instance, name):
        details = {'instance': self.instance, 'root': name,
                   'first': self.scope_line(name), 'head': self.head}
        if instance is not None and instance != self.instance:
            raise Rejected(409, '游标属于不同的服务实例', **details)
        if after > self.head:
            raise Rejected(409, '位置已超出观测线', **details)
        if after < self.floor(name):
            raise Rejected(410, '该目录保留承诺之前的记录已不再保留', **details)

    def scope_has_after(self, name, after):
        overlay = self.overlays.get(name)
        if overlay is not None:
            return bool(overlay.records) and overlay.records[-1].sequence > after
        for record in reversed(self.entries):
            if record.sequence <= after:
                return False
            if name in roots_of(record.change):
                return True
        return False

    def scope_records(self, name, after, limit):
        overlay = self.overlays.get(name)
        records = []
        if overlay is not None:
            for record in overlay.records:
                if record.sequence > after:
                    records.append(record)
                    if len(records) >= limit:
                        break
            return tuple(records)
        for record in self.entries:
            if record.sequence <= after:
                continue
            if name in roots_of(record.change):
                records.append(record)
                if len(records) >= limit:
                    break
        return tuple(records)
