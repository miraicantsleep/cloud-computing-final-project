#!/usr/bin/env python3
"""Manage and verify the Role 3 Service Catalog (flavors, images, quotas, CaaS, and portal).

Reads VDC_API, VDC_USER, VDC_PASS (a provider account), and optional VDC_PORTAL / VDC_CONTAINERS.

    python3 manage_catalog.py sync-flavors [--pricing provider/pricing.json]
    python3 manage_catalog.py check [--catalog provider/catalog.json] [--portal-url URL]
    python3 manage_catalog.py onboard TENANT --admin USER --password PASS [--tier standard|pipeline|dev]
    python3 manage_catalog.py set-quota TENANT --tier standard|pipeline|dev
    python3 manage_catalog.py list
"""
import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from set_flavors import load_flavors, set_flavors  # noqa: E402
from vdc_client import ApiError, Vdc  # noqa: E402

QUOTA_KEYS = (
    "max_vms",
    "max_vcpus",
    "max_mem_mb",
    "max_disk_gb",
    "max_tunnels",
    "max_ips",
    "max_ports",
    "max_floating_ips",
)


def default_portal_url(api_url):
    if os.environ.get("VDC_PORTAL"):
        return os.environ["VDC_PORTAL"].rstrip("/")
    parsed = urllib.parse.urlsplit(api_url)
    return f"{parsed.scheme}://{parsed.hostname}:8080"


def load_catalog(path):
    with open(path) as f:
        return json.load(f)


def resolve_pricing_path(catalog_path, catalog):
    rel = catalog.get("flavors_file", "pricing.json")
    return rel if os.path.isabs(rel) else os.path.join(os.path.dirname(os.path.abspath(catalog_path)), rel)


def get_json_url(url, timeout=15):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return r.status, json.loads(r.read() or b"null")


def check_catalog(vdc, catalog, pricing_path, portal_url, fetch_url=get_json_url):
    """Return list of (component, ok, detail) checks against live API, CaaS, and Portal."""
    checks = []

    # 1. Flavors vs pricing.json
    wanted_flavors = {f["name"]: f for f in load_flavors(pricing_path)}
    live_flavors = {f["name"]: f for f in vdc.api("GET", "/provider/flavors")}
    flavor_diffs = []
    for name, exp in wanted_flavors.items():
        got = live_flavors.get(name)
        if not got:
            flavor_diffs.append(f"missing {name}")
            continue
        for k, v in exp.items():
            if got.get(k) != v:
                flavor_diffs.append(f"{name}.{k}={got.get(k)}!=expected({v})")
    checks.append(("flavors", not flavor_diffs, ", ".join(flavor_diffs) if flavor_diffs else f"{len(wanted_flavors)} match pricing.json"))

    # 2. Images vs catalog.json
    live_images = {i["name"]: i for i in vdc.api("GET", "/provider/images")}
    img_issues = []
    for req_img in catalog.get("images", []):
        name = req_img["name"]
        got = live_images.get(name)
        if not got:
            img_issues.append(f"missing {name}")
        elif got.get("mem_mb", 999999) > req_img["min_mem_mb"]:
            img_issues.append(f"{name} mem_mb={got.get('mem_mb')}>{req_img['min_mem_mb']}")
    checks.append(("images", not img_issues, ", ".join(img_issues) if img_issues else ", ".join(sorted(live_images))))

    # 3. Container service config
    ctr_cfg = vdc.containers("GET", "/config")
    exp_ctr = catalog["container_service"]
    ctr_issues = []
    for key in ("host_image", "host_flavor", "max_hosts", "reserve_mb", "host_ports"):
        if ctr_cfg.get(key) != exp_ctr[key]:
            ctr_issues.append(f"{key}={ctr_cfg.get(key)}!=expected({exp_ctr[key]})")
    checks.append((
        "vdc-containers",
        not ctr_issues,
        ", ".join(ctr_issues) if ctr_issues else (
            f"host_image={ctr_cfg['host_image']} host_flavor={ctr_cfg['host_flavor']} "
            f"max_hosts={ctr_cfg['max_hosts']} reserve_mb={ctr_cfg['reserve_mb']}"
        ),
    ))

    # 4. Portal config & add-on wiring
    portal_issues = []
    try:
        st_cfg, p_cfg = fetch_url(portal_url.rstrip("/") + "/config.json")
        if st_cfg != 200 or not (isinstance(p_cfg, dict) and p_cfg.get("api")):
            portal_issues.append(f"/config.json unexpected ({st_cfg}, {p_cfg})")
        st_add, p_add = fetch_url(portal_url.rstrip("/") + "/addon/addons")
        required_addons = catalog.get("portal", {}).get("required_addons", [])
        missing_addons = [a for a in required_addons if a not in (p_add or [])]
        if st_add != 200 or missing_addons:
            portal_issues.append(f"/addon/addons missing {missing_addons}")
    except (OSError, ValueError, urllib.error.URLError) as e:
        portal_issues.append(str(e))
    checks.append((
        "vdc-portal",
        not portal_issues,
        ", ".join(portal_issues) if portal_issues else f"public_api configured, addons={p_add}",
    ))

    return checks


def quota_for_tier(catalog, tier):
    tiers = catalog["quota_tiers"]
    if tier not in tiers:
        raise ValueError(f"unknown tier {tier!r}; choose from {', '.join(sorted(tiers))}")
    return {k: tiers[tier][k] for k in QUOTA_KEYS}


