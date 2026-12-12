from .model import Change, Rejected
from .options import Policy


def publish(engine, expected, raw):
    policy = Policy.parse(raw)
    with engine.changed:
        engine.require_running()
        engine.revisions.check(expected)
        previous = engine.revisions.current.revision
        record = engine.revisions.set(policy)
        engine.journal.resize(policy.retention)
        engine.settlement.retire(previous, record['revision'])
        return {**record, 'settling': engine.settlement.view(previous)}


def restore(engine, expected, revision):
    with engine.changed:
        engine.require_running()
        engine.revisions.check(expected)
        policy = engine.revisions.previous(revision)
        previous = engine.revisions.current.revision
        record = engine.revisions.set(policy, restored_from=revision)
        engine.journal.resize(policy.retention)
        engine.settlement.retire(previous, record['revision'])
        return {**record, 'settling': engine.settlement.view(previous)}


def reattach(engine, name, coverage):
    with engine.changed:
        engine.require_running()
        root = engine.roots.reopen(name, coverage)
        engine.journal.add(Change('coverage_opened', engine.revisions.current.revision,
                                  root=root.name, coverage=root.coverage))
        return root.present()


def fields(data, *keys):
    if set(data) != set(keys):
        raise Rejected(400, '请求字段不完整或含未知项')
    return tuple(data[key] for key in keys)
