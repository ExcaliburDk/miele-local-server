"""Tests for SuperVision push listener, LAN discovery, and auto IP recovery."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import aiohttp

from miele_local.api import MieleLocalAPI
from miele_local.crypto import MieleCryptoProvider, MieleProvisioningInfo
from miele_local.discovery import (
    DiscoveredAppliance,
    _parse_service_info,
    probe_miele_http,
    subnet_templates,
)
from miele_local.push_listener import (
    MielePushListener,
    PushEvent,
    _decrypt_push,
    _sign_and_encrypt,
    synthetic_mac_hostname,
)

GROUP_ID = "8E156D44B8587D36"
GROUP_KEY = "AB" * 64


def test_synthetic_mac_hostname_and_crypto_roundtrip():
    host = synthetic_mac_hostname("000151876559")
    assert host.startswith("Miele-001D63FFFE")
    assert host.endswith(".local.")

    prov = MieleProvisioningInfo(GROUP_ID, GROUP_KEY)
    payload = b'{"Content":{"Status":5,"ProgramID":190}}'
    ciphertext, auth = _sign_and_encrypt(
        status=200,
        content_type="application/vnd.miele.v1+json; charset=utf-8",
        date="Mon, 28 Dec 2026 12:00:00 GMT",
        body_bytes=payload,
        provisioning=prov,
    )
    sig_hex = auth.split(":", 1)[1]
    plain = _decrypt_push(prov, sig_hex, ciphertext)
    assert plain is not None
    assert '"Status":5' in plain


def test_push_listener_http_and_api_integration(tmp_path):
    events: list[PushEvent] = []

    async def _run():
        api = MieleLocalAPI(str(tmp_path / "push.db"), enable_mdns=False)
        did = api.state_manager.upsert_appliance(
            endpoint_name="washer",
            display_name="Washer WSF363",
            host="10.0.0.185",
            group_id=GROUP_ID,
            group_key=GROUP_KEY,
            device_route="000151876559",
        )
        api.state_manager.update_appliance_metadata(
            did, device_type=1, decoded_device_type="WashingMachine", category="washer"
        )

        async def _on_push(ev: PushEvent):
            events.append(ev)
            await api._handle_push_event(ev)

        listener = MielePushListener(
            our_fab="000000000001",
            group_id=GROUP_ID,
            group_key=GROUP_KEY,
            host_ip="127.0.0.1",
            port=0,
            on_push=_on_push,
            advertise_mdns=False,
        )
        await listener.start()
        try:
            base = f"http://127.0.0.1:{listener.bound_port}"
            prov = MieleProvisioningInfo(GROUP_ID, GROUP_KEY)
            async with aiohttp.ClientSession() as session:
                async with session.get(f"{base}/Devices") as resp:
                    assert resp.status == 200
                    xsig = resp.headers["X-Signature"]
                    raw = await resp.read()
                    iv = MieleCryptoProvider.iv_from_signature(xsig.split(":", 1)[1])
                    dec = MieleCryptoProvider.decrypt_bytes(raw, prov.get_aes_key(), iv).decode()
                    assert "000000000001" in dec

                sub_body, sub_auth = _sign_and_encrypt(
                    status=200,
                    content_type="application/vnd.miele.v1+json",
                    date="Mon, 28 Dec 2026 12:00:00 GMT",
                    body_bytes=b'{"Resource":"/Devices/000000000001/State/"}',
                    provisioning=prov,
                )
                async with session.post(
                    f"{base}/Subscriptions",
                    data=sub_body,
                    headers={"Authorization": sub_auth},
                ) as sresp:
                    assert sresp.status == 201
                    assert "/Subscriptions/1/" in sresp.headers["Location"]

                push_payload = json.dumps(
                    {
                        "HostName": "Miele-001D63FFFE112233",
                        "Content": {
                            "Status": 5,
                            "ProgramID": 190,
                            "ProgramPhase": 260,
                            "RemainingTime": [1, 20],
                            "ElapsedTime": [0, 10],
                        },
                    }
                ).encode("utf-8")
                enc_push, push_auth = _sign_and_encrypt(
                    status=200,
                    content_type="application/vnd.miele.v1+json",
                    date="Mon, 28 Dec 2026 12:00:00 GMT",
                    body_bytes=push_payload,
                    provisioning=prov,
                )
                async with session.post(
                    f"{base}/Devices/000000000001/SuperVision/000151876559/State/",
                    data=enc_push,
                    headers={"Authorization": push_auth},
                ) as presp:
                    assert presp.status == 204
        finally:
            await listener.stop()

        assert len(events) == 1
        assert events[0].peer_fab == "000151876559"
        view = api.get_device_view(did)
        assert view["state"]["Status"] == 5
        assert view["state"]["DecodedProgramID"] == "EuropeanUnionEcoMode"
        assert view["host"] == "127.0.0.1"
        assert api.change_tracker["push_events"] == 1
        assert api.change_tracker["ip_recoveries"] == 1

    asyncio.run(_run())


def test_discovery_parsing_filtering_subnets_and_ip_recovery(tmp_path):
    class FakeInfo:
        def __init__(self, props, server, ip):
            self.properties = props
            self.server = server
            self.port = 80
            self._ip = ip

        def parsed_addresses(self, version=None):
            return [self._ip]

    self_peer = FakeInfo(
        {b"devicetype": b"2147483647", b"group": b"8E156D44B8587D36"},
        "Miele-001D63FFFE000001.local.",
        "10.0.0.181",
    )
    assert (
        _parse_service_info(
            "_mieleathome._tcp.local.", "MieleLocal 0001._mieleathome._tcp.local.", self_peer
        )
        is None
    )

    washer_info = FakeInfo(
        {b"devicetype": b"1", b"group": b"8e156d44b8587d36", b"pairing": b"false"},
        "Miele-001D63FFFEABCDEF.local.",
        "10.0.20.13",
    )
    parsed = _parse_service_info(
        "_mieleathome._tcp.local.", "Miele WSF363._mieleathome._tcp.local.", washer_info
    )
    assert parsed is not None
    assert parsed.ip == "10.0.20.13"
    assert parsed.tech_type == "WSF363"
    assert parsed.group_id == GROUP_ID
    assert parsed.device_type == 1
    assert parsed.pairing is False

    assert subnet_templates(["10.0.20.13", "10.0.20.99", "bad-ip", "192.168.1.5"]) == [
        "10.0.20.13",
        "192.168.1.5",
    ]

    async def _run_probe_and_recovery():
        class FakeResp:
            def __init__(self, ctype):
                self.headers = {"Content-Type": ctype}

            async def read(self):
                return b"{}"

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

        fake_session = SimpleNamespace(get=lambda url, timeout=None: FakeResp("application/vnd.miele.v1+json"))
        assert await probe_miele_http("10.0.20.13", session=fake_session) is True
        bad_session = SimpleNamespace(get=lambda url, timeout=None: FakeResp("text/html"))
        assert await probe_miele_http("10.0.20.99", session=bad_session) is False

        api = MieleLocalAPI(str(tmp_path / "rec.db"), enable_mdns=True)
        did = api.state_manager.upsert_appliance(
            endpoint_name="washer",
            display_name="Washer",
            host="10.0.0.185",
            group_id=GROUP_ID,
            group_key=GROUP_KEY,
            device_route="000151876559",
        )
        app = api.state_manager.get_appliance(did)
        mdns_hits = [DiscoveredAppliance(ip="10.0.20.13", group_id=GROUP_ID, tech_type="WSF363")]
        with (
            patch("miele_local.api.discover_mdns_appliances", AsyncMock(return_value=mdns_hits)),
            patch(
                "miele_local.crypto.MieleCryptoProvider.send_http_request",
                AsyncMock(return_value=(b'{"000151876559": {"href": "000151876559/"}}', 200, {})),
            ),
        ):
            try:
                recovered = await api._try_auto_ip_recovery(app)
            finally:
                if api._session is not None and not api._session.closed:
                    await api._session.close()
        assert recovered == "10.0.20.13"
        assert api.state_manager.get_appliance(did)["host"] == "10.0.20.13"
        assert api.change_tracker["ip_recoveries"] == 1

    asyncio.run(_run_probe_and_recovery())


def test_discover_appliances_autofills_known_keys_and_route(tmp_path):
    async def _run():
        api = MieleLocalAPI(str(tmp_path / "disc_keys.db"), enable_mdns=True)
        api.remember_household_keys(GROUP_ID, GROUP_KEY)

        # Simulate subnet HTTP discovery where mDNS returned nothing, and HTTP probe found 10.0.20.13
        http_hit = DiscoveredAppliance(ip="10.0.20.13", discovery_method="http_probe")

        async def fake_send(method, host, resource_path, **kwargs):
            if resource_path == "Devices":
                return b'{"000151876559": {"href": "000151876559/"}}', 200, {}
            if resource_path == "Devices/000151876559/Ident":
                return (
                    b'{"DeviceType": 1, "DeviceIdentLabel": {"TechType": "WSF363"}}',
                    200,
                    {},
                )
            raise AssertionError(f"Unexpected path {resource_path}")

        with (
            patch("miele_local.api.discover_mdns_appliances", AsyncMock(return_value=[])),
            patch("miele_local.api.detect_lan_ip_toward", return_value="10.0.20.5"),
            patch("miele_local.api.scan_subnet_for_miele", AsyncMock(return_value=[http_hit])),
            patch("miele_local.crypto.MieleCryptoProvider.send_http_request", side_effect=fake_send),
        ):
            try:
                found = await api.discover_appliances(timeout=0.5, scan_subnets=True)
            finally:
                if api._session is not None and not api._session.closed:
                    await api._session.close()

        assert len(found) == 1
        item = found[0]
        assert item["ip"] == "10.0.20.13"
        assert item["route"] == "000151876559"
        assert item["group_id"] == GROUP_ID
        assert item["group_key"] == GROUP_KEY
        assert item["tech_type"] == "WSF363"
        assert item["paired_with_known_keys"] is True
        assert item["matches_configured_household"] is True

    asyncio.run(_run())
