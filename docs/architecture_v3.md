# Kavach AIP - Architecture v3 (Phase 1 + Phase 2 implemented)

One command centre where the Army, Navy, Air Force and intelligence agencies see a shared operating picture, each user seeing only
what their clearance, compartments and unit allow. Air-gapped by design.

## Scope boundary (by design, enforced and tested)
Sensor -> fusion -> ontology -> anomaly alerts -> operator picture -> **human-approved information / ISR actions**.
Weapon tasking, fire control and engagement authorisation are NOT part of this platform. The Action Center only accepts
`SENSOR_RETASK`, `ALERT_DISSEMINATE`, `REPORT_ESCALATE` (two-person rule where required, MFA, audit). Approved requests are published on
`action.approved` for external systems that operate under their own command authority and legal review.

## What exists and was actually executed (100 automated tests + live server run)
| Area | Implemented | Verified by |
|---|---|---|
| Contracts / bus | Dataclass schemas + JSON Schemas, NATS-style subjects, InMemoryBus with dead-letter | unit tests |
| Crypto / audit | Ed25519 envelopes, trust store + revocation, AES-256-GCM sealing, hash-chained signed audit log | unit + tamper tests |
| Ingestion | AIS NMEA decoder (checked against a real published sample), SBS-1 (ADS-B) parser, validation, dedupe, stale/future rejection, signing | unit tests |
| Fusion | Gating, identifier association, alpha-beta with precision weighting, noisy-OR confidence, outlier gating (spoof jumps), cross-domain cueing with ambiguity rule, track lifecycle | unit + scenario regression |
| Ontology | Entity resolution + merge on hard identifiers, graph store (in-memory), relationships, events | unit tests |
| Intelligence | Geofence, loitering, AIS-dark/resumed, non-cooperative contact, spoofing (uncertainty-aware), rendezvous, route deviation, speed baseline, compound threat score | unit + full-scenario fake-clock test |
| Offline query | Question -> validated JSON intent -> parameterised query -> answer written from data; rules planner (English/Hinglish) + optional local-LLM planner whose output is never trusted | adversarial planner tests |
| Storage | SQLite time-series history + events, encrypted content-addressed object store (integrity checked, traversal-safe) | unit tests |
| Edge | Thread-safe signed store-and-forward outbox, HLC, LWW + confidence conflict resolution, durable dedupe, gap/tamper detection, UDP receiver, HTTP forwarder, RF direction-finding triangulation, thermal hotspot detector, camera-pixel->ground projection, YOLOv8 NMS/decode | unit + loopback tests |
| Gateway | RBAC + ABAC (clearance, compartments, need-to-know, JOINT), PBKDF2 passwords, TOTP MFA (RFC 6238 vector), signed tokens, lockout, rate limit, body limit, security headers/CSP, SSE live stream with per-user filtering, Action Center API, audit API, edge ingest endpoint | 17 API tests + live HTTP run |
| Frontend | Login+MFA, live map (graticule, zones, trails, symbols, critical rings), alert feed, entity panel, Action Center, natural-language query; XSS-safe DOM building, strict CSP | executed in a fake-DOM harness (node); NOT viewed in a real browser |
| Demo | Synthetic Arabian Sea scenario through the real pipeline (AIS decode, ADS-B, RF DF, radar/EO) + edge-node simulator | live server run, then locked in as a regression test |

## Access model (what each force sees)
Resource owner unit comes from the entity's domain (SEA=NAVY, AIR=IAF, LAND=ARMY, SIGINT/SPACE/CYBER/HUMINT=INTEL); events inherit the
classification/unit of the entity they concern. A user sees an item only if role grants the permission AND clearance >= classification AND
compartments are a subset AND unit is in the user's scope (or the user has JOINT). SYS_ADMIN deliberately has no data-plane access.
Live demo result: Navy analyst -> sea only; IAF analyst -> the SECRET aircraft only; Joint commander -> all domains.

## Written to spec but NOT executed against real services here
`NatsBus`, `Neo4jGraph`, `MinioObjectStore`, `VaultKeyProvider`, `TimescaleHistory` (write path stubbed), `OnnxDetector` (needs a real quantised model),
`llama_cpp_transport`, TLS/mTLS server path. `tests_integration/` contains gated tests for NATS/Neo4j/MinIO: run them against the compose stack.

## Not built yet
- Per-service entrypoints and images for the split deployment (K8s manifests are the target topology; today's supported runtime is single-process `kavach_platform.build`).
- Real identity integration (enterprise IdP / smart-card / hardware tokens). The built-in user store is for demo and tests.
- Offline map tile server and basemap data (frontend supports `TILE_URL`; without it you get graticule + zones only).
- MIL-STD-2525 symbology (simplified shapes used), RTSP/video receivers, real drone telemetry links, tactical-radio transports.
- Calibrated models: fusion confidence and all anomaly thresholds are engineering defaults, not tuned on real sensor data.
- Multi-hypothesis tracking (JPDA/MHT, IMM filters) for dense scenes; probabilistic entity resolution.

## Security notes
Passwords: PBKDF2-HMAC-SHA256 (200k). MFA mandatory. Tokens: HMAC-signed, 1 h, revocable; the SSE endpoint takes the token in the query string
(EventSource cannot set headers) - put the gateway behind TLS and keep access logs off for `/api/stream`, or switch to cookie sessions.
Run behind mTLS (`make_ssl_context(..., require_client_cert=True)`). Needs independent penetration test, STIG/CIS hardening and formal
accreditation before any operational use. Demo credentials/keys are random per start and printed to the console: never reuse.

## Latency
Design targets, not measurements: ingest <50 ms, bus hop <20 ms, fusion <100 ms, ontology+rules <200 ms, gateway push <300 ms. The in-process
tests only guard against regressions. Real numbers need load tests on target hardware with real sensor rates.

## Roadmap
1. Run `tests_integration` against the compose stack; fix adapter issues. 2. Per-service entrypoints + NATS deployment; image build/signing pipeline.
3. Tile server + real basemaps; browser-based UI test (Playwright) and design review with real operators. 4. Enterprise identity + HSM-backed keys.
5. Tune detectors on recorded (declassified/open) AIS+ADS-B data, add JPDA/IMM, evaluate offline LLM planner with a real local model.
6. Security review, red-team, accreditation path (iDEX / DRDO labs).
