# KAVACH AIP v0.3 — Verification hand-off

This document is the authoritative status for this package. A test is marked **PASS** only if it was executed and passed in the current build environment. A gated or externally dependent test is **NOT RUN**, not PASS.

## Executed in the build environment

| Check | Result | Evidence |
|---|---|---|
| Python suite | PASS — 127 tests | `python -m pytest -q` |
| Offline adapter contracts | PASS — 5 mocked adapters | `python -m unittest discover -s tests_integration -t . -v` (without `KAVACH_INTEGRATION=1`) |
| Integrated offline app + bundled tiles startup | PASS | Demo app, `/health`, `/metadata`, and bundled z=0 tile returned HTTP 200 on loopback |
| Python bytecode compilation | PASS | `python -m compileall -q .` |
| Compose YAML parse | PASS — both compose files | PyYAML parsed both; GIS build contexts, MBTiles mounts and Vault dev command asserted |
| GIS MBTiles tests | PASS | `tests/test_mbtiles_server.py` plus `tests/test_bundled_basemap.py`; bundled tile decoded as PNG and HTTP endpoints smoke-tested |
| TLS configuration contract | PASS — TLS 1.2 minimum and mTLS client-cert requirement | `tests/test_tls_spec.py` |
| Live NATS/Neo4j/MinIO/Vault integration | NOT RUN | Docker-backed tests run only with `KAVACH_INTEGRATION=1`; local mock tests do not certify live services |
| Real Chromium visual review | NOT RUN — blocked | Chromium executable launched, but navigation to local HTTP and file URLs failed with `ERR_BLOCKED_BY_ADMINISTRATOR`; no visual PASS |
| ONNX model inference | NOT RUN | Requires a user-supplied compatible ONNX model and runtime hardware/provider |

## Changes in this hand-off

- Corrected the GIS tile service Docker build context and MBTiles bind mount in both Compose files.
- Added a low-resolution global reference MBTiles demo dataset at `data/mbtiles/gshhg-global-demo.mbtiles` (zoom 0–2), with provenance/licence/limitations documented in `docs/MAP_DATA_PROVENANCE.md`.
- Added dataset-specific tests for MBTiles metadata, tile matrix count, XYZ/TMS lookup, and PNG decoding.
- Added a local PowerShell launcher and Compose app/tile-server services for the all-in-one demo deployment.
- `run_demo.py` now starts the bundled offline MBTiles server alongside the app; the demo no longer requires a separate tile-server terminal or Docker for its basemap.
- Added a startup smoke test that serves the bundled MBTiles dataset through the same in-process launcher used by the demo.
- Documented the current deployment boundary: GIS tile server is independent; remaining application modules are code packages wired into the all-in-one in-memory-bus process, not independently deployable services.
- Configured the local Vault container to start in explicit dev mode with a dev-only token, so the documented local KV-v2 test can connect. Never use this dev mode or token outside a disposable development environment.
- Added offline mocked adapter checks for NATS, Neo4j, MinIO, Vault and ONNX. Set `KAVACH_INTEGRATION=1` to exercise real services; those live checks remain external and are not reported as passing here.
- Added TLS configuration contract tests for TLS 1.2 minimum and mandatory client certificates when mTLS is requested.
- Added AES-256 key-length validation to `VaultKeyProvider`.
- Fixed MBTiles SQLite connection cleanup.
- Retained the original fake-DOM frontend smoke test only as a fast JavaScript unit smoke test. It is not a browser test and is not treated as visual verification. The separate Playwright script is the real-browser check.
- Added opt-in OpenSky/AISStream clients with fictional local fallback, bundled fictional TLE data with optional SGP4 propagation, and observed civil corridor-entry notifications.
- Added map layer toggles and event feed presentation for orbital and high-altitude telemetry. No ballistic apogee or landing/impact prediction is implemented.

## Remaining external / architectural blockers (not honestly completable from this ZIP alone)

1. **Real browser visual sign-off:** the Playwright script must be run on a machine where Chromium can navigate to the local demo. A human must inspect the generated desktop/mobile screenshots for design correctness. This build has no visual PASS.
2. **NATS, Neo4j, MinIO and Vault live integration:** run the local Compose stack and gated integration suite on a Docker-capable machine. Offline adapter mocks passed, but this build has not started real containers.
3. **ONNX detector:** supply the actual model file, class labels, input/output contract, and target provider/hardware. Set `KAVACH_ONNX_MODEL`; run the gated test and a representative performance/accuracy benchmark. The offline adapter mock is not model validation; no model weights are bundled.
4. **Independent per-service images and entrypoints:** current supported application runtime remains the all-in-one demo (`Dockerfile.demo` / `run_demo.py`); the GIS tile server is independently runnable. Ingestion, fusion, ontology, intelligence, storage and gateway modules remain code packages wired together in one process. See `docs/SERVICE_DEPLOYMENT_BOUNDARY.md`.
5. **Smart-card / enterprise IdP:** requires the selected IdP, tenant/client registration, certificate chain, card middleware/reader, role mapping, and test credentials. The current demo identity store is local username/password/TOTP; it is not a smart-card or enterprise IdP integration.
6. **Agency-approved basemap:** a low-resolution, non-operational GSHHG/GMT-derived reference MBTiles dataset is now bundled at `data/mbtiles/gshhg-global-demo.mbtiles`. It is not agency-approved and is not suitable for navigation or operational decisions. Data provenance and licence copies are in `docs/MAP_DATA_PROVENANCE.md` and `licenses/basemap-data/`.
7. **Sensor thresholds, security review and accreditation:** the bundled thresholds are demo/engineering defaults. Representative sensor data, a signed-off operational concept, threat model, independent penetration/security review, and accrediting authority are required. This repository is not accredited or approved for operational use.

## Local Windows PowerShell verification

From the extracted project root:

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python -m unittest discover -s tests -t . -v
python -m compileall -q .
python run_demo.py --host 127.0.0.1 --port 8080
```

Open `http://127.0.0.1:8080` in a real browser. For automated desktop/mobile screenshots, in another terminal:

```powershell
npm install
npx playwright install chromium
npm run test:browser
```

For real local services, start Docker Desktop first:

```powershell
docker compose -f infrastructure/docker-compose.local.yml up -d
python -m pip install -r requirements-integrations.txt
$env:KAVACH_INTEGRATION = "1"
python -m unittest discover -s tests_integration -t . -v
```

For ONNX validation, also set the path to the model supplied by the project owner:

```powershell
$env:KAVACH_ONNX_MODEL = "C:\models\detector.onnx"
$env:KAVACH_ONNX_PROVIDER = "CPUExecutionProvider"
python -m unittest tests_integration.test_live_services.TestOnnxModel -v
```

The bundled demo MBTiles is `data/mbtiles/gshhg-global-demo.mbtiles`. Run `python run_demo.py` (or `.\scripts\start_demo.ps1` on Windows) to start the app and bundled offline tiles without Docker or external map services. The tile server remains independently runnable; the Compose stack is also available with `docker compose -f infrastructure/docker-compose.local.yml up -d --build`. The bundled data is reference-only and not agency-approved.

All demo credentials, local Compose passwords and the Vault dev token are for disposable development only. Rotate/remove them before any shared environment.
