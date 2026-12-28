"""LAN auto-discovery and subnet fallback probing for Miele@home appliances."""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import logging
import re
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, Iterable, List, Optional, Set

import aiohttp

from .enums import MIELE_SERVICE_TYPES

logger = logging.getLogger(__name__)

SYNTHETIC_PEER_PREFIX = "Miele-001D63FFFE"
PANEL_INVISIBLE_DEVICE_TYPE = "2147483647"


@dataclass
class DiscoveredAppliance:
    """Metadata for a Miele appliance discovered on the local network."""

    ip: str
    port: int = 80
    hostname: Optional[str] = None
    service_type: Optional[str] = None
    instance_name: Optional[str] = None
    tech_type: Optional[str] = None
    group_id: Optional[str] = None
    device_type: Optional[int] = None
    pairing: Optional[bool] = None
    raw_txt: Dict[str, str] = field(default_factory=dict)
    discovery_method: str = "mdns"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ip": self.ip,
            "port": self.port,
            "hostname": self.hostname,
            "service_type": self.service_type,
            "instance_name": self.instance_name,
            "tech_type": self.tech_type,
            "group_id": self.group_id,
            "device_type": self.device_type,
            "pairing": self.pairing,
            "discovery_method": self.discovery_method,
        }


def _decode_txt_properties(properties: Optional[Dict[Any, Any]]) -> Dict[str, str]:
    decoded: Dict[str, str] = {}
    for k, v in (properties or {}).items():
        key = k.decode("utf-8", errors="replace") if isinstance(k, bytes) else str(k)
        if v is None:
            val = ""
        elif isinstance(v, bytes):
            val = v.decode("utf-8", errors="replace")
        else:
            val = str(v)
        decoded[key] = val
    return decoded


def _parse_service_info(
    stype: str,
    name: str,
    info: Any,
    exclude_hostnames: Optional[Set[str]] = None,
) -> Optional[DiscoveredAppliance]:
    if not info:
        return None
    txt = _decode_txt_properties(getattr(info, "properties", None))
    device_type_raw = txt.get("devicetype")
    if device_type_raw == PANEL_INVISIBLE_DEVICE_TYPE:
        return None

    server = getattr(info, "server", None)
    if exclude_hostnames and server and server.lower() in {h.lower() for h in exclude_hostnames}:
        return None
    if server and server.startswith(SYNTHETIC_PEER_PREFIX) and name.startswith("MieleLocal "):
        return None

    ip: Optional[str] = None
    try:
        from zeroconf import IPVersion

        addrs = info.parsed_addresses(IPVersion.V4Only)
        if addrs:
            ip = addrs[0]
    except Exception:
        pass
    if not ip:
        return None

    short_name = name
    if name.endswith(f".{stype}"):
        short_name = name[: -len(f".{stype}")]
    tech_type = re.sub(r"^Miele\s*", "", short_name, flags=re.IGNORECASE).strip() or None

    group_id = txt.get("group")
    if group_id:
        group_id = group_id.strip().upper()

    device_type: Optional[int] = None
    if device_type_raw and device_type_raw.isdigit():
        device_type = int(device_type_raw)

    pairing: Optional[bool] = None
    if "pairing" in txt:
        pairing = txt["pairing"].strip().lower() == "true"

    return DiscoveredAppliance(
        ip=ip,
        port=int(getattr(info, "port", 80) or 80),
        hostname=server,
        service_type=stype,
        instance_name=name,
        tech_type=tech_type,
        group_id=group_id or None,
        device_type=device_type,
        pairing=pairing,
        raw_txt=txt,
        discovery_method="mdns",
    )


async def discover_mdns_appliances(
    timeout: float = 3.0,
    zeroconf: Optional[Any] = None,
    exclude_hostnames: Optional[Set[str]] = None,
) -> List[DiscoveredAppliance]:
    """Browse _mieleathome._tcp and _mielesemiprof._tcp on the local network."""
    try:
        from zeroconf import IPVersion, ServiceStateChange
        from zeroconf.asyncio import AsyncServiceBrowser, AsyncZeroconf
    except Exception as exc:
        logger.debug("mDNS discovery unavailable (zeroconf missing): %s", exc)
        return []

    owns_zc = zeroconf is None
    azc = zeroconf or AsyncZeroconf(ip_version=IPVersion.V4Only)
    discovered_names: List[tuple[str, str]] = []
    seen_keys: Set[tuple[str, str]] = set()

    def _on_change(zeroconf: Any, service_type: str, name: str, state_change: Any) -> None:
        if state_change in (ServiceStateChange.Added, ServiceStateChange.Updated):
            key = (service_type, name)
            if key not in seen_keys:
                seen_keys.add(key)
                discovered_names.append(key)

    browsers: List[Any] = []
    try:
        for stype in MIELE_SERVICE_TYPES:
            browsers.append(AsyncServiceBrowser(azc.zeroconf, stype, handlers=[_on_change]))
        await asyncio.sleep(max(0.2, timeout))

        results: Dict[str, DiscoveredAppliance] = {}
        for stype, name in discovered_names:
            try:
                info = await azc.async_get_service_info(stype, name, timeout=1500)
                parsed = _parse_service_info(stype, name, info, exclude_hostnames=exclude_hostnames)
                if parsed and parsed.ip not in results:
                    results[parsed.ip] = parsed
            except Exception as exc:
                logger.debug("Failed resolving mDNS service %s: %s", name, exc)
        return list(results.values())
    except Exception as exc:
        logger.debug("mDNS discovery browse error: %s", exc)
        return []
    finally:
        for browser in browsers:
            with contextlib.suppress(Exception):
                await browser.async_cancel()
        if owns_zc:
            with contextlib.suppress(Exception):
                await azc.async_close()


