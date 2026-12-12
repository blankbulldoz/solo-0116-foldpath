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
        self.by_watch[watch] = root

    def detach(self, root):
        watch = root.watch
        if watch is not None:
            self.source.remove(watch)
            del self.by_watch[watch]
            root.watch = None

    def reopen(self, name, expected):
        if not isinstance(name, str) or type(expected) is not int:
            raise Rejected(400, '须提供根名与整数覆盖号')
        root = self.by_name.get(name)
        if root is None:
            raise Rejected(404, '未知目录根')
        if root.watch is not None or root.coverage != expected:
            raise Rejected(409, '目录仍连接或覆盖号已变', root=root.present())
        try:
            self.attach(root)
        except OSError as error:
            raise Rejected(409, '当前路径无法建立监听', errno=error.errno) from error
        return root

    def inspect_switch(self, name, expected, raw_path):
        if not isinstance(name, str) or type(expected) is not int or not isinstance(raw_path, str):
            raise Rejected(400, '须提供根名、整数覆盖号与候选路径')
        root = self.by_name.get(name)
        if root is None:
            raise Rejected(404, '未知目录根')
        path = Path(raw_path)
        if not path.is_absolute():
            raise Rejected(400, '候选路径须为绝对路径')
        if root.watch is None:
            raise Rejected(409, '目录未在采集，换接不适用', root=root.present())
        if root.coverage != expected:
            raise Rejected(409, '覆盖号已变，换接未生效', root=root.present())
        try:
            directory = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        except OSError as error:
            raise Rejected(409, '候选路径无法建立监听', errno=error.errno) from error
        try:
            info = os.fstat(directory)
            identity = (info.st_dev, info.st_ino)
            if any(other.identity == identity for other in self.by_watch.values()):
                raise Rejected(409, '候选物理目录已在覆盖中', root=root.present())
        except BaseException:
            os.close(directory)
            raise
        return root, directory, identity, path

    def commit_switch(self, root, watch, identity, path):
        # 调用方已移除旧内核监听并排空其残留通知，此处只换接登记与身份
        if root.watch is not None:
            del self.by_watch[root.watch]
        root.watch = watch
        root.identity = identity
        root.path = path
        root.coverage += 1
        self.by_watch[watch] = root
