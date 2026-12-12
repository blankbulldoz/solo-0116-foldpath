"""新版离线校验入口。

明确区分两类处置：
- HandoffUnknown：来源格式未知（空件、首行不是 JSON、缺少可识别的 format），
  接收方不应把它当作已损坏的已知交接件，而应按未知来源隔离。
- HandoffCorrupt：来源是可识别的 foldpath 交接格式，但内容坏了——序号不连续、
  记录被换序或篡改、摘要不符、区间与头部声明不一致、尾部截断等，必须拒收。

用法：
    python -m foldpath.verify < 交接件.jsonl
    python -m foldpath.verify 交接件.jsonl
退出码：0 通过，2 来源格式未知，3 已知格式内容损坏。
"""
import argparse
import hashlib
import json
import sys

from . import handoff


class HandoffUnknown(Exception):
    """来源格式未知：无法识别为任何一代 foldpath 交接件。"""


class HandoffCorrupt(Exception):
    """已知格式的交接件内容损坏，必须拒收。"""


def _first_line(data):
    if not data:
        raise HandoffUnknown('交接件为空')
    end = data.find(b'\n')
    if end < 0:
        raise HandoffUnknown('交接首行缺失或不完整')
    return data[:end], data[end + 1:]


def _json_lines(data):
    """逐行解析 JSON；任何字节层或 JSON 层错误都属于已知格式内容损坏。"""
    try:
        text = data.decode('utf-8')
    except UnicodeDecodeError as error:
        raise HandoffCorrupt(f'交接件不是合法 UTF-8：{error}') from error
    items = []
    lines = text.split('\n')
    if lines and lines[-1] == '':
        lines.pop()
    else:
        raise HandoffCorrupt('末行缺少换行，交接件被截断')
    for index, line in enumerate(lines, start=1):
        try:
            item = json.loads(line)
        except json.JSONDecodeError as error:
            raise HandoffCorrupt(f'第 {index} 行不是合法 JSON：{error}') from error
        if not isinstance(item, dict):
            raise HandoffCorrupt(f'第 {index} 行不是 JSON 对象')
        items.append(item)
    return items


def _check_bounds(header):
    first, head = header.get('first'), header.get('head')
    if type(first) is not int or type(head) is not int:
        raise HandoffCorrupt('区间序号缺失或不是整数')
    if first < 1 or head < first - 1:
        raise HandoffCorrupt('交接区间不合法')
    if type(header.get('instance')) is not str or not header['instance']:
        raise HandoffCorrupt('实例标识缺失')
    if type(header.get('revision')) is not int or header['revision'] < 1:
        raise HandoffCorrupt('发布代次缺失或不合法')


def _verify_v1(data):
    items = _json_lines(data)
    if not items:
        raise HandoffCorrupt('缺少交接头部')
    header, rows = items[0], items[1:]
    _check_bounds(header)
    expected = header['first']
    for offset, item in enumerate(rows, start=2):
        if type(item.get('sequence')) is not int or item['sequence'] != expected:
            raise HandoffCorrupt(f'第 {offset} 行序号不连续或被换序')
        if expected > header['head']:
            raise HandoffCorrupt('记录超出交接头部声明的区间')
        expected += 1
    if expected != header['head'] + 1:
        raise HandoffCorrupt('交接结束前缺少记录')
    return header, rows


def _verify_v2(data):
    items = _json_lines(data)
    if not items:
        raise HandoffCorrupt('缺少交接头部')
    header, rows = items[0], items[1:]
    _check_bounds(header)
    core = {key: header.get(key) for key in ('format', 'instance', 'first', 'head',
                                             'revision', 'count', 'root')}
    digest = header.get('digest')
    if type(digest) is not str or digest != handoff.header_digest(core):
        raise HandoffCorrupt('头部摘要不符，区间或链根被改动')
    count = header['count']
    if type(count) is not int or count < 0 or count != len(rows):
        raise HandoffCorrupt('头部声明的记录数与实际条数不符（交接件没有收齐）')
    previous = handoff.EMPTY_DIGEST
    expected = header['first']
    for offset, item in enumerate(rows, start=2):
        record = item.get('payload')
        given = item.get('digest')
        if not isinstance(record, dict) or type(given) is not str:
            raise HandoffCorrupt(f'第 {offset} 行缺少负载或摘要')
        if type(record.get('sequence')) is not int or record['sequence'] != expected:
            raise HandoffCorrupt(f'第 {offset} 行序号不连续或记录被换序')
        if expected > header['head']:
            raise HandoffCorrupt('记录超出交接头部声明的区间')
        previous = handoff.chain_digest(previous, expected, record)
        if given != previous:
            raise HandoffCorrupt(f'第 {offset} 行摘要不符，记录内容被改动')
        expected += 1
    if expected != header['head'] + 1:
        raise HandoffCorrupt('交接结束前缺少记录')
    if previous != header['root']:
        raise HandoffCorrupt('散列链根与头部声明不符')
    return header, [item['payload'] for item in rows]


def verify(data):
    """校验原始字节，返回 (header, 记录列表)；失败时抛出明确类型的异常。"""
    raw_header, rest = _first_line(data)
    try:
        header = json.loads(raw_header.decode('utf-8'))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise HandoffUnknown(f'首行不是可识别的 JSON 交接头部：{error}') from error
    if not isinstance(header, dict):
        raise HandoffUnknown('交接头部不是 JSON 对象')
    version = header.get('format')
    if version == handoff.V1:
        return version, *_verify_v1(data)
    if version == handoff.V2:
        return version, *_verify_v2(data)
    raise HandoffUnknown(f"不识别的交接格式：{version!r}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('path', nargs='?', help='交接件路径；缺省从标准输入读取')
    args = parser.parse_args(argv)
    if args.path:
        with open(args.path, 'rb') as stream:
            data = stream.read()
    else:
        data = sys.stdin.buffer.read()
    try:
        version, header, records = verify(data)
    except HandoffUnknown as error:
        print(json.dumps({'verdict': 'unknown_format', 'error': str(error)},
                         ensure_ascii=False))
        return 2
    except HandoffCorrupt as error:
        print(json.dumps({'verdict': 'corrupt', 'error': str(error)},
                         ensure_ascii=False))
        return 3
    result = {'verdict': 'ok', 'format': version, 'instance': header['instance'],
              'first': header['first'], 'head': header['head'],
              'revision': header['revision'], 'records': len(records)}
    if version == handoff.V2:
        result['count'] = header['count']
        result['root'] = header['root']
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
