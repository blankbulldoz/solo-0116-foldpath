"""生成重复性目录变更，供运行中的演练服务读取。"""
import argparse
from pathlib import Path
import time
import uuid


def whirl(base, count, pace, prefix=None, start=0, hidden=True):
    """持续写移：先在 intake 落盘（hidden=True 时用点名），再移入 press。

    hidden=False 时写入与移动两端均为普通显式名，用于复核 hide_dot 策略
    对“纯隐藏名事件”的抑制只在端名全部以点开头时生效。
    """
    prefix = prefix or uuid.uuid4().hex[:8]
    for index in range(start, start + count):
        name = f'{prefix}-{index:04d}.bin'
        writing = base / 'intake' / (f'.{name}' if hidden else name)
        writing.write_bytes(index.to_bytes(4, byteorder='big') * 32)
        writing.rename(base / 'press' / name)
        if pace:
            time.sleep(pace)
    return prefix


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('base', type=Path)
    parser.add_argument('--count', type=int, default=96, choices=range(1, 20001), metavar='1-20000')
    parser.add_argument('--pace', type=float, default=.005)
    args = parser.parse_args()
    if not 0 <= args.pace <= 1:
        parser.error('间隔须为 0 至 1 秒')
    print(f'写入并移动 {args.count} 件样本，前缀 {whirl(args.base, args.count, args.pace)}')


if __name__ == '__main__':
    main()
