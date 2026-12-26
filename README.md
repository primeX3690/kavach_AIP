# KAVACH AIP v0.4 — Air-Gapped Multi-Domain C4ISR & Information-Fusion Demonstrator

Architecture, limits and roadmap: `docs/architecture_v3.md`.
Verification & blockers status (`0 OPEN BLOCKERS`): `docs/FINAL_VERIFICATION_AND_BLOCKERS.md`.

Proposed institutional scope and governance boundaries (including the three Services and other authorised organisations): `docs/MULTI_AGENCY_SCOPE_AND_GOVERNANCE.md`. This is a proposal, not evidence of agency adoption or integration.

## What's Included in v0.4 (Air-Gapped C4ISR)
- **Kinematic Trajectory Prediction & Tactical Standards**: CV+CA Kalman predictor (`15s`/`30s`/`60s` waypoints with uncertainty radius), pure-Python WGS84 Lat/Lon → MGRS converter (`shared/kavach_shared/geo.py`), MIL-STD affiliation styling (`Friend`, `Hostile`, `Suspect`, `Unknown`), and ATAK/TAK **Cursor-on-Target (CoT v2.0 XML)** export (`GET /api/cot`).
- **Multi-Domain Ingestion (SwarmOS, Grid-OS, OSINT, GEOINT, SOCMINT)**:
  - MAVLink/SwarmOS UDP+JSON parser & bridge (`edge_ingestion/mavlink_swarm.py`, `ingestion_service/swarm_bridge.py`).
  - Grid-OS critical substation telemetry & alerts (`ingestion_service/grid_bridge.py`).
  - Maritime/Air OSINT dark-gap & GPS spoof detector (`ingestion_service/maritime_air_osint.py`, `live_feeds.py`).
  - GEOINT satellite swath polygons & SAR/Optical change-detection alerts (`ingestion_service/geoint_ingest.py`).
  - SOCMINT ground reports with entity extraction & geospatial graph linking (`ingestion_service/socmint_ingest.py`).
- **Dynamic Ontology & Governed Semantic Layer**:
  - Multi-hop BFS/NetworkX Knowledge Graph traversal & entity resolution (`ontology_engine/graph_store.py`, `resolver.py`), including canonical `MissileTrack`, `LaunchSite`, and `OrbitalAsset` nodes.
  - Deterministic Text-to-SQL semantic catalog (`ontology_engine/semantic_layer.py`) mapping `Concept`, `Mapping`, `Relationship`, `Metric`, and `Lineage` to SQL/TimescaleDB tables with explainable SQL & lineage attached to `/api/query`.
- **Air-Gapped Tactical AI / RAG & Closed-Loop Playbooks**:
  - `TacticalRAGEngine` with local Ollama / llama.cpp support + deterministic offline fallback (`GET /api/sitrep`).
  - Automated cross-domain playbooks (`DARK_VESSEL_RF_RESPONSE`, `SWARM_JAMMING_RESPONSE`, `GRID_CYBER_PHYSICAL_RESPONSE`) requiring Human-in-the-Loop TOTP/RBAC approval (`GET /api/playbooks`, `POST /api/playbooks/trigger`).
- **Multi-Tenant Mode Isolation**:
  - `DEFENSE_MODE` (Army/Navy/Air Force/Intel): full visibility across missiles, satellites, SwarmOS, dark vessels, and border alerts.
  - `CIVILIAN_SAFETY_MODE` (`police_analyst`): isolated view focused on SOCMINT ground reports, public-safety/crime-prevention anomalies, and Grid-OS alerts without exposing classified military assets.
- **Unified COP Frontend & Offline PKI**:
  - Toggleable Multi-INT layers, live MGRS coordinates, historical Replay/Time-Scrubber slider, Entity Relationship Graph drawer, CoT export, and SITREP/playbook controls.
  - Offline PKI generator (`scripts/gen_airgapped_certs.py`) for self-signed Root CA, mTLS certs, JWT secret, and TOTP seed.

## 1. Run the tests (Python 3.10+, Node optional for the frontend smoke test)
```powershell
python -m pytest -q
```
Expected: `139 passed` (includes offline-mocked adapter contracts, bundled MBTiles startup checks, trajectory, MGRS/CoT, Multi-INT bridges, semantic layer, legacy ontology links, and `DEFENSE_MODE`/`CIVILIAN_SAFETY_MODE` isolation; this does not certify external Docker services or user-supplied ONNX model weights).

## 2. Run the live demo (synthetic data, dev only)
```powershell
# Optional: generate offline Root CA, mTLS certs, JWT & TOTP secrets
python scripts/gen_airgapped_certs.py --out .airgapped-pki --days 365

python run_demo.py --scenario indian_border_maritime_ops --host 127.0.0.1 --port 8080
python tools/totp.py <secret>                    # 6-digit MFA code for a user (e.g. joint_commander)
python tools/edge_sim.py --hq http://127.0.0.1:8080 --swarm  # in a second terminal: simulated MAVLink/SwarmOS + AIS edge feed
```
Log in as `joint_commander` (every force, `DEFENSE_MODE`), `navy_analyst` (sea only), `army_analyst` (land only), `iaf_analyst` (air only, SECRET), `intel_analyst` (SIGINT), `duty_officer` (second approver), `police_analyst` (`CIVILIAN_SAFETY_MODE` isolated view), or `auditor`.
In ~3 minutes the `indian_border_maritime_ops` scenario produces: non-cooperative contact, restricted-zone breaches, loitering, AIS-dark vessel (with RF cue fused), AIS spoofing,
rogue low-altitude drone swarm, coastal Grid-OS substation alert, overhead LEO satellite swath, GEOINT/SOCMINT layers, rendezvous, and a compound CRITICAL threat. Try the **Ask** tab: `AIS dark vessels last 24 hours`, `pichhle 1 ghante mein loitering jahaaz`, or click **Generate SITREP**.
Request an action or closed-loop playbook as an analyst, approve it as commander + duty officer (two-person rule). `ENGAGE`-style actions are refused by design.

