import argparse

# `activity.js` reports every 30 seconds, so shorter times would log out users
# who are active.
MIN_IDLE_MINUTES = 5


def at_least(minimum: int):
    """Return a reader for a command-line number with a lower limit."""

    def read(text: str) -> int:
        value = int(text)
        if value < minimum:
            raise argparse.ArgumentTypeError(f"must be {minimum} or more")
        return value

    return read


def args() -> argparse.Namespace:
    """
    The argument handler.

    check `woninet -h` for more info.
    """
    description = """
A local network monitoring system that detects network hosts, tracks their availability,
and measures latency, packet loss, and jitter. It continuously collects metrics and evaluates
configurable alert rules in real time."""

    epilog = ""

    parser = argparse.ArgumentParser(
        description=description,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        prog="woninet",
        epilog=epilog,
    )

    parser.add_argument(
        "-p",
        "--port",
        type=int,
        default=8080,
        help="Port number to serve the web dashboard (default: %(default)s).",
    )

    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="IP address the dashboard listens on (default: %(default)s).",
    )

    parser.add_argument(
        "--allowed-host",
        action="append",
        default=[],
        help="Extra host name accepted in the Host header (repeatable).",
    )

    parser.add_argument("--ssl-certfile", help="TLS certificate file (PEM).")
    parser.add_argument("--ssl-keyfile", help="TLS private key file (PEM).")

    parser.add_argument(
        "--set-password",
        action="store_true",
        help="Create the admin account or change its password, then quit.",
    )

    parser.add_argument(
        "--auth-db",
        help="Path to the account database (default: auth.db next to the config file).",
    )

    parser.add_argument(
        "--session-idle-minutes",
        type=at_least(MIN_IDLE_MINUTES),
        default=30,
        help="Log out after this time without activity, at least 5 (default: %(default)s).",
    )

    parser.add_argument(
        "--session-max-hours",
        type=at_least(1),
        default=12,
        help="Log out this long after logging in (default: %(default)s).",
    )

    parser.add_argument(
        "--logs",
        type=str,
        help="Output path for storing logs.",
    )

    parser.add_argument(
        "--config",
        type=str,
        default="config.json",
        help="Path to the config.json file to load (default: %(default)s).",
    )

    parser.add_argument(
        "--color",
        type=str,
        choices=["true", "false"],
        default="true",
        help="Whether to enable colored console log output (default: %(default)s)",
    )

    parser.add_argument(
        "-v",
        "--verbose",
        action="count",
        default=0,
        help="Increase verbosity. Repeating the flag has no further effect.",
    )

    parser.add_argument(
        "-V", "--version", action="store_true", help="Prints the version and quit."
    )

    return parser.parse_args()
