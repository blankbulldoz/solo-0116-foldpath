from dataclasses import asdict
from threading import Condition, Event, Thread
import time

from .counters import Counters, process
from .ingest import ingest
from .journal import Journal
from .linux_watch import LinuxWatch
from .model import Change, Rejected
from .pairing import Pairing
from .revisions import Revisions
from .roots import Roots
from .settlement import Settlement

class Engine:
    def __init__(self, mapping):
        self.source = LinuxWatch()
        self.changed = Condition()
        self.finished = Event()
        self.revisions = Revisions()
        self.stats = Counters()
        self.journal = Journal(self.revisions.current.policy.retention, self.changed)
        self.pairing = Pairing(self.journal.add)
        self.settlement = Settlement(self.journal, self.pairing.pending_count)
        self.journal.on_add = self.settlement.record_added
        try:
            self.roots = Roots(mapping, self.source)
            self.worker = Thread(target=self.run, name='foldpath-capture', daemon=True)
            self.worker.start()
        except BaseException:
            self.source.close()
            raise

    def run(self):
        try:
            while not self.finished.is_set():
                ready = self.source.readable(.02)
                with self.changed:
                    now = time.monotonic()
                    self.pairing.expire(now)
                    if ready:
                        batch = self.source.receive()
                        self.stats.reads += 1
                        self.stats.notices += len(batch)
                        for notice in batch:
                            ingest(self, notice, now)
                    self.settlement.sweep()
        except (OSError, ValueError) as error:
            with self.changed:
                self.stats.failure = str(error)
                self.pairing.discard()
                self.journal.add(Change('capture_gap', self.revisions.current.revision, reason='capture_stopped'))
                self.settlement.sweep()

    def require_running(self):
        if self.stats.failure is not None:
            raise Rejected(503, '采集线程已停止')

    def summary(self):
        with self.changed:
            edition = self.revisions.current
            return {**self.journal.bounds(), 'revision': asdict(edition),
                    'settlement': self.settlement.summary(),
                    'roots': [root.present() for root in self.roots.by_name.values()],
                    'capture': {**asdict(self.stats), 'pending': len(self.pairing.pending)},
                    'process': process(self.source.fd)}

    def close(self):
        self.finished.set()
        self.worker.join()
        self.source.close()
