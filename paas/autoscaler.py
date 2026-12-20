#!/usr/bin/env python3
"""RPS-based auto-scaler for PaaS apps on vdc-containers.

Reads router stdout logs (`paas <msec> <status> <customer>`), scales replicas up/down
with hysteresis and cooldown, removes empty container hosts on scale-down, and logs
time-series metrics to CSV for D4 graphing.
"""
import argparse
import csv
import dataclasses
import math
import os
import signal
import sys
import time
import urllib.parse
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "provider"))
from paas import AppError, app_containers, check_app_name, heal, scale  # noqa: E402
from router import router_name  # noqa: E402
from vdc_client import ApiError, Vdc  # noqa: E402

CSV_FIELDS = ("timestamp_utc", "elapsed_s", "rps", "replicas", "container_hosts", "action")


def parse_paas_timestamps(log_text):
    """Extract UNIX epoch timestamps (seconds) from router `paas <msec> ...` log lines."""
    out = []
    for line in log_text.splitlines():
        parts = line.split()
        if parts and parts[0] != "paas":
            parts = parts[1:]
        if len(parts) != 4 or parts[0] != "paas" or not parts[2].isdigit():
            continue
        try:
            msec = float(parts[1])
        except ValueError:
            continue
        if math.isfinite(msec):
            out.append(msec)
    return out


def compute_rps(timestamps, now, window):
    """Compute average requests per second over the trailing `window` seconds."""
    if window <= 0:
        raise ValueError("window must be positive")
    cutoff = now - window
    count = sum(1 for ts in timestamps if ts > cutoff)
    return count / float(window)


@dataclasses.dataclass
class ScalerState:
    up_streak: int = 0
    down_streak: int = 0
    last_scale_up: float = -1e18
    last_scale_down: float = -1e18
    last_request: float = 0.0            # newest router request seen at the previous poll


def router_rps(state, timestamps, window):
    """Requests per second over the `window` ending at the newest router request.

    The window is anchored to the router's own clock (its newest request) rather than this PC's, so
    a campus PC whose clock is off by more than the window (seen: 15 s, NTP off) still measures the
    real rate. No request newer than at the previous poll means no traffic: 0.
    """
    if not timestamps:
        return 0.0
    newest = max(timestamps)
    if newest <= state.last_request:
        return 0.0
    state.last_request = newest
    return compute_rps(timestamps, newest + 1e-6, window)


def decide_action(
    state,
    rps,
    current_replicas,
    now,
    *,
    min_replicas=1,
    max_replicas=4,
    scale_up_rps=10.0,
    scale_down_rps=2.0,
    up_checks=2,
    down_checks=3,
    cooldown_up=15.0,
    cooldown_down=30.0,
):
    """Decide target replica count using hysteresis, consecutive streaks, and cooldowns."""
    if current_replicas < min_replicas and (now - state.last_scale_up) >= cooldown_up:
        state.last_scale_up = now
        state.up_streak = 0
        state.down_streak = 0
        return min(max_replicas, min_replicas), "scale_up"

    if rps > scale_up_rps:
        state.up_streak += 1
        state.down_streak = 0
    elif rps < scale_down_rps:
        state.down_streak += 1
        state.up_streak = 0
    else:
        state.up_streak = 0
        state.down_streak = 0

    if (
        state.up_streak >= up_checks
        and current_replicas < max_replicas
        and (now - state.last_scale_up) >= cooldown_up
    ):
        state.last_scale_up = now
        state.up_streak = 0
        return min(max_replicas, current_replicas + 1), "scale_up"

    if (
        state.down_streak >= down_checks
        and current_replicas > min_replicas
        and (now - state.last_scale_down) >= cooldown_down
    ):
        state.last_scale_down = now
        state.down_streak = 0
        return max(min_replicas, current_replicas - 1), "scale_down"

    return current_replicas, "hold"


def count_ready_hosts(vdc):
    return sum(1 for h in vdc.containers("GET", "/hosts") if h.get("status") == "ready")


def fetch_router_logs(vdc, app, tail=5000):
    query = urllib.parse.urlencode({"tail": tail})
    return vdc.containers("GET", f"/{urllib.parse.quote(router_name(app), safe='')}/logs?{query}")["logs"]


