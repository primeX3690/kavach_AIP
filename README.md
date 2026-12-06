# KAVACH AIP v0.3 — Multi-agency information-fusion and situational-awareness demonstrator

Architecture, limits and roadmap: `docs/architecture_v3.md`.

Proposed institutional scope and governance boundaries (including the three Services and other authorised organisations): `docs/MULTI_AGENCY_SCOPE_AND_GOVERNANCE.md`. This is a proposal, not evidence of agency adoption or integration.

## 1. Run the tests (Python 3.10+, Node optional for the frontend smoke test)
```powershell
cd kavach-aip
pip install -r requirements.txt
python -m pytest -q
```
Expected: `127 passed` (includes offline-mocked adapter contracts and bundled MBTiles startup checks; this does not certify external services or ONNX model weights).

## 2. Run the live demo (synthetic data, dev only)
```powershell
python run_demo.py            # prints demo users, passwords and TOTP secrets; open http://127.0.0.1:8080
python tools/totp.py <secret> # 6-digit MFA code for a user (e.g. joint_commander)
python tools/edge_sim.py      # in a second terminal: simulated field node -> signed store-and-forward -> HQ
```
Log in as `joint_commander` (sees every force), `navy_analyst` (sea only), `iaf_analyst` (air only, SECRET), `duty_officer` (second approver), `auditor`.
In ~3 minutes the scenario produces: non-cooperative contact, restricted-zone breaches, loitering, AIS-dark vessel (with RF cue fused), AIS spoofing,
a rendezvous and a compound CRITICAL threat. Try the **Ask** tab: `AIS dark vessels last 24 hours`, `pichhle 1 ghante mein loitering jahaaz`.
Request an action as an analyst, approve it as commander + duty officer (two-person rule). `ENGAGE`-style actions are refused by design.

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
