# Status snapshot: 2026-12-14

The schedule against reality. "Verified" means seen working on the client's sandbox tenant `iampru-dev`. "Built" means
written and passing the offline tests and the offline rehearsal only. "Planned" means not started. Update the date when
you change this page.

## Connectors

| `connectorType` | Status | What is still missing |
|---|---|---|
| `delimited` (File Based) | **Verified** on `iampru-dev`: source, schema, correlation, upload, requestable entitlements, application and access profile (`Sample-FileBased-App-CICD`) | account count and correlation result checked in the UI; the separate entitlement (group) file is built but its result is not what the client's sources show (see the delimited README) |
| `sqlloader` | **Verified** on `iampru-dev` with the `default` template (`Sample-SqlLoader-App-CICD`); `client` template built and rehearsed offline | the `client` template run on the tenant; a repeat run with the final names; the account count in the UI |
| `jdbc` | **Real aggregation verified** (16 Dec) on `iampru-dev` against the non-prod DB2 (`Demo-JDBC-App-CICD` on the Non-Prod Cluster): 155 accounts, 23 `ROLE` entitlements; access profiles and application added from the real role values. Earlier source creation verified with dummy details (`Sample-JDBC-App-CICD`) | correlation: the 155 accounts are uncorrelated because `USR_ID` (e.g. `09AM1S01`) matches no identity `uid`; ask the client which identity attribute holds these IDs; the driver JAR is uploaded by hand on the source |
| `ad` | **Verified** (16 Dec) on `iampru-dev` (`Demo-AD-App-CICD`, on the existing `PCA - PRUASIA` source, which is not changed): 3 governance groups, 3 access profiles with Manager to governance-group approval, and the application `Demo AD App CICD` | the client's design (new AD source versus reusing one); the real group list and approvers |
| `api` | **Source, schema and correlation verified** on `iampru-dev` (`Demo-API-App-CICD`: `web-services-angularsc`, `createOnly`, public test API, first created on the IAMPru Non-Prod Cluster; post-deploy verification green) | a real API and its credentials; aggregation, entitlements, application and access profile |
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
- JDBC: (done for the non-prod DB2) the production database, a firewall rule from the production appliance, and who owns the read-only user and its password rotation.
- AD: whether apps create a source or reuse `Pru AD`, and why `Pru AD` is failing.
- Clean-up of the test objects (`-CICD` sources, applications and access profiles) by the client team.
- Housekeeping: delete the legacy `ISC_*` GitHub secrets, destroy the old Vault versions, make the repository private, restrict environment deployment branches to `main`.
- Production: Vault role and path, `data/production/` feeds, required reviewers.

The evidence to attach per application is in [`validation-evidence.md`](validation-evidence.md).

## Checks added after the first real JDBC run (16 Dec)
Shared by every connector that reads its own data (JDBC, API, Windows, Linux; the file-based ones share the accounts report):
- Preflight: a source whose cluster has no virtual appliance is refused before anything is created (dry runs too); a failing ISC connection test stops the run before the long aggregation wait. If the cluster or the test call cannot be read, the run goes on with a warning.
- The aggregation log now carries ISC's own messages plus a short "what to check" list (appliance, firewall, driver jar, credentials).
- After aggregation: accounts loaded and accounts correlated are logged; zero accounts or zero correlated accounts is a warning. `verify.py` checks that accounts exist for every non-`createOnly` source.
- JDBC: the URL's database (db2, oracle, sqlserver, mysql, mariadb, postgresql) picks the driver class and a valid connection-test query unless the app sets its own; a driver that does not belong to the URL is refused.
- `discover.py clusters` lists the virtual appliance clusters with their appliance count. The cluster lookup and the connection test were confirmed on the tenant on 16 Dec (the run logged the cluster status and "connection test passed").
- **Cluster (21 Dec):** every connector that runs on a virtual appliance (JDBC, API, Windows, Linux) now names the Non-Prod Cluster (`d6872115642c4c5e966a928d4312453a`) in its template; the IAMPru Non-Prod Cluster has no appliance. File Based and SQL Loader do not use a cluster, and AD builds on `PCA - PRUASIA`, which already runs on the Non-Prod Cluster.
- `syncCluster: true` on an app moves an existing source that the pipeline created onto the cluster its template names (a `PATCH /v3/sources/{id}` on `/cluster`, **not yet confirmed on the tenant**); it refuses sources the pipeline did not create. `verify.py` now fails a source that runs on another cluster than its template names. The three demo apps (API, Windows, Linux) carry the flag for the first run.
