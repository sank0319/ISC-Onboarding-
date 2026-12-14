# Status snapshot: 2026-12-14

The schedule against reality. "Verified" means seen working on the client's sandbox tenant `iampru-dev`. "Built" means
written and passing the offline tests and the offline rehearsal only. "Planned" means not started. Update the date when
you change this page.

## Connectors

| `connectorType` | Status | What is still missing |
|---|---|---|
| `delimited` (File Based) | **Verified** on `iampru-dev`: source, schema, correlation, upload, requestable entitlements, application and access profile (`Sample-FileBased-App-CICD`) | account count and correlation result checked in the UI; the separate entitlement (group) file is built but its result is not what the client's sources show (see the delimited README) |
| `sqlloader` | **Verified** on `iampru-dev` with the `default` template (`Sample-SqlLoader-App-CICD`); `client` template built and rehearsed offline | the `client` template run on the tenant; a repeat run with the final names; the account count in the UI |
| `jdbc` | **Source creation verified** on `iampru-dev` with dummy database details and `createOnly` (`Sample-JDBC-App-CICD`: source, cluster, schema, correlation, repeat run reuses it) | real database details and `JDBC_PASSWORD` from the client; aggregation, entitlements, application and access profile; driver JAR handling |
| `ad` | Built | design after the client's answers (create a source or reuse `Pru AD`); governance-group name length limit and self-approval behaviour on the tenant |
| `api` | **Source, schema and correlation verified** on `iampru-dev` (`Demo-API-App-CICD`: `web-services-angularsc` on the IAMPru Non-Prod Cluster, `createOnly`, public test API; post-deploy verification green) | a real API and its credentials; aggregation, entitlements, application and access profile |
| `windows` | **Source and correlation verified** on `iampru-dev` (`Demo-Windows-App-CICD`: `windows-local-angularsc`, `createOnly`, dummy host; the connector's own 27-attribute schema is kept, correlation `uid` to `sAMAccountName`) | a test host reachable from the cluster and its credentials; aggregation, entitlements (`groups`), application and access profile |
| `linux` | **Source and correlation verified** on `iampru-dev` (`Demo-Linux-App-CICD`: `linux-angularsc`, `createOnly`, dummy host; the connector's own 14-attribute schema is kept, correlation `uid` to `username`) | a test host reachable from the cluster and its credentials; aggregation, entitlements (`groups`), application and access profile |

## Workflows

| Workflow | Status |
|---|---|
| `isc-onboarding.yml` | Verified on `sandbox` (real runs, repeat runs, dry runs). Real runs start only from `main`; run logs are committed only when the repository is private |
| `isc-connectivity-test.yml` | Verified (credentials from Vault only) |
| `isc-discover.yml` | Verified: connectors, sources, one source (now with its correlation), and `entitlements` (a source's schemas and entitlements) |
| Post-deploy verification (`verify.py`, a step of `isc-onboarding.yml`) | Verified on `iampru-dev` (it caught a real mismatch while the API demo was built) |
| Offline rehearsal (`isc-rehearsal.yml`) | Runs the tests and the offline rehearsal on pull requests, no credentials |

## Safety

- The pipeline never changes a source it did not create: new sources carry "Onboarded via pipeline" in the description, and
  an existing source without it is refused unless the app sets `adoptExisting: true`.
- Credentials come from Vault only (key `isc/sandbox`); the workflows no longer pass `ISC_*` secrets or variables.
- `sandbox-readonly` is not truly read-only unless it has its own read-only API client.

## Tests

The offline suite (`python -m pytest -q tests`) needs no tenant, credentials or network: 887 tests. Passing it means the
code and docs agree with each other; the verified rows above are what has been seen on the tenant.

## Open items

- Confirm with the client team: correlation for File Based, SQL Loader and JDBC (`uid` to `Correlation_Key` / `CORRELATION_KEY` is what the pipeline writes and discover reads back).
- JDBC: a test database reachable from the IAMPru Non-Prod Cluster, a read-only user, the driver details, and where the password lives.
- AD: whether apps create a source or reuse `Pru AD`, and why `Pru AD` is failing.
- Clean-up of the test objects (`-CICD` sources, applications and access profiles) by the client team.
- Housekeeping: delete the legacy `ISC_*` GitHub secrets, destroy the old Vault versions, make the repository private, restrict environment deployment branches to `main`.
- Production: Vault role and path, `data/production/` feeds, required reviewers.

The evidence to attach per application is in [`validation-evidence.md`](validation-evidence.md).