def ensure_tenant(vdc, name, admin_user, admin_password, quota, display_name="", internet=True):
    """Idempotently onboard a tenant and ensure its quota matches. Returns 'created' | 'updated' | 'unchanged'."""
    existing = {t["name"]: t for t in vdc.api("GET", "/provider/tenants")}
    if name not in existing:
        body = {
            "name": name,
            "display_name": display_name,
            "admin_username": admin_user,
            "admin_password": admin_password,
            "internet": internet,
            "quota": quota,
        }
        vdc.api("POST", "/provider/tenants", body)
        return "created"
    current_q = {k: existing[name]["quota"].get(k) for k in QUOTA_KEYS}
    if current_q != quota:
        vdc.api("PUT", f"/provider/tenants/{urllib.parse.quote(name, safe='')}/quota", quota)
        return "updated"
    return "unchanged"


def cmd_sync_flavors(vdc, args):
    wanted = load_flavors(args.pricing)
    for name, status in set_flavors(vdc, wanted):
        print(f"{name}: {status}")
    return 0


def cmd_check(vdc, args):
    catalog = load_catalog(args.catalog)
    pricing_path = resolve_pricing_path(args.catalog, catalog)
    portal_url = args.portal_url or default_portal_url(vdc.bases["api"])
    checks = check_catalog(vdc, catalog, pricing_path, portal_url)
    failed = False
    for name, ok, detail in checks:
        mark = "PASS" if ok else "FAIL"
        print(f"[{mark}] {name}: {detail}")
        if not ok:
            failed = True
    return 1 if failed else 0


def cmd_onboard(vdc, args):
    catalog = load_catalog(args.catalog)
    quota = quota_for_tier(catalog, args.tier)
    status = ensure_tenant(
        vdc,
        args.tenant,
        args.admin,
        args.password,
        quota,
        display_name=args.display_name,
        internet=not args.no_internet,
    )
    print(f"{args.tenant}: {status} (tier={args.tier})")
    return 0


def cmd_set_quota(vdc, args):
    catalog = load_catalog(args.catalog)
    quota = quota_for_tier(catalog, args.tier)
    vdc.api("PUT", f"/provider/tenants/{urllib.parse.quote(args.tenant, safe='')}/quota", quota)
    print(f"{args.tenant}: quota set to tier={args.tier}")
    return 0


def cmd_list(vdc, _args):
    print("=== Flavors ===")
    for f in vdc.api("GET", "/provider/flavors"):
        print(f"  {f['name']:15s} {f['vcpus']} vCPU  {f['mem_mb']:4d} MB  {f['disk_gb']:2d} GB  ${f['price_per_hour']:.4f}/hr")
    print("=== Images ===")
    for i in vdc.api("GET", "/provider/images"):
        print(f"  {i['name']:15s} type={i['type']}  min_mem={i['mem_mb']} MB  disk={i['disk']}  user={i['user']}")
    print("=== Tenants ===")
    for t in vdc.api("GET", "/provider/tenants"):
        q, u = t["quota"], t["usage"]
        print(
            f"  {t['name']:15s} vni={t['vni']} {t['subnet']:16s} "
            f"vms={u['vms']}/{q['max_vms']} mem={u['mem_mb']}/{q['max_mem_mb']}MB ports={u['ports']}/{q['max_ports']}"
        )
    return 0


def build_parser():
    p = argparse.ArgumentParser(description="Service Catalog administration and verification")
    sub = p.add_subparsers(dest="cmd", required=True)

    sf = sub.add_parser("sync-flavors", help="sync flavors with pricing.json")
    sf.add_argument("--pricing", default=os.path.join(HERE, "pricing.json"))
    sf.set_defaults(func=cmd_sync_flavors)

    ck = sub.add_parser("check", help="verify flavors, images, container service, and portal")
    ck.add_argument("--catalog", default=os.path.join(HERE, "catalog.json"))
    ck.add_argument("--portal-url", default="")
    ck.set_defaults(func=cmd_check)

    ob = sub.add_parser("onboard", help="idempotently create a tenant and apply a quota tier")
    ob.add_argument("tenant")
    ob.add_argument("--admin", required=True)
    ob.add_argument("--password", required=True)
    ob.add_argument("--tier", default="standard")
    ob.add_argument("--display-name", default="")
    ob.add_argument("--no-internet", action="store_true")
    ob.add_argument("--catalog", default=os.path.join(HERE, "catalog.json"))
    ob.set_defaults(func=cmd_onboard)

    sq = sub.add_parser("set-quota", help="apply a quota tier to an existing tenant")
    sq.add_argument("tenant")
    sq.add_argument("--tier", required=True)
    sq.add_argument("--catalog", default=os.path.join(HERE, "catalog.json"))
    sq.set_defaults(func=cmd_set_quota)

    ls = sub.add_parser("list", help="list flavors, images, and tenants")
    ls.set_defaults(func=cmd_list)
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        vdc = Vdc.from_env()
        return args.func(vdc, args)
    except KeyError as e:
        print(f"manage_catalog: missing {e.args[0]} (set VDC_API, VDC_USER, VDC_PASS)", file=sys.stderr)
        return 1
    except (ApiError, OSError, ValueError) as e:
        print(f"manage_catalog: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
