#!/usr/bin/env python3
"""Post-deploy verification gate: after a real onboarding run, check the tenant against the app configs.

Read-only (GET requests only). For every app it checks that the objects the pipeline should have built exist,
exist exactly once, and are wired together:
  source (created by the pipeline) -> correlation rule -> account schema -> accounts -> entitlements
  -> access profiles (one each, holding the wanted entitlements) -> application (the profiles attached)
Apps with `createOnly: true` are checked up to the schema only; AD apps are checked from the access profile on.
Exit code 1 when any check fails, so the workflow goes red instead of a half-built app slipping through.

  python verify.py --apps "onboarding/connectors/*/apps/**/*.yaml" [--wave N] [--apps-csv file.csv]
"""
import argparse
import json
import logging
import os
import sys

from batch import load_apps, select_apps, target_env, with_env
from common import esc, load_defaults
from isc_client import ISCClient, ISCError
from onboarder import is_correlated, is_pipeline_source, list_source_entitlements
from run_log import register_secret
from secrets_store import load_credentials

log = logging.getLogger("verify")


def account_schema(schemas):
    """The account schema, found the way onboarder.apply_schema finds it: some connectors (web services, AD) name it
    'account' but give it the native type 'User', others use 'account' as the native type."""
    by_native = next((s for s in schemas if str(s.get("nativeObjectType") or s.get("name") or "").lower()
                      in ("account", "user")), None)
    by_name = next((s for s in schemas if str(s.get("name") or "").lower() == "account"), None)
    return by_native or by_name or (schemas[0] if len(schemas) == 1 else None)


def expected_cluster(app, defaults):
    """The cluster the app's template names (or the global one), '' when its connector does not run on a cluster."""
    import connectors
    connector = connectors.get(app.get("connectorType"))
    if not defaults or not getattr(connector, "templates_key", ""):
        return ""
    _, tpl = connector.template(defaults, app)
    return (tpl or {}).get("clusterId") or defaults.get("clusterId") or ""


class Verifier:
    def __init__(self, isc, defaults=None):
        self.isc = isc
        self.defaults = defaults

    def named(self, path, name):
        return self.isc.request("GET", path, params={"filters": f'name eq "{esc(name)}"', "limit": 5}, retries=3) or []

    def exactly_one(self, kind, path, name, checks):
        found = self.named(path, name)
        if len(found) == 1:
            checks.append((True, f"{kind} '{name}' exists once"))
            return found[0]
        checks.append((False, f"{kind} '{name}': {len(found)} found, expected exactly 1"))
        return None

    def verify(self, app):
        """Returns {'app', 'ok', 'checks': [(passed, text)], 'facts': {...}}."""
        checks, facts = [], {}
        is_ad = app.get("connectorType") == "ad"
        source = None
        if not is_ad:
            name = app.get("sourceName", app["appName"])
            source = self.exactly_one("source", "/v3/sources", name, checks)
            if source:
                checks.append((is_pipeline_source(source) or bool(app.get("adoptExisting")),
                               "source carries the 'Onboarded via pipeline' marker"))
                want = expected_cluster(app, self.defaults)
                have = (source.get("cluster") or {}).get("id") or ""
                if want:
                    facts["cluster"] = have
                    checks.append((have == want, f"source runs on the template's cluster" if have == want else
                                   f"source runs on cluster '{have or 'none'}', the template names '{want}' "
                                   f"(add syncCluster: true to the app to move it)"))
                self.check_source_config(app, source, checks, facts)
        if not (source and app.get("createOnly")) and (source or is_ad):
            self.check_access(app, source, checks, facts)
        return {"app": app["appName"], "ok": all(p for p, _ in checks), "checks": checks, "facts": facts}

    def check_source_config(self, app, source, checks, facts):
        sid = source["id"]
        corr = self.isc.request("GET", f"/beta/sources/{sid}/correlation-config") or {}
        n_rules = len(corr.get("attributeAssignments") or [])
        facts["correlationRules"] = n_rules
        checks.append((n_rules > 0, f"correlation rule present ({n_rules})"))
        schemas = self.isc.request("GET", f"/v3/sources/{sid}/schemas") or []
        account = account_schema(schemas)
        n_attr = len((account or {}).get("attributes") or [])
        facts["schemaAttributes"] = n_attr
        checks.append((n_attr > 0, f"account schema has attributes ({n_attr})"))
        if app.get("createOnly"):
            checks.append((True, "createOnly: stopped after source, schema and correlation (nothing else expected)"))
            return
        # every source that gets its own data (a feed file, or a connector reading a database/API/host): accounts must exist.
        # Zero correlated accounts is reported in the check text but does not fail: the identities may not carry those IDs.
        accounts = self.isc.get_all("/v3/accounts", params={"filters": f'sourceId eq "{sid}"'})
        correlated = sum(1 for a in accounts if is_correlated(a))
        facts.update(accounts=len(accounts), correlatedAccounts=correlated)
        note = " - none correlated: check the correlation rule" if accounts and not correlated else ""
        checks.append((len(accounts) > 0, f"accounts loaded ({len(accounts)}, {correlated} correlated){note}"))

    def check_access(self, app, source, checks, facts):
        ents = list_source_entitlements(self.isc, source["id"]) if source else []
        if source:
            facts["entitlements"] = len(ents)
        have = {(e.get("value") or "").lower() for e in ents}
        ap_ids = []
        for ap in app.get("accessProfiles") or []:
            found = self.exactly_one("access profile", "/v3/access-profiles", ap["name"], checks)
            if not found:
                continue
            ap_ids.append(found["id"])
            wanted = {str(v).lower() for v in ap.get("entitlementValues") or []}
            if source:
                checks.append((wanted <= have, f"entitlements for '{ap['name']}' exist on the source: {sorted(wanted)}"))
                src = (found.get("source") or {}).get("id")
                checks.append((src == source["id"], f"'{ap['name']}' belongs to the app's source"))
            n_have = len(found.get("entitlements") or [])
            checks.append((n_have >= len(wanted), f"'{ap['name']}' holds {n_have} entitlement(s), expected {len(wanted)}"))
        if app.get("application"):
            application = self.exactly_one("application", "/beta/source-apps/all", app["application"], checks)
            if application:
                attached = {a["id"] for a in self.isc.get_all(f"/beta/source-apps/{application['id']}/access-profiles")}
                missing = [i for i in ap_ids if i not in attached]
                checks.append((not missing, f"application has all {len(ap_ids)} access profile(s) attached"))


