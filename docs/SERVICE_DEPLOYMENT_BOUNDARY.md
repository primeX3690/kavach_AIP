# Service deployment boundary — v0.3 hand-off

## Independently runnable components verified in this package

- `services/gis-tile-server`: independent read-only HTTP process, configured by MBTiles path/host/port; has its own Dockerfile and health/metadata/tile endpoints.
- `run_demo.py` / `Dockerfile.demo`: runnable all-in-one application process containing the in-memory bus and application modules.

## Important architectural boundary

The ingestion, fusion, ontology, intelligence, storage and gateway Python modules are separate code packages, but in the supported demo they are wired together by `kavach_platform.build()` inside one process using `InMemoryBus`. The repository also contains NATS, Neo4j, MinIO, TimescaleDB and Vault adapter/configuration work, but the current demo does not prove that each application module can be independently deployed and communicate over a live broker. Do not describe the current package as a fully split microservice deployment.

The local Compose stack provisions infrastructure dependencies and the demo/tile containers. It is a development environment with disposable credentials only. Live NATS/Neo4j/MinIO/Vault integration tests require Docker and must be run on a Docker-capable host.

## Next engineering step for true service separation

Define versioned event contracts and ownership for each service, move each module to a process entrypoint, configure durable JetStream consumers and acknowledgements, add service-specific readiness/liveness, secrets and TLS/mTLS, then run end-to-end integration and failure-recovery tests against live services. Until those tests pass, per-module independent deployment is not claimed.
