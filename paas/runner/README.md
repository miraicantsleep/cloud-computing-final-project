# CI runner on the campus PC (normal path)

The brief puts the GitHub Actions runner on **a campus PC outside the cluster**: a sixth device,
not one of the five cluster laptops, running no spoke VM. The same machine is the demo client.

"Outside the cluster" does not mean "no access". The runner never touches the hub, the spokes or
the underlay. It reaches the cloud like a customer, through the published ports on `<lab-pc>`:
cloud API `:36100` (`vdc.py`), PaaS API (`paas.py deploy`), guest SSH ports `:4600x` (Ansible) and
the app URL (smoke test). A VPS with no route to the campus network cannot do that.

**Current state (2026-12-19):** the runner `lab-pc-runner` runs on the hub host `<lab-pc>`
(runbook Procedure 6), because the team had no sixth device. The phases below move it.

## Phase 1: Device
- [ ] A computer on the campus network that is not a cluster laptop and runs no spoke VM
      (a lab PC, or a sixth laptop from the group)
- [ ] Linux on it: Ubuntu/Debian (native, WSL or a VM)
- [ ] It reaches `<lab-pc>` and the internet

Done when: `curl http://<lab-pc>:36100/docs` from it returns `200`.

## Phase 2: Install
What it needs: Docker, git, curl, OpenSSH client, Python 3 + `pyyaml`, `ansible-core` +
`community.general`, the kit's `iac-lab` folder, the GitHub Actions runner (label `vdc`).
Not needed: KVM, QEMU, `cluster.sh`, the underlay switch, the join bundle.

- [ ] Copy the kit's `iac-lab` folder and this repo to the campus PC
- [ ] Run the setup script (installs everything above, copies `iac-lab` to
      `/opt/cloud2023/iac-lab`, registers the runner as a service):

```bash
REPO_URL=https://github.com/<owner>/<repo> \
RUNNER_TOKEN=$(gh api -X POST repos/<owner>/<repo>/actions/runners/registration-token --jq .token) \
IAC_LAB_SRC=~/cloud2023/iac-lab \
./paas/runner/setup_runner.sh
```

Done when: the runner shows **online** under Settings → Actions → Runners.

## Phase 3: GitHub settings
- [ ] Repository variable `IAC_LAB` = `/opt/cloud2023/iac-lab`
- [ ] Keep `VDC_API`, `PAAS_URL` and all secrets as they are (`VDC_USER`, `VDC_PASS`,
      `PAAS_TOKEN`, `SAAS_SECRET`, `VDC_SSH_KEY`). If a secret is ever reset from Windows, set it
      byte-exact (no CRLF line endings).

Done when: the variables page shows the new `IAC_LAB`.

## Phase 4: Test the pipelines
- [ ] From the campus PC: `curl` the PaaS API `/health` and the app `/health` (both `200`)
- [ ] Run `paas-infra-pipeline` by hand (Actions → Run workflow): apply and idempotence green
- [ ] Run `saas-pipeline` by hand: test, build_and_push, deploy_staging, deploy_production green

Done when: both runs are green and their job logs show the new runner's name.

## Phase 5: Retire the hub-host runner
- [ ] On `<lab-pc>`, in `~/actions-runner`:
      `sudo ./svc.sh stop && sudo ./svc.sh uninstall && ./config.sh remove --token <removal token>`
      (`gh api -X POST repos/<owner>/<repo>/actions/runners/remove-token --jq .token`)
- [ ] Delete the offline Proxmox runner `vdc-campus` (Settings → Actions → Runners)
- [ ] Remove the local-edge rule on `<lab-pc>` (only the hub-host runner needed it):
      `sudo iptables -t nat -D OUTPUT -d <lab-pc>/32 -p tcp -m comment --comment vdc-local-edge -j VDC-EDGE`

Done when: only the campus-PC runner is listed, and the pipelines still pass.

## Phase 6: Docs
- [ ] `provider/runbook.md` Procedure 6: runner on the campus PC; drop the local-edge part
- [ ] `report/report.typ` §1 (diagram: runner on `<campus-pc>`) and §7 (trust model: CI secrets
      no longer on the hub host); rebuild `report.pdf`
- [ ] Team log entry (date in UTC, who, what, why)

Done when: runbook, report and log describe the runner on the campus PC.

## Phase 7: Demo readiness
- [ ] Browser and `hey` or `ab` on the campus PC
- [ ] Run once from it: `paas/verify_paas_d3.py`, `provider/acceptance_check.py`, the load test,
      the laptop-pull drill
- [ ] Confirm it is not a laptop the lecturer can pull

Done when: every demo step has been run from the campus PC at least once.
