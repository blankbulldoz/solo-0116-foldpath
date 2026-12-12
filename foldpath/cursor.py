from dataclasses import asdict
from itertools import islice
import time

from .model import Rejected


def fetch(journal, changed, after, instance, limit, wait, root=None):
    deadline = time.monotonic() + wait
    with changed:
        if root is not None:
            return scoped(journal, root, after, instance, limit, deadline)
        if after is None:
            after = journal.first - 1
        while True:
            journal.check_position(after, instance)
            remaining = deadline - time.monotonic()
            if journal.head > after or remaining <= 0:
                break
            changed.wait(remaining)
        offset = after - journal.first + 1
        records = tuple(islice(journal.entries, offset, offset + limit))
        result = {**journal.bounds(), 'next': records[-1].sequence if records else after}
    result['records'] = [asdict(record) for record in records]
    return result


def scoped(journal, root, after, instance, limit, deadline):
    if root not in journal.root_names:
        raise Rejected(404, '未知目录根', root=root)
    if after is None:
        after = journal.floor(root)
    while True:
        journal.check_scope(after, instance, root)
        remaining = deadline - time.monotonic()
        if journal.scope_has_after(root, after) or remaining <= 0:
            break
        journal.changed.wait(remaining)
    records = journal.scope_records(root, after, limit)
    result = {'instance': journal.instance, 'root': root, 'first': journal.scope_line(root),
              'head': journal.head, 'next': records[-1].sequence if records else after,
              'records': [asdict(record) for record in records]}
    return result


def parse(query):
    try:
        position = int(query['after']) if 'after' in query else None
        limit = int(query.get('limit', '100'))
        wait = float(query.get('wait', '0'))
    except ValueError as error:
        raise Rejected(400, '读取位置、条数或等待时间无效') from error
    if (position is not None and position < 0) or not 1 <= limit <= 512 or not 0 <= wait <= 2:
        raise Rejected(400, '读取参数超出允许范围')
    root = query.get('root')
    if root is not None and not root:
        raise Rejected(400, '目录根名不能为空')
    return position, query.get('instance'), limit, wait, root
