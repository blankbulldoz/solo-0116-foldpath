import json
from pathlib import Path
import select
import socket
import subprocess
import sys
import tempfile
import time
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen

class Session:
    def __enter__(self):
        self.temp = tempfile.TemporaryDirectory(prefix='foldpath-')
        self.base = Path(self.temp.name)
        self.service = subprocess.Popen([sys.executable, '-m', 'foldpath', '--demo', str(self.base), '--port', '0'],
                                        stdout=subprocess.PIPE, text=True)
        try:
            if not select.select([self.service.stdout], [], [], 5)[0]:
                raise RuntimeError('演练服务启动超时')
            startup = self.service.stdout.readline().strip()
            address = startup.split()[1].split('，')[0]
            self.url = 'http://' + address
            return self
        except BaseException:
            self.__exit__()
            raise

    def __exit__(self, *_):
        self.service.terminate()
        self.service.communicate(timeout=5)
        self.temp.cleanup()

    def get(self, path, payload=None, status=200, raw=False):
        data = None if payload is None else json.dumps(payload).encode()
        request = Request(self.url + path, data=data, headers={'Content-Type': 'application/json'})
        try:
            response = urlopen(request, timeout=5)
        except HTTPError as error:
            response = error
        with response:
            body = response.read()
            if response.code != status:
                raise RuntimeError(f'{path} 期望 {status}，实际 {response.code}: {body[:360]}')
            return body if raw else json.loads(body)

    def wait(self, fn, timeout=3):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            value = fn()
            if value:
                return value
            time.sleep(.005)
        raise RuntimeError('等待目标观测值超时')

    def desk(self):
        return self.get('/v1/desk')

    def stream(self, after, instance, heartbeat=5):
        """打开一条持续接收连接，返回套接字与已读出的响应头。

        持续流没有 Content-Length，按行读取 NDJSON 帧；接收方只把完整
        处理的帧末位置当作确认位置，断开后凭该位置重连续读。
        """
        host, port = self.url.removeprefix('http://').split(':')
        sock = socket.create_connection((host, int(port)), timeout=8)
        query = f'/v1/stream?after={after}&instance={quote(instance)}&heartbeat={heartbeat}'
        sock.sendall(f'GET {query} HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\n\r\n'.encode())
        head = b''
        while b'\r\n\r\n' not in head:
            head += sock.recv(4096)
        status = int(head.split(b'\r\n', 1)[0].split()[1])
        if status != 200:
            body = sock.recv(4096)
            sock.close()
            raise RuntimeError(f'持续流建立失败 {status}: {body[:200]!r}')
        from .streaming import StreamSocket
        leftover = head.split(b'\r\n\r\n', 1)[1]
        return StreamSocket(sock, leftover)

    def changes(self, kind=None):
        records = self.get('/v1/feed?limit=512')['records']
        return [item for item in records if kind is None or item['change']['kind'] == kind]

    def publish(self, status=200, expected=None, **fields):
        active = self.desk()['revision']
        return self.get('/v1/policies', {'expected': active['revision'] if expected is None else expected,
                 'policy': {**active['policy'], **fields}}, status=status)

    def write(self, root, name):
        path = self.base / root / name
        path.write_bytes(b'foldpath example')
        return path

    def move(self, source, target, name, renamed=None):
        (self.base / source / name).rename(self.base / target / (renamed or name))
