#!/usr/bin/env python3
"""security.yml: the report-only credential screen of documentation and examples (#54), run as written.

    GITLEAKS=<path to the gitleaks binary> python3 -I .github/scripts/gitleaks_docs_report_test.py [repo-root]

The block between `# BEGIN docs report` and `# END docs report` is lifted out of the step and run with the REAL
gitleaks over throwaway trees. Arms:

  must find    a dictionary-word password in docs/, a user:password@ URL in examples/ and prose giving a password in a
               README are each reported by rule, file and line (the must-fail controls: a screen that reports nothing
               for them is broken, not clean), and the value itself is never printed;
  the gap      the SHARED scan's own configuration, lifted from the same file, finds none of them, which is why this
               pass exists;
  silent       placeholders ($VAR, <...>, {{ }}, changeme, true) are not findings, and the same literal OUTSIDE the
               allowlisted paths is left to the shared scan;
  never fails  the block exits 0 with findings, without a gitleaks, and when gitleaks cannot read its configuration,
               and says which in each case; the step carries continue-on-error.
"""
import os
import re
import subprocess
import sys
import tarfile
import tempfile

import yaml

ROOT = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else ".")
WF = os.path.join(ROOT, ".github", "workflows", "security.yml")
GITLEAKS = os.environ.get("GITLEAKS", "")
STEP = "Credentials written into documentation and examples (report-only)"
EXPECTED_ARMS = 15
ran, bad = 0, []


def check(label, cond, detail=""):
    global ran
    ran += 1
    print(("ok   " if cond else "FAIL ") + label + ("" if cond else "\n    " + str(detail).replace("\n", "\n    ")))
    if not cond:
        bad.append(label)


if not (GITLEAKS and os.access(GITLEAKS, os.X_OK)):
    print("VOID: set GITLEAKS to the gitleaks binary; this suite runs the real tool")
    sys.exit(2)
jobs = yaml.safe_load(open(WF))["jobs"]
fs = jobs["filesystem"]["steps"]
step = [s for s in fs if s.get("name") == STEP]
if len(step) != 1:
    print("VOID: expected one step named %r in filesystem, found %d" % (STEP, len(step)))
    sys.exit(2)
STEP_D = step[0]
m = re.search(r"# BEGIN docs report.*?# END docs report", STEP_D["run"], re.S)
main = [s for s in fs if s.get("name") == "Gitleaks (secret scan)"]
mc = re.search(r"cat > /tmp/krateo-gitleaks.toml <<'TOML'\n(.*?)\nTOML\n", main[0]["run"] if main else "", re.S)
if not m or not mc:
    print("VOID: the docs-report block or the shared scan's configuration is not where this suite expects it")
    sys.exit(2)
BLOCK, MAIN_TOML = m.group(0), mc.group(1)

tmp = tempfile.mkdtemp()
ARCHIVE = os.path.join(tmp, "gitleaks.tar.gz")
with tarfile.open(ARCHIVE, "w:gz") as t:
    t.add(GITLEAKS, arcname="gitleaks")
N = [0]

LEAKY = {
    "docs/runbook.md": "Log in to the jump host:\n\n```yaml\nauth:\n  username: admin\n  password: baremetal\n```\n",
    "examples/app.yaml": "apiVersion: v1\nkind: ConfigMap\ndata:\n  url: https://deployer:ironic42@registry.internal.lan/v2/\n",
    "README.md": "# Quickstart\n\nThe console password is `stackrox9` for the demo user.\n",
}
PLACEHOLDERS = {
    "docs/install.md": ("password: changeme\npassword: <your-password>\npassword: ${DB_PASSWORD}\n"
                        "token: {{ .Values.token }}\napi_key: $(cat key.txt)\npassword: true\n"
                        "url: https://user:${PASS}@example.com/\nsecret: REPLACE_WITH_SECRET\n"),
}
OUTSIDE = {"src/config.yaml": "auth:\n  password: baremetal\n"}


def tree(files):
    N[0] += 1
    d = os.path.join(tmp, "t%d" % N[0])
    for rel, text in files.items():
        os.makedirs(os.path.dirname(os.path.join(d, rel)) or d, exist_ok=True)
        open(os.path.join(d, rel), "w").write(text)
    subprocess.run(["git", "init", "-q", d], check=True)
    return d


