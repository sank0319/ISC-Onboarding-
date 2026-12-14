"""discover.py is read-only and never prints credential-looking values."""
import discover
from isc_client import ISCError

SECRET = "s3cr3t-value-123"


class StubISC:
    def __init__(self, connectors=None, sources=None, schemas=None):
        self.calls = []
        self.connectors = connectors if connectors is not None else []
        self.sources = sources or []
        self.schemas = schemas or []

    def get_all(self, path, params=None):
        self.calls.append(("GET", path))
        if path == "/v3/connectors":
            return self.connectors
        return self.sources

    def request(self, method, path, **kw):
        self.calls.append((method, path))
        assert method == "GET"
        return self.sources if path == "/v3/sources" else self.schemas


SRC = {"id": "abc", "name": "HR Loader", "connector": "sqlloader-script",
       "cluster": {"id": "cl1", "name": "VA1"},
       "connectorAttributes": {"file": "/data/hr.csv", "password": SECRET, "apiToken": SECRET,
                               "url": f"https://user:{SECRET}@host/x", "nested": {"clientSecret": SECRET}}}
SCHEMA = [{"name": "account", "identityAttribute": "USER_ID", "displayAttribute": "USER_NAME",
           "attributes": [{"name": "USER_ID"}, {"name": "ROLE", "isEntitlement": True}]}]


def test_mask_hides_credential_keys_and_url_userinfo():
    out = discover.mask(SRC["connectorAttributes"])
    assert SECRET not in str(out)
    assert out["file"] == "/data/hr.csv"


def test_connectors_filters_and_reports(capsys):
    isc = StubISC(connectors=[{"scriptName": "sqlloader-script", "name": "SQL Loader", "type": "SQL Loader"},
                              {"scriptName": "delimited", "name": "Delimited File", "type": "Delimited"}])
    assert discover.main(["connectors", "--query", "sql"], isc=isc) == 0
    out = capsys.readouterr().out
    assert "sqlloader-script" in out and "scriptName=delimited" not in out


def test_empty_query_lists_everything(capsys):
    isc = StubISC(connectors=[{"scriptName": "a"}, {"scriptName": "b"}])
    assert discover.main(["connectors"], isc=isc) == 0
    assert "2 of 2 connector(s)" in capsys.readouterr().out


def test_connectors_falls_back_to_beta():
    class Beta(StubISC):
        def get_all(self, path, params=None):
            if path == "/v3/connectors":
                raise ISCError("404")
            return [{"scriptName": "x-sql"}]
    assert discover.main(["connectors"], isc=Beta()) == 0


def test_no_match_is_not_an_error():
    assert discover.main(["connectors", "--query", "zzz"], isc=StubISC()) == 0  # no match is not an error


def test_source_output_has_template_and_no_secret(capsys):
    isc = StubISC(sources=[SRC], schemas=SCHEMA)
    assert discover.main(["source", "--query", "HR Loader"], isc=isc) == 0
    out = capsys.readouterr().out
    assert SECRET not in out
    assert "connector: sqlloader-script" in out and "clusterId: cl1" in out
    assert "entitlementColumns:" in out and "- ROLE" in out
    assert all(m == "GET" for m, _ in isc.calls)


def test_source_needs_name():
    import pytest
    with pytest.raises(SystemExit):
        discover.main(["source"], isc=StubISC())


def test_errors_are_reported_not_raised(capsys):
    class Boom(StubISC):
        def get_all(self, path, params=None):
            raise ISCError("boom")
    assert discover.main(["sources"], isc=Boom()) == 2


def test_jdbc_template_turns_credentials_into_secret_env_and_never_prints_them(capsys):
    src = {**SRC, "connector": "jdbc-script", "connectorAttributes": {
        "url": "jdbc:postgresql://db/hr", "user": "svc", "password": SECRET}}
    isc = StubISC(sources=[src], schemas=SCHEMA)
    assert discover.main(["source", "--query", "HR Loader", "--template", "jdbc"], isc=isc) == 0
    out = capsys.readouterr().out
    assert SECRET not in out
    assert "jdbcTemplates:" in out and "secretEnv:" in out and "password: JDBC_PASSWORD" in out
    assert "clusterId: cl1" in out and "url: jdbc:postgresql://db/hr" in out


def test_source_shows_the_correlation_it_has(capsys):
    class WithCorr(StubISC):
        def request(self, method, path, **kw):
            if path.endswith("/correlation-config"):
                self.calls.append((method, path))
                return {"attributeAssignments": [{"property": "uid", "value": "USER_ID", "operation": "EQ"}]}
            return super().request(method, path, **kw)
    isc = WithCorr(sources=[SRC], schemas=SCHEMA)
    assert discover.main(["source", "--query", "HR Loader"], isc=isc) == 0
    out = capsys.readouterr().out
    assert "correlation: uid -> USER_ID" in out and "accountAttr: USER_ID" in out
    assert "REPLACE_WITH_ACCOUNT_ATTRIBUTE" not in out
    assert all(m == "GET" for m, _ in isc.calls)


def test_source_without_correlation_says_so_and_keeps_the_placeholder(capsys):
    isc = StubISC(sources=[SRC], schemas=SCHEMA)  # the stub answers the correlation call with a list: nothing usable
    assert discover.main(["source", "--query", "HR Loader"], isc=isc) == 0
    out = capsys.readouterr().out
    assert "correlation: none found" in out and "REPLACE_WITH_ACCOUNT_ATTRIBUTE" in out


def test_entitlements_lists_schema_links_and_entitlements_read_only(capsys):
    class Ents(StubISC):
        def get_all(self, path, params=None):
            self.calls.append(("GET", path))
            return [{"id": "e1", "value": "APPROVER", "name": "Approver", "attribute": "Usr_Group", "requestable": True}]

        def request(self, method, path, **kw):
            self.calls.append((method, path))
            if path == "/v3/sources":
                return self.sources
            return [{"name": "User", "nativeObjectType": "User", "identityAttribute": "A", "displayAttribute": "B",
                     "attributes": [{"name": "Usr_Group", "isEntitlement": True, "isGroup": False,
                                     "schemaObjectType": "group"}]}]
    isc = Ents(sources=[SRC])
    assert discover.main(["entitlements", "--query", "HR Loader"], isc=isc) == 0
    out = capsys.readouterr().out
    assert "1 entitlement(s)" in out and "value='APPROVER'" in out and "schemaObjectType=group" in out
    assert all(m == "GET" for m, _ in isc.calls)


def test_template_drops_run_time_fields_and_keeps_auth_method_visible(capsys):
    src = {**SRC, "connector": "web-services-angularsc", "connectorAttributes": {
        "genericWebServiceBaseUrl": "https://api.example/v1", "authenticationMethod": "Basic Auth",
        "password": SECRET, "status": "SOURCE_STATE_HEALTHY", "healthy": True, "since": "2026-11-17",
        "cloudCacheUpdate": 1794896623144, "cloudDisplayName": "X", "encrypted": "password"}}
    isc = StubISC(sources=[src], schemas=SCHEMA)
    assert discover.main(["source", "--query", "HR Loader", "--template", "api"], isc=isc) == 0
    out = capsys.readouterr().out
    assert SECRET not in out
    assert "authenticationMethod: Basic Auth" in out and "password: API_PASSWORD" in out
    for gone in ("SOURCE_STATE_HEALTHY", "cloudCacheUpdate", "cloudDisplayName", "since:", "healthy:", "encrypted:"):
        assert gone not in out
