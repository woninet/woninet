# Core Logic

This section explains the full sequence of operations Woninet performs to scan and
monitor the local network.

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

## 2. Initializing the Monitoring Core

An instance of `NetworkMonitorCore` is created using `MonitorManager`, either by the server or the CLI interface, depending on the running mode.

The core receives:

- The default route address (may be `None`)
- Initial settings (intervals, alert rule)
- The full state containers (devices, history, alerts)
- The arp_noise_limit, and max_thread_workers parameter, which will be passed to PingCollector instance.

The core is responsible for orchestrating:

- Subnet enumeration
- Host detection
- Metric collection
- Data storage
- Alert evaluation
- Configuration file update
- Default gateway adjustment
- Logging

It is the central controller of the system.

## 3. IP address Enumeration

Woninet uses `expand_targets()` to validate the user-provided list and generate a
dictionary of candidate devices. The list can contain up to 1024 IPv4 addresses, given
as single addresses or last-octet ranges (IPv6 is not accepted). For example:

```text
192.168.1.1, 192.168.1.100-200
```

An empty list indicates that no scan cycle will run.

Targets are grouped into `networks`, each with its own `source` address and scan
`interval`. `validate_networks()` checks the whole setting: an address may belong to one
network only, there can be at most 64 networks, and the total is still limited to 1024
addresses. A network may have no targets, in which case it scans nothing. A file from an
earlier version that has `target_ip_list` is converted to a network named `default` when
the application starts, with a backup of the old file.

Every cycle, the monitor scans only the networks that are due. A network is due again after
its `interval` seconds. Addresses that belong to the machine itself (loopback addresses
and the addresses of its interfaces) are never probed.

Enumeration only constructs the list of potential devices and does not
determine whether devices exist or respond.

The output is a dictionary:

```text
{ "192.168.1.1": Device(...), "192.168.1.2": Device(...), ... }
```

Every IP address in the configured list is represented as a Device model with initial
default values.

## 4. ARP + ICMP Host Detection

For each candidate device, a two‑stage detection pipeline runs:

### Stage A — ARP Check

Woninet checks the system ARP table to see if the target IP already has a known MAC address.

This determines:

- Does this IP belong to a real existing device on the LAN?
- Has the device responded to ARP recently?
- Can the system discover a MAC address?

If ARP fails, the device is marked as:

```text
exists = False
```

If ICMP scan returns a valid result for the following IP address, another ARP scan is
performed to prevent stale ARP cache.

### Stage B — ICMP Ping

Woninet sends an ICMP ping using `icmplib`.

Latency is interpreted carefully:

- latency < arp-noise-limit → valid response
- latency ≥ arp-noise-limit → considered "ARP delay noise," treated as unreachable

**Note:** The `arp-noise-limit` parameter is passed via config.json file and has the
default value of 0.0.

## 5. History Storage

The StorageEngine manages the database session and handles the database API:

### Current database tables:

- Device Table (device discoveries and status updates)
- Metric Table (device IP, metric name (e.g, latency, packet loss, jitter), and value)
- Alert State Table (device alert state (e.g. ok, warning))
- Alert Event Table (device alert events types and timestamp (e.g. recover, trigger))

### 1. Device Table

Each device-related update is stored as a Device class, containing:

- Unique ID
- IP address
- MAC address
- Latency
- Packer Loss
- Jitter
- last_seen

The `Device` class has 2 more additional fields which are used in the scanning logic only:

- exists
- reachable

### 2. Metric Table

Each valid measurement (ARP-confirmed + reachability) is stored as a MetricRecord, containing:

- Unique ID
- IP address
- Metric
- value
- timestamp

### 3. Alert State Table

Each unique IP and metric is stored as an `AlertStateTable`, containing:

- Unique ID
- IP address
- metric
- state
- Consecutive_checks
- triggered_at

### 4. Alert Event Table

Each alert evaluation event is stored as an `AlertEventTable`, containing:

- Unique ID
- IP address
- metric
- value
- event_type
- timestamp

## 6. Alert Engine Evaluation

Captured device metrics are passed to the `AlertEngine` in real-time for evaluation.

During the `evaluate()` process, the current alert state of the `(device_ip, metric)`
pair  is retrieved from the database, The engine then determines whether the incoming
metric value violates the configured threshold rule.

If a state transition occurs, two actions are performed:

- The `AlertState` record is updated to reflect the new condition
- A corresponding `AlertEvent` is created to record the transition

State transitions occur in two situations:

- Trigger: `ok → warning`

    The metric value has crossed the configured threshold

- Recovery: `warning → ok`

    The metric value has returned to a healthy range

Alert events are generated only when a state transition occurs, preventing repeated
alerts while a metric remains in the same condition.

When a trigger or recovery occurs, the event is logged and stored in the alert history.

**Note:** The `AlertEngine` evaluation logic verify required consecutive checks before
a state change.

## 7. Looping and Scheduling

Looping behavior depends on the execution mode. The `MonitorManager` is responsible for managing the lifecycle and execution of the network monitoring core.

In the **CLI interface**, `MonitorManager` is initialized within the `main()` function to start and manage the network monitoring core. The monitoring cycle runs continuously until the process is interrupted or stopped.

In the **web-based dashboard**, `MonitorManager` is initialized during the FastAPI application lifespan. It manages the network monitoring core independently of the web server, while periodic updates are handled by `app.js` on the frontend.