# edge-ingestion (Phase 2 - contract only)
`receivers/local_drone_receiver.py` (RTSP/UDP) and `receivers/tactical_radio_rf.py` normalise to `Detection`,
sign with the device key and enqueue in `edge_sync.Outbox`; `forwarder.py` = `Outbox.drain(transport.send)` on link-up.
