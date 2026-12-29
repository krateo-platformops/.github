#!/usr/bin/env python3
"""release-oci.yaml verifies, after the push, that each published chart's appVersion is the value THIS RUN
resolved for it, and refuses BEFORE the push both a dispatched publish that leaves `app_version` at its
default, any run that resolved nothing for a chart authoring APP_VERSION, and a tag push in the application's own
repository whose resolved app version is not the tag being published (#289).

    python3 .github/scripts/release_oci_appversion_test.py [repo-root]

Three blocks are read out of the workflow and run as written, so these are the bytes callers run: the
`appVersion source` block (which placeholder a chart authored, read from the SOURCE Chart.yaml before
stamping), the `appVersion expectations` block (what crosses the step boundary as data), and the
`published appVersion check` block (the comparison against the registry). `helm` is stubbed, so the
"published" chart is whatever an arm says the registry serves — which is the only way to tell a chart
published with the right appVersion apart from one published with a plausible wrong one.

appVersion has THREE legitimate outcomes, and a check that compared against the tag would refuse two:
    authors `appVersion: CHART_VERSION` -> the release version
    authors `appVersion: APP_VERSION`   -> the deployed IMAGE tag, legitimately DIFFERENT
    authors neither                     -> literal, untouched, nothing this run resolved to compare
So the arms below include a chart whose published appVersion legitimately differs from the chart version
(it would be refused by a comparison against the tag), and two charts that author no placeholder at all
(a literal appVersion, and no appVersion key: krateo-platformops/oasgen-provider's oasgen-provider-crds).

Then six mutants, in both directions, because the rule's whole purpose is to catch a result that looks
correct: the verdict forced to pass, the verdict forced to refuse, the comparison aimed at the chart
version instead of the resolved app version (the reporting repository's own mistake, visible only to the
APP_VERSION arm), the unreadable-registry control removed, and each block deleted.

Fails (exit 2) when a block, the workflow or the tools cannot be read: a setup failure must not look like
a subject failure.
"""
import io
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import textwrap

import yaml

ROOT = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else ".")
WF = os.path.join(ROOT, ".github", "workflows", "release-oci.yaml")
PUSH_STEP = "Discover, version, package & push every first-class chart"
VERIFY_STEP = "Verify every published chart's appVersion"
OCI = "oci://ghcr.io/krateo-platformops/charts"


def measurement_failed(msg):
    print("FAILED MEASUREMENT: " + msg)
    sys.exit(2)


try:
    TEXT = open(WF).read()
except OSError as err:
    measurement_failed("cannot read %s: %s" % (WF, err))

for tool, probe in (("yq", ["yq", "--version"]), ("jq", ["jq", "--version"]),
                    ("bash", ["bash", "-c", "echo ${BASH_VERSINFO[0]}.${BASH_VERSINFO[1]}"])):
    try:
        out = subprocess.run(probe, capture_output=True, text=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError) as err:
        measurement_failed("%s is needed to run the workflow's own blocks and is not usable: %s" % (tool, err))
    if tool == "yq" and " v4." not in out:
        measurement_failed("yq is %r, not a v4 release; the blocks use v4 syntax" % out.strip())
    if tool == "bash" and [int(n) for n in out.strip().split(".")] < [4, 4]:
        # Associative arrays, and `${#a[@]}` on an empty array under `set -u`: the blocks use both.
        measurement_failed("bash is %r; the blocks need 4.4 or newer" % out.strip())


def block(name):
    m = re.search(r"\n[ \t]*# BEGIN %s\b.*?\n(.*?)\n[ \t]*# END %s\b" % (re.escape(name), re.escape(name)), TEXT, re.S)
    if not m:
        measurement_failed("the %r block is not marked exactly once in %s" % (name, WF))
    return textwrap.dedent(m.group(1))


SOURCE = block("appVersion source")
EXPECT_BLOCK = block("appVersion expectations")
CHECK = block("published appVersion check")
GATE = block("app-version input gate")

# The line the workflow already uses to record the CHART_VERSION case, taken from the workflow rather than
# re-implemented here: the `appVersion source` block reads it, and a test that guessed its value could run the
# wrong branch and still look green.
_app = re.findall(r"^[ \t]*(app_placeholder=.*)$", TEXT, re.M)
if len(_app) != 1:
    measurement_failed("expected exactly one app_placeholder assignment in %s, found %d" % (WF, len(_app)))
APP_PLACEHOLDER = _app[0].strip()

