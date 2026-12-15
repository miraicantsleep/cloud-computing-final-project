#!/usr/bin/env python3
"""Format vdc.py plan and Ansible --check --diff output, masking the campus host,
writing to GITHUB_STEP_SUMMARY, and posting a comment on the pull request.
"""
import argparse
import json
import os
import re
import sys
import urllib.parse
import urllib.request

ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


def sanitize_output(text, api_url=""):
    cleaned = ANSI_RE.sub("", text or "")
    host = urllib.parse.urlsplit(api_url or "").hostname or ""
    if host:
        cleaned = cleaned.replace(host, "<lab-pc>")
    return cleaned.strip()


def format_markdown(vdc_plan, ansible_plan, api_url=""):
    vdc_clean = sanitize_output(vdc_plan, api_url) or "(no output)"
    ans_clean = sanitize_output(ansible_plan, api_url) or "(no output)"
    return (
        "## PaaS Infrastructure Plan (read-only)\n\n"
        "### `vdc.py plan`\n"
        f"```text\n{vdc_clean}\n```\n\n"
        "### `ansible-playbook site.yml --check --diff`\n"
        f"```text\n{ans_clean}\n```\n"
    )


def _read_optional(path):
    if not path or not os.path.isfile(path):
        return ""
    with open(path, encoding="utf-8", errors="replace") as f:
        return f.read()


def post_pr_comment(repo, pr_number, token, body):
    url = f"https://api.github.com/repos/{repo}/issues/{pr_number}/comments"
    payload = json.dumps({"body": body[:60000]}).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.status


def main(argv=None):
    ap = argparse.ArgumentParser(description="Publish sanitized PaaS plan to summary and PR")
    ap.add_argument("--vdc-plan", default="")
    ap.add_argument("--ansible-plan", default="")
    args = ap.parse_args(argv)

    md = format_markdown(
        _read_optional(args.vdc_plan),
        _read_optional(args.ansible_plan),
        api_url=os.environ.get("VDC_API", ""),
    )

    summary_path = os.environ.get("GITHUB_STEP_SUMMARY", "")
    if summary_path:
        with open(summary_path, "a", encoding="utf-8") as f:
            f.write(md)

    repo = os.environ.get("GITHUB_REPOSITORY", "")
    pr_num = os.environ.get("PR_NUMBER", "")
    token = os.environ.get("GH_TOKEN", "")
    if repo and pr_num and token:
        status = post_pr_comment(repo, pr_num, token, md)
        print(f"Posted PR #{pr_num} plan comment (HTTP {status})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
