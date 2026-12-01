#!/usr/bin/env python3
"""release-notes.yaml must never publish an apology or a tooling-status sentence as a release body, and must
end the run RED when generation failed, after the release has been created and given a factual body.

    python3 .github/scripts/release_notes_fallback_test.py [repo-root]

The `claim`, `result`, `publish` and `red` blocks are read out of the workflow and run as written, in the
workflow's own step order, with `gh` stubbed to record what it is asked to do. A step runs only when its own
`if:` (also read from the workflow) holds, and the run is RED when any step that ran exited non-zero. So the
arms measure the workflow's behaviour, not a re-implementation of it.

Arms (absent, empty and failed are three different states and must not collapse):
    1  generation succeeds        -> body is marker + notes byte-for-byte, run green, no fallback marker
    2  generation fails           -> factual body (version, chart, range link), NO apology/limit/tooling
                                     wording, the release is created and edited, the run ends red; also with a
                                     usage-limit log (the old trigger) and with a partial notes.md left behind
    3  generation returns nothing -> notes.md absent, empty, or whitespace-only after a SUCCESSFUL step is a
                                     failure, not an empty-but-valid body
    4  re-run                     -> the claim step still reclaims a fallback body (new marker AND the legacy
                                     sentence) and still refuses to touch distilled notes
    5  order                      -> claim < publish < red, red last

Then four mutants, each of which must make the named arms fail: generation forced to always fail (arm 1),
forced to always succeed (arms 2 and 3), the red step deleted (arm 2), and the factual body replaced by the
old apology (arm 2).

Exits 2 when the workflow, a block or a tool cannot be read: a setup failure must not look like a subject
failure.
"""
import os
import re
import subprocess
import sys
import tempfile
import textwrap

import yaml

ROOT = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else ".")
WF = os.path.join(ROOT, ".github", "workflows", "release-notes.yaml")


def measurement_failed(msg):
    print("FAILED MEASUREMENT: " + msg)
    sys.exit(2)


try:
    TEXT = open(WF).read()
    DOC = yaml.safe_load(TEXT)
except (OSError, yaml.YAMLError) as err:
    measurement_failed("cannot read %s: %s" % (WF, err))

STEPS = DOC["jobs"]["notes"]["steps"]
ORDER = [s.get("id") or s["name"] for s in STEPS]


def block(name):
    m = re.search(r"\n[ \t]*# BEGIN %s\b.*?\n(.*?)\n[ \t]*# END %s\b" % (re.escape(name), re.escape(name)), TEXT, re.S)
    if not m:
        measurement_failed("the %r block is not marked exactly once in %s" % (name, WF))
    return textwrap.dedent(m.group(1))


def step_if(marker):
    for s in STEPS:
        if marker in (s.get("run") or ""):
            return s.get("if", "true")
    measurement_failed("no step contains the %r block" % marker)


BLOCKS = {n: block(n) for n in ("claim", "result", "publish", "red")}
IFS = {n: step_if("# BEGIN " + n) for n in BLOCKS}

for tool in ("bash",):
    try:
        subprocess.run([tool, "--version"], capture_output=True, check=True)
    except (OSError, subprocess.CalledProcessError) as err:
        measurement_failed("%s is not usable: %s" % (tool, err))

SUBJECTS = "- feat: add the thing\n- fix: repair the other thing\n"
NOTES = "### Added\n\n- the thing\n- the other thing\n"
APOLOGY = re.compile(r"unavailable|usage limit|limit|quota|subscription|token|sorry|apolog|could not|failed|"
                     r"generat|tool|claude|re-run|rerun", re.I)
GH_STUB = """#!/bin/bash
echo "gh $*" >> "$STUB_LOG"
case "$1 $2" in
  "release view") if [ -n "${EXISTING_BODY+x}" ]; then printf '%s' "$EXISTING_BODY"; exit 0; else exit 1; fi ;;
  "release create") exit 0 ;;
  "release edit")
    while [ $# -gt 0 ]; do [ "$1" = "--notes-file" ] && cp "$2" "$STUB_BODY"; shift; done; exit 0 ;;
esac
exit 0
"""


def truth(expr, outputs):
    """Evaluate the small `if:` expressions these steps use against recorded step outputs."""
    e = expr
    for sid, outs in outputs.items():
        for k, v in outs.items():
            e = e.replace("steps.%s.outputs.%s" % (sid, k), repr(v))
    e = re.sub(r"steps\.\w+\.outputs\.\w+", "''", e)
    e = e.replace("&&", " and ")
    return bool(eval(e, {"__builtins__": {}}, {})) if e.strip() != "true" else True


