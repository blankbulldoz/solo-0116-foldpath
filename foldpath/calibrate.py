"""在线校准：给出某根目录在已知接续位置的完整名单。

接收方拿到名单后从接续位置继续读事件流即可复原当前集合。扫描不持锁，
交付前在锁内复核覆盖代次、实际目录身份与位置保留线，任一不符即判本次校准无效。
"""
import os

from .model import Rejected

OPEN_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


def snapshot(engine, name):
    if not isinstance(name, str) or not name:
        raise Rejected(400, '须提供根名')
    with engine.changed:
        engine.require_running()
        root = engine.roots.by_name.get(name)
        if root is None:
            raise Rejected(404, '未知目录根')
        if root.watch is None:
            raise Rejected(409, '目录未连接，无法校准', root=root.present())
        handle, identity = open_attached(root)
        position = engine.journal.head
        coverage = root.coverage
        revision = engine.revisions.current
    try:
        names = scan(handle, revision.policy.hide_dot)
    finally:
        os.close(handle)
    with engine.changed:
        engine.require_running()
        if root.watch is None or root.coverage != coverage:
            raise Rejected(409, '校准期间目录覆盖已变', root=root.present())
        if engine.journal.first - 1 > position:
            raise Rejected(410, '接续位置在交付前已过期', **engine.journal.bounds())
        confirm_identity(root, identity)
        bounds = engine.journal.bounds()
        return {'instance': bounds['instance'], 'root': root.name, 'coverage': coverage,
                'device': identity[0], 'inode': identity[1], 'position': position,
                'first': bounds['first'], 'head': bounds['head'],
                'revision': revision.revision, 'names': names}


def open_attached(root):
    try:
        handle = os.open(root.path, OPEN_FLAGS)
    except OSError as error:
        raise Rejected(409, '当前路径无法打开以校准', errno=error.errno) from error
    info = os.fstat(handle)
    if (info.st_dev, info.st_ino) != root.identity:
        os.close(handle)
        raise Rejected(409, '路径已指向另一实际目录', root=root.present())
    return handle, root.identity


def confirm_identity(root, identity):
    try:
        info = os.stat(root.path, follow_symlinks=False)
    except OSError as error:
        raise Rejected(409, '校准期间目录路径已失效', errno=error.errno) from error
    if (info.st_dev, info.st_ino) != identity:
        raise Rejected(409, '校准期间路径已指向另一实际目录', root=root.present())


def scan(handle, hide_dot):
    names = []
    with os.scandir(handle) as entries:
        for entry in entries:
            try:
                if entry.is_dir(follow_symlinks=False):
                    continue
            except OSError:
                continue
            if hide_dot and entry.name.startswith('.'):
                continue
            names.append(entry.name)
    return sorted(names)