def write_report(results, path):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(results, f, indent=2)
    md = os.environ.get("GITHUB_STEP_SUMMARY")
    if md:
        with open(md, "a", encoding="utf-8") as f:
            f.write("## ISC post-deploy verification\n\n| App | Result | Failed checks |\n|---|---|---|\n")
            for r in results:
                bad = "; ".join(t for p, t in r["checks"] if not p) or "-"
                f.write(f"| {r['app']} | {'PASS' if r['ok'] else 'FAIL'} | {bad} |\n")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--apps", default="onboarding/connectors/*/apps/**/*.yaml")
    p.add_argument("--wave", type=int)
    p.add_argument("--apps-csv")
    p.add_argument("--report", default="verification-report.json")
    args = p.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    entries = load_apps(args.apps, args.wave)
    if args.apps_csv:
        entries, errors = select_apps(entries, args.apps_csv)
        if errors:
            print("Selection failed:\n  " + "\n  ".join(errors))
            sys.exit(1)
    env = target_env(os.environ.get("ISC_TARGET"))
    apps = [with_env(a, env) for _, a in entries]
    creds, _ = load_credentials()
    register_secret(creds["ISC_CLIENT_ID"])
    register_secret(creds["ISC_CLIENT_SECRET"])
    isc = ISCClient(creds["ISC_TENANT"], creds["ISC_CLIENT_ID"], creds["ISC_CLIENT_SECRET"],
                    base_url=creds.get("ISC_BASE_URL") or None)
    v = Verifier(isc, load_defaults(os.environ.get("ISC_DEFAULTS", "onboarding/config/defaults.yaml")))
    results = []
    for app in apps:
        try:
            r = v.verify(app)
        except ISCError as e:
            r = {"app": app.get("appName"), "ok": False, "checks": [(False, f"could not check: {str(e)[:300]}")], "facts": {}}
        for passed, text in r["checks"]:
            log.log(logging.INFO if passed else logging.ERROR, "[%s] %s %s", r["app"], "ok  " if passed else "FAIL", text)
        results.append(r)
    write_report(results, args.report)
    bad = [r["app"] for r in results if not r["ok"]]
    log.info("Verification: %d passed, %d failed %s", len(results) - len(bad), len(bad), bad or "")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
