"""Offline checks (no API calls) shared by several connectors."""
import csv
import os
import re

from common import norm, read_csv

MAX_NAME = 128  # assumed ISC limit (same as the governance group default); verify per tenant
CTRL_RE = re.compile(r"[\x00-\x1f\x7f]")


def name_problem(v):
    if not isinstance(v, str) or not v.strip():
        return "must be a non-empty string"
    if v != v.strip() or CTRL_RE.search(v):
        return "must not have leading/trailing whitespace or control characters"
    if len(v) > MAX_NAME:
        return f"must be at most {MAX_NAME} characters"


def check_text(errs, obj, key, label=None, required=True):
    v = obj.get(key)
    if v is None or (required and v == ""):
        if required:
            errs.append(f"{label or key} is required")
    elif problem := name_problem(v):
        errs.append(f"{label or key} {problem}")


def read_csv_checked(path, delimiter, what):
    """Returns (columns, rows, errors) without ever raising on bad files."""
    if not isinstance(path, str) or not os.path.isfile(path):
        return [], [], [f"{what} not found: {path}"]
    try:
        cols, rows = read_csv(path, delimiter)
    except (OSError, UnicodeDecodeError, csv.Error, TypeError) as e:
        return [], [], [f"{what} unreadable: {e}"]
    if not cols:
        return [], [], [f"{what} has no header row: {path}"]
    return cols, rows, ragged_rows(cols, rows, what)


def ragged_rows(cols, rows, what):
    """Rows with fewer or more values than the header (a missing or extra comma): ISC would reject the file or
    load a wrong account, so stop before uploading."""
    errs = []
    for n, row in enumerate(rows, start=2):  # line 1 is the header
        if any(v is None for k, v in row.items() if k is not None):
            errs.append(f"{what} line {n} has fewer values than the header ({len(cols)} columns): missing a comma or value")
        elif None in row:
            errs.append(f"{what} line {n} has more values than the header ({len(cols)} columns)")
    return errs[:5]


def duplicate_account_problems(rows, id_column, merging, what):
    """The same account id on two rows is one account only when row merging is on; otherwise it is a mistake."""
    if merging or not id_column:
        return []
    seen, dups = set(), []
    for row in rows:
        key = norm(row.get(id_column) or "")
        if key and key in seen and row.get(id_column) not in dups:
            dups.append(row.get(id_column))
        seen.add(key)
    return [f"{what}: account id '{d}' ({id_column}) appears on more than one row but row merging "
            f"(mergeRows) is off - ISC would keep one of them" for d in dups[:5]]


def access_profile_problems(aps):
    if aps is None:
        return []
    if not isinstance(aps, list):
        return ["accessProfiles must be a list"]
    errs, seen = [], set()
    for i, ap in enumerate(aps):
        if not isinstance(ap, dict):
            errs.append(f"accessProfiles[{i}] must be a mapping")
            continue
        if problem := name_problem(ap.get("name")):
            errs.append(f"accessProfiles[{i}].name {problem}")
        elif norm(ap["name"]) in seen:
            errs.append(f"accessProfiles[{i}] duplicate name: {ap['name']}")
        else:
            seen.add(norm(ap["name"]))
        vals = ap.get("entitlementValues")
        if not (isinstance(vals, list) and vals and all(isinstance(v, str) and v.strip() for v in vals)):
            errs.append(f"accessProfiles[{i}].entitlementValues must be a non-empty list of strings")
    return errs


def source_app_problems(app):
    """Checks common to connectors that create a source and then an application with access profiles."""
    errs = []
    check_text(errs, app, "sourceName", required=False)
    check_text(errs, app, "application", required=False)
    return errs + access_profile_problems(app.get("accessProfiles"))


def duplicates(label, names):
    groups = {}
    for n in names:
        if isinstance(n, str) and n.strip():
            groups.setdefault(norm(n), []).append(n)
    return [f"duplicate {label}: {v[0]}" for v in groups.values() if len(v) > 1]
