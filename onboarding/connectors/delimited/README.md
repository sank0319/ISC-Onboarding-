# Delimited File connector (`delimited`)

Creates an ISC **Delimited File** source from a CSV account feed, uploads the feed, and makes the entitlements
requestable. It also serves the "File Based" connector of the schedule: the same connector with the client's columns and row merging (`apps/wave-1/test-filebased.yaml`). Proven on the client's sandbox tenant `iampru-dev`.

| | |
|---|---|
| `connectorType` | `delimited` |
| ISC connector script | `delimited-file-angularsc` (set in [`delimited-template.yaml`](delimited-template.yaml)) |
| Code | [`onboarding/scripts/connectors/delimited.py`](../../scripts/connectors/delimited.py) |
| Virtual appliance cluster | not needed |
| Feed file | yes, one CSV per app (`data/<env>/<source name>.csv`) |
| Status | verified on `iampru-dev` (upload through the File Upload Utility): `Sample-FileBased-App-CICD` |

## File Based
"File Based" in the schedule is this connector with the client's column layout. There is no separate connector or folder for it:
the app is `connectorType: delimited`, in this folder.

| | |
|---|---|
| Test app | [`apps/wave-1/test-filebased.yaml`](apps/wave-1/test-filebased.yaml): `Sample-FileBased-App-CICD`, owner a real alias in the client tenant |
| Feed | [`data/sandbox/Sample-FileBased-App-CICD.csv`](data/sandbox/Sample-FileBased-App-CICD.csv): two accounts |
| Columns | `Account_ID`, `Account_Name`, `Usr_Group`, `Correlation_Key`, `Usr_Entlmt`, `Usr_Permis`, `Last_Login`, `Last_Pwd_Chg` |
| Schema | identity `Account_ID`, display `Account_Name`, entitlement `Usr_Group` (multi-valued) |
| Row merging | `mergeRows: true`, `mergeColumns: [Usr_Group]`, `indexColumns: [Account_ID]`: one row per user per group becomes one account |
| Correlation | `uid` to `Correlation_Key` (applied by the pipeline, read back with *ISC discover* `what = source`) |
| Reference | copied from the client's source `PCA - OneStream` (read with *ISC discover*) |
| Group file | not used, because the client's own File Based sources have none; see "Separate entitlement (group) file" below |

To test it: run **ISC Bulk Onboarding** on `sandbox` with the apps glob
`onboarding/connectors/delimited/apps/wave-1/test-filebased.yaml`, first with `dry_run` on, then off, then once more (the
repeat run must reuse the source and create no duplicate). Check the result with **ISC discover**: `what = source` (connector,
schema, correlation) and `what = entitlements` (entitlements and their links), with the exact source name as `query`.

Verified on `iampru-dev`: source, schema, correlation, upload, requestable entitlements, application and access profile. Not yet
checked: the account count in the ISC UI, which needs someone with UI access.

## What is in this folder
| Path | What it is | Rule |
|---|---|---|
| `delimited-template.yaml` | Keys `connectors.delimited` (the ISC connector script name) and `delimitedConnectorAttributes` (`delimiter`, `hasHeader`). Merged into the global defaults at start-up. | Keep the file name `<type>-template.yaml`; it is found by that pattern. |
| `apps/` | One YAML per application, see [`apps/README.md`](apps/README.md). | Must sit in `apps/` or `apps/wave-N/`; `connectorType` must be `delimited`. |
| `data/` | The feed files, see [`data/README.md`](data/README.md). | `data/sandbox/` and `data/production/`; the file name is `<source name>.csv`. |

## How it works
For each app the pipeline runs these steps in order (shared steps live in
[`onboarder.py`](../../scripts/onboarder.py)):

1. **Validate (no API calls).** Checks the config and the CSV, see "Checks before anything is sent" below.
2. **Find or create the source** named `sourceName` (default `appName`). A new source gets "Onboarded via pipeline" in its
   description. An existing source is reused only if it carries that marker (or the app sets `adoptExisting: true`); an
   existing source without it stops the app, so a client source is never uploaded to or changed by accident. One with a
   different connector also stops the app.
3. **Schema and correlation** are written only when the source was just created, or when the app sets
   `reapplyConfig: true`. The schema comes from the CSV header (or `schema.attributes`).
4. **Upload and aggregate.** With `ISC_UPLOAD_JAR` set, SailPoint's File Upload Utility uploads the file and the
   pipeline waits for accounts to appear. Without it the pipeline calls `load-accounts` and waits for the task.
5. **Make entitlements requestable** with approvals Level 1 = manager, Level 2 = source owner.
6. **Create the application and its access profiles** from `application` and `accessProfiles`.

A dry run (`--dry-run`) never writes and never runs the utility. For a source that does not exist yet it stops after step 2 and
reports what it would create; for an existing source the remaining writes are blocked and logged as `[DRY-RUN]`.

