from . import control, cursor
from .model import Rejected


def query_route(engine, path, query):
    if path == '/v1/feed':
        return cursor.fetch(engine.journal, engine.changed, *cursor.parse(query))
    if path == '/v1/voucher':
        with engine.changed:
            return engine.vouchers.fetch(query.get('token'))
    if path == '/v1/desk':
        return engine.summary()
    if path == '/v1/policies':
        with engine.changed:
            return engine.revisions.snapshot()
    raise Rejected(404, '此入口不存在')


def command_route(engine, path, request):
    if path == '/v1/policies':
        return control.publish(engine, *control.fields(request, 'expected', 'policy'))
    if path == '/v1/restore':
        return control.restore(engine, *control.fields(request, 'expected', 'revision'))
    if path == '/v1/reattach':
        return control.reattach(engine, *control.fields(request, 'root', 'coverage'))
    raise Rejected(404, '此入口不存在')
