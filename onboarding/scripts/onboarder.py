"""Onboarder: the ISC operations shared by all connectors (lookups, sources, schemas, access profiles,
applications, governance groups) and the per-app runner that dispatches to the connector registry."""
import json
import logging
import os
import time

import connectors
from common import chunks, esc, text_or
from isc_client import ISCError
from run_log import RunLog
from uploader import upload_with_utility

log = logging.getLogger("onboard")

# Every source the pipeline creates carries this text in its description. A source without it was made by
# someone else (for example the client), so the pipeline refuses to upload to it or change it.
PIPELINE_MARKER = "Onboarded via pipeline"


def is_pipeline_source(source):
    return PIPELINE_MARKER in (source.get("description") or "")


# Non-AD requirement: Level 1 Manager, Level 2 Source Owner
NON_AD_APPROVALS = [
    {"approverType": "MANAGER", "approverId": None},
    {"approverType": "SOURCE_OWNER", "approverId": None},
]



def is_correlated(account):
    """ISC's own 'uncorrelated' flag when the account carries one (uncorrelated accounts can still have an identityId on
    iampru-dev), otherwise whether it has an identityId."""
    if "uncorrelated" in account:
        return not account["uncorrelated"]
    return bool(account.get("identityId"))


def aggregation_hint(text):
    """What to check when an aggregation stalls or fails, added to the error so the log explains itself."""
    t = str(text).lower()
    if any(k in t for k in ("not be sending responses", "timeout", "timed out", "no response", "client")):
        return (" | Check, in order: the cluster has an active virtual appliance; the appliance can reach the "
                "database host and port (firewall); the JDBC driver jar is uploaded on the source (Connector files); "
                "the credentials are right")
    return ""


def list_source_entitlements(isc, source_id):
    """Entitlements of one source. /beta/entitlements is tried first; if the tenant answers 404, /v2025/entitlements."""
    params = {"filters": f'source.id eq "{source_id}"'}
    try:
        return isc.get_all("/beta/entitlements", params=params)
    except ISCError as e:
        if "-> 404" not in str(e):
            raise
        return isc.get_all("/v2025/entitlements", params=params)

class AmbiguousName(ISCError):
    """Several objects share one name: the run stops rather than guess which one is meant."""


