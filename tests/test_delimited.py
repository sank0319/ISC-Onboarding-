"""Delimited File connector: the optional separate entitlement (group) file."""
import pytest


# ---- optional separate entitlement ("group") file
import copy as _copy


GROUP_CSV = "Group_Code,Group_Description,Group_Display_Value\nAPPROVER,Can approve,Approver\nVIEWER,Read only,Viewer\n"


@pytest.fixture
def fb(tmp_path, monkeypatch):
    base = tmp_path / "onboarding" / "connectors" / "delimited" / "data" / "sandbox"
    base.mkdir(parents=True)
    acc, grp = base / "Fb-App.csv", base / "Fb-App-group.csv"
    acc.write_text("Account_ID,Account_Name,Usr_Group,Correlation_Key\n1,a,APPROVER,a\n2,b,VIEWER,b\n")
    grp.write_text(GROUP_CSV)
    return {"appName": "Fb-App", "connectorType": "delimited", "owner": "asmith", "application": "Fb App",
            "delimited": {"accountFile": str(acc),
                          "entitlementFile": {"path": str(grp), "identityAttribute": "Group_Code",
                                              "displayAttribute": "Group_Display_Value"},
                          "schema": {"identityAttribute": "Account_ID", "displayAttribute": "Account_Name",
                                     "entitlementColumns": ["Usr_Group"]},
                          "correlation": [{"identityAttr": "uid", "accountAttr": "Correlation_Key"}]},
            "accessProfiles": [{"name": "Fb App - Approver", "entitlementValues": ["APPROVER"]}]}


def _errs(app, defaults):
    import connectors as c
    return [e for e in c.get("delimited").validate(app, defaults) if "feed file" not in e]


def test_entitlement_file_missing_column_is_rejected(fb, defaults):
    fb["delimited"]["entitlementFile"]["displayAttribute"] = "Nope"
    assert any("Nope" in e and "not in entitlementFile header" in e for e in _errs(fb, defaults))


def test_entitlement_file_needs_all_three_keys(fb, defaults):
    del fb["delimited"]["entitlementFile"]["identityAttribute"]
    assert any("entitlementFile.identityAttribute missing" in e for e in _errs(fb, defaults))


def test_entitlement_file_must_be_named_after_the_source(fb, defaults):
    fb["delimited"]["entitlementFile"]["path"] = fb["delimited"]["entitlementFile"]["path"].replace("-group", "-other")
    assert any("must be .../connectors/delimited/data/{env}/Fb-App-group.csv" in e for e in _errs(fb, defaults))


def test_no_entitlement_file_is_still_valid(fb, defaults):
    del fb["delimited"]["entitlementFile"]
    assert _errs(fb, defaults) == []


def test_entitlement_file_creates_group_schema_and_uploads(fb, defaults):
    import connectors as c
    from simulator import rehearsal_isc
    from onboarder import Onboarder
    isc = rehearsal_isc([fb], defaults, False)
    assert Onboarder(isc, defaults).run(_copy.deepcopy(fb))["status"] == "ok"
    src = next(iter(isc.sources.values()))
    assert src["connectorAttributes"]["group.columnNames"] == ["Group_Code", "Group_Description", "Group_Display_Value"]
    grp = next(s for s in isc.schemas.values() if s["name"] == "group")
    assert (grp["identityAttribute"], grp["displayAttribute"]) == ("Group_Code", "Group_Display_Value")
    acct = next(s for s in isc.schemas.values() if s["name"] == "account")
    link = next(a for a in acct["attributes"] if a["name"] == "Usr_Group")
    assert link["isGroup"] is True and link["schema"] == {"type": "CONNECTOR_SCHEMA", "id": grp["id"], "name": "group"}
    assert isc.called("POST", "/v2025/sources/.*/load-entitlements")


def test_dry_run_with_entitlement_file_writes_nothing(fb, defaults):
    from simulator import rehearsal_isc
    from onboarder import Onboarder
    isc = rehearsal_isc([fb], defaults, True)
    Onboarder(isc, defaults).run(_copy.deepcopy(fb))
    assert isc.writes == []


def test_access_profile_uses_the_account_level_entitlement_when_the_group_file_adds_a_second(fb, defaults):
    from simulator import rehearsal_isc
    from onboarder import Onboarder
    isc = rehearsal_isc([fb], defaults, False)
    src = isc.seed_source("Fb-App")  # the pipeline created it elsewhere: reuse it
    acct_id = isc.add_entitlement(src["id"], "APPROVER", "Usr_Group")
    group_id = isc.add_entitlement(src["id"], "APPROVER", "Usr_Group")
    isc.ents[group_id]["attribute"] = None  # the entitlement file's own entry
    fb["reapplyConfig"] = True  # the source exists, so ask for the schema/group steps to run again
    Onboarder(isc, defaults).run(_copy.deepcopy(fb))
    ap = next(iter(isc.aps.values()))
    assert [x["id"] for x in ap["entitlements"]] == [acct_id]
