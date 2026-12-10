# Agent 1 — infrastructure verification, 2026-12-10

Repository: `Maximiliamos/torgi`

Baseline inspected: `d9b52adcaffff96f24af932f07d89a36feefd15d` (main).

This is an evidence log for Agent 1's infrastructure, backup, deployment and acceptance work. A successful CI run is not treated as production deployment evidence.

## 1. Backup / Restore — verified

GitHub Actions run [#101](https://github.com/Maximiliamos/torgi/actions/runs/48626594120) completed successfully.

Evidence from the backup job log:

- PostgreSQL source version: 17.11.
- Source and isolated restore encoding: UTF8.
- Source and isolated restore collation/ctype: `en_US.utf8`.
- Source schema revision and restored schema revision: `4ef5a6b7c8d9`.
- Custom-format dump size: 1,186,150,250 bytes.
- Isolated restore result: `restore_verification=passed`.
- Restored critical-table count tuple matched the pre-dump count tuple.
- SHA-256: `6656be05551ae2b62cf3fe878e36d3303359b1fbe04f4914fba83bb80d9a7131`.
- Map storage anomaly: false.
- Superseded C: backup roots were removed only after the verified D: backup passed restore and checksum checks.

The source database changed while the dump was running. The restore matched the captured pre-dump count snapshot; post-dump source counts differed. This is recorded as concurrent source activity, not as a restore mismatch.

Status: `PRODUCTION VERIFIED` for the isolated backup/restore drill represented by run #101. This does not guarantee that future backup runs will succeed.

## 2. Runner diagnostics — production run succeeded; serialization defect fixed in this PR

The post-deployment diagnostics workflow completed successfully in run [#3](https://github.com/Maximiliamos/torgi/actions/runs/48630867978):

- runner service: Running;
- DNS, TCP/443 and HTTPS checks: successful for all probed endpoints;
- failed endpoints: 0;
- likely route interference: false;
- snapshot persistence: successful.

The diagnostic output exposed two reporting defects. First, `Test-NetConnection.SourceAddress` can be a `MSFT_NetIPAddress` CIM object. Casting the object itself to string persisted a CIM/WMI descriptor instead of the actual IP address. Second, the health boolean depended only on endpoint reachability; it could remain true if the Actions runner service was missing or not running.

This PR adds `ConvertTo-IpAddressString` to both the reusable PowerShell diagnostics script and the workflow's inline probe. It reads the CIM object's `IPAddress` property when present and retains a string fallback for scalar/.NET address values. Both code paths now record local and remote address values. The health result also requires the Actions runner service to be present and in `Running` state; the new `runner_service_healthy` field makes that condition explicit. The diagnostic exits non-zero if endpoint checks fail or the runner service is unhealthy. These changes do not alter routing, VPN, firewall or runner configuration.

Regression tests assert that both code paths use the conversion helper, persist scalar local/remote address fields, and fail closed when the runner service is not running.

Status: the initial implementation passed CI run #5419 (all nine jobs). A docs-only update triggered run #5420, whose PostgreSQL integration job failed before pytest because the main branch still uses ubuntu-26.04 and its apt refresh did not provide the Ubuntu package index containing `libegl1`. This is the known base-branch issue addressed by PR #1386, which pins the Python/PostgreSQL jobs to ubuntu-24.04 without skipping tests. The final service-health change requires a fresh CI run after PR #1386 is merged/rebased. Post-merge production verification is still required. The production network snapshot itself is already healthy.

## 3. S3 / map delivery

PR #1376 is merged into main. It correctly treats the S3 manifest as not applicable when production map delivery is configured for DB/API, while preserving fail-closed checks when object storage is enabled.

Production verification is still pending because the main deployment below was blocked before rollout.

## 4. Production deployment — intentionally blocked by active ingestion

For main SHA `d9b52adcaffff96f24af932f07d89a36feefd15d`:

- Home deploy run [#529](https://github.com/Maximiliamos/torgi/actions/runs/48629820133) failed at the explicit guard `Refuse production redeploy while nationwide ingestion is active`.
- The active ingestion run had a live heartbeat and an unexpired lease at the time of the check.
- The guard prevented database migration and production worker/container replacement.
- REG.RU and Cloudflare deployments failed closed while waiting for successful Home deployment of the exact SHA.
- Public WEB smoke, Production functional acceptance, P11 and S5 were skipped downstream.

This is not evidence of a deployment defect in Docker or the web bundle. It is a deliberate safety hold. Do not bypass it or terminate the active import to force deployment.

Status: `BLOCKED — ACTIVE INGESTION`. Recheck only after the durable ingestion run reaches a terminal state and its lease is no longer active. Then deploy the exact current main SHA and verify Home → Cloudflare/REG.RU → Public WEB → Production functional → P11 → S5.

## 5. Consolidated acceptance/CI PR

PR [#1386](https://github.com/Maximiliamos/torgi/pull/1386) consolidates the former #1383 and #1384 work:

- restore automatic P11 push acceptance behind exact-SHA Home deployment;
- make P11 map validation respect DB/API versus S3 configuration;
- trigger S5 after exact-SHA Production reliability as well as P11 and Production functional gates;
- pin SQLite/PostgreSQL test jobs to Ubuntu 24.04 and keep EGL installation/tests enabled.

The latest PR CI run [#5418](https://github.com/Maximiliamos/torgi/actions/runs/48632061198) completed successfully. All reported jobs passed, including PostgreSQL integration, SQLite, Python lint/types, database migrations, WEB checks/build, Docker smoke and Windows desktop smoke.

PR #1386 remains open. Its CI success is not production acceptance. Merge and exact-SHA production evidence are still required.

## 6. Runner IP serialization correction

PR [#1387](https://github.com/Maximiliamos/torgi/pull/1387) contains the CIM IP-address serialization fix, the workflow update, two regression tests and this evidence report. Production reliability CI run [#5419](https://github.com/Maximiliamos/torgi/actions/runs/48637050115) completed successfully across all nine jobs, including the full SQLite suite (2,692 passed), PostgreSQL integration, Python lint/types, WEB checks/build, migrations and both Docker smoke jobs.

Status: `CI GREEN / AWAITING MERGE`. After merge and a safe deployment, run the diagnostic workflow again and verify that `source_address` and `remote_address` are scalar IP strings in the persisted snapshot.

## Remaining Agent 1 work

1. Merge PR #1386 after repository-owner review.
2. Wait for active nationwide ingestion to complete naturally.
3. Re-run Home deployment for the exact main SHA; do not bypass the safety guard.
4. Verify Cloudflare and REG.RU deployment on the same SHA.
5. Obtain successful Public WEB, Production functional, P11 and S5 evidence on that SHA.
6. Verify that the S3/DB-API delivery mode is reported correctly in production Reliability.
7. Re-run runner diagnostics after the scalar-address fix is deployed and inspect persisted IP fields.
8. Update this report and the central repair execution log with the exact deployed SHA and artifact/run links.
