# D3 PaaS CLI/API and D4 pipeline evidence

Owner: nab (PaaS deploy API/CLI and CI/CD). Addresses are masked: `<lab-pc>` is the main PC's
campus address, `<campus-pc>` is the campus VM outside the cluster that runs the GitHub runner.

## D3: PaaS lifecycle through the HTTP API and CLI (2026-12-15)

Run from `<campus-pc>` with `python3 paas/verify_paas_d3.py --mask-host`, against `paasctrl`
(`PAAS_URL=http://<lab-pc>:47000`, Bearer token). The script deploys a temporary app, exercises
every required command, then deletes the app, so it leaves the tenant as it found it.

```
[PASS] GET /health -> HTTP 200 {"status": "ok", "service": "vdc-paas"}
[PASS] Auth enforcement: GET /apps without token -> HTTP 401
[PASS] deploy (1 replica, STAGE=v1): d3v55879: 1 replicas, campus address <lab-pc>:47002
[PASS] Campus reachability: http://<lab-pc>:47002/ -> HTTP 200 (Server=nginx/1.31.11)
[PASS] list:
d3v55879	replicas=1	router=running	address=<lab-pc>:47002
web	replicas=2	router=running	address=<lab-pc>:47001
[PASS] env view/set/unset/idempotent: initial='STAGE=v1' updated='RELEASE=2' rerun='RELEASE=2\nd3v55879: (unchanged)'
[PASS] rolling update (nginx:1.27-alpine, 2 replicas): d3v55879: 2 replicas, campus address <lab-pc>:47002 -> HTTP 200 (Server=nginx/1.31.11)
[PASS] logs (--replica 1 & --router):
  router: 2026-12-15T13:16:00.935907942Z paas 1797340560.929 200 -
  replica1_lines=5
[PASS] scale down (--scale-down-hosts): d3v55879: 1 replicas
[PASS] delete: d3v55879: deleted
All D3 PaaS CLI & HTTP API checks passed.
```

| Required command | Covered by |
|---|---|
| `deploy <app> <image>` | deploy with 1 replica, then deploy of a new image on the existing app (rolling update) |
| `scale <app> <n>` | 1 → 2 replicas in the second deploy, 2 → 1 with `scale --scale-down-hosts` |
| `logs <app>` | `logs --replica 1` and `logs --router` (router lines carry the metering format) |
| `env <app> KEY=VALUE` | view, set, unset, and a rerun that reports `(unchanged)` |
| `delete <app>` | final cleanup |
| `list` | lists the test app next to the running `web` app |

## D4: pipeline runs on the self-hosted runner

All runs are on the `[self-hosted, vdc]` runner on `<campus-pc>`.

### Stopped by a failing check

Pull request #9 (temporary, closed after the run) added a real campus address to `saas/app.py`.
The SaaS lint step refuses real addresses in the code, so the pipeline stopped at its first job:

| Run | Commit | Job | Result |
|---|---|---|---|
| saas-pipeline 49545920198 | `5fd7a0f` | test | **failure**: `LINT FAIL: app.py:38: campus IP leak` |
| | | build_and_push | skipped |
| | | deploy_staging | skipped |
| | | deploy_production | skipped |

Nothing was built or deployed, so production was never touched.

### Pull request checks on #8

| Run | Commit | Jobs |
|---|---|---|
| saas-pipeline 49544846038 | `c2b7594` | test: success; build, staging and production skipped (pull requests only test) |
| paas-infra-pipeline 49544846277 | `c2b7594` | check: success; plan: success (plan and `--check --diff` posted on the PR); apply skipped |

### Still to record

- **A commit that reached production.** This needs a push to `main` (merging #8): the saas-pipeline
  then builds `saas:<sha>`, deploys staging, smoke-tests it and rolls production.
- **Infrastructure apply and idempotence.** The merge also runs `vdc.py apply` and `site.yml`; the
  pipeline fails unless `vdc.py plan` shows nothing left and the second playbook run reports
  `changed=0`.
