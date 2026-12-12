"""单连接持续接收。

接收方在一条 HTTP 连接上持续领取后续记录，确认位置由接收方自行保存，
断线后凭实例标识和最后确认位置重连续读。已写入客户端缓冲区但未被
接收方确认的字节不构成确认，因此服务端只按连接内尚未交付的位置推进，
连接断开即作废，绝不在同一连接上跳过位置。
"""
from dataclasses import asdict
from itertools import islice
import json
import time

from .model import Rejected

# 单批最多同帧条数，与分页接口的上限保持一致。
BATCH_LIMIT = 512
# 心跳参数允许范围（秒）。0 表示关闭心跳。
HEARTBEAT_MIN = 0
HEARTBEAT_MAX = 120


def parse(query):
    try:
        position = int(query['after']) if 'after' in query else None
        heartbeat = float(query.get('heartbeat', '15'))
    except ValueError as error:
        raise Rejected(400, '读取位置或心跳间隔无效') from error
    if position is not None and position < 0:
        raise Rejected(400, '读取位置不能为负')
    if not HEARTBEAT_MIN <= heartbeat <= HEARTBEAT_MAX:
        raise Rejected(400, '心跳间隔须为 0 至 120 秒')
    return position, query.get('instance'), heartbeat


def frame(item):
    return (json.dumps(item, ensure_ascii=True, separators=(',', ':')) + '\n').encode('utf-8')


def error_frame(rejected):
    return frame({'type': 'error', 'status': rejected.status,
                  'error': str(rejected), **rejected.details})


def open_headers(handler):
    handler.send_response(200)
    handler.send_header('Content-Type', 'application/x-ndjson; charset=utf-8')
    handler.send_header('Cache-Control', 'no-store')
    handler.send_header('X-Content-Type-Options', 'nosniff')
    # 持续连接随接收方断开而结束，不声明 Content-Length，也不做分块包装，
    # 每一帧是一行 JSON，接收方按行还原确认位置。
    handler.send_header('Connection', 'close')
    handler.end_headers()
    handler.close_connection = True
    # 长连接需要自行等待记录，不能沿用普通请求的 5 秒套接字超时。
    handler.request.settimeout(None)


def serve(handler, journal, changed, after, instance, heartbeat):
    """在当前连接上持续推送，直到接收方断开或位置不可续读。

    返回时响应头必然已经发出；起始位置不合法时在发头前抛出 Rejected，
    由普通错误路径回标准 HTTP 状态码。
    """
    with changed:
        if after is None:
            after = journal.first - 1
        # 起始位置在响应头发出前核对，失败直接抛出，由普通错误路径回 HTTP 状态码。
        journal.check_position(after, instance)
    open_headers(handler)
    handler.stream_headers_sent = True
    write = handler.wfile.write
    next_beat = time.monotonic() + heartbeat if heartbeat > 0 else None
    while True:
        with changed:
            # 每次被唤醒都重新核对边界：等待期间保留区可能缩容，
            # 过期与超前都必须显式终结，不能跳到新位置继续发。
            journal.check_position(after, instance)
            wait_for = None
            if journal.head <= after:
                if next_beat is not None:
                    wait_for = max(0.0, next_beat - time.monotonic())
                changed.wait(wait_for)
                journal.check_position(after, instance)
            offset = after - journal.first + 1
            records = tuple(islice(journal.entries, offset, offset + BATCH_LIMIT))
            if records:
                # 先在锁内取定本批的下一位置和当前边界，再在锁外写套接字。
                after = records[-1].sequence
                bounds = journal.bounds()
            else:
                bounds = journal.bounds()
        if records:
            # 写失败即接收方已断开；本批未被确认的位置不视为已交付，
            # 重连时仍由接收方持有的旧位置重新领取。
            write(frame({'type': 'records', **bounds,
                         'records': [asdict(record) for record in records]}))
            handler.wfile.flush()
            continue
        now = time.monotonic()
        if next_beat is not None and now >= next_beat:
            write(frame({'type': 'keepalive', **bounds}))
            handler.wfile.flush()
            next_beat = now + heartbeat