## App YAML reference
```yaml
apps:
  - appName: Test-Delimited-App          # required, unique; also the default source name
    connectorType: delimited             # required
    owner: Sanson.Seah                   # required: identity alias or e-mail of the application owner
    application: Test Delimited App      # optional: ISC application to create
    sourceName: Test-Delimited-App       # optional: defaults to appName; also names the feed file
    reapplyConfig: false                 # optional: true = rewrite schema/correlation on an existing source
    adoptExisting: false                 # optional: true = also work on an existing source that the pipeline did not create
    delimited:
      accountFile: onboarding/connectors/delimited/data/{env}/Test-Delimited-App.csv   # required
      connectorAttributes: {}            # optional: overrides delimiter/hasHeader from the template; the client's sources also set
                                         # mergeRows: true, mergeColumns: [<entitlement column>], indexColumns: [<identity column>]
      entitlementFile: {}                # optional: separate entitlement (group) file, see the last section
      schema:
        identityAttribute: EmployeeID    # required: CSV column that identifies the account
        displayAttribute: UserName       # required: CSV column shown as the account name
        entitlementColumns: [Role]       # required: columns whose values are entitlements
        multiValued: [Role]              # optional: columns holding several values
        attributes: [..]                 # optional: columns to import (default: the whole header)
      correlation:                       # required: how accounts match identities
        - identityAttr: uid
          accountAttr: UserName
    accessProfiles:
      - name: Test Delimited App - Approver
        entitlementValues: [Approver]    # values that must exist in the feed's entitlement columns
```
`{env}` becomes `production` when the run's `ISC_TARGET` is `production`, otherwise `sandbox`.
Working examples: [`apps/wave-1/test-delimited.yaml`](apps/wave-1/test-delimited.yaml) (the original pilot) and
[`apps/wave-1/test-filebased.yaml`](apps/wave-1/test-filebased.yaml) (the client's column layout: `Account_ID`, `Account_Name`, `Usr_Group`,
`Correlation_Key`, `Usr_Entlmt`, `Usr_Permis`, `Last_Login`, `Last_Pwd_Chg`, with row merging on `Usr_Group`).

## Checks before anything is sent
These fail the whole run before the first API call (see `Delimited.validate`):
- `defaults connectors.delimited not set` (the template file is missing or empty)
- `delimited.schema.identityAttribute`, `displayAttribute` or `entitlementColumns` missing
- `delimited.correlation missing`, or an entry without `identityAttr` and `accountAttr`
- `delimited.accountFile` missing, unreadable, empty, with a blank or duplicate header, or no account rows
- a schema, entitlement or correlation column that is not in the CSV header
- the feed path is not `.../connectors/delimited/data/{env}/<source name>.csv` (layout rule in `batch.layout_errors`)

## ISC API calls made
`GET/POST /v3/sources`, `GET/PUT /v3/sources/{id}/schemas`, `GET/PUT /beta/sources/{id}/correlation-config`, `POST /v3/sources/{id}/schemas` (group schema, only with `entitlementFile`),
`POST /v2024/sources/{id}/load-accounts` (only without the utility; `/v3/` returned 404 on an earlier tenant),
`POST /v2025/sources/{id}/load-entitlements` (entitlement file, only without the utility),
`GET /beta/task-status/{id}`, `GET /v3/accounts` (utility path), `GET /beta/entitlements`,
`POST /beta/entitlements/bulk-update`, `PUT /beta/entitlements/{id}/entitlement-request-config`,
`GET/POST/PATCH /v3/access-profiles`, `GET/POST/PATCH /beta/source-apps`.

## Credentials
None are stored here. The pipeline's ISC credentials come from HashiCorp Vault (see the main
[README](../../../README.md#credentials-hashicorp-vault)). The feed contains personal data in production:
`data/production/*.csv` is git-ignored.

## Run and test
- Offline, no tenant: `python onboarding/scripts/onboard.py --offline --apps "onboarding/connectors/delimited/apps/**/*.yaml"`
- Dry run on the tenant: Actions > **ISC Bulk Onboarding**, `target = sandbox`, `dry_run = true`.
- Tests: [`tests/test_validation_files.py`](../../../tests/test_validation_files.py),
  [`tests/test_batch_selection.py`](../../../tests/test_batch_selection.py),
  [`tests/test_uploader.py`](../../../tests/test_uploader.py), [`tests/test_repo_layout.py`](../../../tests/test_repo_layout.py).

## Not yet confirmed
The account count in the ISC UI was never checked (nobody on the project can see the UI). Production has no feed or Vault role yet.

## Where to look
Behaviour: [`delimited.py`](../../scripts/connectors/delimited.py) and [`onboarder.py`](../../scripts/onboarder.py).
Upload: [`uploader.py`](../../scripts/uploader.py). Layout decisions: [`docs/structure.md`](../../../docs/structure.md).
Status: [`docs/status.md`](../../../docs/status.md).

## Separate entitlement (group) file (optional, off by default)

An app can add `delimited.entitlementFile` (`path`, `identityAttribute`, `displayAttribute`) to give its entitlement values
friendly names. The file must be `data/{env}/<source name>-group.csv`. The pipeline then sets the `group.*` connector attributes,
creates or updates the `group` schema, links the entitlement column to it (`isGroup` plus a `schema` reference), and uploads the file
after the accounts (File Upload Utility with `--objectType group` when `ISC_UPLOAD_JAR` is set, otherwise
`POST /v2025/sources/{id}/load-entitlements`). Without `entitlementFile` nothing changes.

What was seen on `iampru-dev`: the upload and the group schema work, and access profiles use the account-level entitlements.
When the link was added to a source whose entitlements already existed, ISC kept two entries per value (the account one with the
raw value, and a separate one with the friendly name and no attribute). Whether a fresh source ends with one merged entitlement
per value has not been confirmed. The client's own File Based sources (for example `PCA - OneStream`) have no group-schema
entitlements and no friendly names, so `test-filebased.yaml` does not use `entitlementFile`. Check a source with
*ISC discover* `what = entitlements` before relying on this.
