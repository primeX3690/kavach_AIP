# KAVACH AIP v0.3 — implementation and verification status

See `docs/FINAL_VERIFICATION_AND_BLOCKERS.md` for the authoritative verification table and Windows commands.

## Implemented in this package

- Read-only MBTiles raster tile server with metadata, health endpoint, XYZ-to-TMS row conversion, coordinate bounds checks, and CORS/cache headers.
- Bundled low-resolution global reference MBTiles dataset at `data/mbtiles/gshhg-global-demo.mbtiles` (zoom 0–2), generated from Matplotlib Basemap GSHHG/GMT geography data. This is demo/reference-only, not agency-approved or operational. Provenance and licence copies are in `docs/MAP_DATA_PROVENANCE.md` and `licenses/basemap-data/`.
- GIS Compose build contexts and read-only MBTiles bind mounts corrected in both Compose files; all-in-one demo and GIS tile server included in the local Compose stack.
- Windows PowerShell launcher for the local demo plus independent tile server.
- `run_demo.py` now starts the bundled offline tile server in-process; one command runs the app and basemap without Docker or external map services.
- Frontend tile and metadata endpoints configurable; UI displays dataset name/attribution when the tile service is reachable.
- NATS JetStream adapter, Neo4j/MinIO/Vault adapter improvements, gated integration checks, and TLS contract tests are present in the codebase.
- Playwright desktop/mobile browser harness is present; it is distinct from the legacy fake-DOM smoke test.
- Multi-agency governance proposal covers the three Services and other authorised organisations. It does not add real agency connectors or production tenant isolation.
- Opt-in OpenSky/AISStream connector with explicit offline synthetic fallback; optional orbital TLE propagation with fictional bundled sample data, SGP4 when installed, and Keplerian fallback.
- Added civil high-altitude corridor-entry notifications from observed telemetry and map layers for orbital and high-altitude telemetry tracks. No ballistic landing or impact prediction is implemented.

## Checks actually executed in this environment

- Python suite: **127 passed** (`python -m pytest -q`).
- Five external adapter contracts pass in offline mocked mode; no Docker services or real ONNX model were exercised. `KAVACH_INTEGRATION=1` opts into live-service tests.
- `python -m compileall -q .`: passed.
- Integrated offline app and tile-server startup smoke: passed; app root, tile health/metadata, and bundled tile endpoints returned HTTP 200 on loopback.
- Telemetry, orbital, civil corridor and frontend smoke tests added; run `python -m pytest -q` for the current full result.
- Compose YAML parsed for both local compose files and edge compose; build contexts and MBTiles mounts asserted.
- Bundled MBTiles metadata, tile matrix, XYZ/TMS lookup, PNG decoding and live HTTP `/health` + tile endpoint tests passed.
- Manual local HTTP smoke: demo app returned HTTP 200; tile server `/health`, `/metadata` and `/tiles/0/0/0.png` returned HTTP 200.
- Chromium executable launched, but navigation to local HTTP and local file URLs failed with `ERR_BLOCKED_BY_ADMINISTRATOR`. No browser screenshot or visual PASS is claimed.
- Live integration against NATS, Neo4j, MinIO, Vault and a user-supplied ONNX model was not run; Docker services and model weights were not available.

## Not completed / external blockers

1. Real Chromium desktop/mobile screenshot review and human visual sign-off.
2. Live NATS/Neo4j/MinIO/Vault integration tests on a Docker-capable host.
3. ONNX inference against the actual model, labels, and target hardware/provider.
4. Independent deployable processes and stable APIs for ingestion, fusion, ontology, intelligence, storage and gateway. These modules remain code packages wired inside the all-in-one in-memory-bus demo. Only the GIS tile server is independently runnable. See `docs/SERVICE_DEPLOYMENT_BOUNDARY.md`.
5. Smart-card/enterprise IdP integration; requires a selected IdP, PKI/certificate chain, reader/middleware and test identities.
6. Agency-approved operational basemap data. The included GSHHG/GMT-derived reference map is coarse and not approved for operational use.
7. Representative authorised sensor data, ground-truth accuracy/false-alert validation, threshold tuning, independent security review and accreditation.

All scenario data is synthetic. This is an engineering demonstrator, not an accredited operational system. Development credentials and Vault dev mode are for disposable local testing only.
