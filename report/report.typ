// Final report: Build a Cloud Provider on vdc-cluster.  Build: typst compile --root . report/report.typ report.pdf
// Rule 6: no real IP addresses. Campus addresses are written <lab-pc>, <campus-pc>, <laptop-N>.
#import "architecture.typ": architecture

#set document(title: "Final Project: A Cloud Provider on vdc-cluster")
#set page(paper: "a4", margin: (x: 1.9cm, y: 1.8cm), numbering: "1")
#set text(font: ("Libertinus Serif", "New Computer Modern"), size: 10pt)
#set par(justify: true, leading: 0.55em)
#set heading(numbering: "1.")
#show heading.where(level: 1): set block(above: 1.1em, below: 0.6em)
#show raw: set text(size: 8.3pt)
#show table: set text(size: 8.6pt)
#set table(inset: 4pt, stroke: 0.4pt + luma(150))

#let todo(body) = box(fill: rgb("#fff3cd"), inset: (x: 4pt, y: 2pt), radius: 2pt)[*To be written by the owner:* #body]
#let ev(path) = text(7.8pt, raw(path))
#let shot(path, cap, w: 100%) = figure(image("../evidence/screenshots/" + path, width: w), caption: cap)

#align(center)[
  #text(16pt, weight: "bold")[Final Project: A Cloud Provider on vdc-cluster]
  #v(2pt)
  Cloud Computing 2026 #h(1em)·#h(1em) Team: nab, nas, fib, nat, bas #h(1em)·#h(1em) Demo batch 21/22 Dec 2026
]
#v(4pt)
All evidence is in the team repository under #ev("evidence/"); files from the physical cluster (19 Dec) are in
#ev("evidence/physical/"), earlier rehearsal files (Proxmox VMs standing in for the laptops) are the
#ev("evidence/*.md") files. Campus addresses are masked as `<lab-pc>`, `<campus-pc>`, `<laptop-N>`.

#outline(depth: 1, indent: 1em)

= Architecture

#architecture

