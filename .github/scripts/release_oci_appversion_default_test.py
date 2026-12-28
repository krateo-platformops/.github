#!/usr/bin/env python3
"""release-oci.yaml's default app version is the tag being published, not the application repository's highest tag.

    python3 .github/scripts/release_oci_appversion_default_test.py [repo-root]

Runs release-oci.yaml's own "Resolve versions" step (read out of the workflow, so these are the bytes callers run) with
`gh` replaced by a stub that lists the tags an arm says the application repository has, and checks the app_version the
step writes to GITHUB_OUTPUT:

    tags 1.25.0 1.24.1 1.24.0, publishing 1.24.1    -> 1.24.1   (the defect: oasgen-provider 1.24.1 on 2026-12-28 got 1.25.0)
    tags 1.25.0 1.24.1 1.24.0, publishing 1.25.0    -> 1.25.0
    tags 1.26.0-rc.1 1.25.0, publishing 1.26.0-rc.1 -> 1.26.0-rc.1
    a -chart repository whose application has no tag of the chart's version (tags 1.2.0 1.3.0, publishing 0.5.0)
                                                     -> 1.3.0, the highest X.Y.Z tag, with a warning naming it
    a -chart repository whose application happens to have it (tags 1.2.0 1.3.0, publishing 1.2.0)
                                                     -> 1.3.0 with the warning: chart and app are numbered on their own
    tags 1.24.10 1.24.1, publishing 1.24.1          -> 1.24.1   (exact match, not a prefix)
    app_version given (2.0.0)                        -> 2.0.0 and the tags are never asked for
    the tags cannot be read                          -> nothing resolved (the app-version gate refuses that later)

Then three mutants that must be caught by some arm: the old rule (always the highest X.Y.Z tag) put back in place of
the marked block, the exact-tag branch deleted, and its own-repository condition removed (review on .github#288). A step without the marked block fails (exit 1) after the arms, which
run the whole step, so the old rule is red on the arms themselves. Fails (exit 2) when the workflow or the step cannot
be read: a setup failure must not look like a subject failure.
"""
import os
import subprocess
import sys
import tempfile

import yaml

ROOT = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else ".")
WF = os.path.join(ROOT, ".github", "workflows", "release-oci.yaml")
STEP = "Resolve versions"
BEGIN, END = "# BEGIN app-version default", "# END app-version default"
OLD_RULE = """          if [ -n "${APP_VERSION_INPUT}" ]; then
            APP_VERSION="${APP_VERSION_INPUT}"
          else
            APP_VERSION="$(gh api "repos/${APP_REPO}/tags" --paginate --jq '.[].name' 2>/dev/null \\
              | grep -E '^[0-9]+\\.[0-9]+\\.[0-9]+$' | sort -V | tail -1 || true)"
          fi"""


def measurement_failed(msg):
    print("FAILED MEASUREMENT: " + msg)
    sys.exit(2)


try:
    steps = [s for job in (yaml.safe_load(open(WF))["jobs"] or {}).values() for s in job.get("steps") or []
             if s.get("name") == STEP]
except (OSError, yaml.YAMLError) as err:
    measurement_failed("cannot read %s: %s" % (WF, err))
if len(steps) != 1:
    measurement_failed("expected one %r step in %s, found %d" % (STEP, WF, len(steps)))
script = steps[0]["run"]

STUB = """#!/bin/sh
echo called >> "$GH_CALLS"
[ "$GH_TAGS" = UNREADABLE ] && exit 1
for t in $GH_TAGS; do echo "$t"; done
"""


def run(text, version, tags, given="", repo="krateo-platformops/example"):
    with tempfile.TemporaryDirectory() as d:
        os.mkdir(os.path.join(d, "bin"))
        gh = os.path.join(d, "bin", "gh")
        open(gh, "w").write(STUB)
        os.chmod(gh, 0o755)
        p, out, calls = os.path.join(d, "s.sh"), os.path.join(d, "out"), os.path.join(d, "calls")
        open(p, "w").write(text)
        open(out, "w").close()
        env = dict(os.environ, CHART_VERSION_INPUT=version, APP_VERSION_INPUT=given, GITHUB_REF_NAME=version,
                   GITHUB_REPOSITORY=repo, GH_TOKEN="", GITHUB_OUTPUT=out,
                   GH_TAGS=tags, GH_CALLS=calls, PATH=os.path.join(d, "bin") + os.pathsep + os.environ["PATH"])
        r = subprocess.run(["bash", "--noprofile", "--norc", "-eo", "pipefail", p], env=env, capture_output=True, text=True)
        got = [l.split("=", 1)[1] for l in open(out).read().splitlines() if l.startswith("app_version=")]
        return r.returncode, (got[0] if len(got) == 1 else None), r.stdout + r.stderr, os.path.exists(calls)