PRELUDE = """set -euo pipefail
export LC_ALL=C
export PATH=%s:"${PATH}"
cd %s
CHART_VERSION=%s
APP_VERSION=%s
OCI_REPO=%s
GITHUB_OUTPUT=%s
charts=(chart)
d=chart
declare -A tgz_of=(); tgz_of[chart]=%s
declare -A ok_of=(); ok_of[chart]=1
declare -A appver_src=()
declare -A appver_want=()
appimg_charts=()
%s
"""


def shq(s):
    return "'" + str(s).replace("'", "'\\''") + "'"


def fixture(work, source_chart, packaged_chart):
    """The chart as its author wrote it (on disk, unstamped) and as it was packaged (inside the .tgz)."""
    os.makedirs(os.path.join(work, "chart"), exist_ok=True)
    open(os.path.join(work, "chart", "Chart.yaml"), "w").write(source_chart)
    tgz = os.path.join(work, "demo.tgz")
    with tarfile.open(tgz, "w:gz") as t:
        data = packaged_chart.encode()
        ti = tarfile.TarInfo("demo/Chart.yaml")
        ti.size = len(data)
        t.addfile(ti, io.BytesIO(data))
    return tgz


def helm_stub(work, published_chart, ref=None, version=None):
    """`helm show chart <ref> --version <v>`: the registry, as a registry behaves.

    It serves the arm's published chart only when ASKED FOR THE RIGHT ONE, and otherwise fails the way a
    registry fails on a chart it does not hold. Without that, a check that read back the wrong chart, or the
    wrong version of the right chart, would be served the arm's answer anyway and every arm would pass.
    `published_chart` None is a registry that cannot be reached at all. Chart.yaml goes to stdout and helm's
    own `Pulled:`/`Digest:` lines to stderr, measured against ghcr.io on 2026-12-01.
    """
    d = os.path.join(work, "bin")
    os.makedirs(d, exist_ok=True)
    p = os.path.join(d, "helm")
    if published_chart is None:
        body = ('#!/usr/bin/env bash\necho "Error: failed to download chart: unexpected status from HEAD request: '
                '500 Internal Server Error" >&2\nexit 1\n')
    else:
        open(os.path.join(d, "published.yaml"), "w").write(published_chart)
        body = ('#!/usr/bin/env bash\n'
                'if [ "${1:-}" = show ] && [ "${2:-}" = chart ] && [ "${3:-}" = %s ] \\\n'
                '   && [ "${4:-}" = --version ] && [ "${5:-}" = %s ]; then\n'
                '  echo "Pulled: ${3#oci://}:${5}" >&2\n'
                '  cat "$(dirname "$0")/published.yaml"\n'
                '  exit 0\n'
                'fi\n'
                'echo "Error: ${*} : chart not found: the registry holds %s at %s" >&2\n'
                'exit 1\n') % (shq(ref), shq(version), ref, version)
    open(p, "w").write(body)
    os.chmod(p, 0o755)
    return d


def prelude(work, tgz, cv, av):
    return PRELUDE % (shq(os.path.join(work, "bin")), shq(work), shq(cv), shq(av), shq(OCI),
                      shq(os.path.join(work, "gh-output")), shq(tgz), APP_PLACEHOLDER)


def run(prog):
    p = subprocess.run(["bash", "--noprofile", "--norc", "-c", prog], capture_output=True, text=True)
    return p.returncode, p.stdout + p.stderr


CHART = "apiVersion: v2\nname: demo\nversion: {v}\n"
APPV = CHART + "appVersion: {a}\n"

