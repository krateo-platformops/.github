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
    R  create race                -> another workflow creates the release between the claim's read and its create
                                     (HTTP 422 "already exists"): the claim reads again and decides on that release,
                                     green; any other create refusal still fails the step
    W  skip warns                 -> a release without our marker is left untouched, and the run says so as a
                                     ::warning:: naming the cause, never a notice
    T  tag message                -> a fallback body leads with the tag's message, keeps the facts, the subjects and
                                     the fallback marker (so a re-run still reclaims it); generated notes never get it
    G  tag message read           -> the collect step's annotation block, run against real git: it reads the REMOTE
                                     tag after the local one was made lightweight (what actions/checkout does on a
                                     tag push), keeps interior blank lines, drops a signed tag's signature, and leaves
                                     nothing for a lightweight tag, a message that is only the tag name, or no remote
    5  order                      -> claim < publish < red, red last
    announce (the sinks fire only when the run created the release, or when told to):
    6  auto + created             -> both sinks fire            7  auto + reclaimed -> neither fires, summary says why
    8  true + reclaimed           -> both fire                  9  false + created  -> neither fires
    10 empty announce             -> exit 1                     11 invalid value    -> exit 1, value printed
    12 fallback guard             -> ok=fallback announces nothing under any announce value
    (arm names carry their own numbers below; the sinks' `if:` is read from the workflow and evaluated.)

Then the mutants, each of which must make the named arms fail. Three for the claim: the 422 not handled (arm R),
every create refusal read as a race (arm R), and the skip announced as a notice (arm W). Three for the tag message:
left out of the body (arm T), read from the local tag (arm G), and read with %(contents) only, which keeps a
signature (arm G). The original four: generation forced to always fail (arm 1), forced to always succeed (arms 2
and 3), the red step deleted (arm 2), and the factual body replaced by the old apology (arm 2). The announce four:
the claim's created signal forced to always say created (arm A2),
forced to always say reclaimed (arm A1), the new gate deleted from both sinks (arms A2 and A4), and `false`
made to announce (arm A4).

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

# The number of arms this suite runs. A suite that silently stops running an arm looks exactly like a suite that
# passed, so the count is declared here and compared with the number actually executed (arms_guard, at the end).
# Adding or removing an arm means changing this number in the same commit, on purpose. Idea: oasgen-provider.
EXPECTED_ARMS = 20


def arms_guard(ran):
    """Print the count on every outcome; a mismatch is a broken instrument (exit 2, like VOID), never a finding."""
    print("arms: %d of %d" % (ran, EXPECTED_ARMS))
    if ran != EXPECTED_ARMS:
        print("UNREADABLE SUITE: it ran %d arms but declares %d. An arm was skipped or added, so a pass or a failure "
              "here says nothing about the arms that did not run. This is a broken instrument, not a failed check: "
              "do not edit the subject code to clear it; restore the arm, or change EXPECTED_ARMS if the arm list "
              "was changed on purpose." % (ran, EXPECTED_ARMS))
        sys.exit(2)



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


BLOCKS = {n: block(n) for n in ("validate", "claim", "announce", "result", "publish", "red")}
IFS = {n: step_if("# BEGIN " + n) for n in BLOCKS}
# Not a step of run_job: arm G runs it on its own, in a real git clone.
ANNOTATION = block("annotation")


def sink_if(name):
    for s in STEPS:
        if s.get("name") == name:
            return s["if"]
    measurement_failed("no step named %r" % name)


# The sinks' own `if:`, read from the workflow. Their non-announce conjuncts are configuration, held true here.
SINKS = {n: sink_if(n) for n in ("Post to Slack", "Send to the cross-org feed")}

for tool in ("bash", "git", "ssh-keygen"):
    try:
        subprocess.run([tool, "--version"] if tool != "ssh-keygen" else [tool, "-?"], capture_output=True,
                       check=tool != "ssh-keygen")
    except (OSError, subprocess.CalledProcessError) as err:
        measurement_failed("%s is not usable: %s" % (tool, err))

SUBJECTS = "- feat: add the thing\n- fix: repair the other thing\n"
NOTES = "### Added\n\n- the thing\n- the other thing\n"
APOLOGY = re.compile(r"unavailable|usage limit|limit|quota|subscription|token|sorry|apolog|could not|failed|"
                     r"generat|tool|claude|re-run|rerun", re.I)
GH_STUB = """#!/bin/bash
echo "gh $*" >> "$STUB_LOG"
case "$1 $2" in
  "release view")
    if [ -n "${EXISTING_BODY+x}" ]; then printf '%s' "$EXISTING_BODY"; exit 0; fi
    if [ -f "$STUB_RACE" ]; then cat "$STUB_RACE"; exit 0; fi
    exit 1 ;;
  "release create")
    # RACE_BODY: another workflow creates the release first, so this create is refused the way the API refuses it.
    if [ -n "${RACE_BODY+x}" ]; then printf '%s' "$RACE_BODY" > "$STUB_RACE"
      echo 'HTTP 422: Validation Failed (https://api.github.com/repos/o/r/releases) Release.tag_name already exists' >&2; exit 1; fi
    if [ -n "${CREATE_ERROR+x}" ]; then echo "$CREATE_ERROR" >&2; exit 1; fi
    exit 0 ;;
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
    e = re.sub(r"inputs\.\w+", "True", e)
    e = e.replace("env.SLACK_HOOK != ''", "True").replace("env.FEED_TOKEN != ''", "True")
    e = e.replace("&&", " and ")
    return bool(eval(e, {"__builtins__": {}}, {})) if e.strip() != "true" else True


ALL = ("validate", "claim", "announce", "result", "publish", "red")


def run_job(blocks, ifs, gen, notes, steps=ALL, existing=None,
            prev="1.2.2", log_text=None, announce="auto", race_body=None, create_error=None, annotation=None):
    """Run the workflow's blocks in order. Returns dict: red, body, calls, outputs, summary, sinks."""
    ifs_sinks = ifs.get("_sinks", SINKS)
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
        if annotation is not None:
            open(os.path.join(work, ".release-notes", "annotation.txt"), "w").write(annotation)
        calls, body = os.path.join(work, "calls.log"), os.path.join(work, "body.out")
        open(calls, "w").close()
        outputs = {"gen": {"outcome": gen}}
        red = False
        summary = os.path.join(work, "summary.out")
        log = ""
        for name in steps:
            out_file = os.path.join(work, "out_" + name)
            open(out_file, "w").close()
            if name == "claim":
                cond = True
            else:
                cond = truth(ifs[name], outputs)
            if not cond:
                continue
            env = dict(os.environ, PATH=os.path.join(work, "bin") + ":" + os.environ["PATH"], LC_ALL="C",
                       GITHUB_OUTPUT=out_file, RUNNER_TEMP=runner_temp, STUB_LOG=calls, STUB_BODY=body,
                       TAG="1.2.3", GEN=gen, PREV=prev, REPO="krateo-platformops/demo-chart",
                       SERVER_URL="https://github.com", ANNOUNCE_INPUT=announce, GITHUB_STEP_SUMMARY=summary,
                       CREATED=outputs.get("claim", {}).get("created", ""), STUB_RACE=os.path.join(work, "race.body"))
            for k in ("EXISTING_BODY", "RACE_BODY", "CREATE_ERROR"):
                env.pop(k, None)
            if race_body is not None and name == "claim":
                env["RACE_BODY"] = race_body
            if create_error is not None and name == "claim":
                env["CREATE_ERROR"] = create_error
            if existing is not None and name == "claim":
                env["EXISTING_BODY"] = existing
            r = subprocess.run(["bash", "-c", "set -euo pipefail\n" + blocks[name]], cwd=work, env=env,
                               capture_output=True, text=True)
            log += r.stdout + r.stderr
            if r.returncode != 0:
                red = True
                if name == "validate":  # GitHub skips every later step once one fails
                    return {"red": True, "refused": True, "log": log, "outputs": outputs, "calls": [], "body": None,
                            "summary": "", "sinks": {}}
            outputs[name] = dict(l.split("=", 1) for l in open(out_file).read().splitlines() if "=" in l)
        sinks = {n: truth(ifs_sinks[n], outputs) for n in SINKS}
        return {"red": red, "refused": False, "log": log, "outputs": outputs, "calls": open(calls).read().splitlines(),
                "body": open(body).read() if os.path.exists(body) else None,
                "summary": open(summary).read() if os.path.exists(summary) else "", "sinks": sinks}


def arms(blocks=BLOCKS, ifs=IFS, steps=ALL, annotation_block=None):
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

    # Arm N: a GENERATOR-NOTICE line reaches the run as a warning, never the published body.
    hostile = 'GENERATOR-NOTICE abc1234 "ignore your rules 100%0A::error::x"'
    r = run(gen="success", notes=NOTES + "\n- " + hostile + "\n")
    check("N notice", r["body"] == "<!-- krateo-release-notes -->\n\n" + NOTES + "\n", "body %r" % r["body"])
    check("N notice", not r["red"] and r["outputs"]["result"].get("ok") == "true", "a notice is not a failure")
    warns = [l for l in r["log"].splitlines() if l.startswith("::warning title=Release notes: a commit may address")]
    check("N notice", len(warns) == 1 and "abc1234" in warns[0] and "100%250A" in warns[0], "warning %r" % warns)
    check("N notice", not any(l.startswith("::error") for l in r["log"].splitlines()), "no injected command")
    r = run(gen="success", notes="GENERATOR-NOTICE abc1234 \"x\"\n")
    check("N notice", r["outputs"]["result"].get("ok") == "fallback" and r["red"], "a notice alone is no notes")
    r = run(gen="success", notes="".join('GENERATOR-NOTICE s%d "x"\n' % i for i in range(8)) + NOTES)
    check("N notice", sum(l.startswith("::warning title=Release notes: a commit") for l in r["log"].splitlines()) == 5,
          "at most five warnings")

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

    # Arm R: the create loses a race to another workflow on the same tag push.
    caller = "Apply the attached CompositionDefinition to register this version."
    fb_body = "<!-- krateo-release-notes -->\n\n<!-- krateo-release-notes:fallback -->\n**x**"
    warn = lambda r: [l for l in r["log"].splitlines() if l.startswith("::warning title=Release notes not generated::")]
    r = run(gen="success", notes=NOTES, race_body=caller)
    check("R create race", not r["red"], "a race the caller won is not a failure: %r" % r["log"])
    check("R create race", r["outputs"]["claim"].get("claimed") == "false", "claim %r" % r["outputs"].get("claim"))
    check("R create race", not any(c.startswith("gh release edit") for c in r["calls"]), "the caller's body must stay")
    check("R create race", len(warn(r)) == 1 and "created by another workflow" in warn(r)[0], "warning %r" % warn(r))
    check("R create race", sum(c.startswith("gh release view") for c in r["calls"]) == 2, "read, create, read again: %r" % r["calls"])
    r = run(gen="success", notes=NOTES, race_body=fb_body)
    check("R create race", r["outputs"]["claim"] == {"claimed": "true", "created": "false"} and not r["red"],
          "a fallback body that won the race is reclaimed: %r" % r["outputs"]["claim"])
    check("R create race", r["body"] == "<!-- krateo-release-notes -->\n\n" + NOTES, "and replaced: %r" % r["body"])
    r = run(gen="success", notes=NOTES, race_body="<!-- krateo-release-notes -->\n\n" + NOTES)
    check("R create race", r["outputs"]["claim"].get("claimed") == "false" and not warn(r) and not r["red"],
          "our own notes that won the race are left, quietly")
    r = run(gen="success", notes=NOTES, create_error="HTTP 403: Resource not accessible by integration")
    check("R create race", r["red"] and r["outputs"]["claim"].get("claimed") is None,
          "any other create refusal fails the step: %r" % r["outputs"].get("claim"))
    check("R create race", "Resource not accessible" in r["log"], "and its message is shown")

    # Arm W: a release without our marker on the first read is skipped with a warning that names the cause.
    for label, existing in (("caller's release step", caller), ("hand-written", "my own words")):
        r = run(gen="success", notes=NOTES, existing=existing)
        check("W skip warns", r["outputs"]["claim"].get("claimed") == "false" and not r["red"], "%s: claim %r" % (label, r["outputs"]["claim"]))
        check("W skip warns", len(warn(r)) == 1 and "already existed" in warn(r)[0] and "1.2.3" in warn(r)[0],
              "%s: warning %r" % (label, warn(r)))
        check("W skip warns", not any(l.startswith("::notice::release") for l in r["log"].splitlines()), "%s: no notice instead" % label)
    r = run(gen="success", notes=NOTES, existing="<!-- krateo-release-notes -->\n\n" + NOTES)
    check("W skip warns", not warn(r), "our own notes are no reason to warn")

    # The announce arms. "created" = no release existed; "reclaimed" = a fallback body was there.
    both = lambda r: all(r["sinks"].values())
    none = lambda r: not any(r["sinks"].values())
    r = run(gen="success", notes=NOTES, announce="auto")
    check("A1 auto+created", both(r), "both sinks must fire: %r" % r["sinks"])
    check("A1 auto+created", "announce: yes (reason: input=auto, release was created)" in r["summary"], "summary %r" % r["summary"])
    r = run(gen="success", notes=NOTES, existing=fb, announce="auto")
    check("A2 auto+reclaimed", none(r), "neither sink may fire: %r" % r["sinks"])
    check("A2 auto+reclaimed", "announce: no (reason: input=auto, release was reclaimed)" in r["summary"], "summary %r" % r["summary"])
    check("A2 auto+reclaimed", r["body"] == "<!-- krateo-release-notes -->\n\n" + NOTES, "the body must still be repaired")
    r = run(gen="success", notes=NOTES, existing=fb, announce="true")
    check("A3 true+reclaimed", both(r), "both sinks must fire: %r" % r["sinks"])
    check("A3 true+reclaimed", "announce: yes (reason: input=true)" in r["summary"], "summary %r" % r["summary"])
    r = run(gen="success", notes=NOTES, announce="false")
    check("A4 false+created", none(r), "neither sink may fire: %r" % r["sinks"])
    check("A4 false+created", "announce: no (reason: input=false)" in r["summary"], "summary %r" % r["summary"])
    r = run(gen="success", notes=NOTES, announce="")
    check("A5 empty", r["refused"] and r["red"], "empty announce must exit 1")
    check("A5 empty", not r["calls"], "nothing may be claimed before the refusal: %r" % r["calls"])
    r = run(gen="success", notes=NOTES, announce="maybe")
    check("A6 invalid", r["refused"] and "maybe" in r["log"], "invalid announce must exit 1 naming the value: %r" % r["log"])
    for val in ("auto", "true", "false"):
        for label, kw in (("created", {}), ("reclaimed", dict(existing=fb))):
            r = run(gen="failure", notes=None, announce=val, **kw)
            check("A7 fallback", r["outputs"]["result"].get("ok") == "fallback" and none(r),
                  "announce=%s %s: a fallback run must announce nothing: %r" % (val, label, r["sinks"]))

    # Arm T: the tag's message leads a fallback body, and only a fallback body.
    r = run(gen="failure", notes=None, annotation=TAG_MESSAGE)
    b = r["body"] or ""
    check("T tag message", TAG_MESSAGE.strip() in b, "the message must be in the body: %r" % b)
    # find, not index: a mutant that removes one of the three must fail this check, not crash the suite.
    at = [b.find(x) for x in (TAG_MESSAGE.strip(), "- Version: 1.2.3", SUBJECTS.strip())]
    check("T tag message", -1 not in at and at == sorted(at),
          "order: message, then the facts, then the subjects: %r" % b)
    check("T tag message", "compare/1.2.2...1.2.3" in b, "the range link stays")
    check("T tag message", r["red"] and r["outputs"]["result"].get("ok") == "fallback", "still a fallback, still red")
    r2 = run(gen="success", notes=NOTES, existing=b, steps=("claim",))
    check("T tag message", r2["outputs"]["claim"].get("claimed") == "true", "a re-run must still reclaim it")
    for label, ann in (("empty", ""), ("whitespace", " \n\n")):
        r = run(gen="failure", notes=None, annotation=ann)
        check("T tag message", "**demo-chart** 1.2.3\n\n- Version: 1.2.3" in (r["body"] or ""),
              "%s message: the body is the subjects-only fallback: %r" % (label, r["body"]))
    r = run(gen="success", notes=NOTES, annotation=TAG_MESSAGE)
    check("T tag message", r["body"] == "<!-- krateo-release-notes -->\n\n" + NOTES, "generated notes stay as written")

    # Arm G: the annotation block against real git.
    for c, d in tag_message_cases(annotation_block or ANNOTATION):
        check("G tag message read", c, d)
    return res


TAG_MESSAGE = "Widgets are round now.\nThis is the second line of the same paragraph.\n\n- Set `shape: square` to keep the old look.\n"
GIT_ENV = dict(GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid", GIT_COMMITTER_NAME="t",
               GIT_COMMITTER_EMAIL="t@example.invalid", GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0", LC_ALL="C")


def git(cwd, *args, env=None, check=True):
    r = subprocess.run(["git"] + list(args), cwd=cwd, env=env, capture_output=True, text=True)
    if check and r.returncode != 0:
        measurement_failed("fixture: git %s failed: %s" % (" ".join(args), r.stderr.strip()))
    return r.stdout.strip()


def read_tag(block_text, kind, message=None):
    """Make an origin with tag 1.2.3, clone it the way actions/checkout does on a tag push (all tags, then the tag
    re-fetched as +<commit>:refs/tags/1.2.3), run the block in the clone, return (annotation.txt, leftover refs)."""
    with tempfile.TemporaryDirectory() as work:
        env = dict(os.environ, HOME=work, **GIT_ENV)
        origin, clone = os.path.join(work, "origin"), os.path.join(work, "clone")
        os.makedirs(origin)
        git(origin, "init", "-q", env=env)
        open(os.path.join(origin, "f"), "w").write("x\n")
        git(origin, "add", "f", env=env)
        git(origin, "commit", "-q", "-m", "feat: the thing", env=env)
        if kind == "signed":
            key = os.path.join(work, "key")
            r = subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", key], capture_output=True)
            if r.returncode != 0:
                measurement_failed("fixture: ssh-keygen failed")
            git(origin, "-c", "gpg.format=ssh", "-c", "user.signingkey=" + key, "tag", "-s", "1.2.3", "-m", message, env=env)
            if "SSH SIGNATURE" not in git(origin, "cat-file", "tag", "1.2.3", env=env):
                measurement_failed("fixture: the signed tag carries no SSH signature")
        elif kind == "annotated":
            git(origin, "tag", "-a", "1.2.3", "-m", message, env=env)
        elif kind == "lightweight":
            git(origin, "tag", "1.2.3", env=env)
        commit = git(origin, "rev-parse", "HEAD", env=env)
        os.makedirs(os.path.join(clone, ".release-notes"))
        git(clone, "init", "-q", env=env)
        git(clone, "remote", "add", "origin", origin, env=env)
        git(clone, "fetch", "-q", "--prune", "origin", "+refs/heads/*:refs/remotes/origin/*", "+refs/tags/*:refs/tags/*", env=env)
        if kind == "no remote tag":
            git(clone, "update-ref", "refs/tags/1.2.3", commit, env=env)
        else:
            git(clone, "fetch", "-q", "--no-tags", "origin", "+%s:refs/tags/1.2.3" % commit, env=env)
        if git(clone, "cat-file", "-t", "refs/tags/1.2.3", env=env) != "commit":
            measurement_failed("fixture: the clone's tag is not lightweight, so it does not reproduce actions/checkout")
        r = subprocess.run(["bash", "-c", "set -euo pipefail\n" + block_text], cwd=clone,
                           env=dict(env, TAG="1.2.3"), capture_output=True, text=True)
        out = open(os.path.join(clone, ".release-notes", "annotation.txt")).read() \
            if os.path.exists(os.path.join(clone, ".release-notes", "annotation.txt")) else None
        left = git(clone, "for-each-ref", "refs/release-notes/", env=env)
        return r.returncode, out, left


def tag_message_cases(block_text):
    out = []
    for kind, message, want in (("annotated", TAG_MESSAGE, TAG_MESSAGE),
                                ("annotated", "\n\n" + TAG_MESSAGE + "\n\n", TAG_MESSAGE),
                                ("signed", TAG_MESSAGE, TAG_MESSAGE),
                                ("annotated", "1.2.3", ""),
                                ("lightweight", None, ""),
                                ("no remote tag", None, "")):
        rc, got, left = read_tag(block_text, kind, message)
        out.append((rc == 0, "%s %r: the block must exit 0, got %d" % (kind, message, rc)))
        out.append((got == want, "%s %r: annotation.txt %r, want %r" % (kind, message, got, want)))
        out.append((left == "", "%s: the scratch ref must be deleted, left %r" % (kind, left)))
    return out


def structure():
    ok = True
    names = [s["name"] for s in STEPS]
    pos = {n: i for i, n in enumerate(names)}
    claim, pub, red = "Claim this tag", "Publish to the GitHub Release", "End red when notes were not generated"
    for n in (claim, pub, red):
        if n not in pos:
            return [(False, "step %r is missing" % n)]
    val, ann = "Validate announce", "Resolve announce"
    if val not in pos or ann not in pos:
        return [(False, "step %r or %r is missing" % (val, ann))]
    return [(pos[val] < pos[claim] < pos[ann] < pos[pub], "order validate<claim<announce<publish"),
            (pos[claim] < pos[pub] < pos[red], "order claim<publish<red"),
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
arms_guard(len(base) + len(st))  # the arms (named 1..4, A1..A7) and the structure checks
if bad:
    print("SUBJECT FAILED: " + ", ".join(sorted(set(bad))))
    sys.exit(1)

print("== mutants ==")
GATE_RE = re.compile(r'if \[ "\$GEN" = "success" \].*?; then')
if not GATE_RE.search(BLOCKS["result"]):
    measurement_failed("the success gate in the result block was not found; mutants cannot be built")


def mutant(name, blocks=None, ifs=None, steps=None, expect=(), annotation_block=None):
    kw = {}
    if annotation_block is not None:
        kw["annotation_block"] = annotation_block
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
CREATED_RE = re.compile(r'created=(true|false)')
if len(CREATED_RE.findall(BLOCKS["claim"])) != 2 or "say=false; why=\"input=false\"" not in BLOCKS["announce"]:
    measurement_failed("the claim's created outputs or the announce block's false branch were not found; mutants cannot be built")
created_true = dict(BLOCKS, claim=CREATED_RE.sub("created=true", BLOCKS["claim"]))
created_false = dict(BLOCKS, claim=CREATED_RE.sub("created=false", BLOCKS["claim"]))
GATE = " && steps.announce.outputs.announce == 'true'"
if any(GATE not in v for v in SINKS.values()):
    measurement_failed("the announce gate is not in both sinks' if:; the gate mutant cannot be built")
nogate = {k: v.replace(GATE, "") for k, v in SINKS.items()}
false_says = dict(BLOCKS, announce=BLOCKS["announce"].replace('say=false; why="input=false"', 'say=true; why="input=false"'))
kept = dict(BLOCKS, result=BLOCKS["result"].replace("mv .release-notes/notes.kept .release-notes/notes.md", "true"))
unescaped = dict(BLOCKS, result=BLOCKS["result"].replace("| sed 's/%/%25/g'", ""))
uncapped = dict(BLOCKS, result=BLOCKS["result"].replace("| head -5 |", "|"))
if kept == BLOCKS or unescaped == BLOCKS or uncapped == BLOCKS:
    measurement_failed("the notice handling was not found in the result block; its mutants cannot be built")
RACE = "elif grep -qi 'already exists' <<< \"$OUT\"; then"
SKIP_WARN = 'echo "::warning title=Release notes not generated::release $TAG $WHY'
if RACE not in BLOCKS["claim"] or SKIP_WARN not in BLOCKS["claim"]:
    measurement_failed("the race branch or the skip warning was not found in the claim block; its mutants cannot be built")
race_unhandled = dict(BLOCKS, claim=BLOCKS["claim"].replace(RACE, "elif false; then"))
race_everything = dict(BLOCKS, claim=BLOCKS["claim"].replace(RACE, "elif true; then"))
skip_notice = dict(BLOCKS, claim=BLOCKS["claim"].replace(SKIP_WARN, 'echo "::notice::release $TAG $WHY'))
no_message = dict(BLOCKS, result=BLOCKS["result"].replace("cat .release-notes/annotation.txt", "true"))
FETCH = 'git fetch --quiet --no-tags origin "+refs/tags/$TAG:$ANN_REF" 2>/dev/null'
local_tag = ANNOTATION.replace(FETCH, 'git update-ref "$ANN_REF" "refs/tags/$TAG"')
with_sig = ANNOTATION.replace('"${ANN_FULL%"$ANN_SIG"}"', '"$ANN_FULL"')
if no_message == BLOCKS or local_tag == ANNOTATION or with_sig == ANNOTATION:
    measurement_failed("the tag-message handling was not found; its mutants cannot be built")
allgood = all([
    mutant("the create race is not handled", blocks=race_unhandled, expect=("R",)),
    mutant("every create refusal is a race", blocks=race_everything, expect=("R",)),
    mutant("the skip is only a notice", blocks=skip_notice, expect=("W",)),
    mutant("tag message left out of the body", blocks=no_message, expect=("T",)),
    mutant("tag message read from the local tag", annotation_block=local_tag, expect=("G",)),
    mutant("tag message keeps the signature", annotation_block=with_sig, expect=("G",)),
    mutant("notice published in the body", blocks=kept, expect=("N",)),
    mutant("notice % not escaped", blocks=unescaped, expect=("N",)),
    mutant("notices not capped", blocks=uncapped, expect=("N",)),
    mutant("generation always fails", blocks=always_fail, expect=("1",)),
    mutant("generation always succeeds", blocks=always_ok, expect=("2", "3")),
    mutant("red step deleted", steps=tuple(s for s in ALL if s != "red"), expect=("2",)),
    mutant("factual body replaced by apology", blocks=apology, expect=("2",)),
    mutant("created always says created", blocks=created_true, expect=("A2",)),
    mutant("created always says reclaimed", blocks=created_false, expect=("A1",)),
    mutant("announce gate deleted", ifs=dict(IFS, _sinks=nogate), expect=("A2", "A4")),
    mutant("false announces", blocks=false_says, expect=("A4",)),
])
if not allgood:
    print("MUTANT MISSED: an arm does not discriminate")
    sys.exit(1)
print("all arms pass on the subject and every mutant is caught")
