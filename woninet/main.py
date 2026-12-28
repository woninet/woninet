import getpass
import logging
import socket
import sqlite3
import sys
import threading
from argparse import Namespace
from ipaddress import ip_address
from pathlib import Path

import uvicorn
from sqlalchemy.exc import OperationalError
from yaml import safe_load

from woninet.auth.passwords import hash_password, password_problem
from woninet.auth.store import AuthStore, default_auth_path
from woninet.core.diagnostic import DiagnosticManager
from woninet.core.engine import NetworkMonitorCore
from woninet.exc import DatabaseConnectionFailed
from woninet.migration import run_migrations
from woninet.server.security import LOOPBACK_HOSTS, AuthSettings
from woninet.utilities.arguments import args
from woninet.utilities.load_configuration import load_config_json
from woninet.utilities.logger import get_core_logger

# Global Variables
LOGGING_YAML_PATH = Path(__file__).parent / "logging.yaml"
REMOTE_PROBE_IP = "8.8.8.8"
# The only account until woninet supports several users.
ADMIN_USER = "admin"
diagnostics = None
monitor = None
config_json_path = None
logger = None


class MonitorManager:
    """Manage the lifecycle of the active network monitor instance."""

    def __init__(self):
        """
        Initialize the manager with the configured JSON path and diagnostics state.
        """
        self.config_path = config_json_path
        self.diagnostics = diagnostics
        self._lock = threading.RLock()
        self._restarting = False

    def start(self) -> None:
        """
        Start the network monitor if one is not already running.
        """
        with self._lock:
            self._start_locked()

    def stop(self) -> None:
        """
        Stop the active monitor and clear diagnostics state.
        """
        with self._lock:
            self._stop_locked()

    def restart(self) -> None:
        """
        Stop and start the monitor as one atomic operation. While it runs,
        is_alive() reports True so the watchdog does not trigger a shutdown.
        """
        with self._lock:
            self._restarting = True
            try:
                self._stop_locked()
                self._start_locked()
            finally:
                self._restarting = False

    def is_alive(self) -> bool:
        """
        Return whether the current monitor instance is running.

        Intentionally lock-free: this is called from the asyncio event loop
        and must never block while restart() holds the lock.
        """
        if self._restarting:
            return True
        current = monitor
        return current is not None and current.is_alive()

    def _start_locked(self) -> None:
        """
        Create and start the monitor while holding the manager lock.
        """
        global monitor
        if monitor is None:
            configuration = load_config_json(self.config_path)
            monitor = create_monitor(
                local_ip=detect_local_ip(logger=logger),
                networks=configuration.get("networks"),
                database_config=configuration["database"],
                arp_noise_limit=configuration["monitoring"].get("arp_noise_limit"),
                metric_retention_days=configuration["database"].get(
                    "metric_retention_days", None
                ),
                availability_retention_days=configuration["database"].get(
                    "availability_retention_days", None
                ),
                max_thread_workers=configuration["monitoring"].get("max_workers"),
                logger=logger,
                alert_rules=configuration["alert_rules"],
                config_file_path=self.config_path,
                diagnostics=self.diagnostics,
            )
            monitor.start()

    def _stop_locked(self) -> None:
        """
        Stop the active monitor and reset the global monitor reference.
        """
        global monitor
        if monitor is not None:
            monitor.stop()
            self.diagnostics.remove_all()
            monitor = None

    def get_monitor(self) -> NetworkMonitorCore | None:
        """
        Return the global instance of `NetworkMonitorCore`, or `None`.
        """
        return monitor


def detect_local_ip(logger: logging.Logger) -> str | None:
    """
    Look up the address of the default route by opening a dummy UDP connection
    to `8.8.8.8:80`. No packet is sent.

    The result is only a fallback: it is shown on the dashboard and used to
    skip this machine's own address. It is never used as the source of probes,
    so the lookup may fail on a network without a default route.

    Args:
        logger (Logger): Logger used for recording logs.

    Returns:
        str | None: The address, or `None` if there is no default route.
    """
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            logger.debug(f"Sending a dummy UDP request to {REMOTE_PROBE_IP}:80")
            s.connect((REMOTE_PROBE_IP, 80))
            address = s.getsockname()[0]
        logger.debug(f"The default route uses the address {address}")
        return address
    except OSError:
        logger.warning("No default route found. Using the system's routing table.")
    except Exception as e:
        logger.warning(f"Local IP detection failed: {e}")
    return None


