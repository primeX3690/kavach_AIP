# edge-vision-inference (Phase 2 - contract only)
INT8-quantised detector on Jetson/rugged laptop. Emits signed `Detection` (with `object_ref` to the cropped frame) into the local
`edge-sync` Outbox; HQ re-scores with the heavy model. Needs real hardware benchmarks before any latency claim.
