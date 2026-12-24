import json

import pytest


def test_dashboard_endpoint(client):
    response = client.get("/")
    assert response.status_code == 200


def test_devices_api_returns_mocked_devices(client):
    response = client.get("/api/devices")

    assert response.status_code == 200
    assert response.json()["devices"][0]["ip"] == "192.168.1.10"


def test_devices_api_flags_non_empty_targets(client):
    response = client.get("/api/devices")

    assert response.status_code == 200
    assert response.json()["is_targets_empty"] is False


def test_devices_api_flags_empty_targets(client, fake_monitor):
    fake_monitor.candidate_devices = []

    response = client.get("/api/devices")

    assert response.status_code == 200
    assert response.json()["is_targets_empty"] is True


def test_device_availability_api_returns_mocked_availability(client, fake_monitor):
    response = client.get("/api/devices/192.168.100.1/availability")

    assert response.status_code == 200
    assert response.json() == {
        "ip": "192.168.100.1",
        "granularity": "day",
        "buckets": [],
        "summary": {"uptime": None, "checks": 0},
    }
    assert fake_monitor.availability_calls == [("192.168.100.1", 90, "day")]


def test_device_info_page_serves_availability_dashboard(client):
    response = client.get("/devices/192.168.100.2")

    assert response.status_code == 200
    assert "Availability history and live metrics" in response.text
    assert 'id="heatmap"' in response.text


def test_device_info_page_rejects_unknown_device(client):
    response = client.get("/devices/192.168.100.10")

    assert response.status_code == 404


def test_stats_api_returns_mocked_devices(client):
    response = client.get("/api/stats")

    assert response.status_code == 200
    assert response.json()["health"]["engine_alive"]
    assert response.json()["identity"]["server_ip"] == "192.168.200.100"


def test_settings_page_endpoint(client):
    response = client.get("/settings")

    assert response.status_code == 200


def test_settings_api_returns_initial_configuration(client):
    response = client.get("/api/settings")

    assert response.status_code == 200

    settings = response.json()["settings"]
    assert settings["max_workers"] == 16
    assert settings["arp_noise_limit"] == 50
    assert "target_ip_list" not in settings
    assert settings["networks"] == [
        {
            "name": "default",
            "targets": ["192.168.1.1-100", "192.168.1.110"],
            "source": None,
            "interval": 0,
        }
    ]


def test_update_settings_api_passes_values_to_monitor(client, fake_monitor):
    response = client.post(
        "/api/settings",
        data={
            "max_workers": "8",
            "arp_noise_limit": "100",
            "networks": json.dumps(
                [{"name": "lab", "targets": [" 192.168.1.1-50", "192.168.1.60"]}]
            ),
        },
    )

    assert response.status_code == 201
    assert response.json() == {"success": True}

    updates = {k: v for call in fake_monitor.config_updates for k, v in call.items()}
    assert updates["max_workers"] == 8
    assert updates["arp_noise_limit"] == 100.0
    # The monitor gets the cleaned networks, with the ranges not expanded.
    assert updates["networks"] == [
        {"name": "lab", "targets": ["192.168.1.1-50", "192.168.1.60"]}
    ]


def test_update_settings_api_accepts_partial_form(client, fake_monitor):
    response = client.post("/api/settings", data={"max_workers": "4"})

    updates = {k: v for call in fake_monitor.config_updates for k, v in call.items()}
    assert response.status_code == 201
    assert response.json()["success"] is True
    assert updates["max_workers"] == 4
    assert updates["networks"] is None


def test_update_settings_api_is_reflected_on_next_get(client):
    client.post("/api/settings", data={"max_workers": "32", "arp_noise_limit": "75"})

    settings = client.get("/api/settings").json()["settings"]

    assert str(settings["max_workers"]) == "32"
    assert settings["arp_noise_limit"] == 75


def post_networks(client, networks):
    return client.post("/api/settings", data={"networks": json.dumps(networks)})


def test_networks_are_reflected_on_next_get(client):
    office = {"name": "office", "targets": ["10.0.1.1-50"], "source": "10.0.1.5"}
    slow = {"name": "slow", "targets": [], "interval": 30}

    assert post_networks(client, [office, slow]).status_code == 201

    networks = client.get("/api/settings").json()["settings"]["networks"]
    assert networks == [
        {
            "name": "office",
            "targets": ["10.0.1.1-50"],
            "source": "10.0.1.5",
            "interval": 0,
        },
        {"name": "slow", "targets": [], "source": None, "interval": 30},
    ]