def run_job(blocks, ifs, gen, notes, steps=("claim", "result", "publish", "red"), existing=None,
            prev="1.2.2", log_text=None, claimed_in=None):
    """Run the workflow's blocks in order. Returns dict: red, body, calls, outputs."""
    with tempfile.TemporaryDirectory() as work:
        os.makedirs(os.path.join(work, ".release-notes"))
        os.makedirs(os.path.join(work, "bin"))
        runner_temp = os.path.join(work, "tmp")
        os.makedirs(runner_temp)
        gh = os.path.join(work, "bin", "gh")
        open(gh, "w").write(GH_STUB)
        os.chmod(gh, 0o755)
        open(os.path.join(work, ".release-notes", "subjects.txt"), "w").write(SUBJECTS)
        if notes is not None:
            open(os.path.join(work, ".release-notes", "notes.md"), "w").write(notes)
        if log_text is not None:
            open(os.path.join(runner_temp, "gen.log"), "w").write(log_text)
        calls, body = os.path.join(work, "calls.log"), os.path.join(work, "body.out")
        open(calls, "w").close()
        outputs = {"gen": {"outcome": gen}}
        red = False
        for name in steps:
            out_file = os.path.join(work, "out_" + name)
            open(out_file, "w").close()
            if name == "claim":
                cond = True
            else:
                cond = truth(ifs[name], {"claim": outputs.get("claim", {}), "result": outputs.get("result", {})})
            if not cond:
                continue
            env = dict(os.environ, PATH=os.path.join(work, "bin") + ":" + os.environ["PATH"], LC_ALL="C",
                       GITHUB_OUTPUT=out_file, RUNNER_TEMP=runner_temp, STUB_LOG=calls, STUB_BODY=body,
                       TAG="1.2.3", GEN=gen, PREV=prev, REPO="krateo-platformops/demo-chart",
                       SERVER_URL="https://github.com")
            env.pop("EXISTING_BODY", None)
            if existing is not None and name == "claim":
                env["EXISTING_BODY"] = existing
            r = subprocess.run(["bash", "-c", "set -euo pipefail\n" + blocks[name]], cwd=work, env=env,
                               capture_output=True, text=True)
            if r.returncode != 0:
                red = True
            outputs[name] = dict(l.split("=", 1) for l in open(out_file).read().splitlines() if "=" in l)
        return {"red": red, "outputs": outputs, "calls": open(calls).read().splitlines(),
                "body": open(body).read() if os.path.exists(body) else None}


def arms(blocks=BLOCKS, ifs=IFS, steps=("claim", "result", "publish", "red")):
    res = {}
    run = lambda **kw: run_job(blocks, ifs, **dict({"steps": steps}, **kw))

    def check(name, cond, detail=""):
        res.setdefault(name, []).append((cond, detail))

    # Arm 1: control. The happy path is inert.
    r = run(gen="success", notes=NOTES)
    check("1 success", r["body"] == "<!-- krateo-release-notes -->\n\n" + NOTES, "body %r" % r["body"])
    check("1 success", not r["red"], "run must be green")
    check("1 success", r["outputs"]["result"].get("ok") == "true", "ok output")

    # Arm 2: generation fails.
    for label, kw in (("plain", dict(notes=None)),
                      ("usage-limit log", dict(notes=None, log_text="You've hit your org usage limit; resets 3am (UTC)\n")),
                      ("partial notes left behind", dict(notes="### half a thought"))):
        r = run(gen="failure", **kw)
        b = r["body"] or ""
        check("2 failure", b != "" , "%s: a body must be published" % label)
        check("2 failure", "1.2.3" in b and "demo-chart" in b, "%s: version and chart" % label)
        check("2 failure", "https://github.com/krateo-platformops/demo-chart/compare/1.2.2...1.2.3" in b,
              "%s: range link" % label)
        check("2 failure", SUBJECTS.strip() in b, "%s: subjects" % label)
        # "demo-chart" above is satisfied by the HEADING, not by a chart claim. Do not restore a Chart: line
        # to "fix" that: a repository name is not a chart name.
        check("2 failure", not re.search(r"chart\s*:", b, re.I), "%s: no Chart: label (repo name is not a chart name)" % label)
        body_wo_url = b.replace("krateo-platformops/demo-chart", "").replace("<!-- krateo-release-notes:fallback -->", "")
        check("2 failure", not APOLOGY.search(body_wo_url.replace("Commits in this tag", "")),
              "%s: apology/limit/tooling wording in %r" % (label, body_wo_url))
        check("2 failure", "half a thought" not in b, "%s: partial notes must not be published" % label)
        check("2 failure", any(c.startswith("gh release create") for c in r["calls"]), "%s: release created" % label)
        check("2 failure", any(c.startswith("gh release edit") for c in r["calls"]), "%s: body published" % label)
        check("2 failure", r["red"], "%s: run must end red" % label)
    r = run(gen="failure", notes=None, prev="")
    check("2 failure", "/commits/1.2.3" in (r["body"] or ""), "first release links the commits up to the tag")

    # Arm 3: success that produced nothing is a failure, in each of its three shapes.
    for label, notes in (("absent", None), ("empty", ""), ("whitespace", "  \n\n\t\n")):
        r = run(gen="success", notes=notes)
        b = r["body"] or ""
        check("3 empty", r["outputs"]["result"].get("ok") == "fallback", "%s: ok must be fallback" % label)
        check("3 empty", "compare/1.2.2...1.2.3" in b, "%s: factual body, not an empty one" % label)
        check("3 empty", r["red"], "%s: run must end red" % label)

    # Arm 4: re-run recognition.
    fb = "<!-- krateo-release-notes -->\n\n<!-- krateo-release-notes:fallback -->\n**x**"
    legacy = "<!-- krateo-release-notes -->\n\nGenerated notes are unavailable for this release. Commits in this tag:"
    for label, existing, want in (("new fallback", fb, "true"), ("legacy fallback", legacy, "true"),
                                  ("distilled notes", "<!-- krateo-release-notes -->\n\n" + NOTES, "false"),
                                  ("hand-written", "my own words", "false")):
        r = run(gen="success", notes=NOTES, existing=existing, steps=("claim",))
        check("4 reclaim", r["outputs"]["claim"].get("claimed") == want, "%s -> claimed=%s" % (label, r["outputs"]["claim"]))
    return res


