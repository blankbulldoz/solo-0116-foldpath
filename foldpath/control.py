from dataclasses import asdict

from .model import Change, Rejected
from .options import Policy


def publish(engine, expected, raw):
    policy = Policy.parse(raw)
    with engine.changed:
        engine.require_running()
        engine.revisions.check(expected)
        record = engine.revisions.set(policy)
        engine.journal.resize(policy.retention)
        return record


def restore(engine, expected, revision):
    with engine.changed:
        engine.require_running()
        engine.revisions.check(expected)
        policy = engine.revisions.previous(revision)
        record = engine.revisions.set(policy, restored_from=revision)
        engine.journal.resize(policy.retention)
        return record


def reattach(engine, name, coverage):
    with engine.changed:
        engine.require_running()
        root, prior, identity = engine.roots.reopen(name, coverage)
        opened_at = engine.journal.add(Change('coverage_opened', engine.revisions.current.revision,
                                              root=root.name, coverage=root.coverage))
        # 只有重接真正成功才签发凭证；被拒绝的旧覆盖请求不会留下任何凭证。
        voucher = engine.vouchers.issue(
            instance=engine.journal.instance, root=root, path=root.path,
            revision=engine.revisions.current.revision, prior=prior,
            identity=identity, opened_at=opened_at)
        return {**root.present(), 'voucher': asdict(voucher)}

def fields(data, *keys):
    if set(data) != set(keys):
        raise Rejected(400, '请求字段不完整或含未知项')
    return tuple(data[key] for key in keys)
