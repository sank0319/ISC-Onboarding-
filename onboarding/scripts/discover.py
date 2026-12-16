#!/usr/bin/env python3
"""Read-only look at the tenant: find a connector's settings to copy into onboarding/connectors/<type>/template.yaml.

  discover.py connectors [--query sql]       connector types whose name/type/script name contains the text
  discover.py sources    [--query sql]       existing sources whose connector contains the text
  discover.py clusters [--query text]        virtual appliance clusters: id, status and appliances (pick the right clusterId)
  discover.py source --query "Source name" [--template jdbc|api|windows|linux]
                                             one source: connector, cluster, connectorAttributes (secrets
                                             masked), account schema, and a template block for onboarding/connectors/<type>/template.yaml

Only GET requests are made. Values whose key looks like a credential, and anything that looks like a token,
password or key, are masked before printing; review the output before pasting it anywhere.
"""
import argparse
import re
import sys

import yaml

from isc_client import ISCClient, ISCError
from onboarder import list_source_entitlements
from run_log import redact, register_secret
from secrets_store import SecretsError, load_credentials

SECRET_KEY = re.compile(r"pass|secret|token|key|credential|private|cert|auth", re.I)
MASK = "<REDACTED>"
URL_USERINFO = re.compile(r"(://)[^/\s:@]+:[^/\s@]+@")


def mask(value, key=""):
    """Copy of a JSON-like value with credential-looking data masked."""
    if isinstance(value, dict):
        return {k: mask(v, str(k)) for k, v in value.items()}
    if isinstance(value, list):
        return [mask(v, key) for v in value]
    if value in (None, "") or isinstance(value, (bool, int, float)):
        return value
    if SECRET_KEY.search(key) and not NOT_A_SECRET.search(key):
        return MASK
    return URL_USERINFO.sub(r"\1" + MASK + "@", redact(value))


def match(text, *fields):
    needle = (text or "").lower()
    return any(needle in str(f or "").lower() for f in fields)


def listing(isc, paths):
    """get_all on the first path that works (v3, then beta); error from the last one if none do."""
    err = None
    for path in paths:
        try:
            return isc.get_all(path), path
        except ISCError as e:
            err = e
    raise err


def show_connectors(isc, query):
    rows, path = listing(isc, ["/v3/connectors", "/beta/connectors"])
    hits = [c for c in rows if match(query, c.get("name"), c.get("type"), c.get("scriptName"))]
    print(f"{len(hits)} of {len(rows)} connector(s) match '{query}' ({path})")
    if not hits:
        print("  no match: run 'connectors' with an empty query to list every connector type")
    for c in sorted(hits, key=lambda c: str(c.get("scriptName"))):
        print(f"  scriptName={c.get('scriptName')}  name={c.get('name')}  type={c.get('type')}  "
              f"directConnect={c.get('directConnect')}")
    return 0


def show_clusters(isc, query):
    """Every virtual appliance cluster, with how many appliances it has: the clusterId a template should use."""
    rows, path = listing(isc, ["/beta/managed-clusters", "/v3/managed-clusters"])
    hits = [c for c in rows if match(query, c.get("name"), c.get("id"), c.get("type"))]
    print(f"{len(hits)} of {len(rows)} cluster(s) match '{query}' ({path})")
    for c in sorted(hits, key=lambda c: str(c.get("name"))):
        clients = c.get("clientIds") if "clientIds" in c else c.get("clients")
        n = len(clients) if isinstance(clients, list) else c.get("clientCount")
        print(f"  name={c.get('name')}  id={c.get('id')}  status={c.get('status')}  appliances={n}  type={c.get('type')}")
    return 0


def show_sources(isc, query):
    rows = isc.get_all("/v3/sources")
    hits = [s for s in rows if match(query, s.get("connector"), s.get("type"))]
    print(f"{len(hits)} of {len(rows)} source(s) use a connector matching '{query}'")
    if not hits:
        print("  no match: sources are matched on their connector script name, not on their own name. "
              "Run 'connectors' to see the script names")
    for s in hits:
        cluster = (s.get("cluster") or {}).get("name") or (s.get("cluster") or {}).get("id")
        print(f"  name={s.get('name')}  connector={s.get('connector')}  cluster={cluster}  id={s.get('id')}")
    return 0


