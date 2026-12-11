from .engine import Engine
from .inputs import arguments
from .server import Server


def main():
    args, mapping = arguments()
    engine = Engine(mapping)
    try:
        with Server((args.host, args.port), engine) as server:
            print(f'折径监听 {args.host}:{server.server_port}，实例 {engine.journal.instance}', flush=True)
            server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        engine.close()


if __name__ == '__main__':
    main()
