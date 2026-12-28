# Usage

This guide explains common ways to run Woninet and how to resolve common issues.

## Table of Contents

- [1. How to run](#1-how-to-run)
- [2. Logging](#2-logging)
- [3. Issues and Troubleshooting](#3-issues-and-troubleshooting)
  - [Serving Woninet on Addresses Other Than Localhost](#serving-woninet-on-addresses-other-than-localhost)
  - [Login Problems](#login-problems)
  - [Database Migration Troubleshooting](#database-migration-troubleshooting)
  - [ARP Noise Limit](#arp-noise-limit)
  - [Database and Network Synchronization](#database-and-network-synchronization)
  - [Address Already in Use](#address-already-in-use)

# 1. How to run

The simplest way to run Woninet is:

```shell
woninet
```

Create the dashboard password first with `woninet --set-password` (see [Dashboard Login](../README.md#dashboard-login)). The dashboard is then served on `http://127.0.0.1:8080`.

You can enable more verbose output using:

```shell
woninet -v # DEBUG level
```

# 2. Logging

Logs can be written to a file using the `--logs` parameter.
By default, logs are printed only to `stdout`

```shell
woninet --logs logs.log
```

The server and the monitoring core share one configuration (`woninet/logging.yaml`),
so the console and the log file receive the same messages at the same level.

| Option | Core (monitor) logs | Server and Alembic logs |
|---|---|---|
| default | `INFO` and above | `INFO` and above |
| `-v` | `DEBUG` and above | `INFO` and above |

`DEBUG` shows what the monitor is doing: the networks it scans, a summary of each scan
cycle, devices that became reachable or unreachable, alert changes, retention clean-up
and, if the database migration fails, which part of the schema differs. Repeating the flag
(`-vv`) has no further effect. The server's own `DEBUG` output is protocol detail and is not
enabled.

# 3. Issues and Troubleshooting

## Serving Woninet on Addresses Other Than Localhost

By default, Woninet listens on `http://127.0.0.1:8080`, making the dashboard accessible only from the local machine.

For security reasons, serving Woninet on addresses other than localhost requires TLS. You must provide a TLS certificate and its corresponding private key using the `--ssl-certfile` and `--ssl-keyfile` options.

Once configured, you can access the dashboard using the `HTTPS` scheme (e.g., `https://192.168.10.10:8080`).

Attempting to serve Woninet on a non-localhost address without providing both TLS files will result in the following error:

```text
[ERROR] Listening beyond localhost requires --ssl-certfile and --ssl-keyfile. Quitting.
```

### Command Example

```bash
Woninet --host 192.168.10.10 \
    --ssl-certfile path/to/ssl-cert.pem \
    --ssl-keyfile path/to/ssl-key.pem
```

**Note:** Ensure that the certificate is valid for the hostname or IP address used to access Woninet. Self-signed certificates may trigger browser security warnings unless explicitly trusted.

## Login Problems

| Message | Cause and solution |
|---|---|
| `No account found in ... Quitting.` | Run `woninet --set-password` with the same `--config` or `--auth-db` options as the server. |
| `Wrong user name or password.` | The user name is `admin`. Reset the password with `woninet --set-password`. |
| `Too many failed logins.` | Wait for the time shown. Restarting Woninet also clears the count. |

## Database Migration Troubleshooting

Woninet automatically applies pending database migrations at startup using the `run_migrations()` function.

### Database Configuration Errors

Users may encounter migration errors caused by an invalid or incomplete database configuration, such as:

- `Invalid database configuration`
- `SQLite database path is missing`
- `Database type is missing`
- `PostgreSQL database URL is missing`
- `Unsupported database type: {database_type}`

These issues can be resolved correcting the database configuration. See [Configuration](https://github.com/woninet/woninet/tree/main#configuration) in the README for the required configuration format.

### Alembic Revision Errors

Woninet expects exactly one active Alembic revision in the database version table. If the database contains multiple active revisions, migration will fail with:

`Expected one Alembic revision, found {len(revisions)}`

This usually indicates that the database has multiple migration heads. Ensure that the migration history contains a single active head and avoid modifying the version table manually.

Users may also encounter:

`Unknown Alembic revision: {revision ID}`

This indicates that the database references a migration revision that is not available in the installed Woninet migration scripts. This can happen when the database has been migrated manually or when its migration history is inconsistent with the installed version.

### Database Schema Compatibility

Starting with Woninet 3.0.0, Alembic uses the Woninet v2.3.0 database schema as its baseline.

Existing databases must match this baseline schema before subsequent migrations can be applied. Databases with incompatible or unrecognized schemas are rejected with:

`Unrecognized database schema. Migration aborted.`

Databases using older or manually modified schemas may therefore require an appropriate upgrade or migration path before they can be used with Woninet 3.0.0.

## ARP Noise Limit

Devices with latency equal to or higher than the arp_noise_limit value are considered ARP noise and
will not be stored in the database.
If you are on a weak or unstable network, you may want to adjust this threshold.

**Note:** The `arp_noise_limit` value can be changed from the `config.json` file or the settings page form the web dashboard. Check the `Configuration` section in `README.md`.

**Examples:**

Stores all detected devices regardless of latency:

```json
"arp_noise_limit": 0.0,
```

Only considers devices with latency above 300.0 as ARP noise:

```json
"arp_noise_limit": 300.0
```

## Database and Network Synchronization

The `SQLite` database identifies devices using a combination of MAC and IP addresses.
If you move Woninet to a different network, the IP subnet will likely change (e.g.,
from `192.168.1.x` to `192.168.2.x`).

Using the same database across different subnets can lead to data inconsistency. Stale
records for devices that are not currently online may persist, and historical alert events
may no longer correctly correlate with the new network topology.

**Recommendation:** It is highly recommended to initialize a new database file when switching
to a different network to ensure data integrity. You can do this using:

```json
"database": {
    "type": "Current database type",
    "path":"path_to_new_database"
}
```

**Note:** The `database` value can be changed from the `config.json` file. Check the `Configuration` section in `README.md`.

## Address Already in Use

The default port for server mode is `8080`. If Woninet exits with an `Address already
in use` error, use a different port:

```shell
woninet -p 9090
```

---

If you encounter additional issues, feel free to open an issue on the
[woninet](https://github.com/woninet/woninet) GitHub repository.