def load_logging_yaml(arguments: Namespace) -> dict:
    """
    Load logging YAML configuration and adjust file handler and verbosity.

    Args:
        arguments (Namespace): Command-line arguments.

    Returns:
        dict: Logging configuration for uvicorn.
    """
    with open(LOGGING_YAML_PATH) as file:
        config = safe_load(file)

    log_output = arguments.logs
    if log_output:
        config["handlers"]["file"]["filename"] = log_output
    else:
        config["handlers"].pop("file", None)

        for logger in config.get("loggers", {}).values():
            handlers = logger.get("handlers", [])
            if "file" in handlers:
                handlers.remove("file")

    if arguments.verbose >= 1:
        if log_output:
            config["handlers"]["file"]["level"] = "DEBUG"
        config["handlers"]["console"]["level"] = "DEBUG"
        config["loggers"]["core"]["level"] = "DEBUG"

    return config


def configure_alembic_logger(log_yaml: dict) -> None:
    """
    Apply the Alembic logger from logging.yaml before the migrations run.
    Uvicorn applies the full configuration later, when the server starts.
    """
    logging.config.dictConfig(
        {
            "version": 1,
            "disable_existing_loggers": False,
            "formatters": log_yaml["formatters"],
            "handlers": log_yaml["handlers"],
            "loggers": {"alembic": log_yaml["loggers"]["alembic"]},
        }
    )


def configure_logger(arguments: Namespace) -> logging.Logger:
    """
    Initialize the core logger and adjust verbosity.
    """
    log_output = arguments.logs
    use_color = arguments.color != "false"

    core_logger = get_core_logger(log_output, use_color)
    core_logger.setLevel(logging.DEBUG if arguments.verbose >= 1 else logging.INFO)

    return core_logger


def create_monitor(
    local_ip: str | None,
    networks: list[dict] | None,
    database_config: dict[str, str],
    arp_noise_limit: float,
    metric_retention_days: int,
    availability_retention_days: int,
    max_thread_workers: int,
    logger: logging.Logger,
    alert_rules: dict,
    config_file_path: str,
    diagnostics: DiagnosticManager,
) -> NetworkMonitorCore:
    """
    Create an instance of NetworkMonitorCore.

    Args:
        local_ip (str | None): Address found by the default route lookup, or `None`.
        networks (list[dict] | None): The `networks` setting from config.json.
        database_config (dict[str, str]): The database configuration, including the database type and path.
        arp_noise_limit (float): Threshold above which ARP fluctuations are treated as noise.
        metric_retention_days (int): Number of days to retain metric data.
        availability_retention_days (int): Number of days to retain availability data.
        max_thread_workers (int): The concurrency limit for the
            `ThreadPoolExecutor` handling ICMP probes
        logger (Logger): Logger used for recording logs
        alert_rules (dict): alert_rules loaded from config.json.
        config_file_path (str): Path to the config file to load.
        diagnostics (DiagnosticManager): Instance of DiagnosticManager to collect application's
            issues.

    Returns:
        NetworkMonitorCore: Instance of NetworkMonitorCore.
    """
    global monitor
    if monitor is None:
        logger.debug(
            f"Creating the monitor: database={database_config.get('type')}, "
            f"max_workers={max_thread_workers}, arp_noise_limit={arp_noise_limit}, "
            f"metric_retention_days={metric_retention_days}, "
            f"availability_retention_days={availability_retention_days}"
        )
        monitor = NetworkMonitorCore(
            local_ip=local_ip,
            networks=networks,
            arp_noise_limit=arp_noise_limit,
            metric_retention_days=metric_retention_days,
            availability_retention_days=availability_retention_days,
            database_config=database_config,
            max_thread_workers=max_thread_workers,
            alert_rules=alert_rules,
            config_file_path=config_file_path,
            diagnostics=diagnostics,
        )
    return monitor


def get_monitor() -> NetworkMonitorCore:
    """
    Returns the global instance of NetworkMonitorCore.
    """
    return monitor


def create_diagnostics() -> DiagnosticManager:
    """
    Create and cache the global diagnostics manager if it does not exist.

    Returns:
        DiagnosticManager: The initialized diagnostics manager instance.
    """
    global diagnostics
    if diagnostics is None:
        diagnostics = DiagnosticManager()
    return diagnostics


def get_diagnostics() -> DiagnosticManager:
    """
    Return the global diagnostics manager instance.

    Returns:
        DiagnosticManager: The active diagnostics manager used throughout the app.
    """
    return diagnostics


def is_loopback(host: str) -> bool:
    """Return whether the host is reachable only from this machine."""
    if host == "localhost":
        return True
    try:
        return ip_address(host).is_loopback
    except ValueError:
        return False


def auth_database_path(arguments: Namespace) -> Path:
    """Return the account database path chosen on the command line."""
    if arguments.auth_db:
        return Path(arguments.auth_db)
    return default_auth_path(arguments.config)


def read_new_password() -> str:
    """Read a new password from the terminal, or one line from a pipe."""
    if not sys.stdin.isatty():
        return sys.stdin.readline().rstrip("\r\n")
    password = getpass.getpass("New password: ")
    if getpass.getpass("Repeat the password: ") != password:
        raise ValueError("The passwords do not match.")
    return password


