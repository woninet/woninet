// Session handling shared by every dashboard page. Load it before the page script.
(() => {
    const REPORT_INTERVAL_MS = 30000;
    const originalFetch = window.fetch.bind(window);
    let lastReport = Date.now(); // opening the page already counted

    // An expired session goes to the login page instead of showing empty data.
    window.fetch = async (...args) => {
        const response = await originalFetch(...args);
        if (response.status === 401) {
            window.location.assign("/login");
            return new Promise(() => {}); // the page is being left
        }
        return response;
    };

    // Polling does not keep a session alive, so report that someone is here.
    function reportActivity() {
        if (Date.now() - lastReport < REPORT_INTERVAL_MS) return;
        lastReport = Date.now();
        window.fetch("/api/auth/activity", { method: "POST" })
            .catch(error => console.error(error));
    }

    ["pointerdown", "pointermove", "keydown", "wheel", "touchstart"].forEach(type => {
        document.addEventListener(type, reportActivity, { passive: true });
    });
})();
