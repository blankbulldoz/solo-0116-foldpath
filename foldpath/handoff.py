from dataclasses import asdict
import json


def capture(engine):
    with engine.changed:
        header = {'format': 'foldpath-lines/1', **engine.journal.bounds(),
                  'revision': engine.revisions.current.revision}
        records = tuple(engine.journal.entries)
    return header, records


def encode(header, records):
    yield line(header)
    for record in records:
        yield line(asdict(record))


def line(item):
    return (json.dumps(item, ensure_ascii=True, separators=(',', ':')) + '\n').encode('utf-8')
