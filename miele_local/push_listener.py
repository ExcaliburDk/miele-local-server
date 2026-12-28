"""SuperVision push listener for real-time Miele@home LAN event delivery."""

from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import hmac
import ipaddress
import json
import logging
import re
import socket
from dataclasses import dataclass
from email.utils import format_datetime
from typing import Any, Awaitable, Callable, Dict, Iterable, List, Optional

from aiohttp import web

from .crypto import MIELE_CONTENT_TYPE, MieleCryptoProvider, MieleProvisioningInfo
from .enums import MIELE_SERVICE_TYPES

logger = logging.getLogger(__name__)

MIELE_OUI_EUI64 = "001D63FFFE"
DEFAULT_DEVICE_TYPE = 2147483647  # sentinel hidden from appliance panels
DEFAULT_DEVICE_NAME = "Miele Local"
DEFAULT_CON_STATE = 2
DEFAULT_COUNTRY_DOMAIN = "de_de"
_RE_RESOURCE = re.compile(r'"Resource"\s*:\s*"([^"]+)"')


@dataclass
class PushEvent:
    """One decoded SuperVision push delivered by a Miele appliance."""

    peer_fab: str
    resource: str
    content: Dict[str, Any]
    host_name: Optional[str] = None
    remote_ip: Optional[str] = None
    raw_plain: str = ""


PushCallback = Callable[[PushEvent], Awaitable[None]]


def synthetic_mac_hostname(fab: str) -> str:
    """Derive stable `Miele-<EUI-64>.local.` hostname from a 12-digit fab identifier."""
    digits = "".join(c for c in fab if c.isdigit())
    fab_int = int(digits[-8:] or "0")
    bottom24 = fab_int & 0xFFFFFF
    return f"Miele-{MIELE_OUI_EUI64}{bottom24:06X}.local."


def detect_lan_ip_toward(hosts: Iterable[str]) -> Optional[str]:
    """Return local IPv4 address routing toward the first valid IPv4 host."""
    for host in hosts:
        try:
            addr = ipaddress.ip_address((host or "").strip())
            if addr.version != 4:
                continue
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                sock.connect((str(addr), 80))
                return sock.getsockname()[0]
            finally:
                sock.close()
        except (ValueError, OSError):
            continue
    return None


def _sign_and_encrypt(
    *,
    status: int,
    content_type: str,
    date: str,
    body_bytes: bytes,
    provisioning: MieleProvisioningInfo,
) -> tuple[bytes, str]:
    padded = MieleCryptoProvider.pad_body_bytes(body_bytes)
    canonical = f"{status}\n{content_type}\n{date}\n".encode("utf-8") + padded
    sig = hmac.new(provisioning.get_signature_key(), canonical, hashlib.sha256).digest()
    iv = sig[:16]
    if padded:
        ciphertext = MieleCryptoProvider.encrypt_bytes(padded, provisioning.get_aes_key(), iv)
    else:
        ciphertext = b""
    return ciphertext, f"MieleH256 {provisioning.groupid}:{sig.hex().upper()}"


def _decrypt_push(provisioning: MieleProvisioningInfo, sig_hex: str, body: bytes) -> Optional[str]:
    try:
        cleaned = sig_hex.strip()
        if len(cleaned) % 2:
            cleaned = "0" + cleaned
        iv = MieleCryptoProvider.iv_from_signature(cleaned)
        plain = MieleCryptoProvider.decrypt_bytes(body, provisioning.get_aes_key(), iv)
        return plain.decode("utf-8", errors="replace")
    except Exception as exc:
        logger.debug("Push decryption failed: %s", exc)
        return None