def test_an_empty_list_removes_every_network(client, fake_monitor):
    assert post_networks(client, []).status_code == 201

    assert fake_monitor.config_updates[-1]["networks"] == []
    assert client.get("/api/settings").json()["settings"]["networks"] == []


def test_blank_source_and_missing_keys_use_the_defaults(client, fake_monitor):
    response = post_networks(
        client, [{"name": "a", "targets": ["192.0.2.1"], "source": " "}]
    )

    assert response.status_code == 201
    assert fake_monitor.config_updates[-1]["networks"] == [
        {"name": "a", "targets": ["192.0.2.1"]}
    ]


@pytest.mark.parametrize(
    ("networks", "message"),
    [
        (
            [
                {"name": "a", "targets": ["192.0.2.1-5"]},
                {"name": "b", "targets": ["192.0.2.5"]},
            ],
            "192.0.2.5",
        ),
        ([{"name": "a", "targets": []}, {"name": "a", "targets": []}], "used twice"),
        ([{"name": "", "targets": []}], "needs a name"),
        ([{"name": "a", "targets": ["nope"]}], "nope"),
        ([{"name": "a", "targets": [], "source": "nope"}], "source"),
        ([{"name": "a", "targets": [], "interval": 99999}], "interval"),
        ([{"name": "a", "targets": [], "colour": "red"}], "Unknown"),
        ([{"name": str(i), "targets": []} for i in range(65)], "At most 64"),
    ],
)
def test_invalid_networks_are_rejected_with_a_reason(
    client, fake_monitor, networks, message
):
    response = post_networks(client, networks)

    assert response.status_code == 422
    assert message in response.json()["detail"]
    assert fake_monitor.config_updates == []


@pytest.mark.parametrize("raw", ["", "not json", "{}", "5", '"office"'])
def test_networks_field_must_be_a_json_list(client, fake_monitor, raw):
    response = client.post("/api/settings", data={"networks": raw})

    assert response.status_code == 422
    assert isinstance(response.json()["detail"], str)
    assert fake_monitor.config_updates == []


def test_networks_field_is_limited_in_size(client, fake_monitor):
    response = client.post("/api/settings", data={"networks": "[" + " " * 70_000 + "]"})

    assert response.status_code == 422
    assert fake_monitor.config_updates == []


def test_a_rejection_by_the_monitor_is_reported_not_a_server_error(
    client, fake_monitor
):
    fake_monitor.update_error = ValueError(
        "Source 10.9.9.9 of network 'dmz' is not an address of this machine."
    )

    response = post_networks(client, [{"name": "dmz", "targets": ["192.0.2.1"]}])

    assert response.status_code == 422
    assert "10.9.9.9" in response.json()["detail"]


def test_settings_page_opens_when_the_saved_networks_are_not_valid(
    client, fake_monitor
):
    """A hand-edited file must stay repairable on the settings page."""
    fake_monitor.config["networks"] = [
        {"name": "a", "targets": "192.0.2.1, nonsense", "source": 7, "interval": True},
        {"name": None, "targets": 5},
        "not a network",
    ]

    response = client.get("/api/settings")

    assert response.status_code == 200
    assert response.json()["settings"]["networks"] == [
        {
            "name": "a",
            "targets": ["192.0.2.1", "nonsense"],
            "source": None,
            "interval": 0,
        },
        {"name": "", "targets": [], "source": None, "interval": 0},
    ]


def test_settings_page_edits_networks_not_a_target_list(client):
    page = client.get("/settings").text

    assert "target_ip_list" not in page
    assert 'id="add_network_btn"' in page
    assert 'id="networks_list"' in page
    assert 'id="network_template"' in page


def _alert_events(response):
    data = response.json()

    if isinstance(data, list):
        return data

    for key in ("alerts", "events", "recent_alert_events"):
        if key in data:
            return data[key]

    raise AssertionError(f"No alert events found in response: {data}")


def test_alerts_page_endpoint(client):
    response = client.get("/alerts")

    assert response.status_code == 200


