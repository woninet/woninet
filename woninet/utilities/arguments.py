import argparse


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
        "--cli",
        action="store_true",
        help="Run woninet in CLI mode. (deprecated)",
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
        help="Increase verbosity (repeat for more detail)",
    )

    parser.add_argument(
        "-V", "--version", action="store_true", help="Prints the version and quit."
    )

    return parser.parse_args()
