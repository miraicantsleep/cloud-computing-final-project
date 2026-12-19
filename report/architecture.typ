// Architecture diagram: the four layers on the five laptops, and the API each layer calls.
#let c-iaas = rgb("#dbeafe")
#let c-paas = rgb("#dcfce7")
#let c-saas = rgb("#fef9c3")
#let c-cust = rgb("#f3e8ff")
#let c-ctl = rgb("#e5e7eb")

#let chip(fill, body) = box(fill: fill, inset: (x: 3pt, y: 2pt), radius: 2pt, stroke: 0.4pt + luma(140))[#text(7pt, body)]
#let laptop(title, sub, ..items) = rect(width: 100%, inset: 4pt, radius: 3pt, stroke: 0.7pt + luma(90))[
  #text(8pt, weight: "bold", title) #h(1fr) #text(6.5pt, fill: luma(80), sub)
  #v(2pt)
  #stack(dir: ttb, spacing: 2pt, ..items.pos())
]
#let arrow(body) = align(center)[#text(7pt)[#sym.arrow.b #body]]

#let architecture = block(width: 100%)[
  #set par(justify: false, leading: 0.45em)
  #show raw: set text(size: 6.6pt)
  // customers and CI
  #grid(columns: (1fr, 1fr), gutter: 6pt,
    rect(width: 100%, fill: c-cust, inset: 4pt, radius: 3pt)[#text(8pt, weight: "bold")[`<campus-pc>` (outside the cluster)]
      #h(1fr) #text(7pt)[browser, `curl`, `hey` load test, `paas.py` CLI, `vdc.py`/Ansible operator]],
    rect(width: 100%, fill: c-cust, inset: 4pt, radius: 3pt)[#text(8pt, weight: "bold")[GitHub]
      #h(1fr) #text(7pt)[repo, GHCR images, Actions → self-hosted runner on `<lab-pc>`]],
  )
  #arrow[campus network (Wi-Fi) → edge on `<lab-pc>`: `:36100` API, `:8080` portal, `:4600x` guest SSH, `:470xx` app ports]
  #grid(columns: (1.35fr, 1fr, 1fr, 0.8fr, 1fr), gutter: 4pt,
    laptop([1 `<lab-pc>`], [nas · hub host, never pulled],
      chip(c-ctl)[`hub` VM: DHCP, DNS, routing, NAT, Geneve ends],
      chip(c-ctl)[cloud API · portal · container svc · meter],
      chip(c-ctl)[edge (iptables DNAT) · CI runner],
      chip(c-iaas)[`d1-vm1` (D1 test VM, on hub)]),
    laptop([2 `<laptop-2>`], [nat],
      chip(c-iaas)[hv201: `ctr-d1test-1`],
      chip(c-ctl)[hv202, hv203: excluded by `spreadok`]),
    laptop([3 `<laptop-3>`], [fib],
      chip(c-paas)[hv303: `paasctrl` (PaaS API)],
      chip(c-paas)[hv304: container host]),
    laptop([4 `<laptop-4>`], [bas],
      chip(c-paas)[hv401: `ctr-paas-1` (store, staging)]),
    laptop([5 `<laptop-5>`], [nab],
      chip(c-paas)[hv501: `ctr-paas-2` (routers, replica)],
      chip(c-paas)[hv502: spare / scale-out]),
  )
  #arrow[underlay switch `10.20.0.0/16` (MTU 1500), tenant networks as Geneve overlays (MTU 1450)]
  #v(2pt)
  #table(columns: (auto, 1fr, 1fr), inset: 3pt, stroke: 0.4pt + luma(150),
    table.header([*Layer*], [*Runs as*], [*Calls only*]),
    table.cell(fill: c-saas)[SaaS], [CloudNotes: replicas + router + one store app (`saasdb`)], [the PaaS CLI/API (`saas/deploy.py` → `paas.py`)],
    table.cell(fill: c-paas)[PaaS], [`paasctrl` VM (deploy API), per app 1 nginx router + N replicas], [cloud API + container service, as tenant `paas`],
    table.cell(fill: c-iaas)[IaaS / CaaS], [tenant VMs and container hosts on spokes], [cloud API → hub (`hubctl`), kit only],
  )
]
