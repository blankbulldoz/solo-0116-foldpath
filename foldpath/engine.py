from dataclasses import asdict
from threading import Condition, Event, Thread
import os
import time

from .counters import Counters, process
from .ingest import ingest
from .journal import Journal
from .kernel_events import LOSS
from .linux_watch import LinuxWatch
from .model import Change, Rejected
from .pairing import Pairing
from .revisions import Revisions
from .roots import Roots

class Engine:
    def __init__(self, mapping):
        self.source = LinuxWatch()
        self.changed = Condition()
        self.finished = Event()
        self.revisions = Revisions()
        self.stats = Counters()
        self.journal = Journal(self.revisions.current.policy.retention, self.changed)
        self.pairing = Pairing(self.journal.add)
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
        except (OSError, ValueError) as error:
            with self.changed:
                self.stats.failure = str(error)
                self.pairing.discard()
                self.journal.add(Change('capture_gap', self.revisions.current.revision, reason='capture_stopped'))

    def require_running(self):
        if self.stats.failure is not None:
            raise Rejected(503, '采集线程已停止')

    def switch(self, name, expected, raw_path):
        with self.changed:
            self.require_running()
            root, directory, identity, path = self.roots.inspect_switch(name, expected, raw_path)
            try:
                watch = self.source.add(directory)
            except OSError as error:
                raise Rejected(409, '候选路径无法建立监听', errno=error.errno) from error
            finally:
                os.close(directory)
            old_watch = root.watch
            try:
                now = time.monotonic()
                self.source.remove(old_watch)
                deferred = []
                while True:
                    batch = self.source.receive()
                    if not batch:
                        break
                    self.stats.reads += 1
                    self.stats.notices += len(batch)
                    for notice in batch:
                        if notice.watch == watch:
                            deferred.append(notice)
                        elif notice.watch == old_watch and notice.mask & LOSS:
                            continue  # 旧监听随换接退役：其注销与并发失联不按失联结清
                        else:
                            ingest(self, notice, now)
                if root.watch is None:
                    raise Rejected(409, '采集断点，换接未生效')
                self.roots.commit_switch(root, watch, identity, path)
                self.journal.add(Change('coverage_switched', self.revisions.current.revision,
                                        root=root.name, coverage=root.coverage))
                for notice in deferred:
                    ingest(self, notice, now)
            except BaseException:
                if self.roots.by_watch.get(watch) is not root:
                    self.source.remove(watch)
                raise
            return root.present()

    def summary(self):
        with self.changed:
            return {**self.journal.bounds(), 'revision': asdict(self.revisions.current),
                    'roots': [root.present() for root in self.roots.by_name.values()],
                    'capture': {**asdict(self.stats), 'pending': len(self.pairing.pending)},
                    'process': process(self.source.fd)}

    def close(self):
        self.finished.set()
        self.worker.join()
        self.source.close()
