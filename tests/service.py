"""耦合回归共用的真实服务、连续读者与断言辅助。"""

from __future__ import annotations

import json
import select
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen


class RegressionFailure(AssertionError):
    """回归断言失败，附带可复核的现场。"""


@dataclass(frozen=True)
class Sample:
    sequence: int
    change: dict
    arrived: float


def edges(change):
    return [edge for edge in (change['before'], change['after']) if edge is not None]


class Service:
    """启动一个真实 ``python -m foldpath`` 实例，只经 HTTP 和文件系统交互。"""

    def __init__(self, base=None):
        self.temp = None if base is not None else tempfile.TemporaryDirectory(
            prefix='foldpath-regress-')
        self.base = Path(base if base is not None else self.temp.name)
        self.process = subprocess.Popen(
            [sys.executable, '-m', 'foldpath', '--demo', str(self.base), '--port', '0'],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            if not select.select([self.process.stdout], [], [], 10)[0]:
                stderr = self.process.stderr.read() if self.process.stderr else ''
                raise RuntimeError(f'回归服务启动超时：{stderr[:400]}')
            startup = self.process.stdout.readline().strip()
            self.url = 'http://' + startup.split()[1].split('，')[0]
        except BaseException:
            self.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def close(self):
        if self.process.poll() is None:
            self.process.terminate()
        try:
            self.process.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.communicate(timeout=5)
        if self.temp is not None:
            self.temp.cleanup()

    # -- HTTP -------------------------------------------------------------

    def call(self, path, payload=None, raw=False):
        """返回 (状态码, 解析后的响应)；4xx/5xx 不抛异常，交给调用方断言。"""
        data = None if payload is None else json.dumps(payload).encode()
        request = Request(self.url + path, data=data,
                          headers={'Content-Type': 'application/json'})
        try:
            response = urlopen(request, timeout=10)
        except HTTPError as error:
            response = error
        with response:
            body = response.read()
            return response.code, (body if raw else json.loads(body))

    def get(self, path, payload=None, status=200, raw=False):
        code, body = self.call(path, payload, raw=raw)
        if code != status:
            raise RegressionFailure(
                f'{path} 期望 {status}，实际 {code}: {body if raw else json.dumps(body)[:400]}')
        return body

    # -- 文件动作 ---------------------------------------------------------

    def write(self, root, name, payload=b'foldpath regression'):
        path = self.base / root / name
        path.write_bytes(payload)
        return path

    def move(self, source, target, name, renamed=None):
        (self.base / source / name).rename(self.base / target / (renamed or name))

    def mkdir(self, root):
        path = self.base / root
        path.mkdir()
        return path

    def rename_root(self, root, target):
        (self.base / root).rename(self.base / target)

    def restore_root(self, saved, root):
        (self.base / saved).rename(self.base / root)

    # -- 观测 -------------------------------------------------------------

    def desk(self):
        return self.get('/v1/desk')

    def samples(self):
        return [Sample(item['sequence'], item['change'], time.monotonic())
                for item in self.get('/v1/feed?limit=512')['records']]

    def wait(self, predicate, timeout=10, what='目标观测值'):
        """轮询 desk，直到 predicate 对同一份快照成立。

        predicate 只收到一份快照，禁止在内部另发请求，否则返回的最后状态
        可能比判定所用的状态更旧。
        """
        deadline = time.monotonic() + timeout
        last = None
        while time.monotonic() < deadline:
            last = self.desk()
            if predicate(last):
                return last
            time.sleep(.004)
        raise RegressionFailure(
            f'等待{what}超时，最后状态：{json.dumps(last, ensure_ascii=False)[:600]}')

    def publish(self, expected, **policy):
        active = self.desk()['revision']
        return self.get('/v1/policies',
                        {'expected': expected, 'policy': {**active['policy'], **policy}})

    def root(self, name):
        return next(item for item in self.desk()['roots'] if item['name'] == name)


class FlowReader:
    """从实例起点连续领取的读者：累积全部交付并记录到达时间。

    它不停顿，因此既证明"过程中的交付从未停"，也提供不受保留窗淘汰影响
    的完整交付账本，让归属核对不必只看最后 32 条。
    """

    def __init__(self, service, wait_seconds=.12):
        self.service = service
        self.wait_seconds = wait_seconds
        self.records = []
        self.next = 0
        self.instance = None
        self.expiries = []
        self.reanchored = False
        self.error = None
        self._condition = threading.Condition()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name='flow-reader', daemon=True)

    def start(self):
        # 在实例头部为 0 时锚定位置，之后每一页都从已确认的 next 继续。
        status, body = self.service.call('/v1/feed?after=0&wait=0')
        if status == 410:
            # 读者启动时目的地已被旁路写入挤出保留窗，从保留线前重新锚定。
            status, body = self.service.call(f"/v1/feed?after={body['first'] - 1}&wait=0")
            self.reanchored = True
        if status != 200:
            raise RegressionFailure(f'读者无法从保留线领取：{status} {body}')
        self.instance = body['instance']
        self._absorb(body)
        self._thread.start()

    def stop(self):
        self._stop.set()
        self._thread.join(timeout=5)

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, *_):
        self.stop()

    def _loop(self):
        while not self._stop.is_set():
            status, body = self.service.call(
                f'/v1/feed?after={self.next}&instance={self.instance}&limit=512&wait={self.wait_seconds}')
            if status == 410:
                with self._condition:
                    self.expiries.append(body)
                    self.error = f'连续读者意外过期：{body}'
                    self._condition.notify_all()
                return
            if status != 200:
                with self._condition:
                    self.error = f'连续读者收到 {status}：{body}'
                    self._condition.notify_all()
                return
            self._absorb(body)

    def _absorb(self, body):
        with self._condition:
            for item in body.get('records', ()):
                self.records.append(Sample(item['sequence'], item['change'],
                                           time.monotonic()))
            self.next = body['next']
            self._condition.notify_all()

    # -- 查询 -------------------------------------------------------------

    def snapshot(self):
        with self._condition:
            return list(self.records)

    def sync_to(self, head, timeout=5):
        """等到读者确认到给定头部，保证接下来读到的快照不是旧视图。"""
        deadline = time.monotonic() + timeout
        with self._condition:
            while self.next < head:
                if self.error is not None:
                    raise RegressionFailure(self.error)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise RegressionFailure(f'读者未追到头部 {head}，停在 {self.next}')
                self._condition.wait(remaining)
            return list(self.records)

    def wait(self, predicate, timeout=2):
        """在连续账本上等待条件成立；条件只读已累积的记录。"""
        deadline = time.monotonic() + timeout
        with self._condition:
            while True:
                if self.error is not None:
                    raise RegressionFailure(self.error)
                if predicate():
                    return True
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._condition.wait(remaining)

    def of_kind(self, kind):
        return [item for item in self.snapshot() if item.change['kind'] == kind]

    def bypass_count(self):
        return sum(1 for item in self.snapshot()
                   if item.change['after'] is not None
                   and item.change['after']['name'].startswith('旁路-'))
