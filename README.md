# Woninet

[![PyPI version](https://img.shields.io/pypi/v/woninet)](https://pypi.org/project/woninet/)
[![Python](https://img.shields.io/badge/python-3.12-blue)](https://www.python.org/)
[![License](https://img.shields.io/pypi/l/woninet)](https://github.com/woninet/woninet/blob/main/LICENSE)
[![Downloads](https://img.shields.io/pypi/dm/woninet)](https://pypi.org/project/woninet/)

A local network monitoring system.

**Woninet** detects network hosts, tracks their availability, and measures latency, packet loss, and jitter. It continuously collects metrics and evaluates configurable alert rules in real time.

![Woninet dashboard](https://raw.githubusercontent.com/woninet/woninet/refs/heads/dev/public/img/woninet-dashboard.png)

## Table of Contents

- [Features](#features)
- [Requirements](#requirements)
- [Quick Start](#quick-start)
- [Installation](#installation)
- [Dashboard Login](#dashboard-login)
- [Configuration](#configuration)
- [Usage](#usage)
- [Platform Notes](#platform-notes)
- [Testing](#testing)
- [Known Issues](#known-issues)
- [Documentation](#documentation)
- [Contributing](#contributing)
- [License](#license)

## Features

- **ARP + ICMP host detection.** Distinguishes real devices from nonexistent IP addresses and filters out Wi-Fi ARP-delay noise.
- **Alert engine.** Evaluates real-time alert rules, such as latency thresholds, against collected metrics.
- **Threaded collectors.** Sends ICMP probes concurrently using a configurable number of worker threads.
- **Custom SQL database (PostgreSQL, SQLite).** Persists devices, recorded metrics, alert states, and alert events.
- **Diagnostics Manager.** Preserves, Collects, and handle application's issues and send them to user to resolve.

## Requirements

- Python 3.12 or later.
- Elevated network privileges, because ARP and ICMP probing use raw sockets. On Linux, either of the following satisfies this requirement:
  - the `cap_net_raw` capability granted to the Python interpreter (recommended, see [Installation](#installation)), or
  - root privileges (discouraged for security reasons).

## Quick Start

On Linux, the minimal path is:

```shell
python3 -m venv --copies venv
source venv/bin/activate
pip install woninet
sudo setcap cap_net_raw=eip venv/bin/python3
woninet --help
```

Before starting Woninet, configure the required environment variables as described in [Environment Variables](#environment-variables).

For Docker, macOS, Windows, and source installs, see [Installation](#installation).

## Installation

**Note:** Before starting Woninet, configure the required environment variables as described in [Environment Variables](#environment-variables).

### Option 1: Install from PyPI

#### Linux (recommended: `icmplib` with `cap_net_raw`)

Create and activate a virtual environment. The `--copies` flag forces Python to copy the interpreter instead of symlinking it, which is required because the capability is applied directly to the interpreter binary:

```shell
python3 -m venv --copies venv
source venv/bin/activate
```

Install Woninet:

```shell
pip install woninet
```

Grant the required capability to the Python interpreter:

```shell
sudo setcap cap_net_raw=eip venv/bin/python3
```

Run Woninet:

```shell
woninet --help
```

#### Linux (fallback: system `ping`)

If you do not grant the capability, Woninet falls back to the system `ping` command. Create the environment without `--copies`:

```shell
python3 -m venv venv
source venv/bin/activate
pip install woninet
woninet --help
```

#### macOS and Windows

```shell
pip install woninet
woninet --help
```

See [Platform Notes](#platform-notes) for privilege considerations on these systems.

### Option 2: Docker (Linux only)

Clone the repository and run:

```shell
chmod +x build_docker.sh
sudo ./build_docker.sh
```

The script builds the image, asks for the dashboard password on the first run, starts the container with `docker compose up -d` and prints the localhost address.

To change the password later:

```shell
sudo docker compose run --rm woninet --config /data/config.json --set-password
```

To open Woninet manually, type `http://127.0.0.1:8080` address in the browser.

### Option 3: Install from source

1. Clone the repository:

    ```shell
    git clone https://github.com/woninet/woninet
    cd woninet
    ```

2. Create and activate a virtual environment **outside** the project directory to avoid `Multiple top-level packages discovered in a flat-layout` errors.

    Linux

    ```shell
    python3 -m venv --copies ../venv
    source ../venv/bin/activate
    ```

    Windows (PowerShell):

    ```powershell
    py -m venv ..\venv
    ..\venv\Scripts\Activate.ps1
    ```

3. Install Woninet locally:

   ```shell
   pip3 install .
   ```

4. Grant raw-socket access and run.

   **Linux:** grant the capability to the virtual environment's interpreter, then run Woninet:

   ```shell
   sudo setcap cap_net_raw=eip ../venv/bin/python3
   woninet --version
   ```

   Running with `sudo` instead is possible but discouraged for security reasons:

   ```shell
   sudo ../venv/bin/python3 -m woninet
   ```

   **macOS and Windows:** run `woninet --version` after installation.

## Dashboard Login

The dashboard is protected by a login page. There is one account, `admin`, and there is no sign-up. Create its password before the first start:

```shell
woninet --set-password
```

A password needs at least 15 characters. Any characters are allowed, including spaces, so a passphrase of several words works well. Easily guessed passwords are refused. Run the same command again to change or reset the password, which also logs out every session. No restart is needed.

Scripts can pipe the password in, ideally from a secret store so that it does not stay in the shell history:

```shell
pass show woninet | woninet --set-password
```

### Where accounts are stored

The password hash (Argon2id) and the login sessions are kept in `auth.db`, a SQLite file next to `config.json`. It is separate from the monitoring database, also when that is PostgreSQL. Only its owner can read it on Linux and macOS. Use `--auth-db` to choose another path, and pass the same `--config` or `--auth-db` options to `--set-password` and to the server.

### Sessions

| Option | Default | Description |
|---|---|---|
| `--session-idle-minutes` | `30` | Log out after this time without mouse or keyboard use. At least `5`. An open dashboard that only refreshes itself counts as idle. |
| `--session-max-hours` | `12` | Log out this long after logging in, even when in use. |

### Failed logins

Each failed login is logged with the user name and client address. After 10 failures within a minute, a client has to wait. An account that keeps failing from many addresses is also slowed down. A browser that has logged in successfully before is not affected by that, so someone guessing the password does not lock you out of it.

## Configuration

Alert rules and monitoring settings are defined in a JSON file. Rename `config.example.json` to `config.json`; Woninet loads it at startup.

When installing from PyPI, `config.example.json` is not included, so Woninet creates a `config.json` file with default values.

To use a different configuration file, pass its path with the `--config` CLI flag.

### Example

```json
{
    "monitoring": {
        "arp_noise_limit": 300.0,
        "max_workers": 4
    },
    "database": {
        "type": "sqlite",
        "path": "woninet.db",
        "metric_retention_days": 30,
        "availability_retention_days": 90
    },
    "networks": [
        {
            "name": "default",
            "targets": ["192.168.1.1", "192.168.1.10", "192.168.1.20-30"]
        },
        {
            "name": "office",
            "targets": ["10.0.1.1-50"],
            "source": "10.0.1.5",
            "interval": 30
        }
    ],
    "alert_rules": [
        {
            "metric": "latency",
            "threshold": 100,
            "consecutive_checks": 3
        },
        {
            "metric": "packet_loss",
            "threshold": 0.0,
            "consecutive_checks": 1
        },
        {
            "metric": "jitter",
            "threshold": 40.0,
            "consecutive_checks": 3
        }
    ]
}
```

### Settings reference

#### Monitoring

| Key | Description |
|---|---|
| `arp_noise_limit` | Latency threshold in milliseconds used to filter ARP resolution noise. Set to `0` to disable filtering. Helps eliminate Wi-Fi latency spikes. |
| `max_workers` | Maximum number of worker threads used to send ICMP pings. Higher values may increase system load and latency. |

#### Database

| Key | Description |
|---|---|
| `database.type` | The database backend: `sqlite` or `postgresql`. |
| `database.path` | The database location. For `sqlite`, this is the path to the database file. For `postgresql`, this is a connection URL (see below). |
| `database.metric_retention_days` | Number of days to retain metric data. Data older than this period will be removed. A value of `0` disables automatic removal. |
| `database.availability_retention_days` | Number of days to retain availability data. Data older than this period will be removed. A value of `0` disables automatic removal. |

For PostgreSQL, set `type` to `postgresql` and provide the connection URL as `path`:

```json
"database": {
    "type": "postgresql",
    "path": "postgresql+psycopg://user:password@localhost:5432/woninet_db"
}
```

The URL format is `postgresql+psycopg://<username>:<password>@<host>:<port>/<database>`. If the password contains special characters (such as `@`, `:` or `/`), percent-encode them.

**Note: For the PostgreSQL database, it's recommended to provide the path through `.env`**

A connection URL contains credentials, so storing it in `config.json` is discouraged. Instead, define the `WONINET_DATABASE_URL` variable in a `.env` file. When set, it **overrides** `database.path` in `config.json`:

```shell
WONINET_DATABASE_URL=postgresql+psycopg://user:password@localhost:5432/woninet
```

In this case, `config.json` only needs the backend type:

```json
"database": {
    "type": "postgresql"
}
```

The precedence order is:

1. `WONINET_DATABASE_URL` (`.env` file)
2. `database.path` in `config.json`

Defining the `WONINET_DATABASE_URL` variable in the `.env` file is optional. SQLite users can set `path` directly in `config.json`.

The `.env` should be kept in the project's root directory.

#### Networks

`networks` lists the targets to scan, in groups. Each network can have its own source address and scan interval. By default, probes are sent from the address that the operating system chooses from its routing table, and every target is scanned in every cycle. Networks can be edited in `config.json` or on the Settings page of the dashboard, where **Add network** creates a new one. A new configuration file has one network named `default` without targets, so nothing is scanned until you add some.

| Key | Description |
|---|---|
| `name` | Required. A unique name of up to 64 characters. |
| `targets` | Required. A list of single addresses or last-octet ranges (for example `192.168.1.1-100`) to scan. An empty list indicates that no scan cycle will run for this network. Monitoring is currently limited to a /24 subnet (see [Known Issues](#known-issues)). |
| `source` | Optional. A local IPv4 address to send probes from. Without it, the operating system chooses. Woninet reports an error at startup, and refuses to save the setting on the Settings page, if the address does not belong to this machine. |
| `interval` | Optional. Minimum seconds between two scans of this network, from `0` to `3600`. The default `0` scans it in every cycle. |

An address can be in one network only, there can be at most 64 networks, and the total is limited to 1024 addresses. The addresses of the machine itself, including loopback addresses, are never probed.

**Upgrading from an earlier version:** the `target_ip_list` setting no longer exists. When Woninet starts with a configuration file that still has it, the addresses are moved into a network named `default`, so they are scanned as before, and the old file is saved as `config.json.bak`. If the file cannot be written (for example, a read-only Docker mount), the converted setting is used for that run and a warning is logged. If you downgrade after the conversion, restore the backup.

#### Alert rules

| Key | Description |
|---|---|
| `metric` | The metric to evaluate: `latency`, `packet_loss`, or `jitter`. |
| `threshold` | The value that triggers the alert. |
| `consecutive_checks` | Number of consecutive evaluations required before the alert state changes. Higher values reduce false positives. |

#### Units and ranges

- **Latency:** thresholds are evaluated in milliseconds.
- **Jitter:** thresholds are evaluated in milliseconds.
- **Packet loss:** values are percentages in the range 0.0 to 100.0. A value of 100.0 indicates 100% packet loss, and a threshold of 0.0 triggers on any packet loss.

### Environment Variables

A `.env` file is optional. It is only needed to keep the PostgreSQL connection URL out of `config.json`:

```env
WONINET_DATABASE_URL=postgresql+psycopg://user:password@localhost:5432/woninet_db
```

The `.env` should be kept in the project's root directory.

## Usage

See the [usage guide](https://github.com/woninet/woninet/blob/main/docs/usage.md) for common ways to run Woninet and how to resolve common issues.

## Platform Notes

| Platform | Probing method | Privileges |
|---|---|---|
| Linux | `icmplib` (recommended) or system `ping` (fallback) | `cap_net_raw` on the interpreter, or root |
| macOS | Untested | Untested |
| Windows | `icmplib` (recommended) or system `ping` (fallback) | Untested |

Woninet has been developed and tested on Linux. macOS and Windows have not been extensively tested, so installation and behavior on those platforms are not guaranteed. Feedback and bug reports from users on these systems are welcome.

**Windows Python compatibility:** When using Psycopg's binary distribution, use standard CPython. Free-threaded Python builds (identified by the `t` ABI tag, such as `cp314t`) may not have compatible `psycopg-binary` wheels available. If installation fails with a `psycopg-binary` distribution error, check your Python build and consider using standard CPython instead.

Docker deployment is available on Linux only.

## Testing

Install the optional test dependencies:

```shell
pip install -e ".[test]"
```

Then run:

```shell
pytest
```

## Known Issues

### 1. Monitoring is limited to a single /24 subnet

Monitoring is currently limited to a single /24 subnet.

### 2. Device history does not follow a device that changes IP address

Woninet identifies a device by its IP address and records its MAC address as an attribute. When a device's address changes, for example because DHCP assigns a new one, Woninet may recognize the device by its MAC address and move its record to the new address. Every such move, and every MAC change at an address, is written to the log as a `SECURITY` entry.

**The device's history is not moved with it.** Availability (uptime) data, metrics and alert history stay tied to the old IP address:

- The hourly availability data of the old address is deleted during database cleanup, because that address no longer belongs to a device.
- Metrics and alert history remain under the old address until they expire, and are not shown for the moved device.
- The moved device therefore starts with little or no history at its new address. The availability figures of a device that changes address often will be incomplete.

**Recommendations**

- Give devices you want to track over time a **DHCP reservation** in your router so they always keep the same IP address.
- Do not set a static IP address on a device inside the router's DHCP pool. Two devices can then end up using the same address, which makes the MAC address of that record change back and forth and the availability data unreliable.
- Treat `SECURITY` log entries about moved devices or changed MAC addresses as events to check. A device that copies another device's MAC address looks the same as a real address change.

## Documentation

For questions or clarification, see the [documentation](https://github.com/woninet/woninet/blob/main/docs/documentation.md).

## Contributing

Thank you for considering a contribution to Woninet. To help maintain code quality, stability, and a predictable release process, please review the [Contributing Guide](https://github.com/woninet/woninet/blob/dev/CONTRIBUTING.md) before submitting changes.

## License

This project is licensed under the terms of the MIT license.