# (label, source appVersion, packaged appVersion, published appVersion | None=registry unreachable,
#  chart_version, app_version, refused?, strings the output must carry)
VERIFY = [
    ("authors CHART_VERSION, published value is the resolved chart version",
     "CHART_VERSION", "1.8.0", "1.8.0", "1.8.0", "1.7.0", False, ["ok: demo 1.8.0", "CHART_VERSION this run resolved"]),
    ("authors APP_VERSION, published value is the resolved app version and DIFFERS from the chart version",
     "APP_VERSION", "1.7.0", "1.7.0", "1.8.0-rc.1", "1.7.0", False, ["ok: demo 1.8.0-rc.1", "APP_VERSION this run resolved"]),
    ("authors APP_VERSION, published value is not what this run resolved",
     "APP_VERSION", "4.5.6", "1.2.3", "1.8.0", "4.5.6", True, ["'1.2.3'", "'4.5.6'", "APP_VERSION placeholder"]),
    ("authors CHART_VERSION, published value is not what this run resolved",
     "CHART_VERSION", "1.8.0", "1.7.0", "1.8.0", "4.5.6", True, ["'1.7.0'", "'1.8.0'", "CHART_VERSION placeholder"]),
    ("authors a literal appVersion (PUBLISHING.md rule 4, versioned on its own)",
     "2026.1", "2026.1", "2026.1", "1.8.0", "1.7.0", False, ["skipped: demo 1.8.0", "authors no appVersion placeholder"]),
    ("authors no appVersion at all (oasgen-provider-crds)",
     None, None, None, "1.8.0", "1.7.0", False, ["skipped: demo 1.8.0", "authors no appVersion placeholder"]),
    ("the published chart cannot be read back (the check's own control)",
     "APP_VERSION", "4.5.6", None, "1.8.0", "4.5.6", True, ["cannot read the PUBLISHED chart back"]),
    # The gate refuses this before the push (GATE_CASES below); the comparison is the backstop, and an empty
    # `want` must not read as "equal to a missing appVersion".
    ("authors APP_VERSION while this run resolved no app version: the literal placeholder is published",
     "APP_VERSION", "APP_VERSION", "APP_VERSION", "1.8.0-rc.1", "", True, ["'APP_VERSION'", "'<none>'"]),
]

DISPATCH_MSG = "must pass app_version"
UNRESOLVED_MSG = "resolved no app version"
TAGPUSH_MSG = "resolved for this tag push"
OWN, CHART_REPO = "krateo-platformops/example", "krateo-platformops/example-chart"
# (label, source appVersion, event, app_version input, dry_run, resolved app_version, refused?, message
#  [, the repository the run is in; default OWN [, the ref type; default tag for a push, else branch]]). The chart version is 1.8.0-rc.1 (gate_prog).
GATE_CASES = [
    # Refusal 1: a dispatched publish that left the input at its default. Each of the four arms after it drops
    # exactly one conjunct, so none of them may refuse.
    ("a dispatched publish, app_version at its default, a chart authors APP_VERSION",
     "APP_VERSION", "workflow_dispatch", "", "false", "1.7.0", True, DISPATCH_MSG),
    ("a dispatched publish, app_version at its default, no chart authors APP_VERSION",
     "CHART_VERSION", "workflow_dispatch", "", "false", "1.7.0", False, ""),
    ("a dispatched publish, app_version at its default, a chart authors no appVersion at all",
     None, "workflow_dispatch", "", "false", "1.7.0", False, ""),
    ("a dispatched publish that passes app_version, a chart authors APP_VERSION",
     "APP_VERSION", "workflow_dispatch", "1.7.0", "false", "1.7.0", False, ""),
    ("a tag push, app_version at its default resolved to the tag, a chart authors APP_VERSION",
     "APP_VERSION", "push", "", "false", "1.8.0-rc.1", False, ""),
    ("a dispatched DRY RUN, app_version at its default, a chart authors APP_VERSION",
     "APP_VERSION", "workflow_dispatch", "", "true", "1.7.0", False, ""),
    # Refusal 2: nothing resolved for a chart that authors APP_VERSION. Any event, EITHER mode — publishing the
    # literal placeholder would burn the version number, and a published version cannot be replaced.
    ("a TAG PUSH that resolved no app version, a chart authors APP_VERSION (the residual path)",
     "APP_VERSION", "push", "", "false", "", True, UNRESOLVED_MSG),
    ("a dispatched DRY RUN that resolved no app version, a chart authors APP_VERSION",
     "APP_VERSION", "workflow_dispatch", "", "true", "", True, UNRESOLVED_MSG),
    ("a tag push that resolved no app version, but no chart authors APP_VERSION",
     "CHART_VERSION", "push", "", "false", "", False, ""),
    ("a tag push that resolved no app version, and no chart authors any appVersion",
     None, "push", "", "false", "", False, ""),
    # Refusal 3 (#289): a tag push in the application's own repository whose default is not the tag being published.
    # Each arm after the first drops exactly one conjunct, so none of them may refuse.
    ("a tag push in the app's own repository whose default is ANOTHER version, a chart authors APP_VERSION",
     "APP_VERSION", "push", "", "false", "1.7.0", True, TAGPUSH_MSG),
    ("the same in a -chart repository, numbered on its own",
     "APP_VERSION", "push", "", "false", "1.7.0", False, "", CHART_REPO),
    ("the same with app_version passed",
     "APP_VERSION", "push", "1.7.0", "false", "1.7.0", False, ""),
    ("the same as a DRY RUN",
     "APP_VERSION", "push", "", "true", "1.7.0", False, ""),
    ("the same where no chart authors APP_VERSION",
     "CHART_VERSION", "push", "", "false", "1.7.0", False, ""),
    ("the same on a BRANCH push publishing an explicit chart_version: no tag of that name to resolve to",
     "APP_VERSION", "push", "", "false", "1.7.0", False, "", OWN, "branch"),
]


