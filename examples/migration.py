"""双格式交接迁移演练：同一冻结切面取两版，离线逐项核对并拒收被篡改件。"""
from io import BytesIO
from urllib.request import urlopen

from .read_handoff import read as read_v1
from foldpath import handoff
from foldpath.verify import HandoffCorrupt, HandoffUnknown, verify


def fetch(session, query=''):
    with urlopen(session.url + '/v1/handoff' + query, timeout=5) as response:
        return response.read(), response.headers


def split_bundle(raw, headers):
    content_type = headers.get_content_type()
    assert content_type == 'multipart/mixed'
    boundary = headers.get_param('boundary')
    marker = ('--' + boundary).encode('ascii')
    parts = {}
    for chunk in raw.split(marker):
        if chunk in (b'--\r\n', b'--', b'', b'\r\n'):
            continue
        head, _, body = chunk.lstrip(b'\r\n').partition(b'\r\n\r\n')
        version = next(line.split(b': ', 1)[1].decode()
                       for line in head.split(b'\r\n') if line.startswith(b'X-Foldpath-Format'))
        parts[version] = body.rstrip(b'\r\n') + b'\n'
    return parts, headers['X-Foldpath-Cut']


def expect_corrupt(label, data):
    try:
        verify(data)
    except HandoffCorrupt as error:
        return f'{label}:{error}'
    raise AssertionError(f'{label} 本应判为已知格式内容损坏，却通过了校验')


def expect_unknown(label, data):
    try:
        verify(data)
    except HandoffUnknown as error:
        return f'{label}:{error}'
    raise AssertionError(f'{label} 本应判为来源格式未知，却通过了校验')


def migration(session, contrast):
    for i in range(60):
        session.write('reserve', f'接件甲-{i:02d}')
    session.wait(lambda: session.desk()['head'] == 60)

    v1_raw, v1_headers = fetch(session)
    v2_raw, v2_headers = fetch(session, '?format=2')
    bundle_raw, bundle_headers = fetch(session, '?format=both')
    parts, bundle_cut = split_bundle(bundle_raw, bundle_headers)

    # 旧接收机按原约定读 v1；新版校验入口两版都能读。
    v1_header, v1_records = read_v1(BytesIO(v1_raw))
    v1_verified, v1_check_header, v1_check_records = verify(v1_raw)
    v2_verified, v2_header, v2_records = verify(v2_raw)
    assert v1_verified == handoff.V1 and v2_verified == handoff.V2
    assert v1_header['format'] == handoff.V1
    assert v2_header['format'] == handoff.V2 and v2_header['count'] == 60
    assert [r['sequence'] for r in v1_records] == list(range(1, 61))
    assert [r['sequence'] for r in v2_records] == list(range(1, 61))
    assert [r['change']['after']['name'] for r in v2_records] == [f'接件甲-{i:02d}' for i in range(60)]
    # 多字节文件名在 v2 原样保留，v1 保持 ASCII 转义约定。
    assert '接件甲'.encode('utf-8') in v2_raw
    assert '接件甲'.encode('utf-8') not in v1_raw and b'\\u63a5' in v1_raw
    # 同一切面：两次请求与 multipart 包的链根一致，区间与逐记录负载一致。
    cuts = {v1_headers['X-Foldpath-Cut'], v2_headers['X-Foldpath-Cut'], bundle_cut}
    assert cuts == {v2_header['root']}
    assert verify(parts[handoff.V1])[1]['head'] == verify(parts[handoff.V2])[1]['head']
    assert v1_check_records == v2_records
    assert parts[handoff.V1] == v1_raw

    # 篡改矩阵：等长改名、换序、缺件、截断、头部改动、未知来源。
    renamed = v2_raw.replace('接件甲-07'.encode('utf-8'), '接件乙-07'.encode('utf-8'), 1)
    assert len(renamed) == len(v2_raw)
    lines = v2_raw.splitlines(keepends=True)
    reordered = b''.join([lines[0], lines[2], lines[1], *lines[3:]])
    missing = b''.join(lines[:-1])
    truncated = v2_raw[:-1]
    header_tampered = lines[0].replace(b'"head":60', b'"head":61') + b''.join(lines[1:])
    unknown_garbage = b'\x00\x01 not a handoff at all\n'
    unknown_version = lines[0].replace(handoff.V2.encode(), b'foldpath-lines/9') + b''.join(lines[1:])
    findings = [expect_corrupt('等长改名', renamed),
                expect_corrupt('记录换序', reordered),
                expect_corrupt('尾件缺失', missing),
                expect_corrupt('尾部截断', truncated),
                expect_corrupt('头部改动', header_tampered),
                expect_unknown('乱码来源', unknown_garbage),
                expect_unknown('未知版本', unknown_version)]
    if contrast:
        # 对照工况：v1 同样按原约定拒收换序与缺件。
        v1_lines = v1_raw.splitlines(keepends=True)
        v1_reordered = b''.join([v1_lines[0], v1_lines[2], v1_lines[1], *v1_lines[3:]])
        findings.append(expect_corrupt('v1换序', v1_reordered))
        findings.append(expect_corrupt('v1缺件', b''.join(v1_lines[:-1])))

    return {'formats': [v1_verified, v2_verified], 'records': 60,
            'same_frozen_cut': True, 'multibyte_names_verbatim': True,
            'cut': v2_header['root'], 'rejections': findings}
