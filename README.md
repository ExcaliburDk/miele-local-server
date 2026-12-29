# Miele Local Server

[![License: GPL v3](https://img.shields.io/badge/License-GPLv3-blue.svg)](LICENSE)
[![Version](https://img.shields.io/badge/Version-v1.2.0-blue.svg)](miele_local/__version__.py)
[![Docker](https://img.shields.io/badge/Docker-Compatible-blue.svg)](Dockerfile)
[![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org/downloads/)
[![IoT Class: Local Push](https://img.shields.io/badge/IoT_Class-Local_Push-orange.svg)](https://www.home-assistant.io/blog/2016/02/12/classifying-the-internet-of-things/)
[![HA Integration](https://img.shields.io/badge/Home_Assistant-Integration_v1.2.0-brightgreen.svg)](https://github.com/ExcaliburDk/Miele-local-home-assistant)

A modern, local-first encrypted REST API bridge, Server-Sent Events (SSE) stream, and **Material 3** Web UI for **Miele@home** appliances.

Communicates directly with your Miele appliances over your LAN using Miele's local AES-256-CBC + HMAC-SHA256 protocol — **instant local state updates, cycle logging, energy/water estimation, DOP2 diagnostics, and zero cloud dependency during daily operation.**

---

## Credits & Attribution

This project is an independent rewrite and extension derived from [akappner/MieleRESTServer](https://github.com/akappner/MieleRESTServer) (licensed under GNU GPLv3), adding FastAPI/OpenAPI, SQLite persistence, co-existence Cloud household key setup, run statistics, adaptive polling & XKM resilience, deep-sleep detection, and a Material 3 Web UI.

See [ISSUES_ADDRESSED.md](ISSUES_ADDRESSED.md) for a detailed breakdown of issues resolved and improved relative to the original project.

> **Disclaimer:** Based on independent protocol reverse engineering and **not** authorized, warranted, or tested by Miele. Use at your own risk; incorrect commands or unsupported endpoints may affect appliance behavior or warranty.

---

## Key Features

### Material 3 Web UI (`Google Mist` & `Midnight Slate`)
- **Modern Responsive Interface**: Sticky glass header, filter chips (`All`, `Running`, `Ready / Done`, `Standby / Off`), expandable lifted pill rows, automatic Light (**Google Mist**) and Dark (**Midnight Slate**) themes, and unified side/bottom sheets for desktop & mobile.
- **Inline Quick Controls**: Start, Pause, Stop, Wake Up, Interior Light On/Off, and Refresh actions right inside the expanded appliance row or Details sheet, alongside real-time progress bars and finish ETA.
- **Live SSE Status & Custom Server Name**: Click the header title to rename your instance and monitor live Server-Sent Events push connectivity in real time.

### Flexible Pairing & App Co-Existence
- **Keep Official Miele App Working (`Keep Official App` + Embedded Browser Login)**: Launches an integrated headless Chromium login viewport right inside the Web UI (`/setup/cloud/browser/start`) that automatically captures the `miele://oauth2-code/` redirect (no F12 DevTools needed, with a manual URL fallback still available) and retrieves your household's existing `GroupID` and `GroupKey` so **both** the official Miele phone app and Miele Local work simultaneously without key conflicts.
- **100% Local Only Commissioning**: Generate fresh cryptographic keys directly on LAN appliances (`/setup/commission`, `/setup/generate-keys`) without creating a Miele Cloud account.
- **Multiple Onboarding Options**: Connect using existing `keys.json` credentials (`/setup/pair`), provision Wi-Fi via SoftAP (`/setup/provision-wifi`), or migrate existing setups by importing `MieleRESTServer.config` YAML (`/setup/import-yaml`).

### Cycle Statistics, Charts & Energy/Water Estimates
- **Permanent Run Log & KPIs**: Automatically detects and records finished, aborted, and failed cycles across appliances (`/devices/{id}/statistics`, `/statistics`) with program counts, hourly usage histograms, and interactive Chart.js timelines (`/devices/{id}/history`).
- **Custom Program Energy & Water Estimates**: For appliances without DOP2 energy sensors (such as WSF363 / EK057), save, edit, or delete per-program estimated `kWh` and `L` (`/devices/{id}/program-estimates`) directly from the Statistics sheet.

### Resilient XKM LAN Protocol, Push & Auto-Discovery
- **Real-Time SuperVision Push Listener**: Emulates a local Miele peer (`_mieleathome._tcp.local.` / `_mielesemiprof._tcp.local.`) so appliances push encrypted state/door/light updates immediately to the dashboard and SSE stream without waiting for the next poll.
- **LAN Auto-Discovery & Automatic IP Recovery**: Browse `_mieleathome._tcp` / `_mielesemiprof._tcp` (with optional `/24` HTTP header fallback via `GET /discover` or the **🔍 Scan LAN** button in the Add modal), and automatically recover when an appliance changes IP across subnets/DHCP leases.
- **XKM Wi-Fi Module Friendly Polling**: Caches `/Ident` metadata across polls, enforces `Connection: close` per request to avoid XKM connection exhaustion, and uses adaptive polling (`>=15s` while active, `60s` in standby/off, `300s` offline backoff).
- **Remaining Time & Remote Control Unpacking**: Exposes `FullRemoteControl`, `SmartGridEnabled`, `MobileStartEnabled`, clean idle gating (`IsIdle`), and smoothed `RemainingEstimated` countdown when a Miele appliance freezes its reported remaining minutes.
- **Deep Sleep vs. Key Mismatch Detection**: Distinguishes genuine appliance deep sleep (`HTTP 200 {}` on `/Devices`) from overwritten keys (`HTTP 404` on `/Devices`) and offers one-click recovery guidance in the UI.
- **Alerts, Consumables & DOP2 Inspector**: Probe appliance alerts & consumables (`/devices/{id}/consumables`) and inspect DOP2 trees or individual unit/attribute leaves (`/devices/{id}/dop2`, `/devices/{id}/dop2/{unit}/{attribute}`).

### API, Prometheus Metrics & Legacy Compatibility
- **FastAPI + Interactive Swagger UI (`/docs`)**: Clean typed REST endpoints, optional Bearer/API key auth, mDNS/Zeroconf discovery (`_miele-local._tcp.local.`), SQLite persistence (`/data/miele-local.db`), and automatic state history retention pruning (`PURGE_DAYS`).
- **Prometheus Metrics (`GET /metrics`)**: Native Prometheus `0.0.4` exposition endpoint for server health, status/error gauges, remaining/elapsed minutes, temperatures, spin speed, remote-start flags, and cumulative energy/water totals.
- **Real-Time SSE (`/events`, `/events/devices`)**: Push state and status changes instantaneously to integrations and dashboards.
- **100% Backward Compatible**: Supports legacy `MieleRESTServer` endpoints (`/generate-summary`, `/endpoints`, `/start`, `/wakeup`, `/walkdop2tree`, `/dop2leaf`, `/dop2setting`, `/command`).

---

## Web Interface Preview

| Light Mode (`Google Mist`) Dashboard | Dark Mode (`Midnight Slate`) Dashboard |
|:---:|:---:|
| ![Dashboard Light Mode](docs/images/dashboard-light.png) | ![Dashboard Dark Mode](docs/images/dashboard-dark.png) |

| Appliance Statistics & Program Breakdown | Time of Day Chart & Energy/Water Estimates |
|:---:|:---:|
| ![Appliance Statistics](docs/images/appliance-statistics.png) | ![Program Estimates and Runs](docs/images/energy-estimates-runs.png) |

| 5-Method Onboarding & Cloud Key Setup Sheet |
|:---:|
| ![Add Appliance Sheet](docs/images/add-appliance-setup.png) |

---

## Companion Home Assistant Integration

Use our custom HACS integration built specifically for this server:

👉 **[ExcaliburDk/Miele-local-home-assistant](https://github.com/ExcaliburDk/Miele-local-home-assistant)** (`v1.2.0`)
- Real-time SSE updates with automatic mDNS/Zeroconf server discovery
- Appliance sensors (`Status`, `Program`, `Phase`, `Remaining Time`, `Finish Time`, `Elapsed Time`, `Progress`, `Temperature`, `Target Temperature`, `Spin Speed`, `XKM Module`, `Remote Control`)
- Statistics & Energy Dashboard sensors (`Total Runs`, `Energy Logged (kWh)`, `Water Logged (L)`) backed by your DOP2 data or program estimates
- Direct `Communication Error`, `Door`, `Running`, `Info Alert`, `Failure`, `Remote Start Ready`, and `Deep Sleep` binary sensors plus `Start`, `Pause`, `Stop`, `Wake Up`, and `Refresh` controls

---

## Quick Start & Deployment

### Option 1: Docker Compose (Recommended)

```yaml
services:
  miele-local:
    image: miele-local:latest
    build:
      context: .
      dockerfile: Dockerfile
    container_name: miele-local
    restart: unless-stopped
    ports:
      - "5001:5001"
    environment:
      - EXTERNAL_PORT=5001
      - PURGE_DAYS=30
      - HOME_NAME=Miele Local Server
      # Optional: space-separated Bearer API keys
      # - MIELE_API_KEYS=my-secret-key
      # Optional: legacy YAML config to import at startup
      # - MIELE_CONFIG=/data/MieleRESTServer.config
    volumes:
      - miele-data:/data

volumes:
  miele-data:
    name: miele-local-data
```

```bash
docker compose up -d
```

Open **`http://<SERVER-IP>:5001/`** for the Web UI or **`http://<SERVER-IP>:5001/docs`** for Swagger OpenAPI docs.

### Option 2: QNAP NAS (Container Station / SSH)

Use [qnap-update.sh](qnap-update.sh) on your QNAP NAS to pull the latest source from GitHub, rebuild the Docker image, and recreate the container while preserving the `miele-local-server-data` volume.

---

## License

This program is free software: you can redistribute it and/or modify it under the terms of the **GNU General Public License v3.0 (GPL-3.0)** or later as published by the Free Software Foundation. See the [LICENSE](LICENSE) file for the full license text.
