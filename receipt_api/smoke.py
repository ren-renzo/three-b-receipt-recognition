"""Exercise a running local service with an operator-provided receipt image."""
import argparse
import json
import os
from pathlib import Path
from time import monotonic, sleep
from urllib.parse import urlsplit

import httpx


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", type=Path)
    parser.add_argument("--base", default="http://127.0.0.1:8765")
    parser.add_argument("--register", action="store_true", help="Register completed extraction for owner review")
    parser.add_argument("--timeout", type=int, default=260)
    args = parser.parse_args()
    base = urlsplit(args.base)
    if base.scheme != "http" or base.hostname not in {"127.0.0.1", "::1"} or base.username or base.password:
        parser.error("Use a loopback service address")
    token = os.getenv("RECEIPT_API_SMOKE_TOKEN")
    if not token:
        parser.error("Set RECEIPT_API_SMOKE_TOKEN to a recognition credential")
    with httpx.Client(base_url=args.base, headers={"Authorization": f"Bearer {token}"}, timeout=35) as client:
        client.get("/health/ready").raise_for_status()
        with args.image.open("rb") as image:
            response = client.post("/api/v1/receipts/analyze", files={"file": (args.image.name, image)})
        response.raise_for_status()
        job = response.json()
        deadline = monotonic() + args.timeout
        while monotonic() < deadline:
            current = client.get(job["status_url"])
            current.raise_for_status()
            status = current.json()
            if status["status"] == "COMPLETED":
                result = client.get(status["result_url"])
                result.raise_for_status()
                document = result.json()
                receipt = f"/api/v1/receipts/{job['receipt_id']}"
                evidence = client.get(receipt + "/artifacts")
                evidence.raise_for_status()
                registration = None
                if args.register:
                    registration = client.post(receipt + "/reviews/register")
                    registration.raise_for_status()
                    registration = registration.json()
                print(json.dumps({
                    "job_id": job["job_id"], "receipt_id": job["receipt_id"],
                    "status": status["status"], "extraction_outcome": document["extraction_outcome"],
                    "summary": document["summary"], "artifact_count": len(evidence.json()["artifacts"]),
                    "review_registration": registration,
                }, indent=2))
                return
            if status["status"] in {"FAILED", "CANCELLED"}:
                raise SystemExit(json.dumps({"status": status["status"], "error": status["error"]}))
            sleep(2)
    raise SystemExit("Wait limit reached. The persisted job remains available through its status endpoint.")


if __name__ == "__main__":
    main()
