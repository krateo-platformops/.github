#!/usr/bin/env python3
"""security.yml: web code is found in every folder and each package is audited, findings never block. Run as written.

    python3 -I .github/scripts/security_web_code_test.py [repo-root]

The `detect` and `audit` blocks are lifted out of the workflow and run in throwaway repositories. npm, pnpm and corepack are
fakes that answer from files in the package's folder, so this needs no network. Then mutants, each of which must fail an arm.
"""
import json
import os
import re
import subprocess
import sys
import tempfile

import yaml

WF = os.path.join(os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else "."), ".github", "workflows", "security.yml")
FAKE = """#!/bin/bash
echo "$(basename "$0") $* @ ${PWD##*/repo}" >> "$CALLS"
case "$*" in
  "audit --package-lock-only --json") if [ -f package-lock.json ] || [ -f .resolved ]; then cat .audit 2>/dev/null || echo '{"error":{"code":"EFAKE"}}'; [ ! -s .audit ] || exit 1; else echo '{"error":{"code":"ENOLOCK"}}'; exit 1; fi ;;
  "audit --json") cat .audit 2>/dev/null || { echo ERR_PNPM; exit 1; } ;;
  install*) [ ! -f .unresolvable ] || { echo E401 >&2; exit 1; }; touch .resolved ;;
esac
"""


def audit(c=0, h=0):
    return json.dumps({"vulnerabilities": {"p": {"name": "p", "severity": "critical", "range": "<1", "via": ["q", {"title": "T", "url": "U"}]}} if c else {},
                       "metadata": {"vulnerabilities": {"critical": c, "high": h, "moderate": 0, "low": 0}}})


def blocks(text):
    jobs = yaml.safe_load(text)["jobs"]
    d = [s["run"] for s in jobs["detect"]["steps"] if s.get("id") == "d"][0]
    a = [s["run"] for s in jobs["node"]["steps"] if s.get("name") == "Dependency audit"][0]
    return (re.search(r"# BEGIN detect.*?# END detect", d, re.S).group(0), re.search(r"# BEGIN audit.*?# END audit", a, re.S).group(0))


def run(block, files, env=None):
    """(exit code, outputs, summary, log, calls) of a block in a fresh repository holding `files`."""
    with tempfile.TemporaryDirectory() as t:
        repo, tools = os.path.join(t, "repo"), os.path.join(t, "bin")
        os.makedirs(repo), os.makedirs(tools)
        for tool in ("npm", "pnpm", "corepack"):
            with open(os.path.join(tools, tool), "w") as f:
                f.write(FAKE)
            os.chmod(os.path.join(tools, tool), 0o755)
        for name, body in files.items():
            os.makedirs(os.path.dirname(os.path.join(repo, name)) or repo, exist_ok=True)
            with open(os.path.join(repo, name), "w") as f:
                f.write(body)
        subprocess.run(["git", "init", "-q", repo], check=True)
        subprocess.run(["git", "-C", repo, "add", "-Af"], check=True)
        e = {k: os.path.join(t, k) for k in ("GITHUB_OUTPUT", "GITHUB_STEP_SUMMARY", "GITHUB_ENV", "CALLS")}
        for p in e.values():
            open(p, "w").close()
        e.update(PATH=tools + ":" + os.environ["PATH"], CODEQL_ADVISORY_LANGUAGES="python", HOME=t, TMPDIR=t, **(env or {}))
        r = subprocess.run(["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", block], cwd=repo, env=e, capture_output=True, text=True)
        got = {k: open(e[k]).read() for k in ("GITHUB_OUTPUT", "GITHUB_STEP_SUMMARY", "CALLS")}
        out = dict(x.split("=", 1) for x in got["GITHUB_OUTPUT"].splitlines())
        return r.returncode, out, got["GITHUB_STEP_SUMMARY"], r.stdout + r.stderr, got["CALLS"]


