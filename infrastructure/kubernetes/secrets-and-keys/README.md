# Secrets & key management
- Vault (StatefulSet) with Raft storage, TLS, auto-unseal via HSM/PKCS#11 on the air-gapped site (Shamir for bootstrap only).
- One Vault policy per service (least privilege), e.g. `vault-policy-fusion.hcl`; services authenticate with the K8s auth method.
- Edge device signing keys: generated on-device (Ed25519), public key enrolled into HQ `TrustStore`; revoke on loss/capture.
- Rotation: 90 days service keys, 30 days at-rest data keys; old key IDs stay verify-only until data is re-sealed.
- NEVER commit secrets; compose/K8s files reference Secrets by name only (dev passwords in compose are dev-only).
