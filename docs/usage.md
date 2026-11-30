# Usage

This guide explains common ways to run Woninet and how to resolve common issues.

# 1. Running Modes

## Web Dashboard

The simplest way to run Woninet is:

```shell
woninet
```

Set `WONINET_PASSWORD` first (see the README). The dashboard is then served on `http://127.0.0.1:8080`. In this mode, core logging is set to ERROR to reduce unnecessary output

## CLI mode (deprecated)

You can run Woninet in CLI mode with:

```shell
woninet --cli
```

In this method, logging runs at the `INFO` level. Output is minimal, but warnings will
still appear if a metric exceeds a rule in the `AlertEngine`.

You can enable more verbose output using:

```shell
woninet -v # DEBUG level
woninet -vv # TRACE level
```

---

# 2. Positional Arguments

Positional arguments provide quick access to database information from the CLI.

## List devices

Display all stored devices:

```shell
woninet device list
```

## Show Device Information

Display detailed information about a device by IP address,
including its current alert state and recent alert events:

```shell
woninet device show 192.168.1.10
```

## Statistics report

Saves information about devices and recent alert events into a JSON file.

```shell
woninet stats # default path is stats.json
woninet stats --output stats.json
```

---

# 3. Logging

Logs can be written to a file using the `--logs` parameter.
By default, logs are printed only to `stdout`

```shell
woninet --logs logs.log
```

# 4. Issues and Troubleshooting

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

## ARP Noise Limit

<!-- The default value for the `--arp-noise-limit` parameter is 300.0 ms. -->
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

### Accessing a Specific Database

If you are using a database file other than the default, you must specify it when using positional arguments.

## Address Already in Use

The default port for server mode is `8080`. If Woninet exits with an `Address already
in use` error, use a different port:

```shell
woninet -p 9090
```

---

If you encounter additional issues, feel free to open an issue on the
[woninet](https://github.com/woninet/woninet) GitHub repository.