def arms(text):
    detect, aud = blocks(text)
    res = []

    def check(label, cond, detail=""):
        res.append((label, bool(cond), detail))

    def found(files):
        rc, out, summary, log, _ = run(detect, files)
        return rc, out, summary, log

    js = '["javascript-typescript"]'
    for label, files, pkgs in (
        ("at the top", {"package.json": "{}"}, ["."]),
        ("in two folders", {"ui/package.json": "{}", "gate/package.json": "{}"}, ["gate", "ui"]),
        ("four levels down", {"a/b/c/d/package.json": "{}"}, ["a/b/c/d"]),
        ("top and folder, a name with a space and a $", {"package.json": "{}", "my $(id)/package.json": "{}"}, [".", "my $(id)"]),
        ("a broken file at the top still counts", {"package.json": "{{"}, ["."]),
    ):
        rc, out, summary, log = found(files)
        check("detect: " + label, rc == 0 and out.get("node") == "true" and json.loads(out["nodepkgs"]) == pkgs and out["codeql_langs"] == js
              and "| Web (TypeScript, JavaScript) | found |" in summary, (rc, out, log))
    skip = {"ui/node_modules/x/package.json": "{}", "vendor/x/package.json": "{}", "t/testdata/package.json": "{}", "t/fixtures/a/package.json": "{}",
            "ui/dist/package.json": "{}", "skeleton/package.json": '{"name": {{ .name }}}'}
    rc, out, summary, log = found(skip)
    check("detect: vendored, generated, fixtures and templates are left out", rc == 0 and out.get("node") == "false" and out["nodepkgs"] == "[]"
          and out["codeql_langs"] == "[]" and "6 tracked, 0 checked" in summary, (out, summary, log))
    rc, out, summary, log = found({"README.md": "x", "web/app.js": "1"})
    check("detect: no web code is skipped, and the summary says so", rc == 0 and out.get("node") == "false" and out["codeql_langs"] == "[]"
          and "| Web (TypeScript, JavaScript) | **none found** (no package.json to check; 1 script file(s) without one) | **skipped**" in summary, (out, summary, log))
    rc, out, summary, log = found({"go.mod": "module x", "a.py": "1", "c/Chart.yaml": "a: b", "ui/package.json": "{}"})
    check("detect: all languages together", rc == 0 and json.loads(out["codeql_langs"]) == ["go", "javascript-typescript", "python"] and out["chart"] == "true"
          and out["gomods"] == '["."]' and "skipped" not in summary, (out, summary, log))

    def audited(files, dirs):
        rc, _, summary, log, calls = run(aud, files, {"NODE_PACKAGES": json.dumps(dirs)})
        return rc, summary, log, calls

    rc, s, log, calls = audited({"ui/package-lock.json": "{}", "ui/.audit": audit(1, 2), "b/package-lock.json": "{}", "b/.audit": audit()}, ["b", "ui"])
    check("audit: every package has its row, findings do not fail", rc == 0 and "| ui | npm lockfile | 1 | 2 | 0 | 0 |" in s and "| b | npm lockfile | 0 | 0 | 0 | 0 |" in s
          and "::warning::dependency audit of ui: 1 critical, 2 high" in log and "critical  p <1: T U" in log and "install" not in calls, (rc, s, log, calls))
    rc, s, log, calls = audited({"ui/package.json": "{}", "ui/.audit": audit(0, 1)}, ["ui"])
    check("audit: without a lockfile the versions are resolved first", rc == 0 and "| ui | no lockfile, resolved today | 0 | 1 |" in s
          and "--ignore-scripts" in calls, (rc, s, log, calls))
    rc, s, log, calls = audited({"ui/pnpm-lock.yaml": "x", "ui/.audit": audit(0, 3)}, ["ui"])
    check("audit: pnpm", rc == 0 and "| ui | pnpm-lock.yaml | 0 | 3 |" in s and "npm install" not in calls, (rc, s, log, calls))
    for head, want in (("# yarn lockfile v1", "| ui | yarn.lock | 0 | 1 |"), ("__metadata:", "| ui | package.json, resolved today (npm does not read this yarn.lock) | 0 | 1 |")):
        rc, s, log, calls = audited({"ui/yarn.lock": head + "\n", "ui/.audit": audit(0, 1)}, ["ui"])
        check("audit: yarn, " + head, rc == 0 and want in s, (rc, s, log, calls))
    for lock, body in (("package-lock.json", '{"packages":{"packages/a":{}}}'), ("pnpm-lock.yaml", "importers:\n  packages/a:\n"), ("yarn.lock", "# yarn lockfile v1\n")):
        rc, s, log, calls = audited({"ui/package.json": '{"workspaces":["packages/*"]}', "ui/" + lock: body, "ui/.audit": audit(), "ui/packages/a/package.json": "{}"}, ["ui", "ui/packages/a"])
        check("audit: a workspace member is counted once, " + lock, rc == 0 and "| ui/packages/a | workspace ui |" in s and "packages/a" not in calls, (rc, s, log, calls))
    rc, s, log, calls = audited({"package-lock.json": '{"packages":{"":{}}}', ".audit": audit(), "x/package.json": "{}", "x/.audit": audit(1)}, [".", "x"])
    check("audit: a folder outside the workspace above is audited itself", rc == 0 and "| x | no lockfile, resolved today | 1 |" in s, (rc, s, log, calls))
    bad = {"package.json": "{}", ".unresolvable": "", "ui/package.json": "{}", "ui/.unresolvable": "", "z/package-lock.json": "{}", "z/.audit": audit()}
    rc, s, log, calls = audited(bad, ["ui", "z"])
    check("audit: a folder that could not be audited says so and the next one still runs", rc == 0 and "| ui | no lockfile, resolved today | **not audited**" in s
          and "::warning::ui was NOT audited" in log and "| z | npm lockfile | 0 |" in s, (rc, s, log, calls))
    rc, s, log, calls = audited(bad, [".", "z"])
    check("audit: the same at the top fails the job, after the others ran", rc == 1 and "| . | no lockfile, resolved today | **not audited**" in s and "| z | npm lockfile | 0 |" in s, (rc, s, log, calls))
    odd = "a|b`$(touch hacked)`\n::error::x"
    rc, s, log, calls = audited({odd + "/package-lock.json": "{}", odd + "/.audit": audit(1)}, [odd])
    check("audit: a hostile folder name is data", rc == 0 and "| a?b???touch hacked?????error??x |" in s and "\n::error::" not in log and "hacked" not in os.listdir("."), (rc, s, log, calls))
    rc, s, log, calls = audited({}, [])
    check("audit: an empty list is a failure, not a pass", rc == 1, (rc, s, log))
    return res


