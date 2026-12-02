# `apps/wave-1/`: wave 1 for the `delimited` connector

Holds the app definitions (one YAML per application, or one file with an `apps:` list) in **wave 1**: the pilot: one application, created first to prove the connector end to end. `--wave 1` runs only this folder.

## Rules
- Only `*.yaml` files are read. A `.yaml.example` file is an inactive sample; copy it and drop `.example` to activate.
- Every entry must have `connectorType: delimited`; the folder name and the type must match, or validation fails.
- `appName` must be unique across the whole batch, and feed paths must use `{env}`
  (`onboarding/connectors/delimited/data/{env}/...`).
- No passwords, tokens or keys in these files; use `secretEnv` where the connector needs one.
- `.gitkeep` keeps the folder in git when it is empty; leave it in place.

## Check a file without a tenant
```
python onboarding/scripts/onboard.py --wave 1 --validate-only
python onboarding/scripts/onboard.py --wave 1 --offline
```
The first only validates; the second rehearses the wave against the in-memory ISC simulator.

## Where to look
The connector: [`../../README.md`](../../README.md). The folder rules: [`../README.md`](../README.md). Connector code:
[`onboarding/scripts/connectors/delimited.py`](../../../../scripts/connectors/delimited.py) (for `api`, `jdbc`, `windows` and `linux`,
the shared base is [`_sourcetemplate.py`](../../../../scripts/connectors/_sourcetemplate.py)).

## What is in here now
`test-delimited.yaml` (the original pilot, `Test-Delimited-App`) and `test-filebased.yaml` (`Sample-FileBased-App-CICD`, the client's File Based layout). Both are active and create real objects on the sandbox tenant when run.
