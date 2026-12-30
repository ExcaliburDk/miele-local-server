"""FastAPI integration tests for modern REST, Web UI, Auth, and Legacy endpoints."""

from unittest.mock import AsyncMock, patch
import pytest
from fastapi.testclient import TestClient

from miele_local.api import MieleLocalAPI
from miele_local.crypto import MieleDOP2UnavailableError, MieleLocalError
from miele_local.routes import create_app, register_routes
from miele_local.state import build_annotated_summary


@pytest.fixture
def client_and_api(tmp_path):
    db_path = str(tmp_path / "test_routes.db")
    api = MieleLocalAPI(db_path)
    did = api.state_manager.upsert_appliance(
        endpoint_name="oven",
        display_name="Oven H7264BP",
        host="192.168.1.123",
        group_id="8E156D44B8587D36",
        group_key="AB" * 64,
        device_route="000123456789",
    )
    summary = build_annotated_summary(
        {
            "Status": 4,
            "ProgramType": 1,
            "ProgramID": 24,
            "ProgramPhase": 0,
            "RemainingTime": [0, 6],
            "StartTime": [0, 25],
            "ElapsedTime": [0, 0],
            "TargetTemperature": [4000, -32768, -32768],
            "Temperature": [3648, -32768, -32768],
            "RemoteEnable": [15, 0, 1],
            "SignalDoor": False,
            "SignalInfo": True,
            "SignalFailure": False,
        },
        {"DeviceType": 12, "DeviceIdentLabel": {"TechType": "H7264BP"}},
    )
    api.state_manager.update_appliance_metadata(
        did, device_type=12, decoded_device_type="Oven", category="oven", tech_type="H7264BP"
    )
    api.state_manager.record_state(did, summary)

    app = create_app()
    register_routes(app, lambda: api)
    return TestClient(app), api, did


def test_webui_and_health_routes(client_and_api):
    client, _, _ = client_and_api
    r_root = client.get("/")
    assert r_root.status_code == 200
    assert "Miele Local" in r_root.text

    r_health = client.get("/health")
    assert r_health.status_code == 200
    assert r_health.json()["status"] == "ok"

    r_status = client.get("/status")
    assert r_status.status_code == 200
    assert r_status.json()["configured_devices"] == 1


def test_devices_and_history_routes(client_and_api):
    client, _, did = client_and_api
    r_list = client.get("/devices")
    assert r_list.status_code == 200
    data = r_list.json()
    assert data["count"] == 1
    assert data["devices"][0]["state"]["DecodedProgramID"] == "TopBottomHeat"
    assert data["devices"][0]["state"]["CurrentTemperature"] == 36.48

    r_hist = client.get(f"/devices/{did}/history?hours=24")
    assert r_hist.status_code == 200
    assert r_hist.json()["count"] == 1


def test_legacy_start_get_oven_issue_27(client_and_api):
    client, api, _ = client_and_api
    cached = api.state_manager.current_state[1]
    with patch.object(api, "poll_appliance", new=AsyncMock(return_value=cached)):
        r = client.get("/start/oven")
    assert r.status_code == 200
    body = r.json()
    assert body["DeviceRemoteStartCapable"] is True
    assert body["DeviceRemoteStartEnabled"] is True


def test_walkdop2tree_returns_404_not_500_when_unsupported(client_and_api):
    client, api, _ = client_and_api
    with patch.object(
        api,
        "walk_dop2_tree",
        new=AsyncMock(side_effect=MieleDOP2UnavailableError("DOP2 Root Node not found", "192.168.1.123")),
    ):
        r = client.get("/walkdop2tree/oven")
    assert r.status_code == 404
    assert r.json()["error"] == "DOP2 Root Node not found"


def test_consumables_endpoint_reports_alerts_without_dop2(client_and_api):
    client, api, did = client_and_api
    with patch(
        "miele_local.crypto.MieleCryptoProvider.read_dop2_leaf",
        new=AsyncMock(side_effect=MieleDOP2UnavailableError("not supported", "192.168.1.123")),
    ):
        r = client.get(f"/devices/{did}/consumables")
    assert r.status_code == 200
    body = r.json()
    assert body["signal_info"] is True
    assert body["dop2_available"] is False


def test_home_name_update(client_and_api):
    client, _, _ = client_and_api
    r = client.put("/settings/home-name", json={"name": "My Miele Home"})
    assert r.status_code == 200
    assert r.json()["name"] == "My Miele Home"
    assert client.get("/settings/home-name").json()["name"] == "My Miele Home"

    assert client.get("/settings/pairing-mode").json()["pairing_mode"] == "local_only"
    assert client.get("/status").json()["pairing_mode"] == "local_only"
    r_pm = client.put("/settings/pairing-mode", json={"mode": "app_and_local"})
    assert r_pm.status_code == 200
    assert r_pm.json()["pairing_mode"] == "app_and_local"
    assert client.get("/status").json()["pairing_mode"] == "app_and_local"
    r_bad = client.put("/settings/pairing-mode", json={"mode": "invalid"})
    assert r_bad.status_code == 400