def verify_prog(case, source=SOURCE, expect=EXPECT_BLOCK, check=CHECK):
    label, src_app, pkg_app, pub_app, cv, av, refused, wants = case
    work = tempfile.mkdtemp()
    src = APPV.format(v="CHART_VERSION", a=src_app) if src_app is not None else CHART.format(v="CHART_VERSION")
    pkg = APPV.format(v=cv, a=pkg_app) if pkg_app is not None else CHART.format(v=cv)
    pub = None
    if pub_app is not None:
        pub = APPV.format(v=cv, a=pub_app)
    elif src_app is None:
        pub = CHART.format(v=cv)
    tgz = fixture(work, src, pkg)
    helm_stub(work, pub, ref="%s/demo" % OCI, version=cv)
    out = os.path.join(work, "gh-output")
    return prelude(work, tgz, cv, av) + "\n".join([
        source,
        expect,
        'EXPECT="$(sed -n %s %s | tail -1)"' % (shq("s/^appversion_expect=//p"), shq(out)),
        check,
        "echo PASSED",
    ])


def gate_prog(case, source=SOURCE, gate=GATE):
    label, src_app, event, given, dry, av, refused, msg = case[:8]
    repo = case[8] if len(case) > 8 else OWN
    ref_type = case[9] if len(case) > 9 else ("tag" if event == "push" else "branch")
    work = tempfile.mkdtemp()
    src = APPV.format(v="CHART_VERSION", a=src_app) if src_app is not None else CHART.format(v="CHART_VERSION")
    tgz = fixture(work, src, src)
    helm_stub(work, None)  # the gate runs before any push; it must never consult the registry
    return prelude(work, tgz, "1.8.0-rc.1", av) + "\n".join([
        "EVENT_NAME=%s" % shq(event),
        "GITHUB_REPOSITORY=%s" % shq(repo),
        "REF_TYPE=%s" % shq(ref_type),
        "APP_VERSION_INPUT=%s" % shq(given),
        "DRY_RUN=%s" % shq(dry),
        source,
        gate,
        "echo PASSED",
    ])


def judge(refused, wants, rc, out, absent=()):
    if any(a in out for a in absent):
        return False
    if refused:
        return rc != 0 and all(w in out for w in wants)
    return rc == 0 and "PASSED" in out and all(w in out for w in wants)


bad = []
ARMS_RUN = 0

# The number of arms this suite runs. A suite that silently stops running an arm looks exactly like a suite that
# passed, so the count is declared here and compared with the number actually executed (arms_guard, at the end).
# Adding or removing an arm means changing this number in the same commit, on purpose. Idea: oasgen-provider.
EXPECTED_ARMS = 39


def arms_guard(ran):
    """Print the count on every outcome; a mismatch is a broken instrument (exit 2, like VOID), never a finding."""
    print("arms: %d of %d" % (ran, EXPECTED_ARMS))
    if ran != EXPECTED_ARMS:
        print("UNREADABLE SUITE: it ran %d arms but declares %d. An arm was skipped or added, so a pass or a failure "
              "here says nothing about the arms that did not run. This is a broken instrument, not a failed check: "
              "do not edit the subject code to clear it; restore the arm, or change EXPECTED_ARMS if the arm list "
              "was changed on purpose." % (ran, EXPECTED_ARMS))
        sys.exit(2)



