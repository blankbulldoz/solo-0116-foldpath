from collections import OrderedDict
from dataclasses import dataclass
import time

from .model import Rejected

@dataclass
class Retirement:
    revision: int
    superseded_by: int
    initial: int
    mark: int
    settled: bool = False
    through: int | None = None

class Settlement:
    """追踪退场代次，直到其最后一条记录已经进入历史。

    退场时代次已经留下的最后位置作为起点；退场后旧代半边到期、配对或被丢弃
    仍会产生旧代记录，每新增一条就后移。只有旧代已无待定半边才算结清，此时
    through 就是看全旧版必须读到的位置，initial 是该代第一条记录的位置。结清后
    记录仍可能被保留缩容淘汰，因此 readable 另行判断整段旧版是否还在保留区内。
    """

    ceiling = 64

    def __init__(self, journal, pending_for):
        self.journal = journal
        self.pending_for = pending_for
        self.retirements = OrderedDict()

    def retire(self, revision, superseded_by):
        self.retirements[revision] = Retirement(revision, superseded_by,
                                                self.journal.first_position(revision),
                                                self.journal.last_position(revision))
        self.prune()
        self.sweep()
        return self.view(revision)

    def record_added(self, revision, sequence):
        record = self.retirements.get(revision)
        if record is not None:
            if not record.initial:
                record.initial = sequence
            if sequence > record.mark:
                record.mark = sequence
        self.sweep()

    def sweep(self):
        changed = False
        for record in self.retirements.values():
            if not record.settled and self.pending_for(record.revision) == 0:
                self.finalize(record)
                changed = True
        if changed:
            # 结清可能不伴随新记录（如隐藏名半边被抑制），仍须唤醒等待者。
            self.journal.notify()

    def finalize(self, record):
        """旧代所有半边已有结论时冻结收尾位置；结清后不再回写。"""
        record.settled = True
        record.through = record.mark
        return record

    def prune(self):
        while len(self.retirements) > self.ceiling:
            stale = next((revision for revision, record in self.retirements.items()
                          if record.settled), next(iter(self.retirements)))
            del self.retirements[stale]

    def readable(self, record):
        """整段旧版（首条到收尾位置）是否仍能从头读到；没有记录时视为读全。"""
        return record.settled and (record.initial == 0 or record.initial >= self.journal.first)

    def view(self, revision):
        record = self.retirements[revision]
        return {'revision': record.revision, 'superseded_by': record.superseded_by,
                'settled': record.settled, 'from': record.initial, 'through': record.through,
                'pending': self.pending_for(record.revision),
                'readable': self.readable(record)}

    def summary(self):
        views = [self.view(revision) for revision in self.retirements]
        settled = all(item['settled'] for item in views)
        return {**self.journal.bounds(), 'settled': settled,
                'through': (max(item['through'] for item in views) if settled and views else None),
                'pending': sum(item['pending'] for item in views),
                'readable': settled and all(item['readable'] for item in views),
                'retirements': views}


def settle_view(engine, changed, raw):
    """读取全部退场代次的收尾结论，或指定一个代次。"""
    with changed:
        if 'revision' not in raw:
            return engine.settlement.summary()
        try:
            revision = int(raw['revision'])
        except ValueError as error:
            raise Rejected(400, '退场代次须为整数') from error
        if revision not in engine.settlement.retirements:
            raise Rejected(404, '该代次没有退场记录')
        return engine.settlement.view(revision)


def await_settlement(engine, revision, wait):
    """等待指定退场代次结清；wait 为秒数，0 表示只看当前结论。"""
    if type(revision) is not int:
        raise Rejected(400, '须提供整数退场代次')
    if type(wait) not in (int, float) or not 0 <= wait <= 2:
        raise Rejected(400, '等待时间须为 0 至 2 秒')
    deadline = time.monotonic() + wait
    with engine.changed:
        if revision not in engine.settlement.retirements:
            raise Rejected(404, '该代次没有退场记录')
        while True:
            view = engine.settlement.view(revision)
            if view['settled']:
                return view
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise Rejected(409, '等待收尾超时', **view)
            engine.changed.wait(remaining)
