# Zero-trust & mTLS policy
1. Istio `PeerAuthentication` STRICT in namespace `kavach`; `AuthorizationPolicy` deny-all + explicit allows per service account.
2. Local root CA created offline, intermediate per cluster, workload certs <= 24 h, rotated by Istio. No private key in git.
3. Application-layer signing (Ed25519) on top of mTLS for anything crossing a trust boundary (edge->HQ, ingestion->fusion): mTLS protects the pipe, signatures protect the message and give non-repudiation.
4. Backends never exposed outside the mesh; only `gateway-service` is reachable by clients, with RBAC+ABAC and MFA for approvals.
5. Neo4j/Timescale/MinIO: TLS on, auth from Vault-sourced Secrets, at-rest encryption via encrypted volumes + `seal()` for blobs.
6. NetworkPolicy default-deny; egress only to in-namespace and DNS. No internet egress anywhere (air gap).
7. All access decisions and approvals go to the hash-chained audit log; auditors verify with `AuditLog.verify`.
