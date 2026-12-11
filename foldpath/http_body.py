import json

from .model import Rejected


def request_payload(handler):
    if handler.headers.get_content_type() != 'application/json':
        raise Rejected(415, '请提交 JSON')
    try:
        length = int(handler.headers.get('Content-Length', '0'))
    except ValueError as error:
        raise Rejected(400, '请求长度无效') from error
    if not 1 <= length <= 4096:
        raise Rejected(413, '请求体须为 1 至 4096 字节')
    try:
        body = json.loads(handler.rfile.read(length).decode('utf-8'))
    except (ValueError, UnicodeError) as error:
        raise Rejected(400, '请求体不是有效 UTF-8 JSON') from error
    if not isinstance(body, dict):
        raise Rejected(400, '请求体须为对象')
    return body


def payload(handler, status, body, mime='application/json; charset=utf-8'):
    handler.send_response(status)
    handler.send_header('Content-Type', mime)
    handler.send_header('Content-Length', str(len(body)))
    handler.send_header('Cache-Control', 'no-store')
    handler.send_header('X-Content-Type-Options', 'nosniff')
    handler.end_headers()
    handler.wfile.write(body)


def response(handler, status, obj):
    payload(handler, status, json.dumps(obj, ensure_ascii=True).encode('utf-8'))
