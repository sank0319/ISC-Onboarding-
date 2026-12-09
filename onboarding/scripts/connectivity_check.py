"""Connectivity test: load credentials (Vault or env), get an ISC token, list 5 source names.

Prints only source names. Exit code 1 with a one-line message on SecretsError / ISCError.
"""
import base64
import json
import sys

from isc_client import ISCClient, ISCError
from secrets_store import SecretsError, load_credentials


SAFE_CLAIMS = ("scope", "authorities", "user_level", "org", "pod", "grant_type", "client_id", "exp")


def token_claims(token):
    """The non-secret claims of an ISC access token (rights and tenant), never the token itself."""
    try:
        part = token.split(".")[1]
        data = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
    except (IndexError, ValueError):
        return {}
    return {k: data[k] for k in SAFE_CLAIMS if k in data} | {"claim_names": sorted(data)}


def main():
    try:
        creds, source = load_credentials()
        print(f"Credentials loaded from: {source}")
        isc = ISCClient(creds["ISC_TENANT"], creds["ISC_CLIENT_ID"], creds["ISC_CLIENT_SECRET"],
                        base_url=creds.get("ISC_BASE_URL") or None)
        print(f"Calling {isc.base}")
        sources = isc.request("GET", "/v3/sources", params={"limit": 5}) or []
        claims = token_claims(getattr(isc, "_token", "") or "")
    except SecretsError as e:
        print(f"ERROR (credentials): {e}", file=sys.stderr)
        return 1
    except ISCError as e:
        print(f"ERROR (ISC): {str(e)[:300]}", file=sys.stderr)
        return 1
    print(f"Token claims (rights): {json.dumps(claims)}")
    print(f"Token received; {len(sources)} source(s):")
    for s in sources:
        print(f"  {s.get('name')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
