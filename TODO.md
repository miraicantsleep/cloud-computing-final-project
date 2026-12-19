# Project to-do (status 2026-12-19)

`[x]` done · `[ ]` open · evidence paths are in the repo (`evidence/physical/` = physical cluster).
Demo: 21/22 Dec 2026, 08:00–11:00. Roles: nab, nas, fib, nat, bas.

## Deliverables

| # | Deliverable | Status |
|---|---|---|
| D1 | Provider infrastructure | done |
| D2 | Provider service | done (acceptance by a teammate still recommended, Phase 5) |
| D3 | PaaS | done (teammate deploy still open, Phase 6) |
| D4 | SaaS, elasticity, metering | done |
| D5 | Demo and report | open (Phases 8–9) |

## Phase 0: Laptops (homework)
- [x] Every laptop: Linux, nested KVM, enough RAM and disk
- [x] Proxmox rehearsal of the whole build (VMs 701–706) before the physical cluster

Done when: every laptop passes the checklist. **Done.**

## Phase 1: Data center (nab)
- [x] Hub host chosen (`<lab-pc>`, host 1), host-ID and address plan (report §1, `provider/cluster.conf.changes`)
- [x] `cluster.sh init`, `build`, `up` on the hub host (rebuilt for MTU 1500)
- [x] Laptops 2–5 joined (`host init`, `net-up`, `mtu-check`, `spoke add`)
- [x] Every laptop's spokes `Ready`, a test guest on every laptop (`d1-cluster.txt`, team log 10:31)
- [x] hv202/hv203 cannot boot guests: excluded with the `spreadok` policy
- [ ] Find out why hv202/hv203 cannot boot guests (laptop 2) or remove them
- [ ] `cluster.sh autostart on` checked on every laptop (laptop 2 did not come back after a restart)

Done when: `hubctl nodes` shows every laptop's spokes Ready and a guest runs on each laptop. **Done.**

## Phase 2: Access (nas, fib)
- [x] Cloud API and portal running, provider password set
- [x] `edge up`, `EDGE_ALLOW` = campus range; portal and API use the current campus address
- [x] D1 test from `<campus-pc>`: `/docs`, portal login as a test tenant, VM, SSH via guest port (`evidence/screenshots/d1-*`)

Done when (D1): all of the above from a campus PC outside the cluster. **Done.**

## Phase 3: Catalog and container service (fib)
- [x] Flavors, images, default quotas; prices in `provider/pricing.json`
- [x] One-page service catalog (`provider/service_catalog.md`)
- [x] `vdc-containers` with the plain `alpine` host image, connected to the portal
- [x] A tenant runs `nginx` from the portal and reaches it on a campus port (`d3-container-web.txt`)

Done when: nginx from the portal, reachable from campus. **Done.**

## Phase 4: Metering, billing, placement (nat, bas)
- [x] Prices for every flavor
- [x] `vdc_meter.py`: VM-hours, container vCPU-hours, tunnel-hours (+ VM-hours per node, PaaS, SaaS); `--check`, then the loop as service `vdc-meter` (`d4-meter-install.txt`, `d2-meter-report.txt`)
- [x] Scheduler: mode `active`, default `spreadok`; container hosts `--max-hosts 6`
- [x] Scale-down procedure (`provider/scale_down_hosts.py`, `paas.py scale --scale-down-hosts`)
- [x] Provider runbook: add/remove a laptop, onboard a tenant, recover after a lost laptop (`provider/runbook.md`)
- [ ] Runbook Procedure 4: rewrite with the drill's findings (order of `heal`, wait until the host is marked lost, `repoint`)
- [ ] Runbook: start-up checklist for the hub host after a reboot (boot, edge, services, runner, checks)

Done when: prices, meter loop, scheduler, scale-down and runbook exist. **Done** (2 improvements open).

## Phase 5: Acceptance test (whole team)
- [x] Customer acceptance with the customer account only: login, catalog, container, campus URL, usage, invoice (`d2-acceptance.txt`, `provider/acceptance_check.py`)
- [x] Same test by a "new customer" on the Proxmox rehearsal (`evidence/d2-runbook-and-acceptance.md`)
- [ ] A group member who didn't build it signs up through the portal on the physical cluster, without help

Done when (D2): the test passes without the provider touching the customer's tenant. **Done** (teammate run recommended).

## Phase 6: PaaS (nab, bas; router nas)
- [x] CLI/API: `deploy`, `scale`, `logs`, `env`, `delete`, `list` (`d3-paas-cli.txt`)
- [x] One nginx router per app, one campus URL
- [x] Replicas on different container hosts, hosts on different laptops
- [x] IaC builds the PaaS from an empty tenant; a second run changes nothing (`d3-paas-bootstrap.txt`)
- [x] Dedicated IaC key `~/.ssh/vdc_paas_ed25519` (no personal keys)
- [x] Self-hosted runner + infrastructure pipeline: PR plan posted, apply + idempotence on merge (`d4-pipeline-runs.txt`); runner currently on the hub host
- [ ] A teammate who didn't write it deploys a sample app with the CLI and opens it from campus