class MielePushListener:
    """HTTP + mDNS SuperVision peer receiving instant push notifications from appliances."""

    def __init__(
        self,
        *,
        our_fab: str,
        group_id: str,
        group_key: str,
        host_ip: str,
        port: int = 0,
        on_push: PushCallback,
        device_type: int = DEFAULT_DEVICE_TYPE,
        device_name: str = DEFAULT_DEVICE_NAME,
        country_domain: str = DEFAULT_COUNTRY_DOMAIN,
        zeroconf: Optional[Any] = None,
        advertise_mdns: bool = True,
    ) -> None:
        self._provisioning = MieleProvisioningInfo(group_id, group_key)
        self._our_fab = our_fab
        self._host_ip = host_ip
        self._requested_port = port
        self.bound_port = port
        self._on_push = on_push
        self._device_type = device_type
        self._device_name = device_name
        self._country_domain = country_domain
        self._zc = zeroconf
        self._owns_zc = zeroconf is None
        self._advertise_mdns = advertise_mdns
        self._service_infos: List[Any] = []
        self._runner: Optional[web.AppRunner] = None
        self._sub_slots: Dict[str, int] = {}
        self._hostname = synthetic_mac_hostname(our_fab)
        self.events_received = 0
        self.running = False

    @property
    def hostname(self) -> str:
        return self._hostname

    @property
    def host_ip(self) -> str:
        return self._host_ip

    @property
    def group_id(self) -> str:
        return self._provisioning.groupid

    async def start(self) -> None:
        if self.running:
            return
        try:
            await self._start_http()
            if self._advertise_mdns:
                await self._register_mdns()
            self.running = True
            logger.info(
                "SuperVision push listener started: %s on %s:%s (group=%s)",
                self._hostname,
                self._host_ip,
                self.bound_port,
                self._provisioning.groupid,
            )
        except Exception:
            await self.stop()
            raise

    async def stop(self) -> None:
        self.running = False
        if self._zc is not None:
            for info in self._service_infos:
                with contextlib.suppress(Exception):
                    await self._zc.async_unregister_service(info)
        self._service_infos.clear()
        if self._owns_zc and self._zc is not None:
            with contextlib.suppress(Exception):
                await self._zc.async_close()
            self._zc = None
        if self._runner is not None:
            with contextlib.suppress(Exception):
                await self._runner.cleanup()
            self._runner = None

    async def _register_mdns(self) -> None:
        try:
            from zeroconf import IPVersion, ServiceInfo
            from zeroconf.asyncio import AsyncZeroconf
        except Exception as exc:
            logger.warning("mDNS unavailable for push listener: %s", exc)
            return

        if self._zc is None:
            self._zc = AsyncZeroconf(ip_version=IPVersion.V4Only)

        desc = {
            "txtvers": "1",
            "group": self._provisioning.groupid,
            "path": "/",
            "security": "1",
            "pairing": "false",
            "devicetype": str(self._device_type),
            "con": str(DEFAULT_CON_STATE),
            "subtype": "0",
            "s": "0",
            "cd": self._country_domain,
        }
        for service_type in MIELE_SERVICE_TYPES:
            instance_name = f"MieleLocal {self._our_fab}.{service_type}"
            info = ServiceInfo(
                service_type,
                instance_name,
                addresses=[socket.inet_aton(self._host_ip)],
                port=self.bound_port,
                properties=desc,
                server=self._hostname,
            )
            await self._zc.async_register_service(info, allow_name_change=True)
            self._service_infos.append(info)

    async def _start_http(self) -> None:
        app = web.Application()
        app["push"] = self
        app.router.add_post("/Subscriptions", _handle_subscription_create)
        app.router.add_post("/Subscriptions/", _handle_subscription_create)
        for suffix in ("State/", "State/Light/", "State/Status/", "Ident/"):
            app.router.add_post(
                rf"/Devices/{{ourfab:[0-9]+}}/SuperVision/{{peerfab:[0-9]+}}/{suffix}",
                _handle_supervision_push,
            )
        app.router.add_get("/Devices", _handle_devices_root)
        app.router.add_get("/Devices/", _handle_devices_root)
        app.router.add_get(r"/Devices/{fab:[0-9]+}", _handle_device)
        app.router.add_get(r"/Devices/{fab:[0-9]+}/", _handle_device)
        app.router.add_get(r"/Devices/{fab:[0-9]+}/Ident", _handle_ident)
        app.router.add_get(r"/Devices/{fab:[0-9]+}/Ident/", _handle_ident)
        app.router.add_get(r"/Devices/{fab:[0-9]+}/State", _handle_state)
        app.router.add_get(r"/Devices/{fab:[0-9]+}/State/", _handle_state)
        app.router.add_get(r"/Devices/{fab:[0-9]+}/SuperVision", _handle_supervision_self)
        app.router.add_get(r"/Devices/{fab:[0-9]+}/SuperVision/", _handle_supervision_self)
        app.router.add_get(r"/Devices/{fab:[0-9]+}/SuperVision/{peerfab:[0-9]+}", _handle_supervision_peer)
        app.router.add_get(r"/Devices/{fab:[0-9]+}/SuperVision/{peerfab:[0-9]+}/", _handle_supervision_peer)
        app.router.add_route("*", "/{tail:.*}", _handle_catchall)

        self._runner = web.AppRunner(app, access_log=None)
        await self._runner.setup()
        site = web.TCPSite(self._runner, "0.0.0.0", self._requested_port)
        await site.start()
        if self._requested_port == 0 and getattr(site, "_server", None) and site._server.sockets:
            self.bound_port = int(site._server.sockets[0].getsockname()[1])

    def _signed_response(self, body_text: str) -> web.Response:
        date = format_datetime(dt.datetime.now(dt.timezone.utc), usegmt=True)
        body, sig = _sign_and_encrypt(
            status=200,
            content_type=MIELE_CONTENT_TYPE,
            date=date,
            body_bytes=body_text.encode("utf-8"),
            provisioning=self._provisioning,
        )
        return web.Response(
            body=body,
            headers={
                "Content-Type": MIELE_CONTENT_TYPE,
                "Content-Length": str(len(body)),
                "Date": date,
                "X-Signature": sig,
                "Connection": "close",
            },
        )

    @staticmethod
    def _parse_auth(headers: Dict[str, str]) -> tuple[str, str]:
        auth = ""
        for k, v in headers.items():
            if k.lower() == "authorization":
                auth = v
                break
        if not auth.startswith("MieleH256 "):
            return "", ""
        rest = auth.split(" ", 1)[1]
        if ":" not in rest:
            return "", ""
        gid, sig = rest.split(":", 1)
        return gid.strip(), sig.strip()

    async def _emit(self, ev: PushEvent) -> None:
        self.events_received += 1
        try:
            await self._on_push(ev)
        except Exception:
            logger.exception("Error in push callback")


