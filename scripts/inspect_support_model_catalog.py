"""Read the configured compatible model catalogue once, without inference."""

from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime
from pathlib import Path

from prepare_support_conflict_index import S6, digest, write


def execute(output):
    import httpx

    from techresearch.config import settings

    output = output.resolve()
    if output.exists() or output.parent != S6.resolve():
        raise ValueError("fresh_direct_s6_output_required")
    current = settings()
    if not current.dashscope_api_key:
        raise ValueError("provider_key_missing")
    output.mkdir(exist_ok=False)
    receipt = {"schema_version": "support-model-catalogue-v1", "method": "GET",
               "inference_calls": 0, "actual_requests": 1, "usage": None,
               "captured_at": datetime.now(UTC).isoformat(), "status": "failed",
               "does_not_prove_inference_access_or_quality": True}
    try:
        with httpx.Client(timeout=30, follow_redirects=False) as client:
            response = client.get(current.model_base_url.rstrip("/") + "/models",
                                  headers={"Authorization": "Bearer " + current.dashscope_api_key})
        receipt["http_status"] = response.status_code
        if response.status_code == 200:
            data = response.json()
            values = data.get("data") if isinstance(data, dict) else None
            if not isinstance(values, list) or any(not isinstance(v, dict) or not isinstance(v.get("id"), str) for v in values):
                raise ValueError("unexpected_catalogue_schema")
            receipt.update(status="catalogue_returned", model_ids=sorted({v["id"] for v in values}))
        else:
            receipt["status"] = "catalogue_unavailable"
    except Exception as exc:
        receipt["error_type"] = type(exc).__name__
    write(output / "catalogue.json", receipt)
    write(output / "manifest.json", {"catalogue.json": digest(output / "catalogue.json")})
    print(json.dumps({"status": receipt["status"], "http_status": receipt.get("http_status"),
                      "model_count": len(receipt.get("model_ids", [])), "inference_calls": 0}))
    return 0 if receipt["status"] == "catalogue_returned" else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if not args.execute:
        print(json.dumps({"status": "dry_run", "actual_requests": 0, "inference_calls": 0}))
        return 0
    if args.output is None:
        parser.error("--execute requires a fresh --output")
    return execute(args.output)


if __name__ == "__main__":
    raise SystemExit(main())
