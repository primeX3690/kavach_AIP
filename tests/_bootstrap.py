import os, sys
ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)
for p in ("shared", "services/ingestion-service/src", "services/fusion-service/src", "services/ontology-engine/src",
          "services/gateway-service/src", "services/intelligence-service/src", "services/storage-service/src", "edge-services/edge-sync/src", "edge-services/edge-ingestion/src", "edge-services/edge-vision-inference/src"):
    sys.path.insert(0, os.path.join(ROOT, p))