TEMPLATE_KEYS = {"sqlloader": "sqlLoaderTemplates", "jdbc": "jdbcTemplates", "api": "apiTemplates",
                 "windows": "windowsTemplates", "linux": "linuxTemplates"}
CLUSTER_IN_TEMPLATE = ("jdbc", "api", "windows", "linux")  # these templates carry clusterId and secretEnv


# Fields ISC sets itself on a live source (health, timestamps, display copies). They are not configuration
# and must not be copied into a template: a new source would carry another source's status and cache stamp.
RUNTIME_KEYS = {"cloudCacheUpdate", "since", "status", "healthy", "lockStatus", "deleteStatus", "enableStatus",
                "encrypted", "cloudDisplayName", "cloudExternalId", "cloudExternalID"}
NOT_A_SECRET = re.compile(r"method|type|mode", re.I)  # e.g. authenticationMethod: a choice, not a credential


def secret_env(connector_attrs, kind):
    """{attribute: ENV_NAME} for the credential-looking attributes that have a value (jdbc templates only)."""
    return {k: f"{kind.upper()}_{re.sub('[^A-Za-z0-9]+', '_', str(k)).strip('_').upper()}"
            for k, v in (connector_attrs or {}).items()
            if SECRET_KEY.search(str(k)) and not NOT_A_SECRET.search(str(k)) and v not in (None, "")}


def read_correlation(isc, source_id):
    """[{identityAttr, accountAttr}] from the source's correlation config, or None if it has none or cannot be read."""
    try:
        cfg = isc.request("GET", f"/beta/sources/{source_id}/correlation-config")
    except ISCError:
        return None
    rules = [{"identityAttr": a.get("property"), "accountAttr": a.get("value")}
             for a in (cfg.get("attributeAssignments") or []) if a.get("property") and a.get("value")] \
        if isinstance(cfg, dict) else []
    return rules or None


def template(src, schema, kind="sqlloader", correlation=None):
    """A templates block for a connector template.yaml, built from a working source."""
    attrs = schema.get("attributes") or []
    body = {
        "connector": src.get("connector"),
        "clusterId" if kind in CLUSTER_IN_TEMPLATE else "_": (src.get("cluster") or {}).get("id") or "",
        "connectorAttributes": {k: v for k, v in mask(src.get("connectorAttributes") or {}).items()
                                if k not in RUNTIME_KEYS and not (kind in CLUSTER_IN_TEMPLATE and v == MASK)},
        "schema": {
            "identityAttribute": schema.get("identityAttribute"),
            "displayAttribute": schema.get("displayAttribute"),
            "attributes": [a.get("name") for a in attrs],
            "entitlementColumns": [a.get("name") for a in attrs if a.get("isEntitlement")],
        },
        "correlation": correlation or [{"identityAttr": "uid", "accountAttr": "REPLACE_WITH_ACCOUNT_ATTRIBUTE"}],
    }
    body.pop("_", None)
    if kind in CLUSTER_IN_TEMPLATE:
        body["secretEnv"] = secret_env(src.get("connectorAttributes"), kind)
    out = {TEMPLATE_KEYS[kind]: {"default": body}}
    if kind not in CLUSTER_IN_TEMPLATE:
        out = {"clusterId": (src.get("cluster") or {}).get("id") or "", **out}
    return out


