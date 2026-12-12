from .model import Change, Rejected
from .options import Policy


def publish(engine, expected, raw):
    policy = Policy.parse(raw)
    with engine.changed:
        engine.require_running()
        engine.revisions.check(expected)
        unknown = set(policy.root_retention) - set(engine.journal.root_names)
        if unknown:
            raise Rejected(404, '保留承诺引用了未知目录根', roots=sorted(unknown))
        record = engine.revisions.set(policy)
        engine.journal.set_promises(policy.root_retention)
        engine.journal.resize(policy.retention)
        return record


def restore(engine, expected, revision):
    with engine.changed:
        engine.require_running()
        engine.revisions.check(expected)
        policy = engine.revisions.previous(revision)
        record = engine.revisions.set(policy, restored_from=revision)
        engine.journal.set_promises(policy.root_retention)
        engine.journal.resize(policy.retention)
        return record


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