async def _handle_supervision_push(request: web.Request) -> web.Response:
    listener: MielePushListener = request.app["push"]
    peer_fab = request.match_info.get("peerfab", "")
    body = await request.read()
    headers = dict(request.headers)
    gid, sig = listener._parse_auth(headers)

    plain: Optional[str] = None
    if gid.upper() == listener.group_id and sig and body:
        plain = _decrypt_push(listener._provisioning, sig, body)
    if plain is None:
        logger.debug("Ignored undecrypted push from %s on %s", request.remote, request.path)
        return web.Response(status=204)

    content: Dict[str, Any] = {}
    host_name: Optional[str] = None
    resource = request.path.split(f"SuperVision/{peer_fab}", 1)[-1] or "/"

    stripped = plain.rstrip(" \r\n\t\x00")
    try:
        parsed = json.loads(stripped)
        if isinstance(parsed, dict):
            host_name = parsed.get("HostName")
            raw_content = parsed.get("Content")
            if isinstance(raw_content, dict):
                content = raw_content
            else:
                content = parsed
    except json.JSONDecodeError:
        logger.debug("Push body not JSON (%s): %s", resource, stripped[:160])

    await listener._emit(
        PushEvent(
            peer_fab=peer_fab,
            resource=resource,
            content=content,
            host_name=host_name,
            remote_ip=request.remote,
            raw_plain=plain,
        )
    )
    return web.Response(status=204)


async def _handle_subscription_create(request: web.Request) -> web.Response:
    listener: MielePushListener = request.app["push"]
    body = await request.read()
    headers = dict(request.headers)
    gid, sig = listener._parse_auth(headers)
    plain = (
        _decrypt_push(listener._provisioning, sig, body)
        if gid.upper() == listener.group_id and sig and body
        else None
    )
    resource = "?"
    if plain:
        match = _RE_RESOURCE.search(plain)
        if match:
            resource = match.group(1)
    slot = listener._sub_slots.get(resource)
    if slot is None:
        slot = len(listener._sub_slots) + 1
        listener._sub_slots[resource] = slot
    host = headers.get("Host") or f"{listener.host_ip}:{listener.bound_port}"
    return web.Response(
        status=201,
        headers={"Location": f"http://{host}/Subscriptions/{slot}/", "Content-Length": "0"},
    )


