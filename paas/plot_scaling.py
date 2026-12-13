#!/usr/bin/env python3
"""Render an SVG elasticity chart (RPS, Replicas, and Container Hosts) from autoscaler CSV."""
import argparse
import csv
import html
import os
import sys


def load_csv(path):
    rows = []
    with open(path, newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            rows.append({
                "elapsed_s": float(r["elapsed_s"]),
                "rps": float(r["rps"]),
                "replicas": int(r["replicas"]),
                "container_hosts": int(r["container_hosts"]),
                "action": r.get("action", "hold"),
            })
    if not rows:
        raise ValueError(f"no data rows in {path}")
    return rows


def _polyline(points, color, width=2.5):
    pts = " ".join(f"{x:.1f},{y:.1f}" for x, y in points)
    return f'<polyline fill="none" stroke="{color}" stroke-width="{width}" points="{pts}"/>'


def _step_points(xs, ys):
    if not xs:
        return []
    pts = [(xs[0], ys[0])]
    for i in range(1, len(xs)):
        pts.append((xs[i], ys[i - 1]))
        pts.append((xs[i], ys[i]))
    return pts


def render_svg(rows, title="PaaS Elasticity: Request Rate, Replicas, and Container Hosts"):
    width, height = 920, 560
    left, right = 72, 36
    plot_w = width - left - right

    p1_top, p1_h = 68, 190
    p2_top, p2_h = 310, 190

    t_min = rows[0]["elapsed_s"]
    t_max = max(rows[-1]["elapsed_s"], t_min + 1.0)
    max_rps = max(max(r["rps"] for r in rows) * 1.15, 5.0)
    max_cnt = max(max(max(r["replicas"], r["container_hosts"]) for r in rows) + 1, 3)

    def x_of(t):
        return left + ((t - t_min) / (t_max - t_min)) * plot_w

    def y1_of(rps):
        return p1_top + p1_h - (rps / max_rps) * p1_h

    def y2_of(val):
        return p2_top + p2_h - (val / max_cnt) * p2_h

    xs = [x_of(r["elapsed_s"]) for r in rows]
    rps_pts = [(xs[i], y1_of(rows[i]["rps"])) for i in range(len(rows))]
    rep_pts = _step_points(xs, [y2_of(r["replicas"]) for r in rows])
    host_pts = _step_points(xs, [y2_of(r["container_hosts"]) for r in rows])

    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
        '<rect width="100%" height="100%" fill="#ffffff"/>',
        f'<text x="{left}" y="36" font-family="sans-serif" font-size="18" font-weight="bold" fill="#111827">{html.escape(title)}</text>',
    ]

    # Top panel: RPS
    out.append(f'<text x="{left}" y="{p1_top - 10}" font-family="sans-serif" font-size="13" font-weight="bold" fill="#1d4ed8">Request Rate (RPS)</text>')
    for tick in range(5):
        val = max_rps * tick / 4.0
        y = y1_of(val)
        out.append(f'<line x1="{left}" y1="{y:.1f}" x2="{width - right}" y2="{y:.1f}" stroke="#e5e7eb" stroke-width="1"/>')
        out.append(f'<text x="{left - 8}" y="{y + 4:.1f}" text-anchor="end" font-family="sans-serif" font-size="11" fill="#6b7280">{val:.1f}</text>')
    out.append(f'<rect x="{left}" y="{p1_top}" width="{plot_w}" height="{p1_h}" fill="none" stroke="#9ca3af"/>')
    out.append(_polyline(rps_pts, "#2563eb", 2.5))

    # Bottom panel: Replicas and Container Hosts
    out.append(f'<text x="{left}" y="{p2_top - 10}" font-family="sans-serif" font-size="13" font-weight="bold" fill="#111827">Replicas &amp; Container Hosts</text>')
    for val in range(max_cnt + 1):
        y = y2_of(val)
        out.append(f'<line x1="{left}" y1="{y:.1f}" x2="{width - right}" y2="{y:.1f}" stroke="#e5e7eb" stroke-width="1"/>')
        out.append(f'<text x="{left - 8}" y="{y + 4:.1f}" text-anchor="end" font-family="sans-serif" font-size="11" fill="#6b7280">{val}</text>')
    out.append(f'<rect x="{left}" y="{p2_top}" width="{plot_w}" height="{p2_h}" fill="none" stroke="#9ca3af"/>')
    out.append(_polyline(rep_pts, "#059669", 2.8))
    out.append(_polyline(host_pts, "#d97706", 2.2))

    # Legend for bottom panel
    lx = width - right - 260
    ly = p2_top - 14
    out.append(f'<line x1="{lx}" y1="{ly}" x2="{lx + 20}" y2="{ly}" stroke="#059669" stroke-width="3"/>')
    out.append(f'<text x="{lx + 26}" y="{ly + 4}" font-family="sans-serif" font-size="12" fill="#111827">Replicas</text>')
    out.append(f'<line x1="{lx + 100}" y1="{ly}" x2="{lx + 120}" y2="{ly}" stroke="#d97706" stroke-width="3"/>')
    out.append(f'<text x="{lx + 126}" y="{ly + 4}" font-family="sans-serif" font-size="12" fill="#111827">Container Hosts</text>')

    # X-axis ticks
    for tick in range(6):
        t = t_min + (t_max - t_min) * tick / 5.0
        x = x_of(t)
        out.append(f'<line x1="{x:.1f}" y1="{p2_top + p2_h}" x2="{x:.1f}" y2="{p2_top + p2_h + 5}" stroke="#6b7280"/>')
        out.append(f'<text x="{x:.1f}" y="{p2_top + p2_h + 20}" text-anchor="middle" font-family="sans-serif" font-size="11" fill="#6b7280">{t:.0f}s</text>')
    out.append(f'<text x="{left + plot_w / 2:.1f}" y="{height - 14}" text-anchor="middle" font-family="sans-serif" font-size="12" fill="#374151">Elapsed Time (seconds)</text>')
    out.append("</svg>")
    return "\n".join(out) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description="Plot autoscaler CSV to SVG")
    ap.add_argument("csv_path", help="input CSV produced by autoscaler.py")
    ap.add_argument("-o", "--output", default="scaling.svg", help="output SVG path")
    ap.add_argument("--title", default="PaaS Elasticity: Request Rate, Replicas, and Container Hosts")
    args = ap.parse_args(argv)
    rows = load_csv(args.csv_path)
    parent = os.path.dirname(os.path.abspath(args.output))
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(args.output, "w", encoding="utf-8") as f:
        f.write(render_svg(rows, title=args.title))
    print(f"wrote {args.output} ({len(rows)} points)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
