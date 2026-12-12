import os
from dataclasses import dataclass
from pathlib import Path

from .model import Rejected

@dataclass
class Root:
    name: str
    path: Path
    coverage: int = 0
    watch: int | None = None
    identity: tuple[int, int] | None = None
    lost_at: int | None = None

    def present(self):
        return {'name': self.name, 'path': str(self.path), 'coverage': self.coverage,
                'attached': self.watch is not None, 'device': self.identity[0] if self.identity else None,
                'inode': self.identity[1] if self.identity else None}

class Roots:
    def __init__(self, mapping, source):
        self.by_name = {name: Root(name, path) for name, path in mapping.items()}
        self.by_watch = {}
        self.source = source
        for root in self.by_name.values():
            self.attach(root)

    def attach(self, root):
        directory = os.open(root.path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            info = os.fstat(directory)
            identity = (info.st_dev, info.st_ino)
            if any(other.identity == identity for other in self.by_watch.values()):
                raise Rejected(409, '该物理目录已由其他根覆盖')
            watch = self.source.add(directory)
        finally:
            os.close(directory)
        root.identity = identity
        root.watch = watch
        root.coverage += 1
        root.lost_at = None
        self.by_watch[watch] = root
        return identity

    def detach(self, root, at=None):
        watch = root.watch
        if watch is not None:
            self.source.remove(watch)
            del self.by_watch[watch]
            root.watch = None
            if at is not None:
                root.lost_at = at

    def reopen(self, name, expected):
        if not isinstance(name, str) or type(expected) is not int:
            raise Rejected(400, '须提供根名与整数覆盖号')
        root = self.by_name.get(name)
        if root is None:
            raise Rejected(404, '未知目录根')
        if root.watch is not None or root.coverage != expected:
            raise Rejected(409, '目录仍连接或覆盖号已变', root=root.present())
        prior = {'coverage': root.coverage, 'identity': root.identity, 'lost_at': root.lost_at}
        try:
            identity = self.attach(root)
        except OSError as error:
            raise Rejected(409, '当前路径无法建立监听', errno=error.errno) from error
        return root, prior, identity
