# KAVACH AIP — Multi-agency scope and governance (proposal)

## Intended institutional scope

KAVACH AIP is proposed as a modular, air-gapped information-fusion and situational-awareness demonstrator for authorised users across:

- Indian Army, Indian Navy and Indian Air Force;
- authorised central intelligence and internal-security organisations (for example, IB and RAW);
- other legally authorised national-security, emergency-management and investigative organisations, subject to their own mandates and approvals.

This is a statement of intended design scope only. It does **not** mean that any named organisation has evaluated, endorsed, connected to, or authorised this software.

## Safe design principles

1. **Separate organisational workspaces:** each organisation is represented as a distinct tenant/workspace in any future multi-tenant implementation.
2. **Deny by default:** access requires an explicit role, purpose, classification/clearance and resource-level policy decision.
3. **Need-to-know:** cross-organisation visibility is not implied by membership in a joint environment. It must be explicitly granted for a defined information product and time window.
4. **Data minimisation:** expose only the fields needed for the approved workflow; avoid unrestricted bulk search or bulk export.
5. **Auditable sharing:** record the requesting identity, owning workspace, receiving workspace, purpose, approval, fields released and expiry.
6. **Human review:** alerts and fused records are decision-support outputs, not verified facts. Preserve source provenance and uncertainty.
7. **No autonomous enforcement:** the demonstrator must not initiate force, weapon tasking, interception, detention, or other coercive action.
8. **Offline-first:** map and reference data must be lawfully obtained, licence-checked, versioned and integrity-checked before import.

## Data and integration boundaries

The current package remains a synthetic-data engineering demonstrator. The existing force/unit and classification controls are not evidence of a production-grade agency-tenant boundary. Before any real multi-organisation use, a separately reviewed design must specify tenant isolation in storage, caches, search indexes, event streams, logs, backups, exports, keys and administrator access.

No real IB, RAW, military, law-enforcement, classified, personal, or live sensor feed is included or connected. No connector to a government network is provided by this document. Any future interface must be developed and assessed by the authorised data owner and the receiving organisation under a formally approved data-sharing agreement and security accreditation process.

## Validation plan that can be run without operational data

- Create synthetic organisations and synthetic identities only.
- Test that a user in one workspace cannot read another workspace's records, events, history, streams, attachments, audit details or exports by changing identifiers or query parameters.
- Test explicit, time-limited, field-limited sharing grants and verify revocation/expiry.
- Test that administrators cannot silently bypass data-plane restrictions.
- Verify audit-chain integrity and ensure logs do not contain passwords, MFA secrets, tokens or sensitive payloads.
- Test offline map import with an approved sample MBTiles file and verify attribution, coverage, metadata and file hash.
- Test sensor parsers with synthetic malformed, stale, duplicate, out-of-range and timestamp-inconsistent records. These tests validate software handling only; they do not validate sensor accuracy.

## Evidence required before operational claims

| Area | Evidence required | Current status |
|---|---|---|
| Offline map | Approved/licensed MBTiles file, attribution, coverage and integrity record | Pipeline exists; dataset not supplied |
| Browser UI | Chromium desktop/mobile run and human screenshot review | Harness exists; visual sign-off not run |
| Service deployment | Independently deployable services, stable APIs, secrets/PKI, monitoring, recovery and load tests | Current supported app runtime is all-in-one demo |
| Three-service integration | Authorised interface specifications, test endpoints, data-owner approval and joint acceptance tests | Not integrated |
| Other agency integration | Separate approvals, tenant/security architecture and data-sharing agreements for each organisation | Not integrated |
| Real sensor validation | Representative authorised sensor data, ground truth, calibration and accuracy/false-alert evaluation | Synthetic/demo inputs only |
| Security accreditation | Threat model, independent assessment, remediation evidence and accrediting authority decision | Not accredited |

## Permitted presentation wording

“KAVACH AIP is an indigenous, software-based engineering demonstrator exploring modular multi-source information fusion, offline situational awareness, anomaly flagging, resilient data handling and auditable information-sharing. Its proposed scope includes the three Services and other authorised national-security organisations. The current build uses synthetic data and is not connected to government networks, live sensors or classified systems. We seek technical evaluation and guidance on requirements, interoperability and an appropriately controlled validation pathway.”
