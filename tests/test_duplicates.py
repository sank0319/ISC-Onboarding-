"""Duplicate fail-safes: nothing is ever created twice, and an ambiguous or duplicated object stops the run."""
import pytest

import batch
import onboarder
from common import read_csv
from validation import duplicate_account_problems, ragged_rows


# ---- repeat runs create nothing new
def test_repeat_run_creates_no_second_object(isc, run_one, delim_app):
    first = run_one(delim_app())
    counts = (len(isc.sources), len(isc.aps), len(isc.apps), len(isc.ents), len(isc.groups))
    second = run_one(delim_app())
    assert first["status"] == "ok" and second["status"] == "ok"
    assert (len(isc.sources), len(isc.aps), len(isc.apps), len(isc.ents), len(isc.groups)) == counts
    assert second["source"] == "existing"


def test_third_run_still_creates_nothing(isc, run_one, delim_app):
    for _ in range(3):
        assert run_one(delim_app())["status"] == "ok"
    assert len(isc.sources) == len(isc.aps) == len(isc.apps) == 1


# ---- ambiguous lookups stop instead of guessing
def test_two_sources_with_the_same_name_stop_the_run(isc, run_one, delim_app, defaults):
    isc.seed_source("Demo-App", defaults["connectors"]["delimited"])
    s2 = isc.seed_source("Demo-App2", defaults["connectors"]["delimited"])
    isc.sources[s2["id"]]["name"] = "Demo-App"  # a second source with an identical name
    r = run_one(delim_app())
    assert r["status"] == "failed" and "More than one object" in r["error"]
    assert not isc.called("POST", "load-accounts")


def test_two_access_profiles_with_the_same_name_stop_the_run(isc, run_one, delim_app):
    src = isc.seed_source("Demo-App", "delimited-file-angularsc", ["Approver"])
    for i in ("a", "b"):
        isc.aps[i] = {"id": i, "name": "Demo App - Approver", "source": {"id": src["id"]}, "entitlements": []}
    r = run_one(delim_app())
    assert r["status"] == "partial" and "More than one object" in r["accessProfileError"]
    assert len(isc.aps) == 2  # nothing added or changed


def test_ambiguous_owner_is_refused_before_anything_is_created(isc, run_one, delim_app):
    r = run_one(delim_app(owner="twin"))
    assert r["status"] == "failed" and not isc.sources and not isc.writes


# ---- verification after a run
def test_duplicate_created_behind_our_back_is_reported(isc, defaults, delim_app):
    ob = onboarder.Onboarder(isc, defaults)
    original = ob.ensure_access_profile

    def with_twin(*a, **k):
        out = original(*a, **k)
        isc.aps["twin"] = {"id": "twin", "name": a[0], "source": {"id": a[3]["id"]}, "entitlements": []}
        return out

    ob.ensure_access_profile = with_twin
    r = ob.run(delim_app())
    assert r["status"] == "partial" and "2 x access profile" in r["duplicateError"]


def test_clean_run_is_marked_verified(isc, run_one, delim_app):
    assert run_one(delim_app())["status"] == "ok"


def test_dry_run_skips_the_uniqueness_check(isc, defaults, delim_app):
    isc.dry_run = True
    r = onboarder.Onboarder(isc, defaults).run(delim_app())
    assert "duplicateError" not in r and not isc.writes


# ---- names clashing inside one batch
def test_duplicate_names_inside_a_batch_are_rejected(defaults, delim_app):
    apps = [delim_app(), delim_app()]
    errors = batch.batch_errors(apps, defaults)
    assert any("duplicate appName" in e for e in errors) and any("duplicate source name" in e for e in errors)


def test_names_differing_only_by_case_are_duplicates(defaults, delim_app):
    apps = [delim_app(), delim_app(appName="demo-app", application="Other", accessProfiles=[
        {"name": "Other - Approver", "entitlementValues": ["Approver"]}])]
    assert any("duplicate appName" in e for e in batch.batch_errors(apps, defaults))