def test_setup_commission_returns_readable_error_on_failure(client_and_api):
    client, _, _ = client_and_api
    mock_result = {
        "success": False,
        "error_title": "Appliance at 10.0.0.185 rejected commissioning (HTTP 403 Forbidden)",
        "steps_to_fix": ["Step 1", "Step 2"],
        "attempts": [{"url": "http://10.0.0.185/Security/Commissioning", "status": 403, "response": ""}],
        "hint": "Device returned HTTP 403 Forbidden.",
    }
    with patch("miele_local.routes.provision_keys_on_device", new=AsyncMock(return_value=mock_result)):
        r = client.post("/setup/commission", json={"host": "10.0.0.185", "endpoint_name": "washer"})
    assert r.status_code == 200
    data = r.json()
    assert data["success"] is False
    assert "403" in data["error_title"]
    assert len(data["steps_to_fix"]) == 2


def test_provision_keys_on_device_403_guidance():
    import asyncio
    from unittest.mock import MagicMock
    from miele_local.crypto import provision_keys_on_device

    class FakeResp:
        status = 403

        async def text(self):
            return ""

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

    fake_session = MagicMock()
    fake_session.put = MagicMock(return_value=FakeResp())
    fake_session.__aenter__ = AsyncMock(return_value=fake_session)
    fake_session.__aexit__ = AsyncMock(return_value=False)

    with patch("aiohttp.ClientSession", return_value=fake_session):
        res = asyncio.run(provision_keys_on_device("10.0.20.13"))

    assert res["success"] is False
    assert "403 Forbidden" in res["error_title"]
    joined = " ".join(res["steps_to_fix"])
    assert "Remove device" in joined
    assert "Miele@home" in joined


def test_statistics_and_program_estimates_routes(client_and_api):
    client, _, did = client_and_api
    r_est = client.put(
        f"/devices/{did}/program-estimates",
        json={"program_name": "TopBottomHeat", "energy_kwh": 1.2, "water_litres": 0.0},
    )
    assert r_est.status_code == 200
    assert r_est.json()["saved"] is True

    r_dev_stats = client.get(f"/devices/{did}/statistics?days=30")
    assert r_dev_stats.status_code == 200
    assert r_dev_stats.json()["total_runs"] == 0
    assert r_dev_stats.json()["program_estimates"]["TopBottomHeat"]["energy_kwh"] == 1.2

    r_del_est = client.delete(f"/devices/{did}/program-estimates/TopBottomHeat")
    assert r_del_est.status_code == 200
    assert r_del_est.json()["deleted"] is True
    assert "TopBottomHeat" not in r_del_est.json()["estimates"]

    r_slash_est = client.put(
        f"/devices/{did}/program-estimates",
        json={"program_name": "Pumpe/Centrifugering", "energy_kwh": 0.1, "water_litres": 0.0},
    )
    assert r_slash_est.status_code == 200
    r_del_slash = client.delete(
        f"/devices/{did}/program-estimates",
        params={"program_name": "Pumpe/Centrifugering"},
    )
    assert r_del_slash.status_code == 200
    assert "Pumpe/Centrifugering" not in r_del_slash.json()["estimates"]

    r_global = client.get("/statistics?days=30")
    assert r_global.status_code == 200
    assert "total_runs" in r_global.json()


def test_deep_sleep_404_transitions_cleanly_without_error(client_and_api):
    client, api, did = client_and_api

    async def fake_send(method, host, resource_path, **kwargs):
        if resource_path == "Devices":
            return b"{}", 200, {}
        raise MieleLocalError(
            f"Resource not found on Miele appliance: /{resource_path} (HTTP 404)",
            host=host,
            status_code=404,
        )

    with patch("miele_local.crypto.MieleCryptoProvider.send_http_request", side_effect=fake_send):
        r = client.post(f"/devices/{did}/refresh")
    assert r.status_code == 200
    dev = client.get(f"/devices/{did}").json()
    assert dev["last_error"] is None
    assert dev["state"]["DeepSleep"] is True
    assert dev["state"]["DecodedStatus"] == "Off"


def test_devices_404_reports_key_or_app_error_instead_of_fake_sleep(client_and_api):
    client, _, did = client_and_api

    async def fake_send(method, host, resource_path, **kwargs):
        raise MieleLocalError(
            f"Resource not found on Miele appliance: /{resource_path} (HTTP 404)",
            host=host,
            status_code=404,
        )

    with patch("miele_local.crypto.MieleCryptoProvider.send_http_request", side_effect=fake_send):
        r = client.post(f"/devices/{did}/refresh")
    assert r.status_code == 404
    dev = client.get(f"/devices/{did}").json()
    assert "HTTP 404" in dev["last_error"]
    assert dev["state"].get("DeepSleep") is not True