def arms(source=SOURCE, expect=EXPECT_BLOCK, check=CHECK, gate=GATE, report=True):
    """Every arm's verdict. Returns the labels whose expectation does NOT hold."""
    global ARMS_RUN
    broken = []
    for case in VERIFY:
        label, refused, wants = case[0], case[6], case[7]
        rc, out = run(verify_prog(case, source, expect, check))
        ARMS_RUN += 1 if report else 0
        ok = judge(refused, wants, rc, out)
        if report:
            print("%s  %s: %s" % ("ok  " if ok else "FAIL", "refuses" if refused else "accepts", label))
            if not ok:
                print(textwrap.indent(out, "      "))
        if not ok:
            broken.append(label)
    for case in GATE_CASES:
        label, refused, msg = case[0], case[6], case[7]
        # WHICH refusal fired, not merely that one did: the two are conditional in different ways, so an arm
        # that only asked "did it fail?" could be satisfied by the wrong one. A passing arm must show neither.
        wants = [msg] if refused else []
        absent = [m for m in (DISPATCH_MSG, UNRESOLVED_MSG, TAGPUSH_MSG) if m != msg]
        rc, out = run(gate_prog(case, source, gate))
        ARMS_RUN += 1 if report else 0
        ok = judge(refused, wants, rc, out, absent)
        if report:
            print("%s  %s: %s" % ("ok  " if ok else "FAIL", "refuses" if refused else "accepts", label))
            if not ok:
                print(textwrap.indent(out, "      "))
        if not ok:
            broken.append(label)
    return broken


bad += arms()

# Mutants, in both directions. A check that cannot go red is worse than none here, because the result it
# exists to catch is the one that looks correct.
COMPARE = 'if [ "${pub}" != "${want}" ]; then'
SKIP = 'if [ "${source}" = none ]; then'
UNREADABLE = 'if [ "${rc}" != 0 ]; then'
ASKED = '--version "${version}"'
GATE_IFS = re.findall(r"(?s)^if \[ \"\$\{#appimg_charts\[@\]\}\".*?; then$", GATE, re.M)
for literal, name in ((COMPARE, "the comparison"), (SKIP, "the skip"), (UNREADABLE, "the unreadable-registry control"),
                      (ASKED, "the version asked of the registry")):
    if CHECK.count(literal) != 1:
        measurement_failed("%s is not written exactly once in the published appVersion check: %r" % (name, literal))
if len(GATE_IFS) != 3:
    measurement_failed("the app-version input gate holds %d `if [ \"${#appimg_charts[@]}\" ... ; then conditions, not the"
                       " three independent refusals (a dispatched publish at the default, nothing resolved, and a tag"
                       " push resolved to another version)" % len(GATE_IFS))


DISPATCH_IF, UNRESOLVED_IF, TAGPUSH_IF = GATE_IFS
if ("EVENT_NAME" not in DISPATCH_IF or "EVENT_NAME" in UNRESOLVED_IF or '-z "${APP_VERSION}"' not in UNRESOLVED_IF
        or '"${EVENT_NAME}" = push' not in TAGPUSH_IF or "*-chart" not in TAGPUSH_IF
        or '[ "${REF_TYPE}" = tag ]' not in TAGPUSH_IF):
    measurement_failed("the gate's three conditions are not (a dispatched publish at the default), (nothing "
                       "resolved), (a tag push resolved to another version); the mutants below would aim at the wrong "
                       "one: %r / %r / %r" % (DISPATCH_IF, UNRESOLVED_IF, TAGPUSH_IF))


def gate_forced(to):
    g = GATE
    for cond in GATE_IFS:
        g = g.replace(cond, "if %s; then" % to)
    return g


MUTANTS = [
    ("every verdict forced to PASS", dict(check=CHECK.replace(COMPARE, "if false; then"),
                                          gate=gate_forced("false"))),
    ("every verdict forced to REFUSE", dict(check=CHECK.replace(COMPARE, "if true; then").replace(SKIP, "if false; then"),
                                            gate=gate_forced("true"))),
    ("compared against the chart version, not the resolved app version",
     dict(check=CHECK.replace(COMPARE, 'if [ "${pub}" != "${version}" ]; then'))),
    ("the unreadable-registry control removed", dict(check=CHECK.replace(UNREADABLE, "if false; then"))),
    ("the registry asked for the RESOLVED value as if it were the chart version",
     dict(check=CHECK.replace(ASKED, '--version "${want}"'))),
    ("the published appVersion check deleted", dict(check="true")),
    ("the app-version input gate deleted", dict(gate="true")),
    ("the unresolved-app-version refusal deleted", dict(gate=GATE.replace(UNRESOLVED_IF, "if false; then"))),
    # The asymmetry between the two refusals is deliberate and load-bearing: refusal 1 is publish-only, refusal 2
    # is not, because what it refuses cannot be published in either mode and a green rehearsal would mislead.
    ("the unresolved-app-version refusal mode-gated like the other",
     dict(gate=GATE.replace(UNRESOLVED_IF, UNRESOLVED_IF.replace("; then", ' && [ "${DRY_RUN:-false}" != true ]; then')))),
    ("the tag-push refusal deleted (#289)", dict(gate=GATE.replace(TAGPUSH_IF, "if false; then"))),
    ("the tag-push refusal without its -chart exemption",
     dict(gate=GATE.replace(TAGPUSH_IF, TAGPUSH_IF.replace('[[ "${GITHUB_REPOSITORY}" != *-chart ]] && ', "")))),
    ("the tag-push refusal without its tag-ref condition (a branch push refused)",
     dict(gate=GATE.replace(TAGPUSH_IF, TAGPUSH_IF.replace(' && [ "${REF_TYPE}" = tag ]', "")))),
]
print()
caught_by = {}
for label, kw in MUTANTS:
    caught = arms(report=False, **kw)
    caught_by[label] = caught
    print("%s  mutant: %-62s caught by %d arm(s)" % ("ok  " if caught else "FAIL", label, len(caught)))
    for c in caught:
        print("        %s" % c)
    if not caught:
        bad.append("mutant not caught: " + label)
