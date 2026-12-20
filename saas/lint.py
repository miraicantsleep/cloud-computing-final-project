#!/usr/bin/env python3
"""Static lint & sanity checks for the Note App SaaS directory (stdlib only)."""
import os
import py_compile
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REQUIRED_FILES = ("app.py", "store.py", "ui.html", "Dockerfile", "deploy.py", "pipeline.yml", "README.md")
FORBIDDEN_PATTERNS = (
    ("campus IP leak", re.compile(r"\b10\.28\.\d+\.\d+\b")),
    ("hardcoded private key", re.compile(r"BEGIN (?:OPENSSH|RSA|EC) PRIVATE KEY")),
    ("hardcoded database credentials", re.compile(r"postgres(?:ql)?://[^/\s'\"]+:[^@\s'\"]+@")),
)


def check_saas(saas_dir=HERE):
    errors = []
    for fname in REQUIRED_FILES:
        if not os.path.isfile(os.path.join(saas_dir, fname)):
            errors.append(f"missing required file: {fname}")

    for root, _, files in os.walk(saas_dir):
        if "__pycache__" in root:
            continue
        for fname in sorted(files):
            path = os.path.join(root, fname)
            rel = os.path.relpath(path, saas_dir)
            if fname.endswith(".py"):
                try:
                    py_compile.compile(path, doraise=True)
                except py_compile.PyCompileError as e:
                    errors.append(f"syntax error in {rel}: {e.msg}")
            if fname.endswith((".py", ".html", ".md", ".yml", ".yaml")) or fname == "Dockerfile":
                with open(path, encoding="utf-8", errors="replace") as f:
                    for lineno, line in enumerate(f, 1):
                        if len(line.rstrip("\r\n")) > 240 and fname.endswith(".py"):
                            errors.append(f"{rel}:{lineno}: line exceeds 240 chars")
                        for label, pat in FORBIDDEN_PATTERNS:
                            if pat.search(line):
                                errors.append(f"{rel}:{lineno}: {label}")
    return errors


def main():
    errs = check_saas()
    if errs:
        for e in errs:
            print(f"LINT FAIL: {e}", file=sys.stderr)
        return 1
    print("saas lint: OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
