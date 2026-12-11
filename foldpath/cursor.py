from dataclasses import asdict
from itertools import islice
import time

from .model import Rejected


def fetch(journal, changed, after, instance, limit, wait):
    deadline = time.monotonic() + wait
    with changed:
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


def parse(query):
    try:
        position = int(query['after']) if 'after' in query else None
        limit = int(query.get('limit', '100'))
        wait = float(query.get('wait', '0'))
    except ValueError as error:
        raise Rejected(400, '读取位置、条数或等待时间无效') from error
    if (position is not None and position < 0) or not 1 <= limit <= 512 or not 0 <= wait <= 2:
        raise Rejected(400, '读取参数超出允许范围')
    return position, query.get('instance'), limit, wait
