"""接收方按版本和保留区间复核折径交接件。"""
import json
import sys


def read(stream):
    line = stream.readline()
    if not line.endswith(b'\n'):
        raise ValueError('交接首行缺失或不完整')
    header = json.loads(line)
    if header.get('format') != 'foldpath-lines/1':
        raise ValueError('不识别的交接格式')
    expected = header['first']
    if expected < 1 or header['head'] < expected - 1:
        raise ValueError('交接区间不合法')
    records = []
    for line in stream:
        if not line.endswith(b'\n'):
            raise ValueError('末行不完整')
        item = json.loads(line)
        if item['sequence'] != expected or expected > header['head']:
            raise ValueError('交接位置不连续')
        records.append(item)
        expected += 1
    if expected != header['head'] + 1:
        raise ValueError('交接结束前缺少记录')
    return header, records


if __name__ == '__main__':
    try:
        header, records = read(sys.stdin.buffer)
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        raise SystemExit(f'无法读取交接件：{error}')
    print(json.dumps({**header, 'records': len(records)}, ensure_ascii=False))