def run(files, archive=ARCHIVE, block=None):
    d = tree(files)
    summ = os.path.join(d, "..", "summary%d.md" % N[0])
    open(summ, "w").close()
    script = os.path.join(tmp, "run%d.sh" % N[0])
    open(script, "w").write("set -eo pipefail\n(\n" + (block or BLOCK) + "\n)\necho AFTER-BLOCK\n")
    env = dict(os.environ, GITLEAKS_ARCHIVE=archive, GITHUB_STEP_SUMMARY=summ)
    p = subprocess.run(["bash", script], cwd=d, env=env, capture_output=True, text=True)
    out = p.stdout + p.stderr
    return p.returncode, out.replace("AFTER-BLOCK\n", ""), "AFTER-BLOCK" in out, open(summ).read()


rc, out, after, summ = run(LEAKY)
warn = [l for l in out.splitlines() if l.startswith("::warning file=")]
check("must find: a dictionary-word password in docs/ is reported by rule, file and line",
      any("file=docs/runbook.md,line=6::docs-credential-literal" in l for l in warn), out)
check("must find: a user:password@ URL in examples/ is reported", any("file=examples/app.yaml" in l and "docs-url-userinfo" in l for l in warn), out)
check("must find: prose that gives a password in a README is reported", any("file=README.md" in l and "docs-password-prose" in l for l in warn), out)
check("must find: exactly the three, and the count line says 3", len(warn) == 3 and "(report-only): 3 finding(s)" in out, out)
check("the value is never printed", not any(v in out for v in ("baremetal", "ironic42", "stackrox9")), out)
check("findings reach the step summary", "3 finding(s), report-only" in summ, summ)
check("never fails: with findings the block exits 0 and the step goes on", rc == 0 and after, "rc=%s" % rc)

# the gap: the shared scan's own configuration over the same tree finds nothing
d = tree(LEAKY)
cfg = os.path.join(tmp, "main.toml")
open(cfg, "w").write(MAIN_TOML)
rep = os.path.join(tmp, "main.json")
p = subprocess.run([GITLEAKS, "dir", d, "--config=" + cfg, "--no-banner", "--exit-code=0", "--report-format", "json",
                    "--report-path", rep], capture_output=True, text=True)
import json
main_n = len(json.load(open(rep))) if p.returncode == 0 and os.path.exists(rep) else None
check("the gap: the shared scan's configuration finds none of the three (so this pass is not a duplicate)", main_n == 0,
      "rc=%s n=%s %s" % (p.returncode, main_n, p.stderr[-300:]))

rc, out, after, summ = run(PLACEHOLDERS)
check("silent: placeholders and references are not findings", rc == 0 and "::warning" not in out and "(report-only): 0 finding(s)" in out, out)
check("silent: nothing in the step summary without a finding", summ == "", summ)
rc, out, _, _ = run(OUTSIDE)
check("silent: the same literal outside docs/examples/samples/*.md is left to the shared scan", "::warning" not in out, out)

rc, out, after, _ = run(LEAKY, archive=os.path.join(tmp, "missing.tar.gz"))
check("never fails: without gitleaks it exits 0 and says it could not run", rc == 0 and after and "could not run" in out, out)
broken = BLOCK.replace('title = "krateo-gitleaks-docs"', 'title = "krateo-gitleaks-docs"\n[[rules\n', 1)
check("VOID guard: the broken-configuration mutation applied", broken != BLOCK, "")
rc, out, after, _ = run(LEAKY, block=broken)
check("never fails: a configuration gitleaks cannot read exits 0 and says the screen did not complete",
      rc == 0 and after and "did not complete" in out and "::warning file=" not in out, out)
check("the step itself carries continue-on-error, and is reused by alias in detect",
      STEP_D.get("continue-on-error") is True and any(s is STEP_D for s in jobs["detect"]["steps"]), "")

print("arms: %d of %d" % (ran, EXPECTED_ARMS))
if ran != EXPECTED_ARMS:
    print("UNREADABLE SUITE: it ran %d arms but declares %d." % (ran, EXPECTED_ARMS))
    sys.exit(2)
sys.exit(1 if bad else 0)
