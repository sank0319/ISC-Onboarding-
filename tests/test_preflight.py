"""Preflight and after-the-fact checks shared by every connector that reads its own data, plus the JDBC database presets.

Born from the first real JDBC run on iampru-dev: the source was created on a cluster with no virtual appliance, the
connection test timed out and two aggregations hung for 30 minutes with no useful message."""
import copy

import pytest

import common
import simulator
from conftest import ROOT
from connectors import get
from isc_client import ISCError
from onboarder import Onboarder, aggregation_hint


def build(kind="jdbc", app_extra=None, cluster="clu-1", dry=False, create_only=False, own=None):
    defaults = common.load_defaults(ROOT / "onboarding" / "config" / "defaults.yaml")
    app = {"appName": f"T-{kind}", "connectorType": kind, "owner": "o.wner", "template": "default",
           kind: own or {}, **(app_extra or {})}
    if create_only:
        app["createOnly"] = True
    defaults, _ = simulator.fill_placeholders(copy.deepcopy(defaults))
    defaults[f"{kind}Templates"]["default"]["clusterId"] = cluster
    isc = simulator.rehearsal_isc([app], defaults, dry)
    return Onboarder(isc, defaults), app, isc


@pytest.mark.parametrize("kind", ["jdbc", "api", "windows", "linux"])
def test_cluster_with_no_appliance_stops_before_anything_is_created(kind):
    ob, app, isc = build(kind)
    isc.clusters["clu-1"] = {"id": "clu-1", "name": "Empty cluster", "status": "NORMAL", "clientIds": []}
    res = ob.run(app)
    assert res["status"] == "failed" and "no virtual appliance" in res["error"] and "Empty cluster" in res["error"]
    assert not [w for w in isc.writes if w[1] == "/v3/sources"]


def test_dry_run_also_stops_on_an_empty_cluster():
    ob, app, isc = build(dry=True)
    isc.clusters["clu-1"] = {"id": "clu-1", "name": "Empty", "clientIds": []}
    assert ob.run(app)["status"] == "failed"


def test_healthy_cluster_goes_through():
    ob, app, _ = build(create_only=True)
    assert ob.run(app)["status"] == "ok"


def test_unreadable_cluster_only_warns():
    ob, app, isc = build(create_only=True)
    isc.fail("GET", "/beta/managed-clusters", 403)
    assert ob.run(app)["status"] == "ok"


def test_unusual_cluster_status_only_warns():
    ob, app, isc = build(create_only=True)
    isc.clusters["clu-1"] = {"id": "clu-1", "name": "N", "status": "INSUFFICIENT_CLIENTCOUNT", "clientIds": ["a"]}
    assert ob.run(app)["status"] == "ok"


def test_create_only_on_an_existing_source_skips_the_cluster_check():
    ob, app, isc = build(create_only=True)
    assert ob.run(app)["status"] == "ok"
    isc.clusters["clu-1"] = {"id": "clu-1", "name": "Empty", "clientIds": []}
    assert ob.run(app)["status"] == "ok"  # second run reuses the source and reads nothing


def test_failing_connection_test_stops_before_the_aggregation():
    ob, app, isc = build()
    isc.conn_test = {"status": "FAILURE", "errors": ["timeout waiting for response from client"]}
    res = ob.run(app)
    assert res["status"] == "failed" and "Connection test failed" in res["error"] and "firewall" in res["error"]
    assert not [w for w in isc.writes if "load-accounts" in w[1]]


def test_connection_test_can_be_switched_off():
    ob, app, isc = build(app_extra={"testConnection": False})
    isc.conn_test = {"status": "FAILURE"}
    assert ob.run(app)["status"] == "ok"


def test_connection_test_endpoint_missing_only_warns():
    ob, app, isc = build()
    isc.fail("POST", "test-configuration", 404)
    assert ob.run(app)["status"] == "ok"


