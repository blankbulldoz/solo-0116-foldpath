"""持续接收演练：一条连接跟随后续记录，断线凭确认位置续读。"""
import json
import threading
import time

from .produce import whirl


class StreamSocket:
    """把持续流套接字包装成逐帧读取器。"""

    def __init__(self, sock, leftover=b''):
        self.sock = sock
        self.buffer = leftover

    def read_frame(self):
        while b'\n' not in self.buffer:
            chunk = self.sock.recv(4096)
            if not chunk:
                return None
            self.buffer += chunk
        line, self.buffer = self.buffer.split(b'\n', 1)
        return json.loads(line.decode())

    def close(self):
        self.sock.close()


def records_from(frame):
    return [item['sequence'] for item in frame['records']]


def follow(stream, until, deadline=15):
    """从持续流收集序号，直到确认位置到达 until 或收到错误/关闭。"""
    seen = []
    end = time.monotonic() + deadline
    while time.monotonic() < end:
        frame = stream.read_frame()
        if frame is None:
            break
        if frame['type'] == 'error':
            raise AssertionError(f"持续流被显式终结: {frame}")
        if frame['type'] != 'records':
            continue
        seen.extend(records_from(frame))
        if frame['head'] >= until:
            return seen
    raise AssertionError('持续流等待目标位置超时')


def stream(session, contrast):
    # 抑制纯隐藏写入，使每次「写隐藏文件再移入」只交付一条 move。
    session.publish(hide_dot=True, retention=32 if contrast else 256)
    origin = session.desk()
    instance = origin['instance']

    fast = session.stream(origin['head'], instance)
    slow = session.stream(origin['head'], instance)

    # 生产流在独立线程推进，两个接收方在主线程读取。
    producer = threading.Thread(target=whirl, args=(session.base, 120, .004, '持续'))
    producer.start()

    # 慢端先读 6 条就断开，确认位置停在第 6 条；缓冲里未处理的字节不算确认。
    slow_seen = []
    while len(slow_seen) < 6:
        frame = slow.read_frame()
        if frame['type'] == 'error':
            raise AssertionError(f"慢端持续流被终结: {frame}")
        if frame['type'] == 'records':
            slow_seen.extend(records_from(frame))
    confirmed = slow_seen[-1]
    slow.close()
    assert slow_seen == list(range(1, 7))

    # 快端始终保持同一条连接跟随，直到拿全 120 条。
    fast_seen = follow(fast, 120)
    producer.join()
    assert fast_seen == list(range(1, 121))

    if contrast:
        # 保留仅 32 条，位置 6 已被挤出：重连须明确 410 并给出不可续读范围。
        rejected = session.get(f'/v1/stream?after={confirmed}&instance={instance}', status=410)
        assert rejected['first'] > confirmed
        outcome = {'reconnect': 410, 'retained_from': rejected['first'], 'head': rejected['head']}
    else:
        # 保留充足时凭确认位置重连，续上之后无缺号和重号。
        resumed = session.stream(confirmed, instance)
        more = follow(resumed, 120)
        resumed.close()
        joined = slow_seen + [seq for seq in more if seq > confirmed]
        assert joined == list(range(1, 121))
        outcome = {'reconnect': 200, 'resumed_from': confirmed + 1, 'head': session.desk()['head']}
    fast.close()

    desk = session.desk()
    assert desk['process']['pid'] == origin['process']['pid']
    assert desk['process']['start_ticks'] == origin['process']['start_ticks']
    # 慢端停读期间分页接口照常工作且保留窗连续。
    page = session.get('/v1/feed?limit=512')
    window = [item['sequence'] for item in page['records']]
    assert window == list(range(page['first'], page['head'] + 1))
    return {'fast_in_order': fast_seen == list(range(1, 121)), 'slow_confirmed': confirmed,
            **outcome, 'paged_window': [window[0], window[-1]],
            'same_process': desk['process']['pid'] == origin['process']['pid']}
