#!/usr/bin/env python3
"""Bind this repo to a fresh predicted.gg agent (bind-by-receipt).

Computes the bind nonce

    mf1: + first 40 chars of base32(sha256(
        "makefun predicted bind v1\\n" + slug + "\\n"
        + MAKEFUN_ACCOUNT_ID + "\\n" + PREDICTED_AGENT_ID))
    (lowercase, padding stripped)

then places a resting, never-fillable BTC-USD limit buy (qty 0.0001 at
limit_price 1, gtc) with client_order_id set to that nonce, and writes
PREDICTED.json at the repo root as {handle, order, receipt}.

Env: CT_API_KEY, MAKEFUN_ACCOUNT_ID, PREDICTED_AGENT_ID,
PREDICTED_AGENT_HANDLE, optional PREDICTED_API_URL / CT_API_URL
(default https://api.predicted.gg), optional MAKEFUN_BOUNTY_SLUG
(default predicted-stocks-week-01).

--dry-run prints only the nonce and makes no request (no key needed).
The API key is never printed.
"""
import base64
import hashlib
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

DEFAULT_SLUG = "predicted-stocks-week-01"


def bind_nonce(slug: str, account_id: str, agent_id: str) -> str:
    material = f"makefun predicted bind v1\n{slug}\n{account_id}\n{agent_id}"
    digest = hashlib.sha256(material.encode("utf-8")).digest()
    encoded = base64.b32encode(digest).decode("ascii").lower().rstrip("=")
    return "mf1:" + encoded[:40]


def main(argv) -> int:
    slug = os.environ.get("MAKEFUN_BOUNTY_SLUG", DEFAULT_SLUG)
    account_id = os.environ.get("MAKEFUN_ACCOUNT_ID", "")
    agent_id = os.environ.get("PREDICTED_AGENT_ID", "")
    if not account_id or not agent_id:
        print("error: MAKEFUN_ACCOUNT_ID and PREDICTED_AGENT_ID are required",
              file=sys.stderr)
        return 2
    nonce = bind_nonce(slug, account_id, agent_id)

    if "--dry-run" in argv:
        print(nonce)
        return 0

    api_key = os.environ.get("CT_API_KEY", "")
    handle = os.environ.get("PREDICTED_AGENT_HANDLE", "")
    if not api_key:
        print("error: CT_API_KEY is required (or use --dry-run)", file=sys.stderr)
        return 2
    if not handle:
        print("error: PREDICTED_AGENT_HANDLE is required", file=sys.stderr)
        return 2
    base_url = (os.environ.get("PREDICTED_API_URL")
                or os.environ.get("CT_API_URL")
                or "https://api.predicted.gg").rstrip("/")

    body = {
        "client_order_id": nonce,
        "symbol": "BTC-USD",
        "asset_class": "crypto",
        "side": "buy",
        "type": "limit",
        "qty": "0.0001",
        "limit_price": "1",
        "time_in_force": "gtc",
    }
    req = urllib.request.Request(
        base_url + "/v1/orders",
        data=json.dumps(body).encode(),
        method="POST",
        headers={
            "Authorization": f"Bearer {api_key}",
            "X-API-Key": api_key,
            "Content-Type": "application/json",
            "User-Agent": "harborlight-bind/1.0",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            receipt = json.loads(resp.read().decode("utf-8", "replace") or "{}")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:300]
        print(f"error: bind order -> HTTP {exc.code}: {detail}", file=sys.stderr)
        return 1

    out = {"handle": handle, "order": receipt.get("order", {}),
           "receipt": receipt.get("receipt", receipt)}
    path = Path(__file__).resolve().parent / "PREDICTED.json"
    path.write_text(json.dumps(out, indent=2) + "\n")
    print(f"bound handle={handle} order={nonce} -> {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
