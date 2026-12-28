# Web Dashboard

This section explains the sequence of operations performed to serve the web dashboard.

**Note:** To learn about the scanning logic check -> [Core Logic](./core_logic.md).

## 1. Determining the Source IP

Woninet begins by identifying the local machine’s primary IPv4 address.

It does this by:

- Opening a dummy UDP socket
- Connecting to `8.8.8.8:80` (no data is sent)
- Reading the local address assigned to that connection

This address is only a fallback. It is shown on the dashboard and used to skip the machine
itself, but it is **not** used as the source of probes. By default, the operating system
chooses the source address from its routing table, so targets behind other interfaces are
reachable. To send probes from a specific local address, set a `source` for a group of
targets (see `networks` in the [README](../README.md#networks)).

If there is no default route, a warning is logged and monitoring continues.

## 2. Initializing the Web Application

An instance of the **FastAPI** class is created to power the dashboard and provide
RESTful endpoints.
This object defines and manages the following routes:

- `/api/devices`
- `/devices`
- `/api/stats`
- `/api/alerts`
- `/alerts`
- `/api/settings`
- `/settings`
- `/api/health`
- `/api/health/restart`
- `/health`
- `/about`
- `/ (root dashboard interface)`

The root route ("/") serves **dashboard.html**, which provides the main user interface
for viewing devices and network health.

### Application Lifecycle Management

The FastAPI application manages the lifecycle of the `MonitorManager` instance using the `lifespan()` context manager.

During application startup, `lifespan()` initializes the `MonitorManager`, which is responsible for creating and managing the shared `NetworkMonitorCore` instance. This allows the monitoring service to operate independently of the web server's lifecycle while remaining accessible to API routes.

By centralizing monitor initialization and lifecycle management within `lifespan()`, the application ensures consistent state management and provides a centralized mechanism for handling initialization failures and shutdown procedures.

## 3. Route Overview

Each API route serves a distinct operational purpose. Details are outlined below.

### /api/devices - Device Discovery

The `/api/devices` route invokes `list_devices()`, which calls the **device service** to enumerate all network devices.

Internally:

- The `monitor`'s `get_device_history()` method is invoked to collect a list of discovered devices.
- Discovered devices are returned as a structured JSON list to the dashboard.

This endpoint dynamically reflects real-time network topology.

**Example Response:**

```json
{
  "devices": [
    {
      "ip": "192.168.138.99",
      "last_seen": "2026-10-20T13:14:33.842041",
      "exists": false,
      "reachable": false,
      "mac": "a6:aa:81:83:b7:14",
      "latency": 12.473,
      "packet_loss": 0,
      "jitter": 2.438
    },
    {
      "ip": "192.168.138.101",
      "last_seen": "2026-10-23T13:38:15.753042",
      "exists": false,
      "reachable": false,
      "mac": "f6:ff:80:89:b6:13",
      "latency": 32.937,
      "packet_loss": 0,
      "jitter": 61.889
    }
  ],
  "gateway": "192.168.138.99"
}
```

### /api/alerts - Recent Alert Events

The `/api/alerts` route calls `monitor.classify_recent_alert_events()` which returns the last ten recent alerts events.

**Example Response:**

```json
{
  "recent_alert_events": [
    {
      "device_ip": "192.168.138.99",
      "id": 3,
      "metric": "latency",
      "event_type": "recover",
      "value": 8.927,
      "timestamp": "2026-10-23T10:21:42.146328"
    },
    {
      "device_ip": "192.168.138.99",
      "id": 2,
      "metric": "latency",
      "event_type": "trigger",
      "value": 6.239,
      "timestamp": "2026-10-23T10:19:46.817318"
    },
    {
      "device_ip": "192.168.138.99",
      "id": 1,
      "metric": "jitter",
      "event_type": "trigger",
      "value": 1.693,
      "timestamp": "2026-10-23T10:18:56.677247"
    }
  ]
}
```
### /api/health - Application Health

The `/api/health` route returns the current health status of the application, including the monitoring service and its components.

This endpoint uses the application's diagnostic information to report initialization issues and the current operational state.

**Example Response:**

```json
{
  "health": {
    "monitor_core": {
      "error_code": "DATABASE_FAILED",
      "message": "Database initialization failed"
    },
    "database": {
      "error_code": "DATABASE_CONFIG_FAILED",
      "message": "Cannot validate the database parameters form `config.json`."
    },
    "configuration": {
      "error_code": "CONFIG_KEY_MISSING",
      "message": "Missing required key 'type' under 'database' in 'config.json'.",
      "docs_url": "https://github.com/woninet/woninet#configuration"
    },
    "utility": {
      "error_code": null,
      "message": null
    }
  }
}
```

### /api/health/restart - Restart Monitoring Service

The `/api/health/restart` route attempts to restart the monitoring service using the current application configuration.

This endpoint is intended to recover the monitoring service after configuration issues have been resolved, without restarting the entire application.

This route accepts `POST` only and responds with `{"success": true}`.

### /api/settings - Configuration Settings

The `/api/settings` route calls `monitor.load_config_json()` which returns the parsed application's JSON configuration file.

This route accepts two methods: `GET` for retrieving settings, and `POST` for updating settings.

`networks` is the complete list of networks. Targets are returned as they were saved, so
ranges are not expanded, and every network has all four keys (`name`, `targets`, `source`
and `interval`).

`POST` takes form fields, and every field is optional. A field that is left out keeps its
current value. The `networks` field is a JSON text with the complete list, which replaces the
saved one (`[]` removes all networks). The whole request is validated before anything is
saved. If a value is invalid, for example two networks share an address or a `source` is not
an address of this machine, the response is `422` with a `detail` message and the
configuration file is not changed.

**Example Response:**

```json
{
  "settings": {
    "arp_noise_limit": 0,
    "max_workers": 16,
    "networks": [
      {
        "name": "default",
        "targets": ["192.168.138.90-110"],
        "source": null,
        "interval": 0
      }
    ],
    "metric_retention_days": 30,
    "availability_retention_days": 90
  }
}
```

### /api/stats — Network Statistics

The `/api/stats` route accesses `get_network_stats()` to retrieve basic network performance and status metrics.
This endpoint responds with a JSON object that includes the following sections:

1. **identity:** Basic service identification information.

- service: Name of the service.
- version: Current version of the service.
- server_ip: IP address of the server hosting the service.

2. **health:** Current status regarding system health and connectivity.

- engine_alive: Boolean indicating whether the database engine is running.
- database_connectivity: Status of the database connection (e.g., "ok" or "error").
- database_schema: Status of the database schema (e.g., "ok", "error", "unknown").

**Note:** The `database_schema` returns "unknown" if `database_connectivity` fails.

3. **stats:** Metrics of the network monitoring system.

- devices_total: Total number of devices currently monitored.
- metrics_total: Total number of metrics collected.
- uptime_seconds: Total uptime of the service in seconds..

4. **recent_alert_events:** The last 10 alert events fetched from the database.

**Example Response:**

```json
{
  "identity": {
    "service": "woninet",
    "version": "2.1.0",
    "server_ip": "192.168.120.56",
  },
  "health": {
    "engine_alive": true,
    "database": {
        "connection": "ok",
        "schema": "ok",
    },
  },
  "stats": {
    "devices_total": 15,
    "metrics_total": 125,
    "uptime_seconds": 45685,
  },
  "recent_alert_events": [
    {
      "device_ip": "192.168.120.67",
      "id": 47,
      "metric": "latency",
      "event_type": "recover",
      "value": 41.65,
      "timestamp": "2026-05-14T20:49:52.681306"
    },
    {
      "device_ip": "192.168.120.67",
      "id": 46,
      "metric": "latency",
      "event_type": "trigger",
      "value": 259.642,
      "timestamp": "2026-05-14T20:49:52.681306"
    },
    {
      "device_ip": "192.168.120.85",
      "id": 45,
      "metric": "latency",
      "event_type": "trigger",
      "value": 259.642,
      "timestamp": "2026-05-14T20:49:52.681306"
    }
  ]
}
```

## Authentication

A middleware in `woninet/server/security.py` checks every request. Only the login page and the
files it needs are public. Without a valid session, a browser is redirected to `/login` and
other clients receive `401`.

| Route | Purpose |
|---|---|
| `GET /login`, `POST /login` | Show and submit the login form. |
| `POST /logout` | End the session. |
| `POST /api/auth/activity` | Sent by `activity.js` while the user is active, to restart the idle time. |

Sessions are stored on the server, in `auth.db`, so logging out or changing the password ends
them immediately. The cookie holds only a random token. The `GET` requests that pages use to
poll the API do not restart the idle time.

The account schema is versioned separately from the monitoring database. To change it, append
to `MIGRATIONS` in `woninet/auth/store.py`.