Every layer is a normal customer of the layer below it. The PaaS runs in tenant `paas` with a tenant account and
calls only the cloud API and the container service API; the SaaS is deployed only through the PaaS CLI
(#ev("saas/deploy.py") → #ev("paas/paas.py")); CI logs in as the same tenant on every run. Placement and pricing
happen in the provider layer: the scheduler policy `spreadok` (the kit's `spread` without the two spokes that cannot
boot guests) puts container hosts on different laptops, and every VM-hour is metered per node.

= The five characteristics × the layers

#table(
  columns: (auto, 1fr, 1fr, 1fr),
  table.header([*Characteristic*], [*IaaS / CaaS provider*], [*PaaS*], [*SaaS*]),
  [On-demand self-service],
    [a customer logs in to the portal, starts a VM and an nginx container and reads the invoice with no provider action: #ev("d2-acceptance.txt"), #ev("d1-04…07*.png")],
    [`paas.py deploy/scale/env/logs/delete/list` against the PaaS API with the team's token: #ev("d3-paas-cli.txt"); IaC rebuilds the PaaS from an empty tenant: #ev("d3-paas-bootstrap.txt")],
    [customers sign up themselves (`POST /api/signup`), no operator: #ev("d4-saas-deploy.txt"), smoke test in #ev("d4-pipeline-runs.txt")],
  [Broad network access],
    [`/docs`, portal and guest SSH (`<lab-pc>:46000`) from `<campus-pc>`: #ev("d1-02, d1-05*.png"); container on `<lab-pc>:47000`: #ev("d3-container-web.txt")],
    [each app gets one campus URL through its router (`<lab-pc>:47003` for CloudNotes); PaaS API on `<lab-pc>:47001`: #ev("d3-paas-api.txt")],
    [CloudNotes in a browser or `curl` from campus; two customers in parallel: #ev("d4-saas-deploy.txt"), #ev("d5-laptop-pull.txt")],
  [Resource pooling],
    [one tenant network over all laptops (Geneve); a test guest on every laptop (team log 10:31); container hosts placed by `spreadok`],
    [replicas of one app on different container hosts on different laptops (hv501, hv304, hv401): #ev("d5-laptop-pull.txt") placement line],
    [all customers share the same replicas and one store app; every query filters on the customer, cross-customer reads return 404 (unit test + smoke test)],
  [Rapid elasticity],
    [container hosts created and deleted on demand by the container service (`--max-hosts 6`), 2 → 4 → 2 in the load test],
    [autoscaler on router requests/s: replicas 1 → 3 → 1: #ev("d4-load-test.txt"), #ev("d4-scaling.svg")],
    [the SaaS follows its PaaS app: 4 315 of 4 323 requests answered during scale up and down: #ev("d4-load-test.txt")],
  [Measured service],
    [VM-hours per flavor (kit) + `vdc_meter.py`: container vCPU-hours (billed), container-hours, tunnel-hours, VM-hours per node: #ev("d2-meter-report.txt"); invoice: #ev("d2-acceptance.txt")],
    [`paas-app-replica-hours` and `paas-app-requests` per app (router logs): #ev("d4-usage-3-levels.txt")],
    [`saas-customer-requests` per customer from the `X-Customer` header: #ev("d4-usage-3-levels.txt")],
)

= Service catalog and pricing

#table(
  columns: (auto, auto, auto, auto, auto, 1fr),
  table.header([*Flavor*], [*vCPU*], [*RAM*], [*Disk*], [*USD/h*], [*Basis*]),
  [tiny], [1], [256 MB], [2 GB], [0.0026], [AWS EC2 t3 on-demand: 0.0104 per GiB-hour of RAM],
  [small], [1], [512 MB], [5 GB], [0.0052], [same rate],
  [medium], [2], [1024 MB], [10 GB], [0.0104], [same rate],
  [container-host], [2], [1024 MB], [10 GB], [0], [the containers on it are billed instead],
)

Containers are billed per reserved vCPU-hour at 0.04048 (AWS Fargate list price), public tunnels at 0.0225 per
hour (ALB hour). Prices follow a public cloud so customers can compare; RAM is the scarce resource on 2 GB spokes,
so VMs are priced by RAM. Quota tiers: `standard` (4 VMs, 2 GB RAM, 5 campus ports), `dev` (6 VMs, 8 GB, 10 ports,
for the PaaS tenant), `pipeline` (CI). Images: `cirros` (tests) and `alpine` 3.22 (cloud-init; also the
container-host image). Full catalog: #ev("provider/service_catalog.md"); prices in #ev("provider/pricing.json");
`manage_catalog.py check` confirms flavors, images, container service and portal match it. An example invoice for
December (customer `d1user`): VM charges 0.0082 + container vCPU-hours 0.0051 = 0.0133 USD (#ev("d2-acceptance.txt")).

= Elasticity

*Rule* (#ev("paas/autoscaler.py")): requests per second at the app's nginx router over a 10 s window; scale up
above 8 req/s (one check), down below 1 req/s (two checks), cooldowns 5 s up / 10 s down, 1–3 replicas. A replica
reserves 400 MB of a container host's 1 GB, so new replicas need new hosts; the container service creates them and
`spreadok` places them on other laptops. Empty hosts are deleted on scale-down.

*Load test* (#ev("d4-load-test.txt")): `hey -z 300s -c 4 -q 4` from `<campus-pc>` against production `/health`.

#figure(image("../evidence/physical/d4-scaling.svg", width: 92%),
  caption: [Physical cluster, 19 Dec 12:24–12:33 UTC: replicas 1 → 2 → 3 and container hosts 2 → 3 → 4 under
  ≈ 16 req/s, back to 1 and 2 within 35 s after the load stopped. The straight segments in the request-rate panel
  are gaps: the autoscaler does not sample while it waits for a new host.])

#table(columns: (auto, 1fr),
  [Requests], [4 323 in 300 s, 14.4 req/s average; 4 315 × `200`, 8 × connection refused (0.19 %, while the router was reloaded at a scale step); average latency 0.23 s, slowest 2.27 s],
  [Scale-up time], [84 s and 140 s per step, almost all of it booting a new container host and installing Docker],
  [Scale-down], [3 → 2 → 1 replicas and 4 → 3 → 2 hosts 15–35 s after the load stopped],
)

*What limited us.* (1) Spoke RAM: spokes have 2 GB, a container host 1 GB, so one host per spoke, and two of laptop
2's three spokes cannot boot guests; with one host per tenant already used by staging, `--max-replicas 3` was the
practical limit. (2) Host boot time: a scale step takes minutes, so the rule needs a lower threshold or a warm
spare host. (3) The meter: router request counts are lost when a scale step replaces the router container (the
`saas` router counted 462 of 4 323 requests; the shared store, which every health check reads, counted 4 473).

= The laptop pull

*Drill* (#ev("d5-laptop-pull.txt")), 19 Dec 12:42 UTC: we could not walk to the laptops, so the underlay link of
spoke hv501 (`<laptop-5>`) was taken down from inside the spoke for 240 s, a cable pull that repairs itself. hv501
was the worst case at that moment: it carried the `saas` router, the store's router and one replica; the store
replica itself was on hv401. A probe from `<campus-pc>` read `/health` and one customer's notes every 2 s.

#table(columns: (auto, 1fr),
  table.header([*t*], [*What happened*]),
  [0 s], [link down],
  [7 s], [first failed probe from campus (the router was on hv501): *noticed by the probe before the hub*],
  [25 s], [`hubctl nodes`: hv501 `NotReady`; runbook Procedure 4 started from `<campus-pc>`],
  [42–99 s], [`heal saasdb` and `heal saas` failed with 409: the container service still listed the lost host as ready and tried to reach it over SSH],
  [187 s], [second round: `heal saasdb` recreated the store's router on hv304; `heal saas` again 409 (`saas-1 exists`)],
  [240 s], [link back (by the drill itself), hv501 `Ready`],
  [300 s], [probes OK again — because the old routers on hv501 were reachable again, not because the runbook finished],
  [320 s], [Phase E removed the orphaned `ctr-paas-2` domain on hv501 → `503 degraded`: the app still pointed at the old store router],
  [+183 s], [repair with the same commands in order: `heal saasdb`, `heal saas` (deleted the lost host, new replica), `repoint saas --store saasdb`; smoke and isolation test OK; notes written before the pull were still there],
)

*Result.* 293 s user-visible outage, under the 5-minute limit only because the link came back. With the commands in
the right order once the host is marked lost, recovery is about 25 s + 30 s + 183 s ≈ 4 min: inside the limit, but
with little margin. No data was lost (the store replica was on another laptop; a backup is taken before risky work).

*What we would change.* (1) The store's router must not live on a different laptop from the store — or the app
should reach the store replica directly — so losing a router host does not cut off healthy data. (2) `heal` should
first delete the containers of a host the hub marks `NotReady` instead of asking the container service to reach it.
(3) `heal` should run `repoint` itself. (4) Run two routers per app on different laptops behind the same
campus port, so one lost laptop never takes the only router. Until then the demo plan is: run `paas.py heal` for `saasdb` and `saas`, then `repoint`, as soon as
`hubctl nodes` shows `NotReady`, and re-run while it answers 409.

= Contribution ledger

VM-hours hosted per laptop (`vm-hours-by-node`, #ev("d5-ledger-meter.txt")), metered from 11:30 to 13:00 UTC
on 19 Dec, against the work that used them:

#table(columns: (auto, auto, auto, auto, 1fr),
  table.header([*Laptop (owner)*], [*Spokes*], [*VM-hours hosted*], [*by tenant*], [*Comment*]),
  [1 `<lab-pc>` (nas)], [hub only], [1.42 + hub VM, control plane], [d1test], [carries everything not metered: hub VM, cloud API, portal, container service, meter, edge, CI runner],
  [2 `<laptop-2>` (nat)], [hv201–203], [1.42], [d1test], [3 spokes, but only hv201 boots guests],
  [3 `<laptop-3>` (fib)], [hv303, hv304], [1.83], [paas], [PaaS API VM and a container host],
  [4 `<laptop-4>` (bas)], [hv401], [1.08], [paas], [the SaaS store and staging],
  [5 `<laptop-5>` (nab)], [hv501, hv502], [0.50], [paas], [lost its host in the drill (ctr-paas-2)],
)

Used: tenant `d1test` (provider tests, nab) 2.83 VM-hours, tenant `paas` (Part 2, all five) 3.42 VM-hours.
*Is it fair?* Not quite. The hub host carries the whole control plane and the CI runner, which the meter does not
count at all; laptop 2 gives three spokes of RAM of which two are unusable; laptop 4 gives one spoke but holds the
most valuable container (the store). The window is short (1.5 h), so the numbers show the method more than a
verdict. A fair rule would charge the control plane to all tenants and credit each laptop for the RAM it offers
(usable spokes × 2 GB × hours), not only for the guests that happened to land on it.

= Trust model

Every laptop received `vdc-host-bundle.tar` with the cluster's join token and the lab SSH key, and root on a laptop
sees the tenant traffic of its spokes in clear text (Geneve on the underlay is not encrypted). Any team member could
therefore read or change any tenant's traffic, open a console on any guest through the lab key, or join extra
nodes. The CI runner on the hub host holds the PaaS tenant's password and SSH key. A real provider keeps
hypervisors under one operator with audited access, gives each node its own short-lived credential instead of a
shared token, encrypts the underlay (IPsec/WireGuard between hosts), keeps customer keys out of operator reach, and
runs CI outside the data plane with secrets scoped per job.

= Single points of failure

The hub VM (DHCP, DNS, routing, NAT; every tenant network ends there), the hub host `<lab-pc>` (also the edge, the
cloud API, portal, container service, meter and CI runner) and the switch. Inside the PaaS: each app's single router
and the SaaS store app (§5 showed how a router host failure cuts off the store). We would fix the hub host first: it
fails everything at once and is the only campus entry. A second hub host with the edge address moved by VRRP and the
cloud API state replicated would remove it; the switch is cheap to duplicate (two NICs, bonding).

= Individual sections
#set par(justify: false)

== nab — DC operations; PaaS deploy and CI/CD (with bas)

*Built.* Phase 1–2 on the physical cluster with the team (edge allow-list, portal and API addresses after the network
change, scheduler mode, catalog, D1 test), the `spreadok` placement policy after finding that hv202/hv203 cannot boot
guests, the meter service, the D2 acceptance check that uses only the customer's account
(#ev("provider/acceptance_check.py")), the IaC rebuild of the PaaS (run 1 from an empty tenant, run 2 changes nothing),
the self-hosted runner and both pipelines on the physical cluster, the load test and the laptop-pull drill. In the
PaaS/SaaS code: one shared store app for all replicas, rolling updates for production, routers that keep their
campus port when they move, `repoint`, and a dedicated IaC key.

*What went wrong.* The first IaC run failed because `tenant.yaml` named a personal SSH key with a passphrase, and
the CI workflows would have overwritten that personal key on a self-hosted runner — both fixed with a dedicated key.
A secret pasted with Windows line endings broke the key file on the runner once. The laptop pull showed that our
heal only works after the container service gives up on the lost host, and that a router on the wrong laptop can
cut off a healthy store.

*Learned.* Test the failure path, not only the happy path: the drill found three design faults that every normal
test had passed. Evidence must be produced as it happens (masked command output), and a self-hosted runner is part
of the trust boundary.

== nas — Network and access; PaaS router and scaling
*Built (from the repository).* Edge and access checks (#ev("evidence/d1-d2-network-access.md")), the nginx router per
app and the request-rate autoscaler with its graph (#ev("evidence/d4-paas-router-scaling.md"),
#ev("evidence/d4-d5-saas-elasticity-and-laptop-pull.md")); owner of the hub host, including the MTU-1500 rebuild.
#todo[what went wrong, what was learned.]

== fib — Service catalog; SaaS application
*Built (from the repository).* The service catalog and quota tiers (#ev("evidence/d1-d2-service-catalog.md")) and
CloudNotes, the multi-tenant notes SaaS (#ev("evidence/d4-saas-app.md")).
#todo[what went wrong, what was learned.]

== nat — Metering and billing; metering for PaaS and SaaS
*Built (from the repository).* The meter configuration and metric commands (#ev("provider/meter/"), #ev("provider/pricing.json")):
VM-hours per node, container(-vCPU)-hours, tunnel-hours, PaaS app replica-hours and requests, SaaS requests per customer.
#todo[what went wrong, what was learned.]

== bas — Capacity and placement; PaaS deploy API/CLI (with nab)
*Built (from the repository).* Placement and container-host limits (`--max-hosts`, scale-down procedure
#ev("provider/scale_down_hosts.py")) and the PaaS deploy API/CLI (#ev("paas/server.py"), #ev("paas/paas.py")).
#todo[what went wrong, what was learned.]

#pagebreak()
#heading(numbering: none)[Appendix A: D1 evidence]

#raw(read("../evidence/physical/d1-cluster.txt"), block: true)
#grid(columns: (1fr, 1fr), gutter: 6pt,
  shot("d1-02-api-docs.png", [`/docs` from `<campus-pc>`]),
  shot("d1-04-portal-tenant-vms.png", [portal, tenant `d1test`: VM with campus SSH port]),
  shot("d1-05-guest-ssh.png", [SSH to the VM through `<lab-pc>:46000`]),
  shot("d1-07-portal-container-submitted.png", [container started from the portal]),
)

#pagebreak()
#heading(numbering: none)[Appendix B: team log]
#text(7pt)[
  #let rows = read("../provider/team-log.md").split("\n").filter(l => l.starts-with("| 20"))
  #table(columns: (1.9cm, 1.5cm, 2.4cm, 2fr, 1.3fr), inset: 2.5pt,
    table.header([*Date (UTC)*], [*Who*], [*Host*], [*Command / action*], [*Why*]),
    ..rows.map(l => l.trim("|").split(" | ").map(c => c.trim().replace("`", "").replace("**", ""))).filter(c => c.len() == 5).flatten()
  )
  Entries before 19 Dec are from the rehearsal on Proxmox VMs standing in for the laptops. Source: #raw("provider/team-log.md").
]
