from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from . import assets, handoff, http_body, routes, stream
from .model import Rejected

class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def setup(self):
        self.request.settimeout(5)
        super().setup()

    def serve(self, command=False):
        try:
            path = urlsplit(self.path)
            if command:
                data = routes.command_route(self.server.engine, path.path, http_body.request_payload(self))
            elif path.path in assets.ASSETS:
                content, mime = assets.asset(path.path)
                http_body.payload(self, 200, content, mime)
                return
            elif path.path == '/v1/handoff':
                self.export()
                return
            elif path.path == '/v1/stream':
                self.streaming(path)
                return
            else:
                args = {key: values[-1] for key, values in parse_qs(path.query, keep_blank_values=True).items()}
                data = routes.query_route(self.server.engine, path.path, args)
            http_body.response(self, 200, data)
        except Rejected as error:
            if command:
                self.close_connection = True
            try:
                http_body.response(self, error.status, {'error': str(error), **error.details})
            except (ConnectionError, TimeoutError):
                self.close_connection = True
        except (ConnectionError, TimeoutError):
            self.close_connection = True

    def streaming(self, path):
        engine = self.server.engine
        args = {key: values[-1] for key, values in parse_qs(path.query, keep_blank_values=True).items()}
        # 入参与起始位置在响应头发出前校验，失败按普通请求返回 HTTP 状态码。
        after, instance, heartbeat = stream.parse(args)
        self.stream_headers_sent = False
        try:
            stream.serve(self, engine.journal, engine.changed, after, instance, heartbeat)
        except Rejected as error:
            if not self.stream_headers_sent:
                # 响应头尚未发出：交给 serve() 的统一错误路径回标准 HTTP 状态码。
                raise
            # 响应头已发出，不能再改 HTTP 状态码；以显式错误帧终结，
            # 给出不可续读的范围与当前边界，连接随即关闭。
            try:
                self.wfile.write(stream.error_frame(error))
                self.wfile.flush()
            except (ConnectionError, TimeoutError):
                self.close_connection = True

    def do_GET(self):
        self.serve()

    def do_POST(self):
        self.serve(command=True)

    def export(self):
        header, records = handoff.capture(self.server.engine)
        self.send_response(200)
        self.send_header('Content-Type', 'application/x-ndjson; charset=utf-8')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Connection', 'close')
        self.send_header('Content-Disposition', 'attachment; filename="foldpath-handoff.jsonl"')
        self.end_headers()
        self.close_connection = True
        for block in handoff.encode(header, records):
            self.wfile.write(block)

    def log_message(self, format, *args):
        if args and str(args[1]) not in {'200', '409', '410'}:
            super().log_message(format, *args)

class Server(ThreadingHTTPServer):
    def __init__(self, address, engine):
        self.engine = engine
        super().__init__(address, Handler)