def step_once(
    vdc,
    app,
    state,
    *,
    window=10.0,
    min_replicas=1,
    max_replicas=4,
    scale_up_rps=10.0,
    scale_down_rps=2.0,
    up_checks=2,
    down_checks=3,
    cooldown_up=15.0,
    cooldown_down=30.0,
    scale_down_hosts=True,
    auto_heal=False,
    now=None,
    start_time=None,
):
    """Run one autoscaler evaluation cycle and return a metric dict."""
    check_app_name(app)
    now = time.time() if now is None else now
    start_time = now if start_time is None else start_time

    actions = []
    if auto_heal:
        healed = heal(vdc, app)
        if healed["repaired_replicas"] or healed["recreated_router"]:
            actions.append("heal")

    parts = app_containers(vdc, app)
    current_replicas = len(parts["replicas"])
    if current_replicas == 0:
        raise AppError(f"no running replicas for app {app}")

    log_text = fetch_router_logs(vdc, app)
    timestamps = parse_paas_timestamps(log_text)
    rps = router_rps(state, timestamps, window)

    target, decision = decide_action(
        state,
        rps,
        current_replicas,
        now,
        min_replicas=min_replicas,
        max_replicas=max_replicas,
        scale_up_rps=scale_up_rps,
        scale_down_rps=scale_down_rps,
        up_checks=up_checks,
        down_checks=down_checks,
        cooldown_up=cooldown_up,
        cooldown_down=cooldown_down,
    )

    if decision != "hold":
        changed = scale(vdc, app, target, scale_down_hosts=scale_down_hosts)
        if changed:
            actions.append(decision)
            current_replicas = target

    hosts = count_ready_hosts(vdc)
    action_str = "+".join(actions) if actions else "hold"
    return {
        "timestamp_utc": datetime.fromtimestamp(now, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "elapsed_s": round(now - start_time, 1),
        "rps": round(rps, 2),
        "replicas": current_replicas,
        "container_hosts": hosts,
        "action": action_str,
    }


def _open_csv(path):
    if not path:
        return None, None
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    need_header = not os.path.exists(path) or os.path.getsize(path) == 0
    f = open(path, "a", newline="", encoding="utf-8")
    writer = csv.DictWriter(f, fieldnames=CSV_FIELDS)
    if need_header:
        writer.writeheader()
        f.flush()
    return f, writer


def run_loop(vdc, args):
    state = ScalerState()
    start_time = time.time()
    stop = False

    def _on_signal(signum, frame):
        nonlocal stop
        stop = True

    old_int = signal.signal(signal.SIGINT, _on_signal)
    old_term = signal.signal(signal.SIGTERM, _on_signal)
    csv_file, writer = _open_csv(args.csv)
    try:
        while True:
            tick_start = time.time()
            try:
                row = step_once(
                    vdc,
                    args.app,
                    state,
                    window=args.window,
                    min_replicas=args.min_replicas,
                    max_replicas=args.max_replicas,
                    scale_up_rps=args.scale_up_rps,
                    scale_down_rps=args.scale_down_rps,
                    up_checks=args.up_checks,
                    down_checks=args.down_checks,
                    cooldown_up=args.cooldown_up,
                    cooldown_down=args.cooldown_down,
                    scale_down_hosts=not args.keep_empty_hosts,
                    auto_heal=args.heal,
                    now=tick_start,
                    start_time=start_time,
                )
                print(
                    f"{row['timestamp_utc']} t={row['elapsed_s']:>6.1f}s "
                    f"rps={row['rps']:>6.2f} replicas={row['replicas']} "
                    f"hosts={row['container_hosts']} action={row['action']}",
                    flush=True,
                )
                if writer is not None:
                    writer.writerow(row)
                    csv_file.flush()
            except (ApiError, AppError, OSError) as e:
                print(f"autoscaler: warning: {e}", file=sys.stderr, flush=True)

            if args.once or stop:
                break
            elapsed = time.time() - tick_start
            sleep_for = max(0.0, args.interval - elapsed)
            while sleep_for > 0 and not stop:
                step = min(0.5, sleep_for)
                time.sleep(step)
                sleep_for -= step
            if stop:
                break
    finally:
        signal.signal(signal.SIGINT, old_int)
        signal.signal(signal.SIGTERM, old_term)
        if csv_file is not None:
            csv_file.close()


def build_parser():
    p = argparse.ArgumentParser(description="RPS auto-scaler for PaaS apps on vdc-containers")
    p.add_argument("app", help="PaaS application name")
    p.add_argument("--min-replicas", type=int, default=1)
    p.add_argument("--max-replicas", type=int, default=4)
    p.add_argument("--scale-up-rps", type=float, default=10.0)
    p.add_argument("--scale-down-rps", type=float, default=2.0)
    p.add_argument("--window", type=float, default=10.0, help="trailing seconds for RPS calculation")
    p.add_argument("--interval", type=float, default=5.0, help="polling interval in seconds")
    p.add_argument("--up-checks", type=int, default=2, help="consecutive checks > scale-up-rps")
    p.add_argument("--down-checks", type=int, default=3, help="consecutive checks < scale-down-rps")
    p.add_argument("--cooldown-up", type=float, default=15.0)
    p.add_argument("--cooldown-down", type=float, default=30.0)
    p.add_argument("--keep-empty-hosts", action="store_true", help="skip deleting empty container hosts")
    p.add_argument("--heal", action="store_true", help="automatically replace lost replicas/router")
    p.add_argument("--csv", help="write scaling time-series CSV to this path")
    p.add_argument("--once", action="store_true", help="run a single evaluation cycle and exit")
    return p


def main(argv=None, vdc=None):
    args = build_parser().parse_args(argv)
    if args.min_replicas < 1 or args.max_replicas < args.min_replicas:
        print("autoscaler: require 1 <= min-replicas <= max-replicas", file=sys.stderr)
        return 1
    if args.scale_down_rps >= args.scale_up_rps:
        print("autoscaler: require scale-down-rps < scale-up-rps (hysteresis)", file=sys.stderr)
        return 1
    if vdc is None:
        try:
            vdc = Vdc.from_env()
        except KeyError as e:
            print(f"autoscaler: set {e.args[0]} in the environment", file=sys.stderr)
            return 1
    run_loop(vdc, args)
    return 0


if __name__ == "__main__":
    sys.exit(main())