def test_cloud_oauth_start_and_exchange_routes(client_and_api):
    from miele_local.cloud import CloudGroupKey

    client, _, _ = client_and_api
    r_countries = client.get("/setup/cloud/countries")
    assert r_countries.status_code == 200
    assert "dk" in r_countries.json()["countries"]

    r_start = client.post("/setup/cloud/start", json={"country": "dk"})
    assert r_start.status_code == 200
    start_data = r_start.json()
    assert "authorize_url" in start_data
    assert start_data["country"] == "dk"

    fake_gk = CloudGroupKey(
        group_id="6BD71E44119ABF7F",
        group_key="AB" * 64,
        devices=[{"fabNumber": "000186657498"}],
        region="EU",
    )
    with patch("miele_local.routes.complete_cloud_oauth", new=AsyncMock(return_value=fake_gk)):
        r_ex = client.post(
            "/setup/cloud/exchange",
            json={"redirect_url": f"miele://oauth2-code/?code=testcode&state={start_data['state']}"},
        )
    assert r_ex.status_code == 200
    body = r_ex.json()
    assert body["success"] is True
    assert body["provisioning_info"]["GroupID"] == "6BD71E44119ABF7F"
    assert body["region"] == "EU"


def test_compute_next_poll_delay_and_force_close(client_and_api):
    import asyncio
    from miele_local.api import compute_next_poll_delay

    _, api, _ = client_and_api
    assert compute_next_poll_delay(15, {"Status": 5}) == 15
    assert compute_next_poll_delay(5, {"Status": 5}) == 15
    assert compute_next_poll_delay(30, {"Status": 5}) == 30
    assert compute_next_poll_delay(15, {"Status": 1, "DeepSleep": False}) == 60
    assert compute_next_poll_delay(15, {"Status": 1, "RemoteStartReady": True}) == 15
    assert compute_next_poll_delay(15, {"Status": 7, "DeepSleep": True}) == 60
    assert compute_next_poll_delay(15, {"Status": 7}) == 15

    assert compute_next_poll_delay(15, consecutive_errors=1) == 15
    assert compute_next_poll_delay(15, consecutive_errors=2) == 30
    assert compute_next_poll_delay(15, consecutive_errors=3) == 60
    assert compute_next_poll_delay(15, consecutive_errors=4) == 120
    assert compute_next_poll_delay(15, consecutive_errors=5) == 240
    assert compute_next_poll_delay(15, consecutive_errors=6) == 300
    assert compute_next_poll_delay(15, consecutive_errors=10) == 300

    async def _check_session():
        session = await api._get_session()
        try:
            assert session.connector is not None
            assert session.connector.force_close is True
        finally:
            await session.close()

    asyncio.run(_check_session())


def test_ident_is_cached_across_regular_polls(client_and_api):
    client, api, did = client_and_api
    api.state_manager.update_appliance_metadata(did, dop2_supported=0)
    calls = []

    async def fake_send(method, host, resource_path, **kwargs):
        calls.append(resource_path)
        if resource_path.endswith("/State"):
            return b'{"Status": 5, "ProgramID": 190}', 200, {}
        if resource_path.endswith("/Ident"):
            return b'{"DeviceType": 1, "DeviceIdentLabel": {"TechType": "WSF363"}}', 200, {}
        raise AssertionError(f"Unexpected path: {resource_path}")

    with patch("miele_local.crypto.MieleCryptoProvider.send_http_request", side_effect=fake_send):
        r1 = client.post(f"/devices/{did}/refresh")
        assert r1.status_code == 200
        r2 = client.post(f"/devices/{did}/refresh")
        assert r2.status_code == 200

    assert calls == [
        "Devices/000123456789/State",
        "Devices/000123456789/Ident",
        "Devices/000123456789/State",
    ]
    assert api.get_device_view(did)["tech_type"] == "WSF363"


def test_fastapi_native_telemetry_disabled_if_supported(client_and_api):
    client, _, _ = client_and_api
    native_telemetry = getattr(client.app, "_native_telemetry", None)
    if native_telemetry is not None:
        assert native_telemetry.enabled() is False


