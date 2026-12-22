import logging
import socket
import threading
from argparse import Namespace
from ipaddress import ip_address
from pathlib import Path

import uvicorn
from sqlalchemy.exc import OperationalError
from yaml import safe_load

from woninet.core.diagnostic import DiagnosticManager
from woninet.core.engine import NetworkMonitorCore
from woninet.exc import DatabaseConnectionFailed
from woninet.migration import run_migrations
from woninet.server.security import LOOPBACK_HOSTS, MIN_PASSWORD_LENGTH
from woninet.settings import get_settings
from woninet.utilities.arguments import args
from woninet.utilities.load_configuration import load_config_json
from woninet.utilities.logger import TRACE_LEVEL, get_core_logger

# Global Variables
LOGGING_YAML_PATH = Path(__file__).parent / "logging.yaml"
REMOTE_PROBE_IP = "8.8.8.8"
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

    def wait(self) -> None:
        """Block until the active monitor thread exits."""
        current = monitor
        if current is not None:
            current.wait()

    def _start_locked(self) -> None:
        """
        Create and start the monitor while holding the manager lock.
        """
        global monitor
        if monitor is None:
            configuration = load_config_json(self.config_path)
            monitor = create_monitor(
                local_ip=detect_local_ip(logger=logger),
                target_ip=configuration["target_ip_list"],
                database_config=configuration["database"],
                arp_noise_limit=configuration["monitoring"]["arp_noise_limit"],
                metric_retention_days=configuration["database"].get(
                    "metric_retention_days", None
                ),
                availability_retention_days=configuration["database"].get(
                    "availability_retention_days", None
                ),
                max_thread_workers=configuration["monitoring"]["max_workers"],
                logger=logger,
                alert_rules=configuration["alert_rules"],
                config_file_path=self.config_path,
                diagnostics=self.diagnostics,
                networks=configuration.get("networks"),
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
            logger.trace(f"Sending a dummy UDP request to {REMOTE_PROBE_IP}:80")
            s.connect((REMOTE_PROBE_IP, 80))
            return s.getsockname()[0]
    except OSError:
        logger.warning("No default route found. Using the system's routing table.")
    except Exception as e:
        logger.warning(f"Local IP detection failed: {e}")
    return None


def load_logging_yaml(log_output: str | None) -> dict:
    """
    Load logging YAML configuration and adjust file handler if needed.

    Args:
        log_output (str): The file path to save logs.

    Returns:
        dict: Logging configuration for uvicorn.
    """
    with open(LOGGING_YAML_PATH) as file:
        config = safe_load(file)

    if log_output:
        config["handlers"]["file"]["filename"] = log_output
    else:
        config["handlers"].pop("file", None)

        for logger in config.get("loggers", {}).values():
            handlers = logger.get("handlers", [])
            if "file" in handlers:
                handlers.remove("file")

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

    if arguments.verbose == 1:
        core_logger.setLevel(logging.DEBUG)
    elif arguments.verbose >= 2:
        core_logger.setLevel(TRACE_LEVEL)

    if not arguments.cli:
        core_logger.setLevel(logging.ERROR)

    return core_logger


def create_monitor(
    local_ip: str | None,
    target_ip: list[str],
    database_config: dict[str, str],
    arp_noise_limit: float,
    metric_retention_days: int,
    availability_retention_days: int,
    max_thread_workers: int,
    logger: logging.Logger,
    alert_rules: dict,
    config_file_path: str,
    diagnostics: DiagnosticManager,
    networks: list[dict] | None = None,
) -> NetworkMonitorCore:
    """
    Create an instance of NetworkMonitorCore.

    Args:
        local_ip (str | None): Address found by the default route lookup, or `None`.
        target_ip (list[str]): User-provided IP addresses or ranges to scan.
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
        networks (list[dict] | None): The `networks` setting from config.json.

    Returns:
        NetworkMonitorCore: Instance of NetworkMonitorCore.
    """
    global monitor
    if monitor is None:
        logger.debug(f"ARP noise limit set to {arp_noise_limit}")
        logger.trace(f"Using {database_config.get('type')} as database.")
        logger.trace(f"Max thread workers for scanning set to {max_thread_workers}.")
        monitor = NetworkMonitorCore(
            local_ip=local_ip,
            target_ip=target_ip,
            arp_noise_limit=arp_noise_limit,
            metric_retention_days=metric_retention_days,
            availability_retention_days=availability_retention_days,
            database_config=database_config,
            max_thread_workers=max_thread_workers,
            alert_rules=alert_rules,
            config_file_path=config_file_path,
            diagnostics=diagnostics,
            networks=networks,
        )
    return monitor


def get_monitor() -> NetworkMonitorCore:
    """
    Returns the instance of NetworkMonitorCore for easier access in both CLI mode
    and web dashboard.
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


def check_server_settings(arguments: Namespace, logger: logging.Logger) -> str:
    """
    Refuse to start an unprotected dashboard.

    Returns:
        str: The dashboard password.
    """
    secret = get_settings().woninet_password
    password = secret.get_secret_value() if secret else ""
    if len(password) < MIN_PASSWORD_LENGTH:
        logger.error(
            f"Set WONINET_PASSWORD (at least {MIN_PASSWORD_LENGTH} characters). Quitting."
        )
        raise SystemExit(2)

    has_tls = bool(arguments.ssl_certfile and arguments.ssl_keyfile)
    if not is_loopback(arguments.host) and not has_tls:
        logger.error(
            "Listening beyond localhost requires --ssl-certfile and --ssl-keyfile. Quitting."
        )
        raise SystemExit(2)

    return password


def run_server(
    ip: str,
    port: int,
    log_yaml: dict,
    diagnostics: DiagnosticManager,
    password: str,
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

    app.state.dashboard_password = password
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
    Entry point for woninet. Launch either the web dashboard or the CLI
    monitor based on command-line arguments.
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
    log_yaml = load_logging_yaml(log_output=arguments.logs)

    serves_web = not arguments.cli and not hasattr(arguments, "func")
    password = check_server_settings(arguments, core_logger) if serves_web else ""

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

        if arguments.cli:
            core_logger.warning(
                "The CLI interface is deprecated. Run `woninet` to use server mode instead."
            )
            monitor_manager.start()
            monitor_manager.wait()
        else:
            run_server(
                ip=arguments.host,
                port=port,
                log_yaml=log_yaml,
                diagnostics=diagnostics,
                password=password,
                allowed_hosts=arguments.allowed_host,
                ssl_certfile=arguments.ssl_certfile,
                ssl_keyfile=arguments.ssl_keyfile,
            )
    except KeyboardInterrupt:
        core_logger.info("Keyboard interrupted. Wait for shut down...")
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
