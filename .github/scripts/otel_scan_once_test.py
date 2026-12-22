#!/usr/bin/env python3
"""security.yml's otel-audit reads the scan of the govulncheck step before it, instead of scanning again.

    python3 .github/scripts/otel_scan_once_test.py [repo-root]

Runs both steps as written, with a stand-in scanner that counts its calls: with `bash -e`, as GitHub runs a step that names no
shell, and with pipefail, as it runs `shell: bash`. The scanner's output and exit code must arrive unchanged, a crash included,
because the audit reports a scan that neither succeeded nor said "No vulnerabilities found". Findings never fail either step.
Then mutants, each of which must be caught. Exits 2 when a step cannot be found.
"""
import os
import subprocess
import sys
import tempfile

import yaml

PATH = os.path.join(sys.argv[1] if len(sys.argv) > 1 else ".", ".github", "workflows", "security.yml")
CASES = {  # name: (output, exit code, must the audit report a dependency finding?)
    "clean": ("No vulnerabilities found.", 0, False),
    "findings": ("=== Symbol Results ===\nVulnerability #1: GO-0000-0001", 3, True),
    "crash": ("govulncheck: loading packages: signal: killed", 1, True),
}
SHELLS = {"bash -e": ["bash", "-e"], "bash -e with pipefail": ["bash", "--noprofile", "--norc", "-e", "-o", "pipefail"]}


def tool(d, name, body):
    p = os.path.join(d, name)
    open(p, "w").write("#!/bin/bash\n" + body + "\n")
    os.chmod(p, 0o755)


def problems(text):
    steps = {str(s.get("name", "")).split(" (")[0]: s for s in yaml.safe_load(text)["jobs"]["go"]["steps"]}
    scan, audit, bad = steps["govulncheck"]["run"], steps["otel-audit"]["run"], []
    for sh, argv in SHELLS.items():
        for case, (out, rc, finding) in CASES.items():
            with tempfile.TemporaryDirectory() as d:
                b, repo, tmp = (os.path.join(d, x) for x in ("gopath/bin", "repo", "tmp"))
                for x in (b, repo, tmp):
                    os.makedirs(x)
                open(d + "/out", "w").write(out + "\n")
                tool(b, "govulncheck", 'echo call >> "%s/calls"; cat "%s/out"; exit %d' % (d, d, rc))
                tool(b, "go", 'echo "%s/gopath"' % d)
                tool(b, "nproc", "echo 2")
                open(repo + "/go.mod", "w").write("module x\nrequire go.opentelemetry.io/otel v1.0.0\n")
                open(repo + "/main.go", "w").write("package main\nfunc main() {}\n")
                env = dict(os.environ, RUNNER_TEMP=tmp, OTEL_AUDIT_GATE="0", PATH=b + ":" + os.environ["PATH"])
                said = {}
                for name, body in (("scan", scan), ("audit", audit)):
                    f = os.path.join(d, name + ".sh")
                    open(f, "w").write(body.replace("/proc/meminfo", d + "/meminfo"))
                    open(d + "/meminfo", "w").write("MemTotal: 8000000 kB\n")
                    r = subprocess.run(argv + [f], cwd=repo, env=env, capture_output=True, text=True)
                    said[name] = r.stdout
                    if r.returncode:
                        bad.append("%s, %s: the %s step fails (%d) %s" % (sh, case, name, r.returncode, r.stderr[-120:]))
                calls = open(d + "/calls").read().count("call")
                if calls != 1:
                    bad.append("%s, %s: %d scans" % (sh, case, calls))
                kept = tmp + "/govulncheck.rc"
                if not os.path.exists(kept) or open(kept).read().strip() != str(rc):
                    bad.append("%s, %s: the exit code %d is not the one kept" % (sh, case, rc))
                if out not in said["scan"]:
                    bad.append("%s, %s: the scan's output is not in the log" % (sh, case))
                if ("[deps]" in said["audit"]) != finding:
                    bad.append("%s, %s: the audit %s a finding" % (sh, case, "misses" if finding else "invents"))
    return bad


try:
    TEXT = open(PATH).read()
    found = problems(TEXT)
except (OSError, KeyError, yaml.YAMLError) as e:
    print("FAILED MEASUREMENT:", repr(e))
    sys.exit(2)
for f in found:
    print("::error file=.github/workflows/security.yml::" + f)
MUTANTS = {
    "the code of tee is kept (#244's first version)": ('rc="${PIPESTATUS[0]}"; set -e', "rc=$?; set -e"),
    "a finding fails the scan step": ("set +e; govulncheck", "govulncheck"),
    "the audit scans again": ("scanned:$PATH", "scanned-not:$PATH"),
}
missed = 0
for name, (a, b) in MUTANTS.items():
    r = problems(TEXT.replace(a, b)) if a in TEXT else None
    missed += not r
    print("mutant", "refused " if r else "MISSED  " if r == [] else "NOT MADE", name, "|", (r or [""])[0])
print("otel-audit: %d problem(s), %d of %d mutants refused" % (len(found), len(MUTANTS) - missed, len(MUTANTS)))
sys.exit(1 if found or missed else 0)
