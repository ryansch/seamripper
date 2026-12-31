"""The seamripper-bridge command: manage laptop tokens (and, from Task 8, run the server)."""

import argparse
import sys
from pathlib import Path

from seamripper_bridge import config as config_module
from seamripper_bridge.config import ConfigError
from seamripper_bridge.tokens import Tokens, TokensError

PROG = "seamripper-bridge"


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
    # `serve` is added in Task 8.
    return parser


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


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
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