def test_metrics_discover_and_status_fields(client_and_api):
    from miele_local.discovery import DiscoveredAppliance

    client, api, did = client_and_api

    r_status = client.get("/status")
    assert r_status.status_code == 200
    st_json = r_status.json()
    assert "push_events" in st_json
    assert "ip_recoveries" in st_json
    assert "push_listener" in st_json
    assert "discovery" in st_json

    r_metrics = client.get("/metrics")
    assert r_metrics.status_code == 200
    assert "text/plain" in r_metrics.headers["content-type"]
    body = r_metrics.text
    assert "miele_local_info" in body
    assert "miele_local_push_events_total" in body
    assert 'miele_appliance_status_code{device_id="' + str(did) + '"' in body
    assert "miele_appliance_temperature_celsius" in body
    assert "miele_appliance_remote_start_capable" in body

    fake_found = [
        DiscoveredAppliance(
            ip="10.0.20.13",
            port=80,
            hostname="Miele-001D63FFFE123456.local.",
            service_type="_mieleathome._tcp.local.",
            instance_name="Miele WSF363._mieleathome._tcp.local.",
            tech_type="WSF363",
            group_id="8E156D44B8587D36",
            device_type=1,
            pairing=False,
            discovery_method="mdns",
        ).to_dict()
    ]
    with patch.object(api, "discover_appliances", AsyncMock(return_value=fake_found)):
        r_disc = client.get("/discover?timeout=1.5&scan_subnets=true")
        assert r_disc.status_code == 200
        d_json = r_disc.json()
        assert d_json["count"] == 1
        assert d_json["appliances"][0]["ip"] == "10.0.20.13"
        assert d_json["appliances"][0]["tech_type"] == "WSF363"


def test_embedded_browser_cdp_extraction_and_routes(client_and_api):
    from miele_local.browser_login import (
        EmbeddedBrowserManager,
        EmbeddedBrowserSession,
        _public_url_label,
        extract_oauth_redirect_from_cdp,
    )
    from miele_local.cloud import CloudGroupKey

    assert (
        _public_url_label("https://prod.map.miele-iot.com/dk/authorize?code=secret&state=st")
        == "https://prod.map.miele-iot.com/dk/authorize"
    )
    assert extract_oauth_redirect_from_cdp(
        {
            "method": "Network.requestWillBeSent",
            "params": {"request": {"url": "miele://oauth2-code/?code=abc123&state=xyz"}},
        }
    ) == "miele://oauth2-code/?code=abc123&state=xyz"
    assert extract_oauth_redirect_from_cdp(
        {
            "method": "Network.responseReceivedExtraInfo",
            "params": {"headers": {"Location": "miele://oauth2-code/?code=def456&state=uvw"}},
        }
    ) == "miele://oauth2-code/?code=def456&state=uvw"
    assert (
        extract_oauth_redirect_from_cdp(
            {
                "method": "Network.requestWillBeSent",
                "params": {"request": {"url": "https://prod.map.miele-iot.com/dk/authorize?client_id=abc"}},
            }
        )
        is None
    )

    client, api, _ = client_and_api
    fake_sess = EmbeddedBrowserSession(
        "testsess1",
        "https://prod.map.miele-iot.com/dk/authorize?state=s1",
        "s1",
        "dk",
        host="10.0.20.13",
        endpoint_name="washer",
        save_on_success=False,
    )
    fake_sess.captured_redirect = "miele://oauth2-code/?code=okcode&state=s1"

    def fake_start_session(self, authorize_url, state, country, **kwargs):
        self._sessions[fake_sess.session_id] = fake_sess
        return fake_sess

    gk = CloudGroupKey(
        group_id="6BD71E44119ABF7F",
        group_key="CD" * 64,
        devices=[{"fabNumber": "000151876559"}],
        region="EU",
    )
    with (
        patch(
            "miele_local.routes.start_cloud_oauth",
            AsyncMock(
                return_value={
                    "authorize_url": "https://prod.map.miele-iot.com/dk/authorize?state=s1",
                    "state": "s1",
                    "country": "dk",
                }
            ),
        ),
        patch.object(EmbeddedBrowserManager, "start_session", fake_start_session),
        patch("miele_local.routes.complete_cloud_oauth", AsyncMock(return_value=gk)),
    ):
        r_start = client.post("/setup/cloud/browser/start", json={"country": "dk"})
        assert r_start.status_code == 200
        assert r_start.json()["session_id"] == "testsess1"

        with client.websocket_connect("/setup/cloud/browser/testsess1/ws") as ws:
            msg_url = ws.receive_json()
            assert msg_url["type"] == "url"
            msg_status = ws.receive_json()
            assert msg_status["type"] == "status"
            msg_done = ws.receive_json()
            assert msg_done["type"] == "completed"
            assert msg_done["provisioning_info"]["GroupID"] == "6BD71E44119ABF7F"
            assert msg_done["region"] == "EU"

        r_stop = client.post("/setup/cloud/browser/testsess1/stop")
        assert r_stop.status_code == 200
        assert r_stop.json()["stopped"] is True




