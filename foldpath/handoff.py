"""冻结切面交接件：同时产出 foldpath-lines/1 与 foldpath-lines/2。

v1 保持历史字节约定（ASCII 转义的 JSON Lines），供离线旧接收机继续使用。
v2 在同样的 JSON Lines 骨架上加入 SHA-256 散列链：每条记录的摘要绑定上一条
摘要、自身序号与规范化负载，头部摘要再把区间元数据和整条链的根摘要绑定。
内容被改、记录被换序、条目缺失或头部被换都会让离线校验失败。
"""
from dataclasses import asdict, dataclass
import hashlib
import json

V1 = 'foldpath-lines/1'
V2 = 'foldpath-lines/2'
FORMATS = (V1, V2)
EMPTY_DIGEST = 'sha256:' + hashlib.sha256(b'').hexdigest()


def canonical(item):
    """校验双方共用的规范化 JSON：排序键、紧凑分隔、原始 UTF-8。"""
    return json.dumps(item, ensure_ascii=False, separators=(',', ':'),
                      sort_keys=True).encode('utf-8')


def chain_digest(previous, sequence, payload):
    """散列链一环：上一环摘要 + 序号 + 规范化负载，各自换行定界。"""
    body = previous.encode('utf-8') + b'\n' + str(sequence).encode('ascii')
    body += b'\n' + canonical(payload) + b'\n'
    return 'sha256:' + hashlib.sha256(body).hexdigest()


def header_digest(core):
    return 'sha256:' + hashlib.sha256(canonical(core) + b'\n').hexdigest()


@dataclass(frozen=True)
class FrozenCut:
    """一次捕获得到的冻结切面，两种格式都只能从它派生。"""
    header: dict
    records: tuple
    root_digest: str


def capture(engine):
    with engine.changed:
        header = {**engine.journal.bounds(),
                  'revision': engine.revisions.current.revision}
        records = tuple(asdict(record) for record in engine.journal.entries)
    root = EMPTY_DIGEST
    for record in records:
        root = chain_digest(root, record['sequence'], record)
    return FrozenCut(header, records, root)


def v1_header(cut):
    return {'format': V1, **cut.header}


def v2_header(cut):
    core = {'format': V2, **cut.header, 'count': len(cut.records),
            'root': cut.root_digest}
    return {**core, 'digest': header_digest(core)}


def line_v1(item):
    return (json.dumps(item, ensure_ascii=True, separators=(',', ':')) + '\n').encode('utf-8')


def line_v2(item):
    return (json.dumps(item, ensure_ascii=False, separators=(',', ':')) + '\n').encode('utf-8')


def encode_v1(cut):
    yield line_v1(v1_header(cut))
    for record in cut.records:
        yield line_v1(record)


def encode_v2(cut):
    yield line_v2(v2_header(cut))
    previous = EMPTY_DIGEST
    for record in cut.records:
        previous = chain_digest(previous, record['sequence'], record)
        yield line_v2({'digest': previous, 'payload': record})


def bundle(cut, boundary):
    """同一冻结切面的双格式 multipart 包，部件自带格式与切面摘要。"""
    versions = ((V1, 'foldpath-handoff.jsonl', 'application/x-ndjson; charset=utf-8', encode_v1),
                (V2, 'foldpath-handoff-v2.jsonl', 'application/x-ndjson; charset=utf-8', encode_v2))
    marker = ('--' + boundary).encode('ascii')
    for version, filename, content_type, encoder in versions:
        head = (marker + b'\r\n'
                + f'Content-Type: {content_type}\r\n'.encode('ascii')
                + f'Content-Disposition: attachment; filename="{filename}"\r\n'.encode('ascii')
                + f'X-Foldpath-Format: {version}\r\n'.encode('ascii')
                + f'X-Foldpath-Cut: {cut.root_digest}\r\n'.encode('ascii')
                + b'\r\n')
        yield head
        for block in encoder(cut):
            yield block
        yield b'\r\n'
    yield marker + b'--\r\n'