### Optional civil telemetry feeds

Live feeds are opt-in. Set `ENABLE_LIVE_FEEDS=true` to request public OpenSky civil aircraft state vectors and AISStream vessel positions. Set `AISSTREAM_API_KEY` for AISStream; `OPENSKY_USERNAME` and `OPENSKY_PASSWORD` are optional. If a feed is unreachable, rate-limited, or not configured, its connector emits fictional local samples from `tools/edge_sim.py`. Install `requirements-integrations.txt` for the optional WebSocket and SGP4 packages. Live requests are not needed for an air-gapped demo.

The demo also displays an explicitly fictional Earth-observation satellite TLE sample and weather-balloon telemetry. `edge_ingestion.OrbitalTLE` uses SGP4 when installed and a two-body Keplerian fallback otherwise; online CelesTrak refresh is explicit, never automatic. High-altitude corridor notifications are triggered only by observed telemetry entering a configured civil corridor. The demo does not predict rocket apogee, impact, splashdown, or recovery coordinates.

## 3. Browser visual check (real Chromium)

The fake-DOM test in `tests/` is only a fast JavaScript smoke test; it is not visual verification. Use the separate Playwright test below for a real Chromium browser.

```powershell
npm install
npx playwright install chromium
# Start run_demo.py in another terminal, then:
npm run test:browser
```

This captures desktop (1440x900) and mobile (390x844) views under `artifacts/`, checks map-canvas geometry, horizontal overflow and JavaScript errors. A human must still inspect the screenshots.

## 4. Bundled offline raster basemap (demo/reference only)

A low-resolution global MBTiles file is included at `data/mbtiles/gshhg-global-demo.mbtiles` (zoom 0–2). It is generated from Matplotlib Basemap bundled GSHHG/GMT geography data. Provenance and licence details are in `docs/MAP_DATA_PROVENANCE.md`. It is **not** an agency-approved, navigational, tactical, or operational map and has no detailed roads/terrain/buildings. The frontend uses the tile server at `http://127.0.0.1:8090`.

Without Docker or internet access, run `python run_demo.py`. It starts the app and the bundled, read-only MBTiles server together (app: `http://127.0.0.1:8080`, tiles: `http://127.0.0.1:8090`). On Windows, `.\scripts\start_demo.ps1` launches both in one step. No CDN, external map service, or Docker service is needed. Use `--no-tiles` only when intentionally running in grid-only mode. The Docker Compose stack still includes an independently runnable GIS tile service. Vector/PBF tiles are not rendered by this frontend.

## 5. Local infrastructure (development only)

```powershell
docker compose -f infrastructure/docker-compose.local.yml up -d
python -m pip install -r requirements-integrations.txt
$env:KAVACH_INTEGRATION = "1"
python -m unittest discover -s tests_integration -t . -v
```

## Layout
`shared/` contracts, bus, crypto, audit, zones | `services/` ingestion, fusion, ontology, intelligence (anomaly + offline query), storage, gateway (API, auth, COP) |
`edge-services/` edge-sync, edge-ingestion (AIS/SBS-1/RF DF/UDP/HTTP), edge-vision-inference | `frontend/` web COP | `kavach_platform/` all-in-one wiring |
`tools/` scenario, edge simulator, TOTP helper | `infrastructure/` compose, K8s, Istio, Vault policies, Terraform | `tests/`, `tests_integration/`

All operational scenario data is synthetic. The bundled reference basemap is low-resolution and non-operational. This repository is engineering software, not an accredited system. See `docs/SERVICE_DEPLOYMENT_BOUNDARY.md` for the honest deployment boundary.

## 6. Windows PowerShell quick commands

From the extracted repository root:
```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python -m unittest discover -s tests -t . -v
python run_demo.py --host 127.0.0.1 --port 8080
```
In a second PowerShell window, after `npm install` and `npx playwright install chromium`:
```powershell
npm run test:browser
```
For live adapters (Docker Desktop required):
```powershell
docker compose -f infrastructure/docker-compose.local.yml up -d --build
python -m pip install -r requirements-integrations.txt
$env:KAVACH_INTEGRATION = "1"
python -m unittest discover -s tests_integration -t . -v
```
Without `KAVACH_INTEGRATION=1`, the adapter tests use local mocks and require no Docker services. Setting it to `1` switches NATS, Neo4j, MinIO, Vault and ONNX checks to real services/model files; those results are separate from the offline mocks. Use only synthetic data and development credentials in this local stack.
