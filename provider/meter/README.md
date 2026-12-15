# Metering and billing

> Prices for everything the cloud sells, and the meter that measures it: VM-hours, container vCPU-hours, tunnel-hours, and the usage of each app and customer on the platform.

**Assignment reference:**
- "Set prices for every flavor. Configure vdc_meter.py with at least VM-hours, container vCPU-hours and tunnel-hours; run --check, then the loop."
- "Metering: app-hours and requests per PaaS app, and usage per SaaS customer, as vdc_meter.py command metrics."
- "usage reports at three levels (VM-hours, container-hours, app requests)"; "three levels of metering add up".
- Report: "Contribution ledger: for each laptop, the VM-hours it hosted vs the VM-hours its owner's work used."

**Owner:** Metering and billing; Metering for PaaS and SaaS.

## Table of Contents

- [Background](#background)
- [Prices](#prices)
- [Metrics](#metrics)
- [Install](#install)
- [Usage](#usage)
- [Metering contract](#metering-contract)
- [Files](#files)

## Background

The kit bills every running VM at its machine type's price per hour. `vdc_meter.py` (kit folder
`vdc-portal`) adds further metrics, each with its own price: it asks the cloud API every 5 minutes
what is running, stores the samples in its own database and shows the charges on the console's
billing pages and invoices. While the meter is not running, nothing is metered, so it runs as a
systemd service.

`provider/pricing.json` is the one place for prices: the machine types (`flavors`), the meter's
metrics (`metrics`) and the source of each price (`pricing_basis`). `vdc_meter.py` reads it as its
configuration; `set_flavors.py` applies the machine types to the cloud.

## Prices

All prices are USD per hour, from AWS us-east-1 on-demand list prices (retrieved 2026-12-11).

| What is sold | Price | Based on |
|---|---|---|
| VM `tiny` (1 vCPU, 256 MB, 2 GB) | 0.0026 per hour | EC2 t3: 0.0104 per GiB of RAM per hour (t3.nano 0.5 GiB = 0.0052, t3.micro 1 GiB = 0.0104) |
| VM `small` (1 vCPU, 512 MB, 5 GB) | 0.0052 per hour | same rate |
| VM `medium` (2 vCPU, 1024 MB, 10 GB) | 0.0104 per hour | same rate |
| Container | 0.04048 per reserved vCPU per hour | Fargate Linux/x86: 0.000011244 per vCPU-second |
| Public tunnel to a VM | 0.0225 per hour | Application Load Balancer hour |

Sources: [EC2 on-demand pricing](https://aws.amazon.com/ec2/pricing/on-demand/),
[Fargate pricing](https://aws.amazon.com/fargate/pricing/),
[Elastic Load Balancing pricing](https://aws.amazon.com/elasticloadbalancing/pricing/).

The container service runs containers on VMs of its own (container hosts). Those VMs use the
machine type `container-host`, priced 0, so a customer pays for the container and not again for
its host. `container-host` is only for the container service.

An example month (730 hours) for one tenant: a `small` VM all month (730 × 0.0052 = 3.80), one
container of 0.5 vCPU all month (0.5 × 730 × 0.04048 = 14.78) and a tunnel open 100 hours
(100 × 0.0225 = 2.25) give an invoice of 20.83.

## Metrics

| Metric | Counts | Charged | Command |
|---|---|---|---|
| VM-hours (kit) | each running VM, per hour | machine type price | built into the kit |
| `container-vcpu-hours` | vCPUs reserved by each running container, per hour | 0.04048 | `container_usage.py vcpu-hours` |
| `tunnel-hours` | each open public tunnel, per hour | 0.0225 | built into `vdc_meter.py` |
| `container-hours` | running containers, per hour | usage only | `container_usage.py container-hours` |
| `vm-hours-by-node` | running VMs per node that hosts them, per hour | usage only | `vms_by_node.py` |
| `paas-app-replica-hours` | running replicas of each platform app, per hour | usage only | `app_usage.py app-hours` |
| `paas-app-requests` | requests through each app's router | usage only | `app_usage.py requests` |
| `saas-customer-requests` | requests per customer of each app | usage only | `app_usage.py customers` |

Usage-only metrics are priced 0: the VMs and containers behind them are already charged. In the
meter's output the VM column holds the node (`vm-hours-by-node`), the app
(`paas-app-replica-hours`, `paas-app-requests`) or `app/customer` (`saas-customer-requests`, `-`
for requests without a customer).

A container counts only while its host confirms it is running, so the containers of a laptop that
left the cluster stop counting.

## Install

On the main PC, with the cloud and the container service running.

| Step | Command | Expected result | If it fails |
|---|---|---|---|
| 1. Price the machine types | `VDC_API=http://127.0.0.1:36100 VDC_USER=<provider account> VDC_PASS=<password> python3 provider/set_flavors.py` | one line per machine type: `created`, `changed` or `unchanged` | the message names the missing variable or the API's answer |
| 2. Container hosts on `container-host` | start `vdc_containers.py` with `--host-flavor container-host` | new container hosts use `container-host` | `machine type container-host (--host-flavor) does not exist`: run step 1 |
| 3. Meter account | create a provider account for the meter; put `VDC_METER_USER=<name>` and `VDC_METER_PASSWORD=<password>` in `/etc/vdc-meter.env`, `chmod 600` | file readable by root only | the meter refuses accounts that are not providers |
| 4. Check, then run the meter | `sudo provider/meter/install_meter.sh <kit>/vdc-portal` | the `--check` table (what each metric would charge now), then `vdc-meter` active | the check fails: its message names the metric and the reason; nothing is installed |
| 5. Charges in the console | start `portal.py` with `--meter-config <repo>/provider/pricing.json` | billing pages and invoices list the metrics next to VM-hours | the portal user must be able to read `/var/lib/vdc-meter/meter.db` |

Check: `systemctl status vdc-meter` is `active (running)`; after 5 minutes,
`python3 <kit>/vdc-portal/vdc_meter.py --config provider/pricing.json --report` lists samples.

## Usage

| Need | Where |
|---|---|
| Usage report | `vdc_meter.py --config provider/pricing.json --report [--since DATE] [--until DATE] [--tenant NAME]`; console → Billing → Reports (CSV export) |
| Invoice | console → Billing → Invoices: one per tenant and calendar month; print, save as PDF or export CSV |
| Price list | console → Billing → Pricing |
| Audit log | log in as an auditor → Audit log → filters → CSV |

**The three levels add up.** For one app and one period of the report:

| Check | Holds when |
|---|---|
| VMs hold the containers | every hour with `container-hours` for a tenant has its `container-host` VMs in `vm-hours-by-node` (several containers share one host, so the numbers differ) |
| containers ≥ app | `container-hours` ≥ `paas-app-replica-hours` (the router is a container too) |
| app = customers | `paas-app-requests` of the app = the sum of its `saas-customer-requests` rows, `app/-` included |

**Contribution ledger.** In the report, add up `vm-hours-by-node` per laptop (each laptop's nodes)
for the VM-hours it hosted, and per tenant for the VM-hours each person's work used.

## Metering contract

What the platform and the application must keep so their usage is counted
(`app_usage.py` reads it; `paas/paas.py` follows it):

| Item | Rule |
|---|---|
| Replica containers | `<app>-<n>`, app name of lowercase letters and digits |
| Router container | `<app>-router`, one per app |
| Router log | one stdout line per request: `paas <msec> <status> <customer>` (nginx `log_format paas 'paas $msec $status $paas_customer'`) |
| Customer | the app's `X-Customer` response header (letters, digits, `_ . -`); `-` when absent |

The meter reads up to the last 5000 router log lines per round. Requests logged by a router that
is replaced before the next round are not counted.

## Files

| File | Purpose |
|---|---|
| `../pricing.json` | machine types, metrics, prices and their sources |
| `../set_flavors.py` | makes the cloud's machine types match `pricing.json` |
| `install_meter.sh` | runs `vdc_meter.py --check`, then installs the meter as the systemd service `vdc-meter` |
| `meter_api.py` | the commands' shared calls to the cloud API and the container service |
| `container_usage.py` | container vCPU-hours and container-hours per tenant |
| `vms_by_node.py` | running VMs per tenant and node |
| `app_usage.py` | replicas, requests and customer requests per app, from the router logs |
