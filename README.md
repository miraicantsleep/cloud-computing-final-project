# Cloud Computing Final Project

> Configuration, code and evidence for a small cloud built on laptops with the vdc-cluster kit, plus a platform and a multi-tenant web application that run on it.

## Table of Contents

- [Background](#background)
- [Install](#install)
- [Usage](#usage)
- [Repository layout](#repository-layout)
- [Maintainers](#maintainers)
- [Contributing](#contributing)

## Background

Final project for the Cloud Computing course: *Build a Cloud Provider on vdc-cluster*.

The cloud runs on five laptops. One machine is the hub and stays in place; the other laptops join
as hosts and can leave at any time. The cloud sells virtual machines and containers: customers
sign up, start them from a web portal or an API, reach them from the campus network, and receive
an invoice for their usage.

On top of the container service runs a small platform. It deploys an app from a container image,
puts a router in front of the app's copies, and adds or removes copies as traffic changes. On that
platform runs a web application shared by several customers, each seeing only their own data. The
application keeps working when a laptop is unplugged.

## Install

Not available yet.

## Usage

Not available yet.

## Repository layout

| Folder | Contents |
|---|---|
| `provider/` | `cluster.conf` changes, service catalog, meter config, scheduler choice, runbook, team log |
| `paas/` | platform code, its infrastructure-as-code, its pipeline file, and a README on how to use it |
| `saas/` | the web application, its deploy script for the platform, and its pipeline file |
| `evidence/` | screenshots, command output, load-test data and graphs |
| `report.pdf` | the final report |

## Maintainers

To be added.

## Contributing

Members of the team only.
