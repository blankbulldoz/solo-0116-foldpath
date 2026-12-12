from pathlib import Path

BASE = Path(__file__).resolve().parent.parent / 'web'
ASSETS = {'/': ('index.html', 'text/html'),
          '/desk.css': ('desk.css', 'text/css'),
          **{f'/{name}.js': (f'{name}.js', 'application/javascript')
             for name in ('desk', 'client', 'cover', 'flow', 'policies', 'preview')}}


def asset(path):
    name, mime = ASSETS[path]
    return (BASE / name).read_bytes(), mime + '; charset=utf-8'
