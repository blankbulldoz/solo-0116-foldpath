"""由接收程序启动临时服务并演练真实文件事件、控制和读取。"""
import argparse
import json

from . import capture, operation, preview, reading, reconnect
from .session import Session

WORKFLOWS = {'move': capture.move, 'half': capture.half, 'hidden': capture.hidden,
             'feed': reading.feed, 'publish': operation.publish, 'restore': operation.restore,
             'reattach': reconnect.reattach, 'handoff': reading.handoff,
             'observe': operation.observe, 'web': operation.web,
             'preview': preview.preview, 'preview-settle': preview.settle}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('workflow', nargs='?', choices=WORKFLOWS)
    parser.add_argument('--contrast', action='store_true')
    args = parser.parse_args()
    targets = [args.workflow] if args.workflow else list(WORKFLOWS)
    for name in targets:
        with Session() as session:
            result = WORKFLOWS[name](session, args.contrast)
        print(json.dumps({'workflow': name, 'contrast': args.contrast, **result}, ensure_ascii=False), flush=True)


if __name__ == '__main__':
    main()
