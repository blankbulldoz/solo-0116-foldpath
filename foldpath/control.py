from .model import Change, Rejected
from .options import Policy
from .preview import DEFAULT_WINDOW_MS, MAX_WINDOW_MS, MIN_WINDOW_MS


def publish(engine, expected, raw, approval=None):
    policy = Policy.parse(raw)
    with engine.changed:
        engine.require_running()
        engine.revisions.check(expected)
        if approval is not None:
            engine.previews.approve(approval, policy, expected)
        record = engine.revisions.set(policy)
        engine.journal.resize(policy.retention)
        return record


def preview(engine, expected, raw, window_ms=None):
    policy = Policy.parse(raw)
    if type(expected) is not int:
        raise Rejected(400, '须提供整数策略代次')
    if window_ms is None:
        window_ms = DEFAULT_WINDOW_MS
    if type(window_ms) is not int or not MIN_WINDOW_MS <= window_ms <= MAX_WINDOW_MS:
        raise Rejected(400, f'预演窗口须为 {MIN_WINDOW_MS} 至 {MAX_WINDOW_MS} 毫秒整数')
    session = engine.previews.create(policy, expected, window_ms)
    return session.created()


def preview_listing(engine):
    return engine.previews.listing()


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
        root = engine.roots.reopen(name, coverage)
        engine.journal.add(Change('coverage_opened', engine.revisions.current.revision,
                                  root=root.name, coverage=root.coverage))
        return root.present()


def fields(data, *keys):
    if set(data) != set(keys):
        raise Rejected(400, '请求字段不完整或含未知项')
    return tuple(data[key] for key in keys)