def show_source(isc, name, kind="sqlloader"):
    found = isc.request("GET", "/v3/sources", params={"filters": f'name eq "{name.replace(chr(34), "")}"', "limit": 2})
    if not found:
        print(f"no source named '{name}'")
        return 1
    src = found[0]
    schemas = isc.request("GET", f"/v3/sources/{src['id']}/schemas") or []
    schema = next((s for s in schemas if str(s.get("nativeObjectType") or s.get("name")).lower() in ("account", "user")),
                  schemas[0] if len(schemas) == 1 else {})
    cluster = src.get("cluster") or {}
    correlation = read_correlation(isc, src["id"])
    print(f"Source: {src.get('name')} ({src.get('id')})")
    print(f"connector: {src.get('connector')}   cluster: {cluster.get('id')} ({cluster.get('name')})")
    print(f"account schema: {schema.get('name')}  identity={schema.get('identityAttribute')}  "
          f"display={schema.get('displayAttribute')}  attributes={[a.get('name') for a in schema.get('attributes') or []]}")
    print("correlation: " + (", ".join(f"{r['identityAttr']} -> {r['accountAttr']}" for r in correlation)
                             if correlation else "none found on the source (or not readable)"))
    print("\n--- merge into onboarding/connectors/<type>/template.yaml (masked values must be filled in, secrets never committed) ---")
    print(yaml.safe_dump(template(src, schema, kind, correlation), sort_keys=False, default_flow_style=False).rstrip())
    return 0


def show_entitlements(isc, name):
    """The source's schemas (entitlement links) and every entitlement ISC holds for it: for debugging access profiles."""
    found = isc.request("GET", "/v3/sources", params={"filters": f'name eq "{name.replace(chr(34), "")}"', "limit": 2})
    if not found:
        print(f"no source named '{name}'")
        return 1
    sid = found[0]["id"]
    print(f"Source: {found[0].get('name')} ({sid})")
    for sch in isc.request("GET", f"/v3/sources/{sid}/schemas") or []:
        print(f"schema name={sch.get('name')} nativeObjectType={sch.get('nativeObjectType')} "
              f"identity={sch.get('identityAttribute')} display={sch.get('displayAttribute')}")
        for a in sch.get("attributes") or []:
            if a.get("isEntitlement") or a.get("isGroup") or a.get("schemaObjectType"):
                print(f"  attribute {a.get('name')}: isEntitlement={a.get('isEntitlement')} isGroup={a.get('isGroup')} "
                      f"schemaObjectType={a.get('schemaObjectType')} isMulti={a.get('isMulti')}")
    ents = list_source_entitlements(isc, sid)
    print(f"{len(ents)} entitlement(s):")
    for e in ents:
        print(f"  id={e.get('id')} value={e.get('value')!r} name={e.get('name')!r} attribute={e.get('attribute')!r} "
              f"schema={e.get('schema') or e.get('sourceSchemaObjectType')!r} requestable={e.get('requestable')}")
    return 0


def main(argv=None, isc=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("what", choices=["connectors", "sources", "source", "entitlements", "clusters"])
    p.add_argument("--query", default=None, help="text to look for (default: empty = list everything; required for 'source' and 'entitlements')")
    p.add_argument("--template", choices=sorted(TEMPLATE_KEYS), default="sqlloader",
                   help="which template block for onboarding/connectors/<type>/template.yaml 'source' prints (default: sqlloader)")
    args = p.parse_args(argv)
    if args.what in ("source", "entitlements") and not args.query:
        p.error(f"'{args.what}' needs --query \"<source name>\"")
    query = args.query or ""
    try:
        if isc is None:
            creds, _ = load_credentials()
            for k in ("ISC_CLIENT_ID", "ISC_CLIENT_SECRET"):
                register_secret(creds[k])
            isc = ISCClient(creds["ISC_TENANT"], creds["ISC_CLIENT_ID"], creds["ISC_CLIENT_SECRET"],
                            base_url=creds.get("ISC_BASE_URL"))
        if args.what == "source":
            return show_source(isc, query, args.template)
        if args.what == "entitlements":
            return show_entitlements(isc, query)
        return {"connectors": show_connectors, "sources": show_sources, "clusters": show_clusters}[args.what](isc, query)
    except (SecretsError, ISCError) as e:
        print(f"discover failed: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