def set_admin_password(arguments: Namespace, logger: logging.Logger) -> None:
    """Create the admin account, or replace its password and end its sessions."""
    path = auth_database_path(arguments)
    try:
        password = read_new_password()
        problem = password_problem(password, ADMIN_USER)
        if problem:
            raise ValueError(problem)
        AuthStore(path).set_password(ADMIN_USER, hash_password(password))
    except (KeyboardInterrupt, EOFError):
        logger.error("No password was set.")
        raise SystemExit(2) from None
    except (ValueError, OSError, sqlite3.Error, RuntimeError) as e:
        logger.error(f"No password was set. {e}")
        raise SystemExit(2) from None
    logger.info(f"Password set for user {ADMIN_USER!r} in {path}.")


def check_server_settings(arguments: Namespace, logger: logging.Logger) -> AuthSettings:
    """
    Refuse to start an unprotected dashboard.

    Returns:
        AuthSettings: The account database and the session lifetimes.
    """
    has_tls = bool(arguments.ssl_certfile and arguments.ssl_keyfile)
    if not is_loopback(arguments.host) and not has_tls:
        logger.error(
            "Listening beyond localhost requires --ssl-certfile and --ssl-keyfile. Quitting."
        )
        raise SystemExit(2)

    path = auth_database_path(arguments)
    try:
        # Opening a missing file would create it, so look first.
        store = AuthStore(path) if path.exists() else None
        has_account = store is not None and store.has_users()
    except (OSError, sqlite3.Error, RuntimeError) as e:
        logger.error(f"Cannot open the account database {path}: {e} Quitting.")
        raise SystemExit(2) from None
    if not has_account:
        logger.error(
            f"No account found in {path}. Create it with `woninet --set-password`, "
            "adding the same --config or --auth-db options. Quitting."
        )
        raise SystemExit(2)

    return AuthSettings(
        store=store,
        idle_seconds=arguments.session_idle_minutes * 60,
        max_seconds=arguments.session_max_hours * 3600,
    )


def run_server(
    ip: str,
    port: int,
    log_yaml: dict,
    diagnostics: DiagnosticManager,
    auth: AuthSettings,
    allowed_hosts: list[str] | None = None,
    ssl_certfile: str | None = None,
    ssl_keyfile: str | None = None,
) -> None:
    """
    Initialize and run the uvicorn ASGI server.

    Args:
        ip (str): Host used for running the server.
        port (int): Port number to serve the host.
        log_yaml (dict): Logging configuration for uvicorn.
    """
    from woninet.server.app import app

    app.state.auth = auth
    hosts = set(LOOPBACK_HOSTS) | {name.lower() for name in allowed_hosts or []}
    # Bandit false positive: this compares addresses and binds nothing.
    if ip not in ("0.0.0.0", "::"):  # nosec B104
        hosts.add(ip.lower())
    app.state.allowed_hosts = frozenset(hosts)
    config = uvicorn.Config(
        app,
        host=ip,
        port=port,
        log_config=log_yaml,
        ssl_certfile=ssl_certfile,
        ssl_keyfile=ssl_keyfile,
    )
    server = uvicorn.Server(config)
    app.state.uvicorn_server = server
    app.state.diagnostics = diagnostics
    server.run()


def main() -> None:
    """
    Entry point for woninet.
    """
    global diagnostics
    global config_json_path
    global logger

    arguments = args()

    if arguments.version:
        from woninet.__init__ import __version__

        print(__version__)
        return

    config_json_path = arguments.config

    port = arguments.port

    core_logger = configure_logger(arguments=arguments)
    logger = core_logger
    log_yaml = load_logging_yaml(arguments=arguments)

    if arguments.set_password:
        set_admin_password(arguments, core_logger)
        return

    auth = check_server_settings(arguments, core_logger)

    diagnostics = create_diagnostics()

    monitor_manager = MonitorManager()
    try:
        try:
            # migrate the database
            configure_alembic_logger(log_yaml)
            run_migrations(config_json_path)
        except Exception:
            core_logger.error("Database migration failed.")
            raise

        run_server(
            ip=arguments.host,
            port=port,
            log_yaml=log_yaml,
            diagnostics=diagnostics,
            auth=auth,
            allowed_hosts=arguments.allowed_host,
            ssl_certfile=arguments.ssl_certfile,
            ssl_keyfile=arguments.ssl_keyfile,
        )
    except KeyboardInterrupt:
        pass
    except ValueError as e:
        core_logger.error(f"{e} Quitting.")
    except NameError as e:
        core_logger.error(e)
    except OperationalError as e:
        core_logger.error(e)
    except DatabaseConnectionFailed as e:
        core_logger.error(e)
    except Exception as e:
        core_logger.error(e)
    finally:
        if monitor_manager is not None:
            monitor_manager.stop()
