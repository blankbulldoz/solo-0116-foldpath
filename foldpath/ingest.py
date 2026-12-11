from . import kernel_events as masks
from .model import Change, Edge


def ingest(engine, notice, now):
    edition = engine.revisions.current
    if notice.mask & masks.OVERFLOW:
        engine.stats.overflows += 1
        engine.pairing.discard()
        engine.journal.add(Change('capture_gap', edition.revision, reason='kernel_overflow'))
        for attached in tuple(engine.roots.by_watch.values()):
            engine.roots.detach(attached)
            engine.journal.add(Change('coverage_lost', edition.revision, root=attached.name,
                                      coverage=attached.coverage, reason='kernel_overflow'))
        return
    root = engine.roots.by_watch.get(notice.watch)
    if root is None:
        return
    if notice.mask & masks.LOSS:
        engine.pairing.settle_root(root.name)
        engine.roots.detach(root)
        engine.journal.add(Change('coverage_lost', edition.revision, root=root.name,
                                  coverage=root.coverage, reason='directory_detached'))
        return
    if notice.mask & masks.ISDIR or not notice.name:
        return
    edge = Edge(root.name, root.coverage, notice.name)
    if notice.mask & (masks.MOVED_FROM | masks.MOVED_TO):
        engine.pairing.accept(notice.cookie, edge, bool(notice.mask & masks.MOVED_FROM), now, edition)
    elif notice.mask & masks.CLOSE_WRITE:
        engine.pairing.emit(Change('write', edition.revision, after=edge), edition)
    elif notice.mask & masks.DELETE:
        engine.pairing.emit(Change('remove', edition.revision, before=edge), edition)