def test_aggregation_failure_explains_what_to_check():
    ob, app, isc = build()
    isc.agg_status = "ERROR"
    res = ob.run(app)
    assert res["status"] == "failed" and "boom" in res["error"]
    assert "Connector may not be sending responses" not in res["error"]  # the simulator says only 'boom'
    assert "firewall" in aggregation_hint("Connector may not be sending responses")
    assert aggregation_hint("column not found") == ""


def test_no_correlated_accounts_is_a_warning_not_a_failure():
    ob, app, isc = build()
    res = ob.run(app)
    assert res["status"] == "ok" and res.get("accounts") is not None
    assert res["correlatedAccounts"] == 0 and any("correlated" in w for w in res.get("warnings", []))


def test_zero_accounts_is_reported():
    ob, app, isc = build()
    isc.fail("GET", "/v3/accounts", simulator.Returns([]))
    res = ob.run(app)
    assert res["status"] == "ok" and any("no accounts" in w for w in res["warnings"])


# ----- JDBC works with the databases a client is likely to have
URLS = {"jdbc:db2://h:50000/D": ("com.ibm.db2.jcc.DB2Driver", "select 1 from sysibm.sysdummy1"),
        "jdbc:oracle:thin:@h:1521/S": ("oracle.jdbc.OracleDriver", "select 1 from dual"),
        "jdbc:sqlserver://h:1433;databaseName=D": ("com.microsoft.sqlserver.jdbc.SQLServerDriver", "select 1"),
        "jdbc:postgresql://h:5432/D": ("org.postgresql.Driver", "select 1")}


@pytest.mark.parametrize("url,expected", URLS.items())
def test_url_selects_the_driver_and_test_query(url, expected):
    defaults = common.load_defaults(ROOT / "onboarding" / "config" / "defaults.yaml")
    app = {"appName": "A", "connectorType": "jdbc", "owner": "o", "template": "client",
           "jdbc": {"connectorAttributes": {"url": url}}}
    _, tpl = get("jdbc").template(defaults, app)
    assert (tpl["connectorAttributes"]["driverClass"], tpl["connectorAttributes"]["testConnSQL"]) == expected


def test_apps_own_values_win_over_the_preset():
    defaults = common.load_defaults(ROOT / "onboarding" / "config" / "defaults.yaml")
    app = {"appName": "A", "connectorType": "jdbc", "owner": "o", "template": "client",
           "jdbc": {"connectorAttributes": {"url": "jdbc:db2://h:1/D", "testConnSQL": "select 2 from sysibm.sysdummy1"}}}
    _, tpl = get("jdbc").template(defaults, app)
    assert tpl["connectorAttributes"]["testConnSQL"] == "select 2 from sysibm.sysdummy1"


def test_driver_of_another_database_is_refused():
    defaults = common.load_defaults(ROOT / "onboarding" / "config" / "defaults.yaml")
    app = {"appName": "A", "connectorType": "jdbc", "owner": "o", "template": "client", "application": "A",
           "jdbc": {"connectorAttributes": {"url": "jdbc:oracle:thin:@h:1521/S", "driverClass": "com.ibm.db2.jcc.DB2Driver",
                                            "SQL": "select 1 from dual"}, "secretEnv": {"password": "JDBC_PASSWORD"}}}
    errs = get("jdbc").validate(app, defaults)
    assert any("does not belong to a jdbc:oracle:" in e for e in errs)


def test_new_jdbc_source_logs_the_driver_reminder(caplog):
    ob, app, _ = build(create_only=True)
    with caplog.at_level("WARNING"):
        ob.run(app)
    assert not any("driver jar" in r.message for r in caplog.records)  # createOnly stops before the reminder
    ob, app, _ = build()
    with caplog.at_level("WARNING"):
        ob.run(app)
    assert any("driver jar" in r.message for r in caplog.records)


def test_correlated_uses_the_uncorrelated_flag_before_identity_id():
    from onboarder import is_correlated
    assert not is_correlated({"identityId": "x", "uncorrelated": True})   # seen on iampru-dev
    assert is_correlated({"identityId": "x", "uncorrelated": False})
    assert is_correlated({"identityId": "x"}) and not is_correlated({})