Done when (D3): a teammate deploys with the CLI and opens the app from campus. **Open: teammate run.**

### Phase 6b: Runner on the campus PC (normal path)
Steps in `paas/runner/README.md`.
- [ ] Device: campus PC outside the cluster, no spoke VM, Linux (native/WSL/VM)
- [ ] Install with `paas/runner/setup_runner.sh` (Docker, Ansible + `community.general`, Python, `iac-lab`, runner label `vdc`)
- [ ] GitHub: variable `IAC_LAB` = `/opt/cloud2023/iac-lab`; other variables and secrets unchanged
- [ ] Both pipelines green by hand on the new runner
- [ ] Retire `lab-pc-runner` on the hub host, delete `vdc-campus`, remove the local-edge rule
- [ ] Runbook Procedure 6, report §1/§7, team log updated

Done when: pipelines run on the campus PC and nothing CI-related is left on the hub host.

## Phase 7: SaaS and elasticity (fib; scaling nas; metering nat)
- [x] CloudNotes deployed on the PaaS with the PaaS CLI only; two customers, data kept apart (`d4-saas-deploy.txt`, smoke test)
- [x] Application pipeline: test → build/push `saas:<sha>` → staging + smoke → production (rolling) with rollback (`d4-pipeline-runs.txt`)
- [x] A commit reached production through the pipeline (run 50485777873)
- [x] A pipeline run stopped by a failing test (run 50487139164, PR #12)
- [x] Scaling loop on router req/s, hosts follow, empty hosts removed (`paas/autoscaler.py`)
- [x] Metering: app-hours and requests per app, usage per SaaS customer (`d4-usage-3-levels.txt`)
- [x] Load test from campus, graph of scale up and down (`d4-load-test.txt`, `d4-scaling.svg`)
- [ ] Router request counts are lost when a scale step replaces the router: fix the meter (or count at the store) so the three levels add up

Done when (D4): one graph up and down, usage at three levels. **Done** (meter accuracy open).

## Phase 8: Demo (whole team)
- [ ] Register the group in a demo batch (sheet)
- [ ] Decide the demo machine (campus PC outside the cluster); not a laptop that can be pulled (this PC hosts laptop 5's spokes)
- [ ] Laptop-pull fixes decided and done (report §5):
  - [ ] the store's router on the same laptop as the store (or the app reaches the store directly)
  - [ ] `heal` drops containers on `NotReady` hosts instead of SSH to them
  - [ ] `heal` runs `repoint` itself
  - [ ] optional: two routers per app on different laptops
- [ ] Laptop-pull drill again after the fixes: recovery under 5 min (first run: 293 s, `d5-laptop-pull.txt`)
- [ ] Rehearse each part with its owner:
  - [ ] Provider, 10 min: nodes, catalog, new tenant live, VM + container from the portal, meter + invoice
  - [ ] PaaS, 5 min: fresh app with the CLI, push a one-line SaaS change through the pipeline
  - [ ] SaaS, 5 min: two customers at the same time, data apart
  - [ ] Elasticity, 5 min: load test, replicas and hosts up, then down
  - [ ] Laptop pull, 5 min: recovery with the runbook while talking it through
- [ ] Servers up before the session (start-up checklist, `hubctl nodes` all Ready)

Done when (D5): the live demo survives the laptop pull.

## Phase 9: Report (whole team)
- [x] Report draft with every required section (`report/report.typ` → `report.pdf`, 5 pages + appendices)
- [x] Characteristics × layers table with evidence files
- [ ] Individual pages: nas, fib, nat, bas write "what went wrong / what I learned" (§9)
- [ ] §5 updated after the second drill; §1/§7 updated if the runner moves (Phase 6b)
- [ ] Rebuild `report.pdf` (`typst compile --root . report/report.typ report.pdf`), max 15 pages + appendices
- [ ] Every member uploads the report to myITS Classroom

Done when: final PDF uploaded by every member.

## Housekeeping
- [ ] Ask the lecturer: runner on the hub host acceptable if Phase 6b is not done?
- [ ] Make the hub host's local-edge rule survive a reboot (only while the runner is on the hub host)
- [ ] Rotate the Proxmox root password and the NABU admin token shared in chat
- [ ] Keep secrets out of the repo (`vdc-keys/` stays outside; `SAAS_SECRET` only in GitHub secrets)
