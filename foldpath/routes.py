from . import control, cursor
from .model import Rejected


def query_route(engine, path, query):
    if path == '/v1/feed':
        return cursor.fetch(engine.journal, engine.changed, *cursor.parse(query))
    if path == '/v1/desk':
        return engine.summary()
    if path == '/v1/policies':
        with engine.changed:
            return engine.revisions.snapshot()
    if path == '/v1/previews':
        return control.preview_listing(engine)
    if path.startswith('/v1/preview/'):
        return engine.previews.result(path[len('/v1/preview/'):])
    raise Rejected(404, '此入口不存在')


def command_route(engine, path, request):
    if path == '/v1/policies':
        keys = ('expected', 'policy') + (('approval',) if 'approval' in request else ())
        return control.publish(engine, *control.fields(request, *keys))
    if path == '/v1/restore':
        return control.restore(engine, *control.fields(request, 'expected', 'revision'))
    if path == '/v1/reattach':
        return control.reattach(engine, *control.fields(request, 'root', 'coverage'))
    if path == '/v1/preview':
        keys = ('expected', 'policy') + (('window_ms',) if 'window_ms' in request else ())
        return control.preview(engine, *control.fields(request, *keys))
    raise Rejected(404, '此入口不存在')
