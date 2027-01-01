// ---------------------------------------------------------------------------
// Configuration
// ---------------------------------------------------------------------------
const INT_RULES = {
    max_workers:                 { min: 1, label: "Max Workers" },
    arp_noise_limit:             { min: 0, label: "ARP Noise Limit" },
    metric_retention_days:       { min: 0, label: "Metric Retention Days" },
    availability_retention_days: { min: 0, label: "Availability Retention Days" },
};

// Limits of a network. They mirror woninet/utilities/validation.py, which
// stays the authority: the server validates everything again.
const MAX_NETWORKS = 64;
const MAX_NETWORK_NAME_LENGTH = 64;
const MAX_INTERVAL = 3600;

// ---------------------------------------------------------------------------
// Elements and state
// ---------------------------------------------------------------------------
const form = document.getElementById("settings_form");
const saveBtn = document.getElementById("save_btn");
const resetBtn = document.getElementById("reset_btn");
const messageEl = document.getElementById("form_message");
const networksList = document.getElementById("networks_list");
const networksEmpty = document.getElementById("networks_empty");
const addNetworkBtn = document.getElementById("add_network_btn");
const networkTemplate = document.getElementById("network_template");

// Every named input in the form is a plain setting. The inputs inside a
// network have no `name`: networks are read with `readNetworks()` instead.
const FIELDS = Array.from(form.elements)
    .filter(el => el.name && ["INPUT", "TEXTAREA", "SELECT"].includes(el.tagName))
    .map(el => el.name);

let savedValues = {};      // normalized values as last loaded from / saved to the server
let savedNetworks = [];    // networks as last loaded from / saved to the server
let savedNetworksKey = "[]";
let loaded = false;        // the add button stays disabled until the settings are loaded
let networkCounter = 0;    // makes the ids of the inputs in the network cards unique
let messageTimer = null;

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------
function showMessage(text, type) {
    clearTimeout(messageTimer);
    messageEl.textContent = text;
    messageEl.className = `form-message ${type}`;
    messageEl.hidden = false;
    // The form is long, and the save button is at its end.
    messageEl.scrollIntoView({ behavior: "smooth", block: "nearest" });

    if (type === "success") {
        messageTimer = setTimeout(() => { messageEl.hidden = true; }, 4000);
    }
}

function setConnected(connected) {
    document.getElementById("status_dot").classList.toggle("disconnected", !connected);
    document.getElementById("status_text").textContent = connected ? "Connected" : "Disconnected";
}

