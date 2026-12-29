#!/usr/bin/env python3
"""release-oci.yaml resolves the chart and app versions ONCE, and the image check probes the version that is stamped.

    python3 .github/scripts/release_oci_one_resolution_test.py [repo-root]

On oasgen-provider 1.24.1 (2026-12-28) verify-images passed on 1.25.0's images while 1.24.1's did not exist yet (#290):
chart-images resolved the app version with its own default, separately from package-and-push. The rule, read from the
file:
    exactly one "Resolve versions" step, in the `mode` job, and `mode` outputs its chart_version and app_version;
    verify-images needs `mode` and passes needs.mode.outputs.chart_version and .app_version to chart-images;
    package-and-push's push step reads CHART_VERSION and APP_VERSION from needs.mode.outputs;
    no other step of the workflow lists the application repository's tags (a second resolution).
Then four mutants, each of which must fail the rule: verify-images back on inputs.app_version, the push step back on a
step output of its own, a second tag lookup in package-and-push, and the step moved back into package-and-push.
Fails (exit 2) when the workflow cannot be read.
"""
import copy
import os
import sys

import yaml

ROOT = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else ".")
WF = os.path.join(ROOT, ".github", "workflows", "release-oci.yaml")
STEP = "Resolve versions"
PUSH_STEP = "Discover, version, package & push every first-class chart"
LOOKUP = "repos/${APP_REPO}/tags"


def measurement_failed(msg):
    print("FAILED MEASUREMENT: " + msg)
    sys.exit(2)


try:
    WFDOC = yaml.safe_load(open(WF))
    JOBS = WFDOC["jobs"]
    for j in ("mode", "verify-images", "package-and-push"):
        JOBS[j]
except (OSError, yaml.YAMLError, KeyError, TypeError) as err:
    measurement_failed("cannot read the jobs of %s: %s" % (WF, err))


def problems(jobs):
    out = []
    where = [name for name, job in jobs.items() for s in job.get("steps") or [] if s.get("name") == STEP]
    if where != ["mode"]:
        out.append("the %r step is in %s, not once in mode" % (STEP, where or "no job"))
    mo = jobs["mode"].get("outputs") or {}
    for k in ("chart_version", "app_version"):
        if mo.get(k) != "${{ steps.ver.outputs.%s }}" % k:
            out.append("mode does not output %s from the step: %r" % (k, mo.get(k)))
    vi = jobs["verify-images"]
    needs = vi.get("needs") if isinstance(vi.get("needs"), list) else [vi.get("needs")]
    if "mode" not in needs:
        out.append("verify-images does not need mode")
    for k in ("chart_version", "app_version"):
        if (vi.get("with") or {}).get(k) != "${{ needs.mode.outputs.%s }}" % k:
            out.append("verify-images passes %s=%r, not mode's" % (k, (vi.get("with") or {}).get(k)))
    push = [s for s in jobs["package-and-push"].get("steps") or [] if s.get("name") == PUSH_STEP]
    if len(push) != 1:
        out.append("no single %r step in package-and-push" % PUSH_STEP)
    else:
        env = push[0].get("env") or {}
        for k in ("CHART_VERSION", "APP_VERSION"):
            if env.get(k) != "${{ needs.mode.outputs.%s }}" % k.lower():
                out.append("the push step's %s is %r, not mode's" % (k, env.get(k)))
    others = ["%s / %s" % (name, s.get("name")) for name, job in jobs.items() for s in job.get("steps") or []
              if s.get("name") != STEP and LOOKUP in str(s.get("run", ""))]
    if others:
        out.append("a second app-version lookup: %s" % ", ".join(others))
    return out


failures = []
real = problems(JOBS)
for p in real:
    print("FAIL  " + p)
failures += real
if not real:
    print("ok    one resolution, in mode; verify-images and the push step read it")


def mutant(fn):
    j = copy.deepcopy(JOBS)
    fn(j)
    return j


def push_step(j):
    return next(s for s in j["package-and-push"]["steps"] if s.get("name") == PUSH_STEP)


def move_back(j):
    s = next(s for s in j["mode"]["steps"] if s.get("name") == STEP)
    j["mode"]["steps"].remove(s)
    j["package-and-push"]["steps"].insert(0, s)


MUTANTS = [
    ("verify-images back on inputs.app_version",
     lambda j: j["verify-images"]["with"].__setitem__("app_version", "${{ inputs.app_version }}")),
    ("the push step back on a step output of its own",
     lambda j: push_step(j)["env"].__setitem__("APP_VERSION", "${{ steps.ver.outputs.app_version }}")),
    ("a second tag lookup in package-and-push",
     lambda j: j["package-and-push"]["steps"].insert(0, {"name": "again", "run": 'gh api "%s"' % LOOKUP})),
    ("the step moved back into package-and-push", move_back),
]
ran = 0
for label, fn in MUTANTS:
    ran += 1
    found = problems(mutant(fn))
    print("%s  mutant %-48s %s" % ("ok  " if found else "FAIL", label, found[0] if found else "NOT CAUGHT"))
    if not found:
        failures.append("mutant not caught: " + label)
if ran != len(MUTANTS) or len(MUTANTS) != 4:
    measurement_failed("ran %d mutants, declares 4" % ran)
if failures:
    print("\n".join(["", "FAILED:"] + failures))
    sys.exit(1)
print("PASS: the versions are resolved once and the image check probes the stamped version")
