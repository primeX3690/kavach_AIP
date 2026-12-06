# Secure data fusion protocol
- **Envelope**: `{v, node_id, seq, ts, key_id, payload, sig}`; signature over canonical JSON of everything except `sig`.
- **Replay/duplicate**: HQ keeps `(node_id, seq) -> payload hash`. Same hash = idempotent DUPLICATE; different hash = REJECTED_TAMPER (audited).
- **Gaps**: HQ reports missing seqs per node so the edge can retransmit; outbox keeps items until acked.
- **Ordering**: Hybrid Logical Clock (physical ms, counter, node) tolerates drifting edge clocks; per-field LWW.
- **Conflicts**: different nodes, different values, within 5 s window -> higher confidence wins (then HLC), conflict recorded for analyst review. Set fields (`sensors`, `domains`) merge by union. Merge is order-independent (convergence tested).
- **Revocation**: `TrustStore.revoke(key_id)` rejects all later messages from a compromised/captured device.
- **Classification**: every Detection/Track/Entity carries a classification label enforced by ABAC (clearance, compartments, need-to-know unit).
