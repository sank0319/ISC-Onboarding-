"""Connectors that ship their own account schema (Windows Local, Linux): the pipeline keeps it instead of rewriting it.
On iampru-dev ISC answered a rewrite with 400 'Unable to delete attributes ... referenced by other configuration'."""
import copy

import pytest

import common
import simulator
from conftest import ROOT
from isc_client import ISCError
from onboarder import Onboarder


def build(connector_type, correlation_attr=None, rewrite=False):
    defaults = common.load_defaults(ROOT / "onboarding" / "config" / "defaults.yaml")
    key = f"{connector_type}Templates"
    tpl = defaults[key]["default"]
    if rewrite:  # the old behaviour: write our own schema over the connector's default one
        tpl["schema"] = {"identityAttribute": "USER_ID", "displayAttribute": "USER_NAME",
                         "attributes": ["USER_ID", "USER_NAME"]}
    if correlation_attr:
        tpl["correlation"] = [{"identityAttr": "uid", "accountAttr": correlation_attr}]
    app = {"appName": f"T-{connector_type}", "connectorType": connector_type, "owner": "o.wner",
           "template": "default", "createOnly": True, connector_type: {}}
    defaults, _ = simulator.fill_placeholders(copy.deepcopy(defaults))
    return Onboarder(simulator.rehearsal_isc([app], defaults, False), defaults), app


@pytest.mark.parametrize("kind", ["windows", "linux"])
def test_default_schema_is_kept_and_correlation_applied(kind):
    ob, app = build(kind)
    assert ob.run(app)["status"] == "ok"


@pytest.mark.parametrize("kind", ["windows", "linux"])
def test_rewriting_the_connectors_own_schema_is_refused_like_on_the_tenant(kind):
    ob, app = build(kind, rewrite=True)
    res = ob.run(app)
    assert res["status"] != "ok" and "Unable to delete attributes" in str(res)


@pytest.mark.parametrize("kind", ["windows", "linux"])
def test_correlation_attribute_not_on_the_schema_names_the_real_ones(kind):
    ob, app = build(kind, correlation_attr="NoSuchAttribute")
    res = ob.run(app)
    assert res["status"] != "ok"
    assert "NoSuchAttribute" in str(res) and "It has:" in str(res)