def test_alerts_api_returns_mocked_events(client):
    response = client.get("/api/alerts")

    assert response.status_code == 200

    events = _alert_events(response)
    assert len(events) == 3
    assert {e["device_ip"] for e in events} == {"192.168.1.10", "192.168.100.1"}


def test_alerts_api_events_have_expected_fields(client):
    events = _alert_events(client.get("/api/alerts"))

    for event in events:
        assert event["event_type"] in {"trigger", "recover"}
        assert {"device_ip", "metric", "value", "timestamp"} <= event.keys()


def test_alerts_api_returns_both_event_types(client):
    events = _alert_events(client.get("/api/alerts"))

    assert {e["event_type"] for e in events} == {"trigger", "recover"}


def test_alerts_api_returns_empty_list_when_no_events(client, fake_monitor):
    fake_monitor.alert_events = []

    response = client.get("/api/alerts")

    assert response.status_code == 200
    assert _alert_events(response) == []


def test_alerts_api_filters_by_event_type(client):
    response = client.get("/api/alerts", params={"event_type": "trigger"})

    assert response.status_code == 200

    events = _alert_events(response)
    assert len(events) == 2
    assert {e["event_type"] for e in events} == {"trigger"}
    assert response.json()["total_events"] == 2


def test_alerts_api_filters_by_ip(client):
    response = client.get("/api/alerts", params={"ip": "192.168.100"})

    assert response.status_code == 200

    events = _alert_events(response)
    assert [e["device_ip"] for e in events] == ["192.168.100.1"]
    assert response.json()["total_events"] == 1


def test_alerts_api_combines_ip_and_event_type_filters(client):
    response = client.get(
        "/api/alerts", params={"ip": "192.168.1.10", "event_type": "recover"}
    )

    assert response.status_code == 200

    events = _alert_events(response)
    assert len(events) == 1
    assert events[0]["device_ip"] == "192.168.1.10"
    assert events[0]["event_type"] == "recover"


def test_alerts_api_returns_no_events_when_filters_match_nothing(client):
    response = client.get("/api/alerts", params={"ip": "10.0.0.1"})

    assert response.status_code == 200
    assert _alert_events(response) == []
    assert response.json()["total_events"] == 0
    assert response.json()["page_details"]["total_pages"] == 0


def test_alerts_api_page_details_use_the_filtered_count(client):
    response = client.get(
        "/api/alerts", params={"event_type": "trigger", "page_size": 1}
    )

    assert response.status_code == 200
    assert response.json()["total_events"] == 2
    assert response.json()["page_details"] == {
        "page": 1,
        "page_size": 1,
        "total_pages": 2,
    }


def test_alerts_api_passes_filters_and_pagination_to_monitor(client, fake_monitor):
    response = client.get(
        "/api/alerts",
        params={
            "ip": "  192.168.1.10  ",
            "event_type": "trigger",
            "page": 2,
            "page_size": 5,
        },
    )

    assert response.status_code == 200
    assert fake_monitor.alert_query_calls == [
        {"limit": 5, "offset": 5, "ip": "192.168.1.10", "event_type": "trigger"}
    ]


def test_alerts_api_sends_no_filters_when_none_are_given(client, fake_monitor):
    client.get("/api/alerts")

    assert fake_monitor.alert_query_calls == [
        {"limit": 10, "offset": 0, "ip": None, "event_type": None}
    ]


@pytest.mark.parametrize("blank_ip", ["", "   "])
def test_alerts_api_treats_blank_ip_as_no_filter(client, fake_monitor, blank_ip):
    response = client.get("/api/alerts", params={"ip": blank_ip})

    assert response.status_code == 200
    assert fake_monitor.alert_query_calls[0]["ip"] is None
    assert len(_alert_events(response)) == 3


def test_alerts_api_rejects_unknown_event_type(client, fake_monitor):
    response = client.get("/api/alerts", params={"event_type": "bogus"})

    assert response.status_code == 422
    assert fake_monitor.alert_query_calls == []


def test_alerts_api_rejects_overlong_ip(client, fake_monitor):
    response = client.get("/api/alerts", params={"ip": "1" * 46})

    assert response.status_code == 422
    assert fake_monitor.alert_query_calls == []
