import argparse
from pathlib import Path
import re


def demo(base):
    roots = {}
    for name in ('intake', 'press', 'reserve', 'transit'):
        path = base.absolute() / name
        path.mkdir(parents=True, exist_ok=True)
        if name != 'transit':
            roots[name] = path
    return roots


def arguments():
    parser = argparse.ArgumentParser(description='折径目录变更交付服务')
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--port', default=8765, type=int)
    scope = parser.add_mutually_exclusive_group(required=True)
    scope.add_argument('--demo', type=Path)
    scope.add_argument('--root', action='append', default=[])
    args = parser.parse_args()
    if args.demo is not None:
        return args, demo(args.demo)
    mapping = {}
    for item in args.root:
        name, separator, path = item.partition('=')
        if (not separator or not re.fullmatch(r'[a-z][a-z0-9-]{0,23}', name)
                or not Path(path).is_absolute() or name in mapping):
            parser.error('目录根须使用不重复的短根名和绝对路径')
        mapping[name] = Path(path)
    if not mapping or len(mapping) > 64:
        parser.error('需要 1 至 64 个目录根')
    return args, mapping