class Onboarder:
    def __init__(self, isc, defaults, runlog=None):
        self.isc = isc
        self.d = defaults
        self.runlog = runlog or RunLog(None)  # disabled when not given
        self._identity, self._approver, self._ents = {}, {}, {}

    # ----- run log
    def rec(self, event, message, level="INFO", **fields):
        self.runlog.event(event, level, message=message, **fields)

    def note(self, event, msg, *args, level=logging.INFO, **fields):
        """Console log line plus the same text as a run-log event."""
        log.log(level, msg, *args)
        self.rec(event, (msg % args).strip(), logging.getLevelName(level), **fields)

    # ----- lookups
    def find_one(self, path, name, retries=10):
        res = self.isc.request("GET", path, params={"filters": f'name eq "{esc(name)}"', "limit": 2},
                               retries=retries)
        if res and len(res) > 1:
            # never guess which of several same-named objects to reuse or write to
            raise AmbiguousName(f"More than one object is named '{name}' ({path}): refusing to pick one. "
                           f"Remove or rename the duplicate in ISC first")
        return res[0] if res else None

    def verify_unique(self, app, source, result):
        """After a real run: each object the app owns must exist exactly once. Anything else marks the app
        'partial' and names the object, so a duplicate is never silent."""
        if self.isc.dry_run or source.get("_dry"):
            return
        checks = [("source", "/v3/sources", source["name"])]
        if app.get("application"):
            checks.append(("application", "/beta/source-apps/all", app["application"]))
        checks += [("access profile", "/v3/access-profiles", ap["name"]) for ap in app.get("accessProfiles") or []]
        dups = []
        for kind, path, name in checks:
            try:
                n = len(self.isc.request("GET", path, params={"filters": f'name eq "{esc(name)}"', "limit": 5},
                                         retries=3) or [])
            except ISCError as e:
                self.note("uniqueness_check_skipped", "  could not check for duplicate %s '%s': %s", kind, name,
                          str(e)[:120], level=logging.WARNING, step="verify")
                continue
            if n > 1:
                dups.append(f"{n} x {kind} '{name}'")
        if dups:
            self.note("duplicates_found", "  DUPLICATES in ISC: %s", "; ".join(dups), level=logging.ERROR,
                      step="verify")
            result.update(status="partial", duplicateError="; ".join(dups)[:500])
        else:
            self.rec("uniqueness_verified", "no duplicate source, application or access profile",
                     step="verify")

    def created(self, res, what):
        """Result of a create call. None is only legitimate when dry-run swallowed the write."""
        if res is None and self.isc.dry_run:
            return None
        if not isinstance(res, dict) or not res.get("id"):
            raise ISCError(f"{what}: unexpected response {str(res)[:200]}")
        return res

    def identity_ref(self, key):
        if key not in self._identity:
            field = "email" if "@" in key else "alias"
            res = self.isc.request("GET", "/v3/public-identities",
                                   params={"filters": f'{field} eq "{esc(key)}"', "limit": 2}) or []
            if len(res) != 1:
                raise ISCError(f"Owner '{key}' resolved to {len(res)} identities (expected 1)")
            self._identity[key] = {"type": "IDENTITY", "id": res[0]["id"], "name": res[0].get("name")}
        return self._identity[key]

    def approver_identity_id(self, email):
        """Exact lookup by email. Returns None when 0 or >1 identities match."""
        if email not in self._approver:
            res = self.isc.request("GET", "/v3/public-identities",
                                   params={"filters": f'email eq "{esc(email)}"', "limit": 2}) or []
            self._approver[email] = res[0]["id"] if len(res) == 1 else None
            if len(res) > 1:
                self.note("approver_ambiguous", "  approver %s matches %d identities", email, len(res),
                          level=logging.WARNING, step="approvers")
        return self._approver[email]

    def ensure_governance_group(self, name, owner, member_ids, sync_remove=False):
        """Create (or reuse) a governance group named after the access profile and sync members."""
        gg = self.find_one("/beta/workgroups", name)
        state = "existing"
        if not gg:
            gg = self.created(self.isc.request("POST", "/beta/workgroups", write=True, json_body={
                "name": name,
                "description": f"Level 2 approvers for access profile '{name}' (managed by onboarding pipeline)",
                "owner": {"type": "IDENTITY", "id": owner["id"]}}), f"create governance group '{name}'")
            state = "created"
            if gg is None:  # dry-run
                self.note("governance_group_created", "  [DRY-RUN] governance group '%s' with %d member(s)",
                          name, len(member_ids), step="governance_group")
                return f"DRYRUN-GG-{name}", state
        gg_id = gg["id"]
        current = set()
        if state == "existing":
            current = {m["id"] for m in self.isc.get_all(f"/beta/workgroups/{gg_id}/members")}
        to_add = [i for i in member_ids if i not in current]
        to_remove = [i for i in current if i not in set(member_ids)] if sync_remove else []
        # VERIFY in sandbox: bulk-add / bulk-delete body is a list of identity references
        if to_add:
            self.isc.request("POST", f"/beta/workgroups/{gg_id}/members/bulk-add", write=True,
                             json_body=[{"type": "IDENTITY", "id": i} for i in to_add])
        if to_remove:
            self.isc.request("POST", f"/beta/workgroups/{gg_id}/members/bulk-delete", write=True,
                             json_body=[{"type": "IDENTITY", "id": i} for i in to_remove])
        self.note("governance_group_" + ("created" if state == "created" else "reused"),
                  "  governance group '%s' [%s]: +%d / -%d member(s)", name, state, len(to_add),
                  len(to_remove), step="governance_group", added=len(to_add), removed=len(to_remove))
        return gg_id, state

    def source_entitlements(self, source_id, refresh=False):
        if refresh or source_id not in self._ents:
            self._ents[source_id] = list_source_entitlements(self.isc, source_id)
        return self._ents[source_id]

    def wait_task(self, task_id):
        if not task_id:
            return
        timeout = time.time() + 60 * int(self.d.get("aggregationTimeoutMinutes", 30))
        while time.time() < timeout:
            st = self.isc.request("GET", f"/beta/task-status/{task_id}") or {}
            if st.get("completed"):
                status = st.get("completionStatus")
                self.note("aggregation_done", "  aggregation task %s finished: %s", task_id, status,
                          step="aggregate", task_status=status)
                detail = json.dumps(st.get("messages"))[:500] if st.get("messages") else ""
                if status != "SUCCESS" and detail:
                    self.note("aggregation_detail", "  aggregation messages: %s", detail,
                              level=logging.WARNING, step="aggregate")
                if status in ("ERROR", "TERMINATED", "TEMP_ERROR"):
                    raise ISCError(f"Aggregation failed: {detail}{aggregation_hint(detail)}")
                if status == "WARNING":
                    self.note("aggregation_hint", "  aggregation warning:%s", aggregation_hint(detail) or " see the source's Aggregation tab",
                              level=logging.WARNING, step="aggregate")
                return
            time.sleep(15)
        raise ISCError(f"Aggregation task {task_id} timed out{aggregation_hint('timeout')}")

    # ----- preflight and after-the-fact checks (shared by every connector that reads from a source)
    def check_cluster(self, cluster_id):
        """Stop before creating a source on a virtual appliance cluster that has no appliance at all.
        Only an explicit empty client list blocks: an unreadable cluster, or a status other than NORMAL, only warns."""
        try:
            cl = self.isc.request("GET", f"/beta/managed-clusters/{cluster_id}", retries=2)
        except ISCError as e:
            self.note("cluster_unreadable", "  cluster %s could not be read (%s): cluster check skipped", cluster_id,
                      str(e)[:150], level=logging.WARNING, step="preflight")
            return
        if not isinstance(cl, dict):
            self.note("cluster_unreadable", "  cluster %s returned nothing readable: cluster check skipped", cluster_id,
                      level=logging.WARNING, step="preflight")
            return
        name = cl.get("name") or cluster_id
        clients = cl.get("clientIds") if "clientIds" in cl else cl.get("clients")
        if (isinstance(clients, list) and not clients) or cl.get("clientCount") == 0:
            raise ISCError(f"Cluster '{name}' ({cluster_id}) has no virtual appliance, so nothing can run this source's "
                           f"jobs. Use a cluster that has an active appliance (see the cluster of an existing working "
                           f"source: discover.py source --query \"<that source>\") or ask the client to add one")
        status = str(cl.get("status") or "").upper()
        if status and status != "NORMAL":
            self.note("cluster_status", "  cluster '%s' reports status %s: check its virtual appliances if the aggregation stalls",
                      name, status, level=logging.WARNING, step="preflight")
        else:
            self.note("cluster_ok", "  cluster '%s' has virtual appliance(s)", name, step="preflight")

    def move_to_cluster(self, source, cluster_id):
        """Move a source the pipeline created onto `cluster_id` (the cluster its template names). Returns True if moved.
        Never touches a source the pipeline did not create. Not yet confirmed on the tenant: a refusal by ISC fails the app."""
        current = (source.get("cluster") or {}).get("id")
        if current == cluster_id:
            self.note("cluster_in_sync", "  source '%s' already runs on the template's cluster", source.get("name"),
                      step="cluster")
            return False
        if not is_pipeline_source(source):
            raise ISCError(f"Source '{source.get('name')}' was not created by this pipeline: refusing to move it to "
                           f"another cluster")
        self.isc.patch(f"/v3/sources/{source['id']}",
                       [{"op": "replace", "path": "/cluster", "value": {"type": "CLUSTER", "id": cluster_id}}])
        self.note("cluster_moved", "  source '%s' moved from cluster %s to %s", source.get("name"), current or "none",
                  cluster_id, step="cluster", source_id=source["id"])
        return True

    def test_connection(self, source_id):
        """Ask ISC to test the source's connection before a long aggregation. Only an explicit failure blocks:
        if the call itself is unavailable or answers in an unexpected shape, the run goes on."""
        try:
            res = self.isc.request("POST", f"/beta/sources/{source_id}/connector/test-configuration")
        except ISCError as e:
            self.note("connection_test_unavailable", "  connection test could not be run (%s): continuing", str(e)[:150],
                      level=logging.WARNING, step="preflight")
            return
        res = res if isinstance(res, dict) else {}
        failed = str(res.get("status") or "").upper() in ("FAILURE", "FAILED", "ERROR") or res.get("success") is False
        if failed:
            detail = json.dumps(res.get("errors") or res.get("message") or res)[:400]
            raise ISCError(f"Connection test failed: {detail}{aggregation_hint(detail)}")
        self.note("connection_ok", "  connection test passed", step="preflight")

    def account_stats(self, source_id, cap=2000):
        """(accounts, correlated, capped): counted from the first `cap` accounts only."""
        n = corr = offset = 0
        while n < cap:
            page = self.isc.request("GET", "/v3/accounts", params={"filters": f'sourceId eq "{source_id}"',
                                                                   "limit": 250, "offset": offset}) or []
            n += len(page)
            corr += sum(1 for a in page if is_correlated(a))
            if len(page) < 250:
                return n, corr, False
            offset += 250
        return n, corr, True

    def report_accounts(self, source_id, result):
        """Say how many accounts the aggregation loaded and how many were correlated; warn on zero (never fails the run)."""
        if self.isc.dry_run or str(source_id).startswith("DRYRUN"):
            return
        try:
            n, corr, capped = self.account_stats(source_id)
        except ISCError as e:
            self.note("accounts_unreadable", "  accounts could not be counted: %s", str(e)[:150],
                      level=logging.WARNING, step="accounts")
            return
        plus = "+" if capped else ""
        result.update(accounts=n, correlatedAccounts=corr)
        self.note("accounts_loaded", "  %d%s account(s) loaded, %d%s correlated to an identity", n, plus, corr, plus,
                  step="accounts", accounts=n, correlated=corr)
        if n == 0:
            self.warn(result, "no accounts after aggregation: check the source's query/feed and its Aggregation tab")
        elif corr == 0:
            self.warn(result, "no account is correlated to an identity: the correlation rule compares an identity "
                              "attribute with an account attribute, and none of the values match. Find which identity "
                              "attribute holds these accounts' IDs and change the rule (then run once with reapplyConfig: true)")

    def warn(self, result, text):
        self.note("warning", "  WARNING: %s", text, level=logging.WARNING, step="check")
        result.setdefault("warnings", []).append(text)

    # ----- source build steps
    def ensure_source(self, app, connector, connector_attrs, cluster_id=None):
        name = app.get("sourceName", app["appName"])
        owner = self.identity_ref(app["owner"])  # fail before touching anything
        existing = self.find_one("/v3/sources", name)
        if existing:
            if existing.get("connector") not in (None, connector):
                raise ISCError(f"Source '{name}' already exists with connector '{existing.get('connector')}' "
                               f"(expected '{connector}')")
            if not is_pipeline_source(existing) and not app.get("adoptExisting"):
                raise ISCError(f"Source '{name}' already exists but was not created by this pipeline: refusing to "
                               f"upload to it or change it. Choose a different appName/sourceName, or set "
                               f"adoptExisting: true on the app only if you really mean to take it over")
            self.note("source_reused", "  source '%s' exists (%s) - reusing", name, existing["id"],
                      step="source", name=name, id=existing["id"])
            return existing, False
        body = {
            "name": name,
            "description": self.source_description(app),
            "owner": owner,
            "connector": connector,
            "connectorAttributes": connector_attrs or {},
            "deleteThreshold": self.d.get("deleteThreshold", 10),
            "authoritative": False,
        }
        if cluster_id:
            body["cluster"] = {"type": "CLUSTER", "id": cluster_id}
        res = self.created(self.isc.request("POST", "/v3/sources", json_body=body, write=True),
                           f"create source '{name}'")
        if res is None:
            self.rec("source_created", f"would create source '{name}'", step="source", name=name)
            return {"id": f"DRYRUN-{name}", "name": name, "_dry": True}, True
        self.note("source_created", "  created source '%s' (%s)", name, res["id"],
                  step="source", name=name, id=res["id"])
        return res, True

    @staticmethod
    def source_description(app):
        """The app's own description (or a default) - always carrying the pipeline marker."""
        desc = text_or(app.get("description"), f"{PIPELINE_MARKER}: {app['appName']}")
        return desc if PIPELINE_MARKER in desc else f"{desc} ({PIPELINE_MARKER})"

    def apply_schema(self, source_id, sch, columns, ent_schema=None):
        schemas = self.isc.request("GET", f"/v3/sources/{source_id}/schemas") or []
        log.info("  schemas on source: %s", [(s.get("name"), s.get("nativeObjectType")) for s in schemas])
        acct = next((s for s in schemas if (s.get("nativeObjectType") or s.get("name", "")).lower() in ("account", "user")), None)
        if not acct and len(schemas) == 1:
            acct = schemas[0]
        if not acct:
            raise ISCError(f"Account schema not found on source (found: {[s.get('name') for s in schemas]})")
        ent_cols = set(sch.get("entitlementColumns") or [])
        multi = set(sch.get("multiValued", list(ent_cols)))
        needed = {sch["identityAttribute"], sch["displayAttribute"]} | ent_cols
        missing = needed - set(columns)
        if missing:
            raise ISCError(f"Schema columns not present in attributes/header: {sorted(missing)}")
        acct["attributes"] = [{
            "name": c, "type": "STRING", "description": "",
            "isMulti": c in multi, "isEntitlement": c in ent_cols, "isGroup": False,
            # entitlement column backed by a separate group schema: link it (this is what merges the entitlement
            # file's names onto the account entitlements instead of creating duplicates)
            **({"schema": {"type": "CONNECTOR_SCHEMA", "id": ent_schema["id"], "name": ent_schema["name"]}}
               if ent_schema and c in ent_cols else {}),
        } for c in columns]
        if ent_schema:
            for a in acct["attributes"]:
                if a["isEntitlement"]:
                    a["isGroup"] = True
        acct["identityAttribute"] = sch["identityAttribute"]
        acct["displayAttribute"] = sch["displayAttribute"]
        self.isc.request("PUT", f"/v3/sources/{source_id}/schemas/{acct['id']}", json_body=acct, write=True)
        self.note("schema_applied", "  schema applied (%d attributes, entitlements: %s)",
                  len(columns), sorted(ent_cols), step="schema", source_id=source_id)

    def keep_default_schema(self, source_id, correlation):
        """Connectors that ship their own account schema (Windows, Linux): leave it alone and only check that every
        attribute the correlation rules use really exists on it. Rewriting it is refused by ISC because the built-in
        correlation config references its attributes."""
        schemas = self.isc.request("GET", f"/v3/sources/{source_id}/schemas") or []
        acct = next((s for s in schemas if str(s.get("nativeObjectType") or s.get("name") or "").lower()
                     in ("account", "user")), None)
        if not acct and len(schemas) == 1:
            acct = schemas[0]
        if not acct:
            raise ISCError(f"Account schema not found on source (found: {[s.get('name') for s in schemas]})")
        names = [a.get("name") for a in acct.get("attributes") or []]
        missing = [r["accountAttr"] for r in correlation if r["accountAttr"] not in names]
        if missing:
            raise ISCError(f"Correlation attribute(s) {missing} are not on the connector's own account schema. "
                           f"It has: {names}. Set the correlation accountAttr to one of these")
        self.note("schema_kept", "  connector's own account schema kept (%d attributes: %s)",
                  len(names), names, step="schema", source_id=source_id)

    def apply_group_schema(self, source_id, group_cols, identity, display):
        """Entitlement ("group") schema for a delimited source that gets a separate entitlement file."""
        missing = {identity, display} - set(group_cols)
        if missing:
            raise ISCError(f"Entitlement schema columns not in the entitlement file header: {sorted(missing)}")
        schemas = self.isc.request("GET", f"/v3/sources/{source_id}/schemas") or []
        grp = next((s for s in schemas if (s.get("nativeObjectType") or s.get("name", "")).lower() == "group"), None)
        body = dict(grp or {"name": "group", "nativeObjectType": "group", "features": [], "configuration": {},
                            "includePermissions": False})
        body.update({"identityAttribute": identity, "displayAttribute": display,
                     "attributes": [{"name": c, "type": "STRING", "description": "", "isMulti": False,
                                     "isEntitlement": False, "isGroup": False} for c in group_cols]})
        if grp:
            self.isc.request("PUT", f"/v3/sources/{source_id}/schemas/{grp['id']}", json_body=body, write=True)
        else:
            self.isc.request("POST", f"/v3/sources/{source_id}/schemas", json_body=body, write=True)
        self.note("group_schema_applied", "  entitlement (group) schema applied (%d columns, identity %s, display %s)",
                  len(group_cols), identity, display, step="schema", source_id=source_id)
        if grp:
            return {"id": grp["id"], "name": grp.get("name") or "group"}
        created = self.isc.request("GET", f"/v3/sources/{source_id}/schemas") or []
        made = next((s for s in created if (s.get("nativeObjectType") or s.get("name", "")).lower() == "group"), None)
        if not made:
            raise ISCError("group schema was not found after creating it")
        return {"id": made["id"], "name": made.get("name") or "group"}

    def load_entitlement_file(self, source_id, file_path):
        """Upload the entitlement file (group names/descriptions) for a delimited source."""
        jar = os.environ.get("ISC_UPLOAD_JAR", "").strip()
        if self.isc.dry_run:
            self.note("entitlement_upload_dry_run", "  [DRY-RUN] would upload entitlement file %s", file_path, step="entitlements")
            return
        if jar:
            out = upload_with_utility(jar, self.isc.base, self.isc.client_id, self.isc.client_secret, source_id,
                                      file_path, object_type="group")
            self.note("entitlement_upload_done", "  entitlement file uploaded with the File Upload Utility: %s", out[-300:],
                      step="entitlements")
            time.sleep(int(self.d.get("postAggregationPauseSeconds", 20)))
            return
        with open(file_path, "rb") as fh:
            res = self.isc.request("POST", f"/v2025/sources/{source_id}/load-entitlements",
                                   files={"file": (os.path.basename(file_path), fh, "text/csv")}, write=True)
        if res:
            self.wait_task((res.get("task") or {}).get("id"))
        self.note("entitlement_upload_done", "  entitlement file uploaded", step="entitlements")

    def apply_correlation(self, source_id, rules):
        # VERIFY in sandbox: payload shape of the correlation-config API for your tenant version.
        cfg = self.isc.request("GET", f"/beta/sources/{source_id}/correlation-config") or {}
        cfg["attributeAssignments"] = [{
            "property": r["identityAttr"], "value": r["accountAttr"], "operation": "EQ",
            "complex": False, "ignoreCase": r.get("ignoreCase", True),
            "matchMode": "ANYWHERE", "filterString": "",
        } for r in rules]
        self.isc.request("PUT", f"/beta/sources/{source_id}/correlation-config", json_body=cfg, write=True)
        self.note("correlation_applied", "  correlation applied: %s",
                  [(r["identityAttr"], r["accountAttr"]) for r in rules],
                  step="correlation", source_id=source_id)

    def aggregate(self, source_id, file_path=None):
        jar = os.environ.get("ISC_UPLOAD_JAR", "").strip()
        if jar and file_path:
            return self.aggregate_with_utility(jar, source_id, file_path)
        fh = open(file_path, "rb") if file_path else None
        try:
            files = {"file": (os.path.basename(file_path), fh, "text/csv")} if fh else None
            # /v3/ returned 404 for load-accounts on partner7884, so this one call uses /v2024/
            res = self.isc.request("POST", f"/v2024/sources/{source_id}/load-accounts",
                                   files=files, data={"disableOptimization": "true"}, write=True)
        finally:
            if fh:
                fh.close()
        if res:
            self.wait_task((res.get("task") or {}).get("id"))

    def aggregate_with_utility(self, jar, source_id, file_path):
        """Feed upload through SailPoint's File Upload Utility JAR, then wait for the accounts to appear."""
        if self.isc.dry_run:
            self.note("upload_dry_run", "  [DRY-RUN] would upload %s with the File Upload Utility", file_path, step="aggregate")
            return
        out = upload_with_utility(jar, self.isc.base, self.isc.client_id, self.isc.client_secret, source_id, file_path)
        self.note("upload_utility_done", "  File Upload Utility finished: %s", out[-300:], step="aggregate")
        timeout = time.time() + 60 * int(self.d.get("aggregationTimeoutMinutes", 30))
        while time.time() < timeout:
            if self.isc.request("GET", "/v3/accounts", params={"filters": f'sourceId eq "{source_id}"', "limit": 1}):
                time.sleep(int(self.d.get("postAggregationPauseSeconds", 20)))  # let entitlements settle
                return
            time.sleep(15)
        raise ISCError("no accounts appeared on the source after the File Upload Utility finished")

    # ----- access build steps
    def make_requestable(self, ents):
        to_flag = [e["id"] for e in ents if not e.get("requestable")]
        for batch in chunks(to_flag, 50):  # bulk-update max 50 ids per call
            self.isc.request("POST", "/beta/entitlements/bulk-update", write=True, json_body={
                "entitlementIds": batch,
                "jsonPatch": [{"op": "replace", "path": "/requestable", "value": True}]})
        cfg = {"accessRequestConfig": {
            "approvalSchemes": NON_AD_APPROVALS,
            "requestCommentRequired": self.d.get("requestCommentRequired", True),
            "denialCommentRequired": False}}
        for e in ents:
            self.isc.request("PUT", f"/beta/entitlements/{e['id']}/entitlement-request-config",
                             json_body=cfg, write=True)
        self.note("entitlements_requestable",
                  "  %d entitlements requestable (%d newly flagged), approvals: Manager -> Source Owner",
                  len(ents), len(to_flag), step="requestable", count=len(ents), newly_flagged=len(to_flag))

    def ensure_access_profile(self, name, desc, owner, source, ent_ids, schemes):
        req_cfg = {"commentsRequired": self.d.get("requestCommentRequired", True),
                   "denialCommentsRequired": False, "approvalSchemes": schemes}
        try:
            # short retry here: if the lookup is unavailable we fall back to creating directly
            existing = self.find_one("/v3/access-profiles", name, retries=4)
        except AmbiguousName:
            raise  # never fall back to creating when the name is already taken twice
        except ISCError as e:
            self.note("access_profile_lookup_failed",
                      "  access profile lookup unavailable (%s) - trying to create directly", str(e)[:150],
                      level=logging.WARNING, step="access_profile")
            existing = None
        if existing:
            on = (existing.get("source") or {}).get("id")
            if on and on != source["id"]:
                raise ISCError(f"Access profile '{name}' already exists on another source ({on})")
            if self.d.get("updateExistingAccessProfiles"):
                self.isc.patch(f"/v3/access-profiles/{existing['id']}", [
                    {"op": "replace", "path": "/entitlements",
                     "value": [{"type": "ENTITLEMENT", "id": i} for i in ent_ids]},
                    {"op": "replace", "path": "/accessRequestConfig", "value": req_cfg}])
                self.note("access_profile_updated", "  updated access profile '%s'", name,
                          step="access_profile", id=existing["id"])
            else:
                self.rec("access_profile_reused", f"access profile '{name}' exists - reusing",
                         step="access_profile", id=existing["id"])
            return existing["id"], "existing"
        body = {
            "name": name, "description": desc, "owner": owner,
            "source": {"type": "SOURCE", "id": source["id"], "name": source["name"]},
            "entitlements": [{"type": "ENTITLEMENT", "id": i} for i in ent_ids],
            "enabled": True, "requestable": True, "accessRequestConfig": req_cfg,
        }
        res = self.created(self.isc.request("POST", "/v3/access-profiles", json_body=body, write=True),
                           f"create access profile '{name}'")
        ap_id = res["id"] if res else f"DRYRUN-{name}"
        self.rec("access_profile_created", f"access profile '{name}' created", step="access_profile", id=ap_id)
        return ap_id, "created"

    def patch_app_with_retry(self, app_id, ops):
        """A just-created access profile can take a few seconds to be visible to the applications service.
        A 404 naming the access profile is retried; anything else is raised straight away."""
        tries = int(self.d.get("attachRetries", 8))
        wait = int(self.d.get("attachRetrySeconds", 10))
        for n in range(1, tries + 1):
            try:
                return self.isc.patch(f"/beta/source-apps/{app_id}", ops)
            except ISCError as e:
                if "404" not in str(e) or "Access Profile" not in str(e) or n == tries:
                    raise
                self.note("attach_retry", "  access profile not visible to the application yet; retry %d/%d in %ds",
                          n, tries - 1, wait, step="application")
                time.sleep(wait)

    def ensure_source_app(self, app_name, desc, owner, source, ap_ids):
        desc = text_or(desc, f"{app_name} - created by the ISC onboarding pipeline")
        real_ids = [i for i in ap_ids if not i.startswith("DRYRUN")]
        existing = self.find_one("/beta/source-apps/all", app_name)
        if existing:
            on = (existing.get("accountSource") or {}).get("id")
            if on and on != source["id"]:
                raise ISCError(f"Application '{app_name}' already exists for another source ({on})")
            app_id = existing["id"]
            self.rec("application_reused", f"application '{app_name}' exists - reusing",
                     step="application", id=app_id)
            current = [a["id"] for a in self.isc.get_all(f"/beta/source-apps/{app_id}/access-profiles")]
        else:
            res = self.created(self.isc.request("POST", "/beta/source-apps", write=True, json_body={
                "name": app_name, "description": desc, "matchAllAccounts": False,
                "accountSource": {"type": "SOURCE", "id": source["id"], "name": source["name"]}}),
                f"create application '{app_name}'")
            if res is None:
                self.note("application_created", "  [DRY-RUN] would create application '%s' with %d access profiles",
                          app_name, len(ap_ids), step="application")
                return
            app_id, current = res["id"], []
            self.rec("application_created", f"application '{app_name}' created", step="application", id=app_id)
        merged = list(dict.fromkeys(current + real_ids))
        ops = [{"op": "replace", "path": "/owner", "value": {"type": "IDENTITY", "id": owner["id"]}},
               {"op": "replace", "path": "/enabled", "value": True}]
        if merged:
            ops.insert(0, {"op": "replace", "path": "/accessProfiles", "value": merged})
        self.patch_app_with_retry(app_id, ops)
        self.note("access_profile_attached", "  application '%s': %d access profiles attached",
                  app_name, len(merged), step="application", count=len(merged))

    # ----- shared tail of the source-based connectors (sqlloader, delimited)
    def finish_non_ad(self, app, source, result):
        self.report_accounts(source["id"], result)
        ents = self.source_entitlements(source["id"], refresh=True)
        if not ents:
            self.note("no_entitlements", "  no entitlements found on source after aggregation",
                      level=logging.WARNING, step="requestable")
        self.make_requestable(ents)
        result["entitlementsRequestable"] = len(ents)
        owner = self.identity_ref(app["owner"])

        # 1. Application first - it does not depend on access profiles
        if app.get("application"):
            self.ensure_source_app(app["application"], app.get("description", ""),
                                   owner, source, [])
            result["application"] = app["application"]

        # 2. Access profiles afterwards - a failure here keeps the application
        # an entitlement file can leave a second, attribute-less entry per value: access profiles need the account-level one
        by_value = {e["value"].lower(): e["id"] for e in sorted(ents, key=lambda e: bool(e.get("attribute")))}
        ap_ids, problems = [], []
        try:
            for ap in app.get("accessProfiles") or []:
                wanted = list(dict.fromkeys(v.lower() for v in ap["entitlementValues"]))
                missing = [v for v in wanted if v not in by_value]
                if missing:
                    self.note("entitlements_missing", "  AP '%s' skipped: entitlement values not found: %s",
                              ap["name"], missing, level=logging.ERROR, step="access_profile")
                    problems.append(f"{ap['name']}: entitlement values not found {missing}")
                    continue
                ap_id, _ = self.ensure_access_profile(ap["name"], text_or(ap.get("description"), ap["name"]),
                                                      owner, source, [by_value[v] for v in wanted], NON_AD_APPROVALS)
                ap_ids.append(ap_id)
            if app.get("application") and ap_ids:
                self.ensure_source_app(app["application"], app.get("description", ""),
                                       owner, source, ap_ids)
        except ISCError as e:
            self.note("access_profiles_failed", "  access profiles not created (application kept): %s", e,
                      level=logging.ERROR, step="access_profile")
            problems.append(str(e))
        if problems:
            result.update(status="partial", accessProfileError="; ".join(problems)[:500])
        self.verify_unique(app, source, result)

    def run(self, app):
        result = {"app": app["appName"], "type": app["connectorType"], "status": "ok"}
        self.runlog.app = app["appName"]
        self.note("app_start", "=== %s (%s)", app["appName"], app["connectorType"], type=app["connectorType"])
        try:
            connectors.get(app["connectorType"]).handle(self, app, result)
        except Exception as e:  # keep going with the rest of the batch
            log.exception("  FAILED: %s", e)
            result.update(status="failed", error=str(e)[:500])
            self.runlog.failure("app_failed", e)
        else:
            self.rec("app_done", f"{app['appName']} finished: {result['status']}", outcome=result["status"])
        return result