async def _handle_devices_root(request: web.Request) -> web.Response:
    listener: MielePushListener = request.app["push"]
    body_text = (
        "{\n"
        f'\t"{listener._our_fab}":{{"href":"{listener._our_fab}/",'
        f'\t\t"Group":"{listener.group_id}",\n'
        '\t\t"Pairing":false\n'
        "}\n"
        "}\n"
    )
    return listener._signed_response(body_text)


async def _handle_device(request: web.Request) -> web.Response:
    listener: MielePushListener = request.app["push"]
    body_text = (
        "{\n"
        '\t"DOP2":{"href":"DOP2/"},\n'
        '\t"Ident":{"href":"Ident/"},\n'
        '\t"State":{"href":"State/"},\n'
        '\t"Settings":{"href":"Settings/"},\n'
        '\t"SuperVision":{"href":"SuperVision/"}\n'
        "}\n"
    )
    return listener._signed_response(body_text)


async def _handle_ident(request: web.Request) -> web.Response:
    listener: MielePushListener = request.app["push"]
    body_text = (
        "{\n"
        f'\t"DeviceType":{listener._device_type},\n'
        '\t"SubType":0,\n'
        f'\t"DeviceName":"{listener._device_name}",\n'
        '\t"AppSupport":661,\n'
        '\t"FctSupport":7,\n'
        '\t"XKMSupport":7,\n'
        '\t"ProtocolVersion":4,\n'
        '\t"DeviceIdentLabel":\n'
        "\t{\n"
        '\t\t"Version":"E",\n'
        f'\t\t"FabNumber":"{listener._our_fab}",\n'
        '\t\t"FabIndex":"01",\n'
        '\t\t"TechType":"MIELELOCAL",\n'
        '\t\t"MatNumber":"00000001",\n'
        '\t\t"SWIDs":[1]\n'
        "\t},\n"
        '\t"XKMIdentLabel":\n'
        "\t{\n"
        '\t\t"Version":"E",\n'
        '\t\t"FabNumber":"000000000001",\n'
        '\t\t"FabIndex":"00",\n'
        '\t\t"TechType":"EK057S",\n'
        '\t\t"MatNumber":"00000000",\n'
        '\t\t"SWIDs":[1],\n'
        '\t\t"ReleaseVersion":"09.14"\n'
        "\t}\n"
        "}\n"
    )
    return listener._signed_response(body_text)


async def _handle_state(request: web.Request) -> web.Response:
    listener: MielePushListener = request.app["push"]
    body_text = (
        "{\n"
        '\t"Status":1,\n'
        '\t"InternalState":0,\n'
        '\t"ProgramType":0,\n'
        '\t"ProgramID":0,\n'
        '\t"ProgramPhase":0,\n'
        '\t"RemainingTime":[0,0],\n'
        '\t"StartTime":[0,0],\n'
        '\t"TargetTemperature":[-32768,-32768,-32768],\n'
        '\t"Temperature":[-32768,-32768,-32768],\n'
        '\t"SignalInfo":false,\n'
        '\t"SignalFailure":false,\n'
        '\t"SignalDoor":false,\n'
        '\t"RemoteEnable":[15,1,1],\n'
        '\t"ProcessAction":0,\n'
        '\t"DeviceAction":0,\n'
        '\t"Light":2,\n'
        '\t"StandbyState":1,\n'
        '\t"ElapsedTime":[0,0],\n'
        '\t"SyncState":1\n'
        "}\n"
    )
    return listener._signed_response(body_text)


async def _handle_supervision_self(request: web.Request) -> web.Response:
    listener: MielePushListener = request.app["push"]
    body_text = '{\n\t"Enabled":true,\n\t"ErrorOnly":false\n}\n'
    return listener._signed_response(body_text)


async def _handle_supervision_peer(request: web.Request) -> web.Response:
    listener: MielePushListener = request.app["push"]
    body_text = '{\n\t"Show":true,\n\t"Signal":true\n}\n'
    return listener._signed_response(body_text)


async def _handle_catchall(request: web.Request) -> web.Response:
    return web.Response(status=204)
