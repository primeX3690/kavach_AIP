# intelligence-service (Phase 2 - contract only)
Consumes `fusion.track.updated` / `ontology.event`, publishes `intelligence.*` annotations.
- `models/anomaly_detector.py` - AIS-dark / route-deviation / loitering rules + statistical baselines (build first, no GPU needed)
- `aip/tactical_llm.py` - offline LLM (llama.cpp / vLLM, weights loaded from air-gapped registry). **Read-only over the ontology**:
  natural-language query -> parameterised graph query (never free-form Cypher), every prompt/response written to the audit log.
- `models/object_detection.py` - HQ-grade vision model reading frames from MinIO (`object_ref`).
Output contract: annotations with `confidence`, `model_version`, `explanation`; low-confidence output must never auto-trigger actions.