// Splits a target string into trimmed entries, ignoring empty ones and
// optional surrounding quotes (e.g. "192.168.1.1-100" -> 192.168.1.1-100).
function parseTargets(raw) {
    return String(raw ?? "")
        .split(/[,\n]/)
        .map(entry => entry.trim().replace(/^["']+|["']+$/g, "").trim())
        .filter(Boolean);
}

// Canonical form used for comparison and for sending to the API.
function normalizeValue(raw) {
    return String(raw ?? "").trim();
}

function currentValues() {
    const values = {};
    FIELDS.forEach(name => {
        values[name] = normalizeValue(form.elements[name].value);
    });
    return values;
}

function isDirty() {
    const now = currentValues();
    return FIELDS.some(name => now[name] !== (savedValues[name] ?? ""))
        || JSON.stringify(readNetworks()) !== savedNetworksKey;
}

function updateButtons() {
    const dirty = isDirty();
    saveBtn.disabled = !dirty;
    resetBtn.disabled = !dirty;
    addNetworkBtn.disabled = !loaded || networksList.children.length >= MAX_NETWORKS;
}

function setFieldError(name, text) {
    const input = form.elements[name];
    const errorEl = document.getElementById(`${name}_error`);
    if (errorEl) errorEl.textContent = text;
    input.classList.toggle("invalid", Boolean(text));
}

// ---------------------------------------------------------------------------
// Validation
// ---------------------------------------------------------------------------
const OCTET_MAX = 255;
const TARGET_PATTERN = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})(?:-(\d{1,3}))?$/;
const ADDRESS_PATTERN = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/;

// Accepts a single IPv4 address ("192.168.1.110") or a last-octet range
// ("192.168.1.1-100"). Returns an error string, or "" when valid.
function validateTarget(entry) {
    const match = entry.match(TARGET_PATTERN);

    if (!match) {
        return `"${entry}" is not a valid IP address or range.`;
    }

    const octets = match.slice(1, 5).map(Number);
    if (octets.some(octet => octet > OCTET_MAX)) {
        return `"${entry}" has an octet above ${OCTET_MAX}.`;
    }

    if (match[5] !== undefined) {
        const rangeEnd = Number(match[5]);

        if (rangeEnd > OCTET_MAX) {
            return `"${entry}" has a range end above ${OCTET_MAX}.`;
        }
        if (rangeEnd < octets[3]) {
            return `"${entry}" has a range end lower than its start.`;
        }
    }

    return "";
}

// Lists the addresses of a target that passed `validateTarget`.
function expandTarget(entry) {
    const [start, end] = entry.split("-");
    const octets = start.split(".").map(Number);
    const last = end === undefined ? octets[3] : Number(end);
    const base = octets.slice(0, 3).join(".");
    const addresses = [];

    for (let octet = octets[3]; octet <= last; octet++) {
        addresses.push(`${base}.${octet}`);
    }
    return addresses;
}

function validateSource(value) {
    if (value === null) return "";

    const match = value.match(ADDRESS_PATTERN);
    if (!match || match.slice(1).some(octet => Number(octet) > OCTET_MAX)) {
        return `"${value}" is not a valid IPv4 address.`;
    }
    return "";
}

function validateField(name) {
    const raw = form.elements[name].value;
    let error = "";

    if (INT_RULES[name]) {
        const { min, label } = INT_RULES[name];
        const trimmed = raw.trim();
        const num = Number(trimmed);

        if (trimmed === "") {
            error = `${label} is required.`;
        } else if (!Number.isInteger(num)) {
            error = `${label} must be a whole number.`;
        } else if (num < min) {
            error = `${label} must be at least ${min}.`;
        }
    }

    setFieldError(name, error);
    return !error;
}

// Checks every network card and shows its errors. Returns true when all are valid.
function validateNetworks() {
    const rows = Array.from(networksList.children);
    const names = new Set();
    const owners = new Map();   // address -> index of the card that has it
    let valid = true;

    rows.forEach((row, index) => {
        const network = readNetwork(row);
        const errors = { name: "", targets: "", source: "", interval: "" };

        if (!network.name) {
            errors.name = "A name is required.";
        } else if (network.name.length > MAX_NETWORK_NAME_LENGTH) {
            errors.name = `The name can have at most ${MAX_NETWORK_NAME_LENGTH} characters.`;
        } else if (names.has(network.name)) {
            errors.name = `The name "${network.name}" is used twice.`;
        }
        names.add(network.name);

        errors.targets = network.targets.map(validateTarget).find(Boolean) || "";
        if (!errors.targets) {
            // An address can be in one network only. Repeating it inside a
            // network is harmless.
            for (const entry of network.targets) {
                for (const address of expandTarget(entry)) {
                    const owner = owners.get(address);
                    if (owner !== undefined && owner !== index) {
                        errors.targets = `${address} is also in another network.`;
                        break;
                    }
                    owners.set(address, index);
                }
                if (errors.targets) break;
            }
        }

        errors.source = validateSource(network.source);

        if (!Number.isFinite(network.interval) || network.interval < 0 || network.interval > MAX_INTERVAL) {
            errors.interval = `Enter a number from 0 to ${MAX_INTERVAL}.`;
        }

        Object.entries(errors).forEach(([key, text]) => setNetworkError(row, key, text));
        if (Object.values(errors).some(Boolean)) valid = false;
    });

    return valid;
}

function validate() {
    // Run every check (no short-circuit) so all errors are displayed.
    const fieldsValid = FIELDS.map(validateField).every(Boolean);
    const networksValid = validateNetworks();
    return fieldsValid && networksValid;
}

// ---------------------------------------------------------------------------
// Networks
// ---------------------------------------------------------------------------
function networkInput(row, key) {
    return row.querySelector(`[data-key="${key}"]`);
}

function setNetworkError(row, key, text) {
    row.querySelector(`[data-error="${key}"]`).textContent = text;
    networkInput(row, key).classList.toggle("invalid", Boolean(text));
}

function updateRowTitle(row) {
    const name = networkInput(row, "name").value.trim();
    // `textContent` never interprets the name as HTML.
    row.querySelector(".network-card-title").textContent = name || "New network";
}

function updateNetworksEmpty() {
    networksEmpty.hidden = networksList.children.length > 0;
}

// The values of one network card, in the form the API expects.
function readNetwork(row) {
    const source = networkInput(row, "source").value.trim();
    const interval = networkInput(row, "interval").value.trim();

    return {
        name: networkInput(row, "name").value.trim(),
        targets: parseTargets(networkInput(row, "targets").value),
        source: source === "" ? null : source,
        interval: interval === "" ? 0 : Number(interval),
    };
}

function readNetworks() {
    return Array.from(networksList.children).map(readNetwork);
}

function createNetworkRow(network) {
    const row = networkTemplate.content.firstElementChild.cloneNode(true);
    const id = ++networkCounter;

    // Give every input an id that is unique on the page, for its label.
    row.querySelectorAll("label[data-for]").forEach(label => {
        const input = networkInput(row, label.dataset.for);
        input.id = `network_${id}_${label.dataset.for}`;
        label.htmlFor = input.id;
    });

    networkInput(row, "name").value = network.name ?? "";
    networkInput(row, "targets").value = Array.isArray(network.targets)
        ? network.targets.join(", ")
        : (network.targets ?? "");
    networkInput(row, "source").value = network.source ?? "";
    networkInput(row, "interval").value = network.interval ? String(network.interval) : "";
    updateRowTitle(row);

    return row;
}

function renderNetworks(networks) {
    networksList.replaceChildren(...networks.map(createNetworkRow));
    updateNetworksEmpty();
}

function addNetwork() {
    if (networksList.children.length >= MAX_NETWORKS) return;

    const row = createNetworkRow({});
    networksList.appendChild(row);
    updateNetworksEmpty();
    updateButtons();
    networkInput(row, "name").focus();
}

function onNetworkInput(event) {
    const row = event.target.closest(".network-card");
    const key = event.target.dataset.key;
    if (!row || !key) return;

    setNetworkError(row, key, "");
    if (key === "name") updateRowTitle(row);
    updateButtons();
}

function onNetworkClick(event) {
    const button = event.target.closest(".network-remove");
    if (!button) return;

    button.closest(".network-card").remove();
    updateNetworksEmpty();
    updateButtons();
}

// ---------------------------------------------------------------------------
// API
// ---------------------------------------------------------------------------
function populate(settings) {
    FIELDS.forEach(name => {
        const input = form.elements[name];

        input.value = settings[name] ?? "";
        input.disabled = false;
        setFieldError(name, "");
    });

    renderNetworks(Array.isArray(settings.networks) ? settings.networks : []);
    savedNetworks = readNetworks();
    savedNetworksKey = JSON.stringify(savedNetworks);
    savedValues = currentValues();
    loaded = true;
    updateButtons();
}

async function loadSettings() {
    try {
        const response = await fetch("/api/settings");
        if (!response.ok) throw new Error(`HTTP ${response.status}`);

        const data = await response.json();
        populate(data.settings || {});
        setConnected(true);

    } catch (error) {
        setConnected(false);
        showMessage("Unable to load settings. Please try again later.", "error");
        console.error("Error loading settings:", error);
    }
}

// The message of a rejected save: the server explains what is wrong with a
// value (HTTP 422 with a text `detail`). Anything else gets a general message.
async function saveErrorMessage(response) {
    if (response.status === 422) {
        try {
            const data = await response.json();
            if (typeof data.detail === "string") return data.detail;
        } catch (error) {
            // Fall through to the general message.
        }
    }
    return "Failed to save settings. Please try again.";
}

async function saveSettings(event) {
    event.preventDefault();

    if (!validate()) {
        const firstError = document.querySelector(".invalid");
        if (firstError) {
            firstError.scrollIntoView({ behavior: "smooth", block: "center" });
            firstError.focus({ preventScroll: true });
        }
        return;
    }

    // The endpoint reads Form fields, so send url-encoded form data. The
    // networks are nested, so they travel as one JSON text that replaces the
    // saved list.
    const values = currentValues();
    const networks = readNetworks();
    const body = new URLSearchParams(values);
    body.set("networks", JSON.stringify(networks));

    saveBtn.disabled = true;
    resetBtn.disabled = true;

    try {
        const response = await fetch("/api/settings", { method: "POST", body });
        if (!response.ok) {
            showMessage(await saveErrorMessage(response), "error");
            updateButtons();
            return;
        }

        // Show the cleaned-up networks (e.g. stray quotes / spaces removed).
        renderNetworks(networks);
        savedValues = values;
        savedNetworks = networks;
        savedNetworksKey = JSON.stringify(networks);
        updateButtons();
        setConnected(true);
        showMessage("Settings saved successfully.", "success");

    } catch (error) {
        updateButtons();
        showMessage("Failed to save settings. Please try again.", "error");
        console.error("Error saving settings:", error);
    }
}

function resetForm() {
    populate({ ...savedValues, networks: savedNetworks });
    messageEl.hidden = true;
}

// ---------------------------------------------------------------------------
// Events
// ---------------------------------------------------------------------------
FIELDS.forEach(name => {
    form.elements[name].addEventListener("input", () => {
        setFieldError(name, "");
        updateButtons();
    });
});

networksList.addEventListener("input", onNetworkInput);
networksList.addEventListener("click", onNetworkClick);
addNetworkBtn.addEventListener("click", addNetwork);
form.addEventListener("submit", saveSettings);
resetBtn.addEventListener("click", resetForm);

loadSettings();
