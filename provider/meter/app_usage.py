#!/usr/bin/env python3
"""Metric command for vdc_meter.py: usage of the apps on the PaaS, read from the container service.

    app_usage.py app-hours   TENANT APP VALUE            running replicas <app>-<n> (confirmed by their host)
    app_usage.py requests    TENANT APP VALUE            router log lines since the last round
    app_usage.py customers   TENANT APP/CUSTOMER VALUE   the same, per X-Customer value ("-": none)

The newest msec counted per router is kept in <state dir>/paas-<mode>.json, and only newer
lines are counted; the first round only records it. The state dir is APP_USAGE_STATE, else
STATE_DIRECTORY (set by systemd for the meter service). Without one, requests and customers
count nothing, so a trial `vdc_meter.py --check` does not use up the requests of the next round.
A router whose logs cannot be read is skipped this round and keeps its mark.
"""
import argparse
import json
import math
import os
import re
import sys
import time
import urllib.parse
from collections import Counter

from meter_api import all_containers, containers, is_running, run

LOG_LINES = 5000                                         # the most the logs call returns

# What the PaaS must keep (paas/paas.py follows it): containers <app>-<n> and <app>-router, and
# one router log line per request: `paas <msec> <status> <customer>`.
CONTAINER_NAME = re.compile(r"^([a-z][a-z0-9]*)-(\d+|router)$")


def parse_container_name(name):
    """(app, replica number or "router") for a PaaS container name, else None"""
    m = CONTAINER_NAME.match(name)
    if not m:
        return None
    return m.group(1), ("router" if m.group(2) == "router" else int(m.group(2)))


def parse_log_line(line):
    """(msec, customer) of a router log line, or None; a leading docker timestamp is dropped"""
    parts = line.split()
    if parts and parts[0] != "paas":
        parts = parts[1:]
    if len(parts) != 4 or parts[0] != "paas" or not parts[2].isdigit():
        return None
    try:
        msec = float(parts[1])
    except ValueError:
        return None
    return (msec, parts[3]) if math.isfinite(msec) else None


def count_new(text, mark):
    """(Counter of customer -> lines newer than mark, the new mark)"""
    counts, newest = Counter(), mark
    for line in text.splitlines():
        parsed = parse_log_line(line)
        if parsed and parsed[0] > mark:
            counts[parsed[1]] += 1
            newest = max(newest, parsed[0])
    return counts, newest


def app_hours(listing):
    hours = Counter()
    for c in listing:
        parsed = parse_container_name(c["name"])
        if parsed and parsed[1] != "router" and is_running(c):
            hours[(c["tenant"], parsed[0])] += 1
    return hours


def routers(listing):
    for c in listing:
        parsed = parse_container_name(c["name"])
        if parsed and parsed[1] == "router":
            yield c, parsed[0]


def unread_mark(old, running, first, now):
    """the mark of a router whose log was not read this round"""
    if old is not None:
        return old
    if running and first:
        return now                   # nothing to go by on the first round: count from now on
    return None


def read_log(logs, tenant, router):
    try:
        return logs(tenant, router)
    except (OSError, ValueError) as e:
        print(f"app_usage: logs of {tenant}/{router}: {e}", file=sys.stderr)
        return None


def new_requests(listing, logs, marks, now):
    """({(tenant, app, customer): n}, marks); marks is None on the first round"""
    first = marks is None
    old_marks, marks, counted = marks or {}, {}, Counter()
    for c, app in routers(listing):
        tenant, router = c["tenant"], c["name"]
        old = old_marks.get(tenant, {}).get(router)
        running = is_running(c)
        text = read_log(logs, tenant, router) if running else None
        if text is None:
            mark = unread_mark(old, running, first, now)
        else:
            counts, mark = count_new(text, old or 0)
            if not first:
                for customer, n in counts.items():
                    counted[(tenant, app, customer)] += n
        if mark is not None:
            marks.setdefault(tenant, {})[router] = mark
    return counted, marks


def state_path(mode):
    folder = os.environ.get("APP_USAGE_STATE") or os.environ.get("STATE_DIRECTORY")
    return os.path.join(folder, f"paas-{mode}.json") if folder else None


def load_marks(path):
    try:
        with open(path) as f:
            marks = json.load(f)
    except (OSError, ValueError):
        return None
    return marks if isinstance(marks, dict) else None


def save_marks(path, marks):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(marks, f)
    os.replace(tmp, path)


def rows(mode, listing, logs, path, now):
    """[(tenant, label, value)] for one round; the marks are saved before anything is printed"""
    if mode == "app-hours":
        return [(t, app, n) for (t, app), n in sorted(app_hours(listing).items())]
    if path is None:
        print("app_usage: no state dir (APP_USAGE_STATE or STATE_DIRECTORY): nothing counted",
              file=sys.stderr)
        return []
    counted, marks = new_requests(listing, logs, load_marks(path), now)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    save_marks(path, marks)
    if mode == "requests":
        totals = Counter()
        for (t, app, _), n in counted.items():
            totals[(t, app)] += n
        return [(t, app, n) for (t, app), n in sorted(totals.items())]
    return [(t, f"{app}/{customer}", n) for (t, app, customer), n in sorted(counted.items())]


def fetch_logs(tenant, name):
    query = urllib.parse.urlencode({"tail": LOG_LINES, "tenant": tenant})
    return containers(f"/{urllib.parse.quote(name)}/logs?{query}")["logs"]


def main(argv=None):
    ap = argparse.ArgumentParser(description="PaaS usage lines for vdc_meter.py")
    ap.add_argument("mode", choices=("app-hours", "requests", "customers"))
    mode = ap.parse_args(argv).mode
    for tenant, label, value in rows(mode, all_containers(), fetch_logs, state_path(mode), time.time()):
        print(tenant, label, value)


if __name__ == "__main__":
    run("app_usage", main)
