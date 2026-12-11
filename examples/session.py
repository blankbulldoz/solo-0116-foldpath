import json
from pathlib import Path
import select
import subprocess
import sys
import tempfile
import time
from urllib.error import HTTPError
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