# (label, chart version, tags the application repository has, app_version given, wanted, wanted warning, gh may be asked,
#  the repository the run is in: the application's own, or a -chart repository whose application is krateo-platformops/example)
OWN, CHART = "krateo-platformops/example", "krateo-platformops/example-chart"
ARMS = [
    ("repair of an older line", "1.24.1", "1.25.0 1.24.1 1.24.0", "", "1.24.1", False, True, OWN),
    ("the newest line", "1.25.0", "1.25.0 1.24.1 1.24.0", "", "1.25.0", False, True, OWN),
    ("a pre-release with its own tag", "1.26.0-rc.1", "1.26.0-rc.1 1.25.0", "", "1.26.0-rc.1", False, True, OWN),
    ("a -chart repository, no tag of the chart's version", "0.5.0", "1.2.0 1.3.0", "", "1.3.0", True, True, CHART),
    ("a -chart repository whose application happens to have the chart's version as a tag", "1.2.0", "1.2.0 1.3.0", "",
     "1.3.0", True, True, CHART),
    ("exact match, not a prefix", "1.24.1", "1.24.10 1.24.1", "", "1.24.1", False, True, OWN),
    ("app_version given", "1.24.1", "1.25.0 1.24.1", "2.0.0", "2.0.0", False, False, OWN),
    ("the tags cannot be read", "1.24.1", "UNREADABLE", "", "", False, True, OWN),
]
EXPECTED_ARMS = len(ARMS) + 3


def judge(text, arm):
    label, version, tags, given, want, warn, may_ask, repo = arm
    rc, got, out, asked = run(text, version, tags, given, repo)
    problems = []
    if rc != 0:
        problems.append("the step failed (exit %d): %s" % (rc, out.strip()[-300:]))
    if got != want:
        problems.append("app_version %r, wanted %r" % (got, want))
    if warn != ("::warning::" in out):
        problems.append("a warning was %s" % ("missing" if warn else "printed"))
    if asked and not may_ask:
        problems.append("the tags were asked for although app_version was given")
    return problems


failures, ran = [], 0
for arm in ARMS:
    ran += 1
    problems = judge(script, arm)
    print("%s  %s" % ("ok  " if not problems else "FAIL", arm[0]) + ("" if not problems else ": " + "; ".join(problems)))
    failures += ["%s: %s" % (arm[0], p) for p in problems]

# The arms above run the whole step whatever it holds, so the defect itself turns them red; the mutants need the marked
# block, and a step without it is a failure here, not a broken instrument (it is what the rule looked like before).
lines = script.split("\n")
b = [i for i, l in enumerate(lines) if BEGIN in l]
e = [i for i, l in enumerate(lines) if END in l]
if len(b) != 1 or len(e) != 1 or b[0] >= e[0]:
    print("FAIL  the app-version default block is not marked exactly once: the mutants cannot run")
    print("\n".join(["", "FAILED:"] + failures + ["the app-version default block is not marked"]))
    sys.exit(1)
block_old = "\n".join(lines[:b[0]] + [OLD_RULE] + lines[e[0] + 1:])
EXACT = 'if [ "${APP_REPO}" = "${GITHUB_REPOSITORY}" ] && grep -qxF -- "${CHART_VERSION}" <<< "${APP_TAGS}"; then'
no_exact = script.replace(EXACT, "if false; then", 1)
no_repo = script.replace(EXACT, 'if grep -qxF -- "${CHART_VERSION}" <<< "${APP_TAGS}"; then', 1)
if no_exact == script or no_repo == script:
    measurement_failed("the exact-tag branch could not be found to mutate")
for label, text in (("the old rule, always the highest tag", block_old), ("the exact-tag branch deleted", no_exact),
                    ("the own-repository condition removed", no_repo)):
    ran += 1
    caught = [a[0] for a in ARMS if judge(text, a)]
    print("%s  mutant %-40s %s" % ("ok  " if caught else "FAIL", label, "caught by: " + ", ".join(caught) if caught else "NOT CAUGHT"))
    if not caught:
        failures.append("mutant %s not caught" % label)

print("arms: %d of %d" % (ran, EXPECTED_ARMS))
if ran != EXPECTED_ARMS:
    measurement_failed("ran %d arms, declares %d" % (ran, EXPECTED_ARMS))
if failures:
    print("\n".join(["", "FAILED:"] + failures))
    sys.exit(1)
print("PASS: the default app version is the tag being published")