# The APP_VERSION arm is the one that proves nothing is compared against the tag, so it must be the
# discriminator for the mutant aimed at exactly that: a count is not enough, the right arm must be the one.
aimed = "compared against the chart version, not the resolved app version"
if not any("DIFFERS from the chart version" in c for c in caught_by.get(aimed, [])):
    bad.append("the chart-version mutant is not caught by the arm whose published appVersion differs from it")
else:
    print("ok  the chart-version mutant is caught by the arm whose published appVersion legitimately differs")

# Structure, read from the file.
print()
wf = yaml.safe_load(TEXT)
steps = wf["jobs"]["package-and-push"]["steps"]
names = [s.get("name", "") for s in steps]
if PUSH_STEP not in names:
    measurement_failed("no %r step in package-and-push" % PUSH_STEP)
push_script = steps[names.index(PUSH_STEP)]["run"]
verify = steps[names.index(VERIFY_STEP)] if VERIFY_STEP in names else {}
vif = str(verify.get("if", ""))
checks = [
    ("the verification is a step of package-and-push", bool(verify)),
    ("it runs AFTER the push step", VERIFY_STEP in names and names.index(VERIFY_STEP) > names.index(PUSH_STEP)),
    ("it is gated on the RESOLVED mode, like the collect job", "needs.mode.outputs.dry_run != 'true'" in vif),
    ("it is not gated on the event or the input instead",
     "github.event_name" not in vif and "inputs.app_version" not in vif and "inputs.dry_run" not in vif),
    ("it keeps the implicit success() explicitly, so a failed push is not re-reported as an unreadable chart",
     "success()" in vif),
    ("it reads the expectations the push step emitted", "appversion_expect" in str(verify.get("env", {}))),
    ("it takes no credential of its own", not re.search(r"secrets\.|REGISTRY_PASSWORD", str(verify.get("env", {})))),
    ("the appVersion source is read BEFORE Chart.yaml is stamped",
     0 <= push_script.find("# BEGIN appVersion source") < push_script.find('sed -i "s/CHART_VERSION/')),  # sed-i-ok: asserts the workflow's text (Linux), never runs it
    ("the app-version input gate comes before push_chart is defined",
     0 <= push_script.find("# BEGIN app-version input gate") < push_script.find("push_chart() {")),
    ("the gate reads the app_version INPUT, not only the resolved value", "APP_VERSION_INPUT" in GATE),
    ("both refusals are pre-push, in the gate, not only in the post-push check",
     DISPATCH_MSG in GATE and UNRESOLVED_MSG in GATE),
    ("the unresolved-app-version refusal is not mode-gated", "DRY_RUN" not in UNRESOLVED_IF),
    ("the step wires inputs.app_version to it",
     str(steps[names.index(PUSH_STEP)].get("env", {})).find("inputs.app_version") >= 0),
    ("the comparison never reaches for the tag or the chart version",
     not re.search(r"GITHUB_REF_NAME|CHART_VERSION", CHECK)),
    ("the published appVersion check is not in the push step",
     "# BEGIN published appVersion check" not in push_script),
]
for label, ok in checks:
    ARMS_RUN += 1
    print("%s  %s" % ("ok  " if ok else "FAIL", label))
    if not ok:
        bad.append(label)

print()
arms_guard(ARMS_RUN)
if bad:
    print("%d expectation(s) failed" % len(bad))
    sys.exit(1)
print("all %d arms (%d verification, %d gate), %d mutants and %d structural checks hold"
      % (len(VERIFY) + len(GATE_CASES), len(VERIFY), len(GATE_CASES), len(MUTANTS), len(checks)))
