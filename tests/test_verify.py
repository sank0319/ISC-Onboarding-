"""Post-deploy verification gate (verify.py), against a tiny fake tenant."""
import verify


class FakeISC:
    def __init__(self, **kw):
        self.src = kw.get("sources", [{"id": "s1", "name": "App1", "description": "x (Onboarded via pipeline)"}])
        self.aps = kw.get("aps", [{"id": "p1", "name": "App1 - Approver", "source": {"id": "s1"},
                                   "entitlements": [{"id": "e1"}]}])
        self.apps = kw.get("apps", [{"id": "a1", "name": "App 1"}])
        self.attached = kw.get("attached", [{"id": "p1"}])
        self.accounts = kw.get("accounts", [{"id": "c1", "identityId": "i1"}, {"id": "c2", "identityId": None}])
        self.rules = kw.get("rules", [{"property": "uid"}])
        self.ents = kw.get("ents", [{"id": "e1", "value": "APPROVER"}])

    def request(self, method, path, params=None, **kw):
        name = ((params or {}).get("filters") or "").split('"')[1:2]
        name = name[0] if name else None
        if path == "/v3/sources":
            return [s for s in self.src if s["name"] == name]
        if path == "/v3/access-profiles":
            return [a for a in self.aps if a["name"] == name]
        if path == "/beta/source-apps/all":
            return [a for a in self.apps if a["name"] == name]
        if path.endswith("/correlation-config"):
            return {"attributeAssignments": self.rules}
        if path.endswith("/schemas"):
            return [{"nativeObjectType": "account", "attributes": [{"name": "USER_ID"}]}]
        return []

    def get_all(self, path, params=None, page_size=250):
        if path == "/v3/accounts":
            return self.accounts
        if path.endswith("/access-profiles"):
            return self.attached
        if "entitlements" in path:
            return self.ents
        return []


APP = {"appName": "App1", "connectorType": "sqlloader", "application": "App 1",
       "accessProfiles": [{"name": "App1 - Approver", "entitlementValues": ["APPROVER"]}]}


def run(isc, app=APP):
    return verify.Verifier(isc).verify(app)


def failed(r):
    return [t for p, t in r["checks"] if not p]


def test_healthy_app_passes():
    r = run(FakeISC())
    assert r["ok"], failed(r)
    assert r["facts"]["accounts"] == 2 and r["facts"]["correlatedAccounts"] == 1


def test_duplicate_source_fails():
    s = {"id": "s1", "name": "App1", "description": "(Onboarded via pipeline)"}
    assert any("source 'App1'" in t for t in failed(run(FakeISC(sources=[s, dict(s, id="s2")]))))


def test_source_not_made_by_pipeline_fails():
    assert any("marker" in t for t in failed(run(FakeISC(sources=[{"id": "s1", "name": "App1", "description": ""}]))))


def test_no_accounts_fails():
    assert any("accounts loaded" in t for t in failed(run(FakeISC(accounts=[]))))


def test_missing_correlation_rule_fails():
    assert any("correlation" in t for t in failed(run(FakeISC(rules=[]))))


def test_missing_entitlement_fails():
    assert any("entitlements for" in t for t in failed(run(FakeISC(ents=[]))))


def test_duplicate_access_profile_fails():
    ap = {"id": "p1", "name": "App1 - Approver", "source": {"id": "s1"}, "entitlements": [{"id": "e1"}]}
    assert any("access profile" in t for t in failed(run(FakeISC(aps=[ap, dict(ap, id="p2")]))))


def test_profile_not_attached_to_application_fails():
    assert any("attached" in t for t in failed(run(FakeISC(attached=[]))))


def test_missing_application_fails():
    assert any("application 'App 1'" in t for t in failed(run(FakeISC(apps=[]))))


def test_create_only_stops_after_source_schema_and_correlation():
    r = run(FakeISC(aps=[], apps=[], accounts=[]), dict(APP, connectorType="jdbc", createOnly=True))
    assert r["ok"], failed(r)
    assert "accounts" not in r["facts"]


def test_ad_app_is_checked_from_the_access_profile_on():
    ad = {"appName": "AdApp", "connectorType": "ad", "application": "App 1", "ad": {"sourceName": "Pru AD"},
          "accessProfiles": [{"name": "App1 - Approver", "entitlementValues": ["CN=x"]}]}
    r = run(FakeISC(), ad)
    assert r["ok"], failed(r)


def test_account_schema_is_found_when_native_type_is_user():
    """Web services sources: schema name 'account', nativeObjectType 'user' (seen on iampru-dev)."""
    schemas = [{"name": "account", "nativeObjectType": "user", "attributes": [{"name": "id"}]},
               {"name": "group", "nativeObjectType": "group", "attributes": []}]
    assert verify.account_schema(schemas)["name"] == "account"
    assert verify.account_schema([{"name": "x", "nativeObjectType": "account"}])["name"] == "x"
    assert verify.account_schema([]) is None


def test_source_with_user_native_type_schema_passes():
    class UserSchema(FakeISC):
        def request(self, method, path, params=None, **kw):
            if path.endswith("/schemas"):
                return [{"name": "account", "nativeObjectType": "user", "attributes": [{"name": "id"}]},
                        {"name": "group", "nativeObjectType": "group", "attributes": []}]
            return super().request(method, path, params, **kw)
    r = run(UserSchema(aps=[], apps=[], accounts=[]), dict(APP, connectorType="api", createOnly=True))
    assert r["ok"], failed(r)
    assert r["facts"]["schemaAttributes"] == 1