TEXT = open(WF).read()
results = arms(TEXT)
for label, ok, detail in results:
    print(("ok   " if ok else "FAIL ") + label + ("" if ok else "\n     %r" % (detail,)))
failed = sum(not ok for _, ok, _ in results)
MUTANTS = {
    "only the top is searched": ("git ls-files -z 'package.json' '**/package.json' | while", "git ls-files -z 'package.json' | while"),
    "node_modules counts": ("(node_modules|bower_components", "(bower_components"),
    "templates count": (" || ! jq -e 'type == \"object\"' < \"$f\" > /dev/null 2>&1", ""),
    "only the first package is audited": ('for dir in "${dirs[@]}"; do', 'for dir in "${dirs[0]}"; do'),
    "findings block": ('[ "$((c + h))" -eq 0 ] || echo', '[ "$((c + h))" -eq 0 ] || red=1; echo'),
    "a failed audit passes silently": ('echo "::warning::$name was NOT audited', 'echo "$name'),
    "a failed audit at the top passes": ("then red=1; fi", "then red=0; fi"),
    "workspace members are audited again": ('elif up="$(workspace "$dir")"; then', "elif false; then"),
    "raw names in the log": ('name="$(show "$dir")"', 'name="$dir"'),
}
missed = 0
for name, (a, b) in MUTANTS.items():
    m = TEXT.replace(a, b, 1)
    hit = None if m == TEXT else [label for label, ok, _ in arms(m) if not ok]
    missed += not hit
    print("mutant", "refused " if hit else "NOT MADE" if hit is None else "MISSED  ", name, "|", (hit or [""])[0])
print("%d of %d arms passed, %d of %d mutants refused" % (len(results) - failed, len(results), len(MUTANTS) - missed, len(MUTANTS)))
sys.exit(1 if failed or missed else 0)
