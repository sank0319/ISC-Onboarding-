# Repository structure - decisions from the 2026-11-04 meeting

Source: [meeting notes](meeting-notes/2026-11-04-utility-structure-and-migration.md) (verbatim).
The notes describe the server-side migration utilities; this repo is the CI/CD pipeline, so only the parts that
shape app configs, feed files and pipeline inputs are applied.

## Layout

```
onboarding/
  config/defaults.yaml
  connectors/                      one folder per connector type, each with two folders (agreed layout):
    delimited/
      apps/                        app definitions: the YAMLs that create the applications
        wave-1/test-delimited.yaml wave 1 = one pilot app
        wave-2/                    wave 2 = all remaining apps (created with the first remaining app)
      data/                        app data: the feed files
        sandbox/<source name>.csv
        production/                filled at run time from secure storage (*.csv git-ignored)
    sqlloader/                     same shape: apps/wave-1/, apps/wave-2/, data/ if it is file fed
    ad/                            no waves: apps/<app>.yaml, data/{sandbox,production}/<app>-group.csv
  scripts/
    onboard.py                     CLI entrypoint (main)
    onboarder.py                   shared ISC operations + per-app runner
    batch.py                       load / wave / apps CSV / layout check / validation of a batch
    common.py, validation.py       shared helpers
    connectors/                    one file per connector: delimited.py, sqlloader.py, ad.py, _template.py
docs/examples/                     batch-01.yaml (example, outside the default glob), apps.csv, sample feeds
```

`sqlloader/` exists as a skeleton (`apps/wave-1`, `apps/wave-2`, `data/`) with an inactive sample, `apps/wave-1/sample-sqlloader.yaml.example`, and its own README; it needs the real connector settings in `defaults.yaml` before it validates. `ad/` has no waves; its `data/sandbox/` and `data/production/` folders are created with `.gitkeep` files, and its first real app is still to come.

## Notes -> decisions

| Meeting note | Decision |
|---|---|
| Feed files in separate production and sandbox folders | `data/sandbox/` and `data/production/` inside each connector folder. Feed paths in app YAML use `{env}`; `onboard.py` fills it from `ISC_TARGET` (`production` -> production, anything else -> sandbox). A sandbox run can never read a production feed and vice versa. Production `*.csv` are git-ignored (personal data). |
| Incoming files `source name.csv`, group files `source name-group.csv` | Enforced at validation (`batch.layout_errors`) for configs under `onboarding/connectors/`: account feed = `<sourceName or appName>.csv`; group/entitlement export = `<name>-group.csv` (AD uses the app name for now). |
| Organise application files into connector-based folders, aggregation data inside them | `onboarding/connectors/<type>/`, split into `apps/` (app definitions) and `data/` (feeds, aggregation data); a config must sit in `<its connectorType>/apps/` (checked). Old `onboarding/apps/` and `onboarding/data/` are gone. |
| Separate waves for SQL Loader; delimited has two waves (1 = test one app, 2 = the rest) | `wave-<N>` sub-folders. `--wave N` (workflow input `wave`) runs one wave; no option = all. Waves are a folder convention, so no schema change. |
| Application CSV with application name and type as input; selected apps are created | `--apps-csv file.csv` (workflow input `apps_csv`), columns `applicationName`, `applicationType`. Selects among the configs found, runs them in CSV order. Missing or unknown names, unknown types, type mismatch, duplicates and bad headers stop the run before any API call. |
| Pipeline script calls the stages in sequence | Already how `onboard.py` works (validate -> per app steps). No extra wrapper script. |
| Utilities for sandbox and production; scripts, logs, config, secrets | Scripts in `onboarding/scripts`, config in `onboarding/config`, logs in `onboarding/logs` (bot-committed, untouched), secrets in HashiCorp Vault (README "Credentials"). Sandbox/production separation is the GitHub environment plus the `{env}` feed folder; no second copy of the scripts. |
| Simple validation screenshots now, full SIT later | [validation-evidence.md](validation-evidence.md). |
| (requirement from the team) every future connector gets its own file | `scripts/connectors/<type>.py` auto-registered; JDBC, API, Windows/Linux = add one file plus one config folder. See README "Adding a connector". |

## Deliberately not implemented

| Note | Reason |
|---|---|
| IIQ Easy Transfer (IIQ XML -> CSV), IIQ Export, IIQ Import | Server-side migration tooling. Client lead: CI/CD does not need it, only the CSV files. |
| Sequential analyze / transfer / validate / load / scorecard stages | Same: part of the IIQ migration, not of this pipeline. |
| Migration application-creation and dependency files | Client lead: not required by CI/CD. |
| Temp files, file state, secrets storage folders | The pipeline writes none (state is in ISC; secrets are in Vault). Nothing added to `.gitignore` for them. |
| Active Directory layout | Client lead: AD is implemented differently; to be discussed with the AD engineer. AD keeps its current behaviour and a provisional folder shape (`ad/`, `-group.csv`); revisit after that call. |
| "Views" split during creation | Covered by waves/folders; no separate concept. |
| 2HK 14-day period and manual process | Process discussion with the LBUs, not code. |
| Full SIT | Later phase; only the simple evidence checklist is added. |

## Behaviour changes to be aware of

- The default `--apps` glob is now `onboarding/connectors/*/apps/**/*.yaml` (recursive). `batch-01.yaml` is no longer in it.
- The pilot app's feed moved to `data/sandbox/`; a production run needs `data/production/Test-Delimited-App.csv` (or its own app) and fails validation, before any API call, if it is missing.