# ---- the feed itself
def test_same_account_id_twice_is_rejected_without_row_merging():
    rows = [{"Account_ID": "1"}, {"Account_ID": "1"}]
    assert duplicate_account_problems(rows, "Account_ID", False, "feed")
    assert not duplicate_account_problems(rows, "Account_ID", True, "feed")


def test_account_ids_differing_only_by_case_count_as_the_same():
    rows = [{"Account_ID": "A1"}, {"Account_ID": "a1"}]
    assert duplicate_account_problems(rows, "Account_ID", False, "feed")


def test_a_row_with_a_missing_value_is_rejected(tmp_path):
    f = tmp_path / "feed.csv"
    f.write_text("A,B,C\n1,x,y\n2,x\n", encoding="utf-8")
    cols, rows = read_csv(str(f))
    errs = ragged_rows(cols, rows, "feed")
    assert len(errs) == 1 and "line 3" in errs[0] and "fewer values" in errs[0]


def test_a_row_with_an_extra_value_is_rejected(tmp_path):
    f = tmp_path / "feed.csv"
    f.write_text("A,B\n1,x,extra\n", encoding="utf-8")
    cols, rows = read_csv(str(f))
    assert "more values" in ragged_rows(cols, rows, "feed")[0]


def test_delimited_app_with_a_short_row_fails_validation(defaults, delim_app, tmp_path):
    f = tmp_path / "feed.csv"
    f.write_text("EmployeeID,UserName,Role\ne1,u1,Approver\ne2,u2\n", encoding="utf-8")
    app = delim_app(delimited={"accountFile": str(f)})
    assert any("fewer values" in e for e in batch.batch_errors([app], defaults))


def test_delimited_app_with_a_repeated_account_id_fails_validation(defaults, delim_app, tmp_path):
    f = tmp_path / "feed.csv"
    f.write_text("EmployeeID,UserName,Role\ne1,u1,Approver\ne1,u1,Viewer\n", encoding="utf-8")
    app = delim_app(delimited={"accountFile": str(f)})
    assert any("more than one row" in e for e in batch.batch_errors([app], defaults))


def test_repeated_account_id_is_fine_when_rows_are_merged(defaults, delim_app, tmp_path):
    f = tmp_path / "feed.csv"
    f.write_text("EmployeeID,UserName,Role\ne1,u1,Approver\ne1,u1,Viewer\n", encoding="utf-8")
    app = delim_app(delimited={"accountFile": str(f), "connectorAttributes": {"mergeRows": True,
                                                                              "mergeColumns": ["Role"]}})
    assert not batch.batch_errors([app], defaults)


def test_application_attach_retries_while_new_profile_is_not_visible(monkeypatch):
    """404 'Access Profile ... was not found' right after creation is retried, not fatal."""
    import onboarder
    from isc_client import ISCError

    calls = []

    class FakeISC:
        def patch(self, path, ops):
            calls.append(path)
            if len(calls) < 3:
                raise ISCError("PATCH /beta/source-apps/x -> 404: Access Profile with ID or name abc was not found.")
            return {}

    ob = onboarder.Onboarder.__new__(onboarder.Onboarder)
    ob.isc, ob.d, ob.rl = FakeISC(), {"attachRetrySeconds": 0}, None
    monkeypatch.setattr(ob, "note", lambda *a, **k: None)
    ob.patch_app_with_retry("x", [])
    assert len(calls) == 3


def test_application_attach_does_not_retry_other_errors():
    import onboarder
    from isc_client import ISCError
    import pytest

    class FakeISC:
        def patch(self, path, ops):
            raise ISCError("PATCH /beta/source-apps/x -> 403: forbidden")

    ob = onboarder.Onboarder.__new__(onboarder.Onboarder)
    ob.isc, ob.d = FakeISC(), {"attachRetrySeconds": 0}
    with pytest.raises(ISCError):
        ob.patch_app_with_retry("x", [])
