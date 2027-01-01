"""The seamripper-bridge command: run the server and manage laptop tokens."""

import argparse
import logging
import os
import signal
import sys
import threading
from pathlib import Path

from seamripper_bridge import config as config_module
from seamripper_bridge.config import ConfigError
from seamripper_bridge.cutter import Cutter
from seamripper_bridge.fakecutter import FakeCutter
from seamripper_bridge.jobs import Jobs
from seamripper_bridge.sends import SendLog
from seamripper_bridge.server import make_server
from seamripper_bridge.tokens import Tokens, TokensError
from seamripper_bridge.transport import UsbTransport

PROG = "seamripper-bridge"
FAKE_CUTTER_NOTICE = "Using a fake cutter: nothing is sent over USB."
STOPPING_NOTICE = (
    "Stopping: waiting for the current job to finish (press Ctrl-C again to quit now)."
)

log = logging.getLogger(__name__)


def _port(text: str) -> int:
    try:
        port = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text} isn't a whole number") from None
    if not 0 <= port <= 65535:
        raise argparse.ArgumentTypeError(f"{port} isn't a port from 0 to 65535")
    return port


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog=PROG)
    commands = parser.add_subparsers(dest="command", required=True)

    def command(name: str, help: str) -> argparse.ArgumentParser:
        sub = commands.add_parser(name, help=help)
        sub.add_argument(
            "--config",
            type=Path,
            default=config_module.DEFAULT_PATH,
            help=f"config file (default {config_module.DEFAULT_PATH})",
        )
        return sub

    add = command(
        "add-laptop",
        "make a token for a laptop and show it once "
        "(run it with sudo or as the service user; the file keeps its owner)",
    )
    add.description = (
        "Make a token for a laptop and show it once. Run it with sudo or as the service user; "
        "the tokens file keeps its owner either way."
    )
    add.add_argument("name")
    command("list-laptops", "show the laptops that have tokens")
    command("remove-laptop", "take a laptop's token away").add_argument("name")
    serve_cmd = command("serve", "run the bridge's web service")
    serve_cmd.add_argument(
        "--fake-cutter",
        action="store_true",
        help="answer with a pretend cutter; nothing is sent over USB",
    )
    serve_cmd.add_argument(
        "--host", default="0.0.0.0", help="address to listen on (default all, 0.0.0.0)"
    )
    serve_cmd.add_argument(
        "--port", type=_port, help="port to listen on (default the config's port, 8125)"
    )
    return parser


def serve(
    config_path: Path,
    fake_cutter: bool = False,
    host: str = "0.0.0.0",
    port: int | None = None,
    ready: threading.Event | None = None,
    stop: threading.Event | None = None,
) -> int:
    """Run the bridge until SIGTERM, SIGINT or `stop` is set.

    Once listening, `ready.port` is the port in use and `ready` is set (for tests, where
    `--port 0` picks a free one). Signals are only caught when run on the main thread.
    """
    config = config_module.load(config_path)
    stop = stop or threading.Event()
    if fake_cutter:
        print(FAKE_CUTTER_NOTICE, flush=True)
        transport = FakeCutter()
    else:
        transport = UsbTransport()
    cutter = Cutter(transport, config.ready_values)
    jobs = Jobs(cutter, config, SendLog(config.state_dir / "sends.json"))
    server = make_server(config, cutter, jobs, Tokens(config.tokens), host=host, port=port)

    previous = {}
    if threading.current_thread() is threading.main_thread():
        signalled = []

        def on_signal(signum, _frame):
            if signalled:
                # A second signal: quit now, even in the middle of a job.
                signal.signal(signum, signal.SIG_DFL)
                _quit_now(signum)
                return
            signalled.append(signum)
            log.info(STOPPING_NOTICE)
            # Not stop.set() here: the main thread may hold the event's lock inside stop.wait().
            threading.Thread(target=stop.set, name="stop", daemon=True).start()

        for signum in (signal.SIGTERM, signal.SIGINT):
            previous[signum] = signal.signal(signum, on_signal)
    serving = threading.Thread(target=server.serve_forever, name="http", daemon=True)
    try:
        jobs.start()
        serving.start()
        bound_host, bound_port = server.server_address[:2]
        log.info("Listening on http://%s:%d", bound_host, bound_port)
        if ready is not None:
            ready.port = bound_port
            ready.set()
        stop.wait()
    finally:
        if serving.is_alive():
            server.shutdown()
        server.server_close()
        # Waits for a running job to end, so a send is never cut off halfway by a stop.
        jobs.stop()
        for signum, handler in previous.items():
            signal.signal(signum, handler)
    return 0


def _quit_now(signum: int) -> None:
    """Raise `signum` again with its default handler in place, ending the process."""
    os.kill(os.getpid(), signum)


def _add_laptop(tokens: Tokens, name: str) -> int:
    token = tokens.add(name)
    print(f"Token for {name}'s laptop (shown once):")
    print(token)
    print("On that Mac, run: seamripper cutter setup")
    return 0


def _list_laptops(tokens: Tokens) -> int:
    names = tokens.names()
    print("\n".join(names) if names else "No laptops yet.")
    return 0


def _remove_laptop(tokens: Tokens, name: str) -> int:
    if not tokens.remove(name):
        raise TokensError(f"There's no laptop called {name}.")
    print(f"Removed {name}'s laptop.")
    return 0


def main(
    argv: list[str] | None = None,
    ready: threading.Event | None = None,
    stop: threading.Event | None = None,
) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "serve":
            logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
            return serve(args.config, args.fake_cutter, args.host, args.port, ready, stop)
        tokens = Tokens(config_module.load(args.config).tokens)
        if args.command == "add-laptop":
            return _add_laptop(tokens, args.name)
        if args.command == "list-laptops":
            return _list_laptops(tokens)
        return _remove_laptop(tokens, args.name)
    except (ConfigError, TokensError) as e:
        print(f"{PROG}: {e}", file=sys.stderr)
        return 2
    except OSError as e:
        where = f" ({e.filename})" if e.filename else ""
        print(f"{PROG}: {e.strerror or e}{where}.", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