async def probe_miele_http(
    ip: str,
    session: Optional[aiohttp.ClientSession] = None,
    timeout: float = 0.7,
) -> bool:
    """Probe an IP for Miele XKM HTTP server headers (Content-Type: application/vnd.miele.v1+json)."""
    owns_session = session is None
    req_timeout = aiohttp.ClientTimeout(total=timeout)
    if owns_session:
        session = aiohttp.ClientSession(
            connector=aiohttp.TCPConnector(force_close=True),
            timeout=req_timeout,
        )
    try:
        async with session.get(f"http://{ip}/Devices", timeout=req_timeout) as resp:
            ctype = (resp.headers.get("Content-Type") or "").lower()
            await resp.read()
            return "application/vnd.miele" in ctype or "vnd.miele" in ctype
    except Exception:
        return False
    finally:
        if owns_session and session is not None:
            await session.close()


def subnet_templates(ips: Iterable[str]) -> List[str]:
    """Return one representative IPv4 address per unique /24 subnet."""
    seen: Set[str] = set()
    out: List[str] = []
    for ip in ips:
        try:
            addr = ipaddress.ip_address((ip or "").strip())
            if addr.version != 4:
                continue
        except ValueError:
            continue
        prefix = ".".join(str(addr).split(".")[:3])
        if prefix not in seen:
            seen.add(prefix)
            out.append(str(addr))
    return out


async def scan_subnet_for_miele(
    template_ip: str,
    timeout: float = 0.7,
    concurrency: int = 32,
) -> List[DiscoveredAppliance]:
    """Probe all 254 addresses in the /24 subnet of `template_ip` with bounded concurrency."""
    try:
        addr = ipaddress.ip_address((template_ip or "").strip())
        if addr.version != 4:
            return []
    except ValueError:
        return []

    prefix = ".".join(str(addr).split(".")[:3])
    sem = asyncio.Semaphore(max(1, concurrency))
    req_timeout = aiohttp.ClientTimeout(total=timeout)
    connector = aiohttp.TCPConnector(force_close=True, limit=concurrency)

    async with aiohttp.ClientSession(connector=connector, timeout=req_timeout) as session:
        async def _check(candidate: str) -> Optional[DiscoveredAppliance]:
            async with sem:
                if await probe_miele_http(candidate, session=session, timeout=timeout):
                    return DiscoveredAppliance(ip=candidate, discovery_method="http_probe")
                return None

        tasks = [_check(f"{prefix}.{host_octet}") for host_octet in range(1, 255)]
        checked = await asyncio.gather(*tasks, return_exceptions=True)

    return [item for item in checked if isinstance(item, DiscoveredAppliance)]


AnnounceCallback = Callable[[DiscoveredAppliance], Awaitable[None]]


class MieleDiscoveryWatcher:
    """Background mDNS watcher reacting when Miele appliances announce or change IP."""

    def __init__(
        self,
        *,
        on_announced: AnnounceCallback,
        zeroconf: Optional[Any] = None,
        exclude_hostnames: Optional[Set[str]] = None,
    ) -> None:
        self._on_announced = on_announced
        self._zc = zeroconf
        self._owns_zc = zeroconf is None
        self._exclude_hostnames = exclude_hostnames or set()
        self._browsers: List[Any] = []
        self._tasks: Set[asyncio.Task] = set()
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._running = False

    @property
    def running(self) -> bool:
        return self._running

    async def start(self) -> None:
        if self._running:
            return
        try:
            from zeroconf import IPVersion, ServiceStateChange
            from zeroconf.asyncio import AsyncServiceBrowser, AsyncZeroconf
        except Exception as exc:
            logger.debug("Discovery watcher unavailable (zeroconf missing): %s", exc)
            return

        self._loop = asyncio.get_running_loop()
        if self._zc is None:
            self._zc = AsyncZeroconf(ip_version=IPVersion.V4Only)

        def _handler(zeroconf: Any, service_type: str, name: str, state_change: Any) -> None:
            if state_change not in (ServiceStateChange.Added, ServiceStateChange.Updated):
                return
            if not self._loop or self._loop.is_closed():
                return
            task = self._loop.create_task(self._resolve_and_emit(service_type, name))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

        for stype in MIELE_SERVICE_TYPES:
            self._browsers.append(AsyncServiceBrowser(self._zc.zeroconf, stype, handlers=[_handler]))
        self._running = True
        logger.info("Miele mDNS discovery watcher started (%s)", ", ".join(MIELE_SERVICE_TYPES))

    async def _resolve_and_emit(self, service_type: str, name: str) -> None:
        if not self._zc:
            return
        try:
            info = await self._zc.async_get_service_info(service_type, name, timeout=2000)
            parsed = _parse_service_info(
                service_type, name, info, exclude_hostnames=self._exclude_hostnames
            )
            if parsed:
                await self._on_announced(parsed)
        except Exception as exc:
            logger.debug("Discovery watcher resolve error for %s: %s", name, exc)

    async def stop(self) -> None:
        self._running = False
        for browser in self._browsers:
            with contextlib.suppress(Exception):
                await browser.async_cancel()
        self._browsers.clear()
        for task in list(self._tasks):
            if not task.done():
                task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()
        if self._owns_zc and self._zc is not None:
            with contextlib.suppress(Exception):
                await self._zc.async_close()
            self._zc = None
