#!/usr/bin/env python3
"""security.yml's checks have two forms: four parallel jobs, or one job on a caller's own runner. Both must run the same steps.

    python3 .github/scripts/security_one_job_test.py [repo-root]

Every step of filesystem, chart and sbom must be in `detect` too, as the very same YAML node (an *alias*, so it cannot
drift), in the same order, and its `if:` is evaluated here for both forms. The three jobs are required checks or feed one,
so they keep their names. Then mutants, each of which must be refused. Exits 2 when security.yml cannot be read.
"""
import os
import re
import sys

import yaml

PATH = os.path.join(sys.argv[1] if len(sys.argv) > 1 else ".", ".github", "workflows", "security.yml")
SPLIT = ("filesystem", "chart", "sbom")


def truth(cond, own_job, runner, failed, chart="true", image="x"):
    """GitHub's value of a step's `if:`. Without a status function it is success() && (cond)."""
    e = re.sub(r"^\$\{\{|\}\}$", "", str(cond).strip()).strip()
    if not re.search(r"\b(success|failure|always|cancelled)\(\)", e):
        e = "success() && (%s)" % e
    for a, b in (("env.OWN_JOB", repr("true" if own_job else "")), ("inputs.runner", repr(runner)), ("inputs.image-ref", repr(image)),
                 ("env.HAS_CHART", repr("" if own_job else chart)), ("success()", str(not failed)), ("!cancelled()", "True")):
        e = e.replace(a, b)
    return bool(eval(e.replace("&&", " and ").replace("||", " or "), {"__builtins__": {}}))   # our own file, not input


def problems(text):
    jobs, bad = yaml.safe_load(text)["jobs"], []
    combined = jobs["detect"]["steps"]
    if "if" in jobs["detect"] or "needs" in jobs["detect"]:
        bad.append("detect must always run")
    order = []
    for job in SPLIT:
        j = jobs[job]
        if not str(j.get("if", "")).startswith("inputs.runner == 'ubuntu-latest'"):
            bad.append("%s would also take a caller's own runner" % job)
        if j.get("env") != {"OWN_JOB": "true"}:
            bad.append("%s does not say OWN_JOB: its steps would be skipped" % job)
        for s in j["steps"]:
            if str(s.get("uses", "")).startswith("actions/checkout@"):
                continue
            name = s.get("name") or s.get("uses")
            at = [i for i, c in enumerate(combined) if c is s]
            if len(at) != 1:
                bad.append("%s: '%s' is not in detect as an alias" % (job, name))
                continue
            order += at
            c, extra = s.get("if", ""), "image-ref" in str(s.get("if", ""))
            want = (("own job", (True, "ubuntu-latest", False), True), ("own job, after a failure", (True, "ubuntu-latest", True), False),
                    ("detect on ubuntu-latest", (False, "ubuntu-latest", False), False), ("detect, own runner", (False, "mine", False), True),
                    ("detect, own runner, after a failure", (False, "mine", True), True))
            for what, args, expect in want:
                if truth(c, *args) != expect:
                    bad.append("%s: '%s' runs wrongly: %s" % (job, name, what))
            if job == "chart" and truth(c, False, "mine", False, chart="false"):
                bad.append("chart: '%s' runs without a chart" % name)
            if extra and truth(c, False, "mine", False, image=""):
                bad.append("%s: '%s' runs without an image" % (job, name))
    if order != sorted(order):
        bad.append("the steps are in another order in detect")
    clean = [i for i, c in enumerate(combined) if str(c.get("run", "")).startswith("git clean -ffdxq")]
    firsts = [next((i for i, c in enumerate(combined) if any(c is s for s in jobs[j]["steps"])), -1) for j in ("chart", "sbom")]
    if [f - 1 for f in firsts] != clean:
        bad.append("a check does not start from a clean checkout")
    for job in ("codeql", "go", "node"):
        if "!cancelled()" not in str(jobs[job].get("if", "")):
            bad.append("%s is skipped when a check in detect fails" % job)
    return bad


try:
    TEXT = open(PATH).read()
    found = problems(TEXT)
except (OSError, KeyError, TypeError, SyntaxError, NameError, yaml.YAMLError) as e:
    print("FAILED MEASUREMENT:", repr(e))
    sys.exit(2)
for b in found:
    print("::error file=.github/workflows/security.yml::" + b)
OWN = "env.OWN_JOB == 'true' && success() || "
MUTANTS = {
    "a step only in filesystem": ("      - *trivy_gate\n", ""),
    "a new step in sbom only": ("      - &generate_sbom\n", "      - run: echo new\n      - &generate_sbom\n"),
    "a step copied instead of reused": ("      - *helm_lint\n", "      - name: helm lint\n        run: 'true'\n"),
    "sbom before the scan": ("      - *trivy_exceptions\n", "      - *download_syft\n      - *trivy_exceptions\n"),
    "no clean checkout": ("        run: git clean -ffdxq   # or", "        run: 'true'   # or"),
    "stops at the first failure": (" || inputs.runner != 'ubuntu-latest' && !cancelled() }}", " || inputs.runner != 'ubuntu-latest' && success() }}"),
    "never runs in its own job": (OWN, ""),
    "filesystem on own runners too": ("    if: inputs.runner == 'ubuntu-latest'\n    env", "    env"),
    "go skipped after a failed check": ("!cancelled() && needs.detect.outputs.go", "needs.detect.outputs.go"),
    "chart checks without a chart": (" && env.HAS_CHART == 'true'", ""),
}
missed = 0
for name, (a, b) in MUTANTS.items():
    m = TEXT.replace(a, b, 1)
    r = problems(m) if m != TEXT else None
    missed += not r
    print("mutant", "refused " if r else "MISSED  " if r == [] else "NOT MADE", name, "|", (r or [""])[0])
print("security.yml: %d problem(s), %d of %d mutants refused" % (len(found), len(MUTANTS) - missed, len(MUTANTS)))
sys.exit(1 if found or missed else 0)
