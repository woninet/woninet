let allAlerts = [];
let totalEvents = 0;
let currentPage = 1;
let totalPages = 0;
const pageSize = 10;

// Filters sent to the API. They only change when the search form is
// submitted, so typing in the box alone never triggers a request.
let activeFilters = { ip: "", eventType: "all" };

// The request currently in flight, if any.
let activeRequest = null;

function escapeHtml(value) {
    return String(value ?? "").replace(/[&<>"']/g, ch => ({
        "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
    }[ch]));
}

// Accepts a bare array, or an object wrapping the list.
function extractAlerts(data) {
    if (Array.isArray(data)) return data;
    return data?.alerts || data?.events || data?.recent_alert_events || [];
}

function createAlertCard(event) {
    const type = (event.event_type || "").toLowerCase();
    const eventClass = type === "trigger" ? "event-trigger" : "event-recover";
    const unit = (event.metric === "latency" || event.metric === "jitter") ? "ms" : "%";
    const value = Number.isFinite(Number(event.value)) ? Number(event.value).toFixed(2) : "--";
    const time = event.timestamp ? new Date(event.timestamp).toLocaleString() : "--";

    return `
    <div class="event ${eventClass}">
        <div class="event-main">
            <span class="event-type">${escapeHtml(type.toUpperCase())}</span>
            <span class="event-details">
                <strong>${escapeHtml(event.device_ip)}</strong>
                <span class="sep">|</span>
                ${escapeHtml(event.metric)}: ${value} ${unit}
            </span>
        </div>
        <span class="event-time">${escapeHtml(time)}</span>
    </div>
    `;
}

function hasActiveFilters() {
    return activeFilters.ip !== "" || activeFilters.eventType !== "all";
}

function renderAlerts() {
    const resultStart = totalEvents === 0 ? 0 : (currentPage - 1) * pageSize + 1;
    const resultEnd = Math.min(currentPage * pageSize, totalEvents);

    document.getElementById("alert_count").textContent = totalEvents === 0
        ? "No events found"
        : `Showing ${resultStart} - ${resultEnd} of ${totalEvents} events`;

    const emptyMessage = hasActiveFilters()
        ? "No alert events match the current filters."
        : "No alert events have been recorded yet.";

    document.getElementById("alerts").innerHTML = allAlerts.length
        ? allAlerts.map(createAlertCard).join("")
        : `<div class="no-alerts">${emptyMessage}</div>`;
}

function PaginationBtnHandler() {
    // Also covers totalPages === 0 (no results): both buttons stay disabled.
    document.getElementById("previous-page").disabled = currentPage <= 1;
    document.getElementById("next-page").disabled = currentPage >= totalPages;
}

function buildAlertsQuery(page) {
    const params = new URLSearchParams({ page, page_size: pageSize });

    if (activeFilters.ip) params.set("ip", activeFilters.ip);
    if (activeFilters.eventType !== "all") params.set("event_type", activeFilters.eventType);

    return params.toString();
}

async function loadAlerts(page = currentPage, { background = false } = {}) {
    // Polling must not cancel or replace a request the user is waiting for.
    if (background && activeRequest) return;

    // A newer user action supersedes the previous request.
    if (activeRequest) activeRequest.abort();

    const controller = new AbortController();
    activeRequest = controller;

    const statusDot = document.getElementById("status_dot");
    const statusText = document.getElementById("status_text");

    try {
        const response = await fetch(`/api/alerts?${buildAlertsQuery(page)}`, {
            signal: controller.signal,
        });
        if (!response.ok) throw new Error(`Alerts request failed: HTTP ${response.status}`);

        const data = await response.json();

        currentPage = data.page_details.page;
        totalPages = data.page_details.total_pages;
        totalEvents = data.total_events;

        // The result set can shrink between polls and leave this page out of range.
        if (totalPages > 0 && currentPage > totalPages) {
            return loadAlerts(totalPages);
        }

        document.getElementById("current-page").textContent = currentPage;

        allAlerts = extractAlerts(data);

        renderAlerts();

        statusDot.classList.remove("disconnected");
        statusText.textContent = "Connected";
        PaginationBtnHandler();

    } catch (error) {
        // An aborted request was replaced by a newer one; that is not an error.
        if (error.name === "AbortError") return;

        statusDot.classList.add("disconnected");
        statusText.textContent = "Disconnected";
        console.error("Error loading alerts:", error);

    } finally {
        if (activeRequest === controller) activeRequest = null;
    }
}

function applyFilters() {
    activeFilters = {
        ip: document.getElementById("alert_search").value.trim(),
        eventType: document.getElementById("alert_type").value,
    };

    // A new search always starts from the first page.
    loadAlerts(1);
}

document.getElementById("next-page").addEventListener("click", () => {
    if (currentPage < totalPages) loadAlerts(currentPage + 1);
});

document.getElementById("previous-page").addEventListener("click", () => {
    if (currentPage > 1) loadAlerts(currentPage - 1);
});

// The Search button and the Enter key both submit the form.
document.getElementById("alert_filters")?.addEventListener("submit", event => {
    event.preventDefault();
    applyFilters();
});

// Changing the event type applies immediately, together with the typed IP.
document.getElementById("alert_type")?.addEventListener("change", applyFilters);

PaginationBtnHandler();
loadAlerts();
setInterval(() => loadAlerts(currentPage, { background: true }), 5000);
