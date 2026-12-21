"""Moving a pipeline source onto the cluster its template names (syncCluster), and the verify check that finds a mismatch.

Born from iampru-dev: the API, Windows and Linux demo sources were created on the IAMPru Non-Prod Cluster, which has no
virtual appliance; the working cluster is the Non-Prod Cluster."""
import copy

import pytest

import common
import simulator
from conftest import ROOT
from onboarder import Onboarder
from verify import Verifier, expected_cluster

OLD, NEW = "old-cluster", "new-cluster"


def build(kind="windows", **extra):
    defaults = common.load_defaults(ROOT / "onboarding" / "config" / "defaults.yaml")
    app = {"appName": f"T-{kind}", "connectorType": kind, "owner": "o.wner", "template": "default",
           "createOnly": True, kind: {}, **extra}
    defaults, _ = simulator.fill_placeholders(copy.deepcopy(defaults))
    defaults[f"{kind}Templates"]["default"]["clusterId"] = OLD
    isc = simulator.rehearsal_isc([app], defaults, False)
    ob = Onboarder(isc, defaults)
    assert ob.run(app)["status"] == "ok"  # first run creates the source on OLD
    defaults[f"{kind}Templates"]["default"]["clusterId"] = NEW  # the template now names another cluster
    return ob, app, isc, defaults


def source_cluster(isc):
    return next(iter(isc.sources.values()))["cluster"]["id"]


def test_without_the_flag_an_existing_source_keeps_its_cluster():
    ob, app, isc, _ = build()
    res = ob.run(app)
    assert res["status"] == "ok" and source_cluster(isc) == OLD and not [w for w in isc.writes if w[0] == "PATCH"]


@pytest.mark.parametrize("kind", ["windows", "linux", "api", "jdbc"])
def test_sync_cluster_moves_a_pipeline_source(kind):
    ob, app, isc, _ = build(kind, syncCluster=True)
    res = ob.run(app)
    assert res["status"] == "ok" and res.get("clusterMoved") is True and source_cluster(isc) == NEW


def test_sync_cluster_is_a_no_op_when_already_there():
    ob, app, isc, _ = build(syncCluster=True)
    assert ob.run(app).get("clusterMoved") is True
    patches = len([w for w in isc.writes if w[0] == "PATCH"])
    res = ob.run(app)
    assert res["status"] == "ok" and "clusterMoved" not in res
    assert len([w for w in isc.writes if w[0] == "PATCH"]) == patches


def test_a_source_the_pipeline_did_not_create_is_never_moved():
    ob, app, isc, _ = build(syncCluster=True)
    next(iter(isc.sources.values()))["description"] = "made by hand"
    res = ob.run(app)
    assert res["status"] == "failed" and "not created by this pipeline" in res["error"] and source_cluster(isc) == OLD


def test_sync_cluster_must_be_true_or_false():
    from connectors import get
    defaults = common.load_defaults(ROOT / "onboarding" / "config" / "defaults.yaml")
    app = {"appName": "A", "connectorType": "windows", "owner": "o", "template": "default", "syncCluster": "yes",
           "application": "A", "windows": {}}
    assert any("syncCluster must be true or false" in e for e in get("windows").validate(app, defaults))


def test_dry_run_does_not_move():
    ob, app, isc, defaults = build(syncCluster=True)
    dry = simulator.rehearsal_isc([app], defaults, True)
    dry.sources, dry.schemas = isc.sources, isc.schemas
    assert Onboarder(dry, defaults).run(app)["status"] == "ok" and source_cluster(isc) == OLD


# ----- verify finds the mismatch
def test_verify_flags_a_source_on_the_wrong_cluster_and_passes_after_the_move():
    ob, app, isc, defaults = build(syncCluster=True)
    checks = Verifier(isc, defaults).verify(app)["checks"]
    assert any(not ok and "template names" in text and "syncCluster" in text for ok, text in checks)
    ob.run(app)
    checks = Verifier(isc, defaults).verify(app)["checks"]
    assert any(ok and "template's cluster" in text for ok, text in checks)


def test_verify_without_defaults_skips_the_cluster_check():
    ob, app, isc, _ = build()
    assert not any("cluster" in text for _, text in Verifier(isc).verify(app)["checks"])


def test_connectors_without_a_cluster_have_no_expected_cluster():
    defaults = common.load_defaults(ROOT / "onboarding" / "config" / "defaults.yaml")
    assert expected_cluster({"connectorType": "delimited", "appName": "A"}, defaults) == ""
    assert expected_cluster({"connectorType": "ad", "appName": "A"}, defaults) == ""


def test_every_cluster_connector_template_names_the_non_prod_cluster():
    defaults = common.load_defaults(ROOT / "onboarding" / "config" / "defaults.yaml")
    wrong = {"jdbcTemplates": "client", "apiTemplates": "client", "windowsTemplates": "default", "linuxTemplates": "default"}
    for key, name in wrong.items():
        assert defaults[key][name]["clusterId"] == "d6872115642c4c5e966a928d4312453a", key