def structure():
    ok = True
    names = [s["name"] for s in STEPS]
    pos = {n: i for i, n in enumerate(names)}
    claim, pub, red = "Claim this tag", "Publish to the GitHub Release", "End red when notes were not generated"
    for n in (claim, pub, red):
        if n not in pos:
            return [(False, "step %r is missing" % n)]
    return [(pos[claim] < pos[pub] < pos[red], "order claim<publish<red"),
            (pos[red] == len(names) - 1, "red is the last step"),
            (STEPS[pos[red]].get("if") == "steps.result.outputs.ok == 'fallback'", "red runs on fallback only")]


def failing(res):
    return sorted({a for a, checks in res.items() for c, _ in checks if not c})


def report(res):
    bad = []
    for arm, checks in sorted(res.items()):
        fails = [d for c, d in checks if not c]
        print("arm %-10s %s (%d checks)" % (arm, "FAIL" if fails else "ok", len(checks)))
        for d in fails:
            print("    - " + d)
        if fails:
            bad.append(arm)
    return bad


print("== subject ==")
base = arms()
bad = report(base)
st = structure()
for c, d in st:
    print("structure %-32s %s" % (d, "ok" if c else "FAIL"))
    if not c:
        bad.append("5 order")
if bad:
    print("SUBJECT FAILED: " + ", ".join(sorted(set(bad))))
    sys.exit(1)

print("== mutants ==")
GATE_RE = re.compile(r'if \[ "\$GEN" = "success" \].*?; then')
if not GATE_RE.search(BLOCKS["result"]):
    measurement_failed("the success gate in the result block was not found; mutants cannot be built")


def mutant(name, blocks=None, ifs=None, steps=None, expect=()):
    kw = {}
    if blocks is not None:
        kw["blocks"] = blocks
    if ifs is not None:
        kw["ifs"] = ifs
    if steps is not None:
        kw["steps"] = steps
    res = arms(**kw)
    got = failing(res)
    n = sum(1 for a in res.values() for c, _ in a if not c)
    ok = all(any(g.startswith(e) for g in got) for e in expect)
    print("mutant %-34s failing arms %-22s failing checks %-3d %s" % (name, got, n, "CAUGHT" if ok else "MISSED"))
    return ok


always_fail = dict(BLOCKS, result=GATE_RE.sub("if false; then", BLOCKS["result"]))
always_ok = dict(BLOCKS, result=GATE_RE.sub("if true; then", BLOCKS["result"]))
apology = dict(BLOCKS, result=BLOCKS["result"].replace(
    'echo "- Version: $TAG"', 'echo "Generated notes are unavailable for this release. The usage limit was hit."'))
allgood = all([
    mutant("generation always fails", blocks=always_fail, expect=("1",)),
    mutant("generation always succeeds", blocks=always_ok, expect=("2", "3")),
    mutant("red step deleted", steps=("claim", "result", "publish"), expect=("2",)),
    mutant("factual body replaced by apology", blocks=apology, expect=("2",)),
])
if not allgood:
    print("MUTANT MISSED: an arm does not discriminate")
    sys.exit(1)
print("all arms pass on the subject and every mutant is caught")
