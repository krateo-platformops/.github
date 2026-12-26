#!/usr/bin/env python3
"""release-oci.yaml resolves every chart it published ANONYMOUSLY, after the push, and proves the probe
before it believes it.

    python3 .github/scripts/release_oci_anonymous_test.py [repo-root]

The third read-back. push.sh reads every pushed manifest back as the AUTHENTICATED PUSHER, and the
appVersion step reuses the job's `helm registry login` on purpose; a GHCR package that is PRIVATE resolves
perfectly for both, so both stay green on a chart nobody else can pull. The kubelet and core-provider that
install these charts pull WITHOUT credentials (preflight-refs.yaml's header), so this step asks the
consumer's question: does the published chart resolve with no credentials at all?

The `anonymous resolution check` block is read out of the workflow and run AS WRITTEN, so these are the
bytes callers run. `curl` is stubbed, so "the registry" is whatever an arm says it is — the only way to
tell a reachable chart from a plausibly-unreachable one, and the only way to run the arm that matters most:
a registry that answers everything.

ghcr.io distinguishes FOUR anonymous states, measured on 2026-12-01 (token exchange, then manifest GET):
    token refused, errors[0].code = UNAUTHORIZED   -> the package exists and is PRIVATE
    token refused, errors[0].code = DENIED         -> there is NO SUCH PACKAGE at that path
    token OK, manifest 404 MANIFEST_UNKNOWN        -> public package, that VERSION is absent
    token OK, manifest 200                         -> reachable
Private and absent are different findings with different fixes, so each has an arm, and both messages must
print the path they asked for: a reproduction of this check dropped the `charts/` namespace segment and got
DENIED for two real, public, working packages, which a three-state classifier would have called private.

The control is the point of the step, so most of what is below is about the control: "the absent version did
not resolve" is NOT a control, because a wrong host, a DNS fault, a refused token exchange and a private
package all make an absent version fail. The wrong-host arm is the one that proves the control discriminates
rather than merely exists, and the loosened-control mutant is the one it catches.

The invariant is a MATCH: package visibility must equal repository visibility ("if a repo is private, its
packages must be private"). The visibility block is read out of the workflow and run too, against a stubbed
GitHub API, and chained into the anonymous block exactly as the steps chain. No credentialed re-read exists
(the anonymous classifier already decides all four cases; a repo-linked token proves only its own access).

Fails (exit 2) when the block, the workflow or the tools cannot be read: a setup failure must not look like
a subject failure.
"""
import os
import re
import subprocess
import sys
import tempfile
import textwrap

import yaml

ROOT = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else ".")
WF = os.path.join(ROOT, ".github", "workflows", "release-oci.yaml")
PUSH_STEP = "Discover, version, package & push every first-class chart"
APPVER_STEP = "Verify every published chart's appVersion"
ANON_STEP = "Resolve every published chart ANONYMOUSLY"
OCI = "oci://ghcr.io/krateo-platformops/charts"


def measurement_failed(msg):
    print("FAILED MEASUREMENT: " + msg)
    sys.exit(2)


try:
    TEXT = open(WF).read()
except OSError as err:
    measurement_failed("cannot read %s: %s" % (WF, err))

for tool, probe in (("jq", ["jq", "--version"]),
                    ("bash", ["bash", "-c", "echo ${BASH_VERSINFO[0]}.${BASH_VERSINFO[1]}"])):
    try:
        out = subprocess.run(probe, capture_output=True, text=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError) as err:
        measurement_failed("%s is needed to run the workflow's own block and is not usable: %s" % (tool, err))
    if tool == "bash" and [int(n) for n in out.strip().split(".")] < [4, 4]:
        # `${#a[@]}` on an empty array under `set -u`, and `local` in a function: the block uses both.
        measurement_failed("bash is %r; the block needs 4.4 or newer" % out.strip())


def block(name):
    m = re.search(r"\n[ \t]*# BEGIN %s\b.*?\n(.*?)\n[ \t]*# END %s\b" % (re.escape(name), re.escape(name)), TEXT, re.S)
    if not m:
        measurement_failed("the %r block is not marked exactly once in %s" % (name, WF))
    return textwrap.dedent(m.group(1))


CHECK = block("anonymous resolution check")
VIS = block("repository visibility check")
# The block's executable lines only, for the checks that ask what it DOES rather than what it says.
CODE = "\n".join(ln for ln in CHECK.split("\n") if not ln.lstrip().startswith("#"))

PRELUDE = """set -euo pipefail
export LC_ALL=C
export PATH=%s:"${PATH}"
OCI_REPO=%s
PUBLISHED=%s
GITHUB_RUN_ID=%s
GITHUB_RUN_ATTEMPT=1
export GITHUB_REPOSITORY=krateo-platformops/demo GH_TOKEN=job-token
GITHUB_OUTPUT="$(mktemp)"
"""


def shq(s):
    return "'" + str(s).replace("'", "'\\''") + "'"


# `curl`, as ghcr.io answers an unauthenticated client. It serves the arm's registry and nothing else: a
# request to another HOST fails the way a wrong host fails (no stdout at all, so the block's `|| echo 000`
# is what it reads), and a manifest is served only for a version the arm says is there. Without that, every
# arm would be handed the answer it was looking for.
#
# It also decides whether the caller was ANONYMOUS: a credential on the token exchange (an Authorization
# header, or -u) makes it answer as the registry answers a logged-in maintainer, which for a PRIVATE
# package means serving it. That is what makes the private arm a test of anonymity and not just of a 401.
CURL_STUB = r"""#!/usr/bin/env bash
set -u
out=/dev/null; url=""; authed=0
while [ $# -gt 0 ]; do
  case "$1" in
    -o) out="$2"; shift 2 ;;
    -u) authed=1; shift 2 ;;
    -H) hv="$2"; case "$hv" in @*) hv="$(cat "${hv#@}" 2>/dev/null)" ;; esac
        case "$hv" in Authorization:*|authorization:*) authed=1 ;; esac; shift 2 ;;
    -w|-m|--max-time) shift 2 ;;
    -sS|-s|-S|-f|-fsSL) shift ;;
    *) url="$1"; shift ;;
  esac
done
. "$(dirname "$0")/state"
h="${url#https://}"; h="${h%%/*}"
if [ "${h}" = api.github.com ]; then
  case "${repo}" in
    public)    printf '%s' '{"name":"demo","private":false}' >"${out}"; echo 200 ;;
    private)   printf '%s' '{"name":"demo","private":true}' >"${out}"; echo 200 ;;
    forbidden) printf '%s' '{"message":"Resource not accessible"}' >"${out}"; echo 403 ;;
    nofield)   printf '%s' '{"name":"demo"}' >"${out}"; echo 200 ;;
    stringy)   printf '%s' '{"private":"true"}' >"${out}"; echo 200 ;;
  esac
  exit 0
fi
if [ "${h}" != "${host}" ]; then
  echo "curl: (6) Could not resolve host: ${h}" >&2
  exit 6
fi
case "${url}" in
  *"/token?"*)
    if [ "${mode}" = private ] && [ "${authed}" = 0 ]; then
      printf '%s' '{"errors":[{"code":"UNAUTHORIZED","message":"authentication required"}]}' >"${out}"
      echo 401; exit 0
    fi
    if [ "${mode}" = denied ]; then
      printf '%s' '{"errors":[{"code":"DENIED","message":"denied"}]}' >"${out}"
      echo 403; exit 0
    fi
    printf '%s' '{"token":"anonymous-pull-token"}' >"${out}"
    echo 200; exit 0 ;;
  *"/manifests/"*)
    ref="${url##*/manifests/}"
    if [ "${mode}" = answers_everything ]; then
      printf '%s' '{"schemaVersion":2}' >"${out}"
      echo 200; exit 0
    fi
    for v in ${present}; do
      if [ "${v}" = "${ref}" ]; then
        printf '%s' '{"schemaVersion":2}' >"${out}"
        echo 200; exit 0
      fi
    done
    printf '%s' '{"errors":[{"code":"MANIFEST_UNKNOWN","message":"manifest unknown"}]}' >"${out}"
    echo 404; exit 0 ;;
esac
echo "curl: the block asked for a URL this registry does not serve: ${url}" >&2
exit 1
"""


def stub(work, mode, present, host="ghcr.io", repo="public"):
    d = os.path.join(work, "bin")
    os.makedirs(d, exist_ok=True)
    open(os.path.join(d, "state"), "w").write("host=%s\nmode=%s\npresent='%s'\nrepo=%s\n" % (host, mode, present, repo))
    p = os.path.join(d, "curl")
    open(p, "w").write(CURL_STUB)
    os.chmod(p, 0o755)
    return d


# (label, registry mode, versions the registry holds, published charts, oci_repo, expected rc,
#  strings the output must carry, strings it must NOT carry)
CHARTS = '[{"name":"demo","version":"1.8.0"}]'
_BASE_ARMS = [
    ("the chart resolves anonymously and the absent-version control does not",
     "public", "1.8.0", CHARTS, OCI, 0,
     ["ok: demo 1.8.0 resolves WITHOUT credentials at ghcr.io/krateo-platformops/charts/demo",
      "absent-version manifest=404/MANIFEST_UNKNOWN",
      "anonymous resolution verified"],
     ["MEASUREMENT FAILED", "UNREACHABLE"]),
    ("the package is PRIVATE: it resolves for this job's login, and not without credentials",
     "private", "1.8.0", CHARTS, OCI, 1,
     ["UNAUTHORIZED", "EXISTS and is PRIVATE", "private WHEN IT IS FIRST CREATED", "Change visibility",
      "krateo-platformops organisation", "krateo-platformops/charts/demo",
      "PUBLISHED BUT UNREACHABLE WITHOUT CREDENTIALS", "it cannot prevent it"],
     ["MEASUREMENT FAILED", "THE PROBE IS BROKEN"]),
    ("the registry answers EVERY version, so the absent-version control resolves",
     "answers_everything", "1.8.0", CHARTS, OCI, 2,
     ["THE PROBE IS BROKEN", "the CONTROL RESOLVED", "0.0.0-absent-anon-control", "MEASUREMENT FAILED"],
     ["PUBLISHED BUT UNREACHABLE", "Change visibility"]),
    # The fourth required arm is the dry-run gate, below: it is not shell, so it is read off the step itself.
    ("there is NO SUCH PACKAGE at the path (DENIED), which is not a private one",
     "denied", "1.8.0", CHARTS, OCI, 1,
     ["DENIED", "NO PACKAGE", "krateo-platformops/charts/demo", OCI, "PUBLISHED BUT UNREACHABLE"],
     ["MEASUREMENT FAILED", "Change visibility", "PRIVATE"]),
    ("the registry host is wrong, so nothing lands in any state the registry defines",
     "public", "1.8.0", CHARTS, "oci://ghcr.invalid/krateo-platformops/charts", 2,
     ["THE PROBE IS BROKEN", "did not land in any state", "MEASUREMENT FAILED"],
     ["PUBLISHED BUT UNREACHABLE", "Change visibility"]),
    ("the package is public and resolves, but the version this run published is not in it",
     "public", "9.9.9", CHARTS, OCI, 1,
     ["MANIFEST_UNKNOWN", "is NOT in it", "not the package's visibility", "PUBLISHED BUT UNREACHABLE"],
     ["MEASUREMENT FAILED", "Change visibility"]),
    ("no published chart was listed, so the check read nothing",
     "public", "1.8.0", "[]", OCI, 1,
     ["nothing checked is not nothing wrong"],
     ["anonymous resolution verified"]),
    # EVERY published chart, not the first one: a release publishes a set, and a loop that resolved one and
    # reported the set would pass every arm above.
    ("every chart of a multi-chart release is resolved, not just the first",
     "public", "1.8.0 2.0.0",
     '[{"name":"demo","version":"1.8.0"},{"name":"demo-crds","version":"2.0.0"}]', OCI, 0,
     ["ok: demo 1.8.0 resolves", "ok: demo-crds 2.0.0 resolves",
      "charts/demo-crds", "2 chart(s) have the visibility a repository with private=false requires"],
     ["MEASUREMENT FAILED", "UNREACHABLE"]),
]

# Every arm above is a PUBLIC repository. The match check adds the PRIVATE-repository cases and the
# visibility-undeterminable ones. The arm's repo field is what the stubbed GitHub API says.
ARMS = [c + ("public",) for c in _BASE_ARMS] + [
    # case 3: repo PRIVATE + package PRIVATE
    ("repo PRIVATE + package PRIVATE: the correct state, so it passes (UNAUTHORIZED anonymously)",
     "private", "1.8.0", CHARTS, OCI, 0,
     ["ok: demo 1.8.0 is PRIVATE at ghcr.io/krateo-platformops/charts/demo", "private=true",
      "statement about visibility", "anonymous resolution verified"],
     ["LEAK", "MEASUREMENT FAILED", "UNREACHABLE"], "private"),
    # case 4: repo PRIVATE + package PUBLIC: the leak
    ("repo PRIVATE + package PUBLIC: a LEAK, which passed silently before",
     "public", "1.8.0", CHARTS, OCI, 1,
     ["LEAK", "PRIVATE repository", "PUBLICLY READABLE", "Change visibility", "Private",
      "krateo-platformops/charts/demo", "WITH THE WRONG VISIBILITY"],
     ["MEASUREMENT FAILED", "ok: demo", "anonymous resolution verified"], "private"),
    ("repo PRIVATE + package PUBLIC but this version absent: still a leak (the package is public)",
     "public", "9.9.9", CHARTS, OCI, 1,
     ["LEAK", "PUBLICLY READABLE"], ["MEASUREMENT FAILED", "anonymous resolution verified"], "private"),
    ("repo PRIVATE + no package at the path (DENIED): private is not the same as absent, the push failed",
     "denied", "1.8.0", CHARTS, OCI, 1,
     ["DENIED", "NO PACKAGE", "krateo-platformops/charts/demo", "PUBLISHED BUT UNREACHABLE"],
     ["MEASUREMENT FAILED", "ok: demo", "LEAK"], "private"),
    # arm 5: visibility cannot be determined -> exit 2, in each way it can fail
    ("visibility UNDETERMINABLE (API refuses, 403): exit 2, no default",
     "public", "1.8.0", CHARTS, OCI, 2,
     ["MEASUREMENT FAILED", "could not determine whether", "HTTP 403"],
     ["PASSED", "ok: demo", "LEAK", "PUBLISHED BUT UNREACHABLE"], "forbidden"),
    ("visibility UNDETERMINABLE (200 but no boolean `private`): exit 2, no default",
     "private", "1.8.0", CHARTS, OCI, 2,
     ["MEASUREMENT FAILED", "could not determine whether"], ["PASSED", "ok: demo", "LEAK"], "nofield"),
    ("visibility UNDETERMINABLE (`private` is a string, not a boolean): exit 2",
     "public", "1.8.0", CHARTS, OCI, 2,
     ["MEASUREMENT FAILED", "could not determine whether"], ["PASSED", "ok: demo"], "stringy"),
    # arm 6: the absent-version control is still required in BOTH visibility modes
    ("control required, repo PRIVATE: a registry that answers every version is a broken probe, not a leak",
     "answers_everything", "1.8.0", CHARTS, OCI, 2,
     ["THE PROBE IS BROKEN", "the CONTROL RESOLVED", "MEASUREMENT FAILED"],
     ["LEAK", "PUBLISHED BUT UNREACHABLE", "PASSED"], "private"),
    ("control required, repo PRIVATE: a wrong registry host is a broken probe, not a private package",
     "private", "1.8.0", CHARTS, "oci://ghcr.invalid/krateo-platformops/charts", 2,
     ["THE PROBE IS BROKEN", "did not land in any state", "MEASUREMENT FAILED"],
     ["LEAK", "PASSED", "ok: demo"], "private"),
    ("every chart of a multi-chart release is resolved, repo PRIVATE: one public package among them is a leak",
     "public", "1.8.0", '[{"name":"demo","version":"1.8.0"},{"name":"demo-crds","version":"2.0.0"}]', OCI, 1,
     ["LEAK", "demo-crds"], ["MEASUREMENT FAILED", "PASSED"], "private"),
]


def arm_prog(case, check=CHECK, vis=VIS):
    label, mode, present, published, oci, rc, wants, absent, repo = case
    work = tempfile.mkdtemp()
    stub(work, mode, present, host="ghcr.io", repo=repo)
    # The steps chain: the visibility step writes its output, the anonymous step reads it as REPO_PRIVATE.
    # `set -e` ends the program at the visibility step's exit 2, as Actions ends the job.
    return (PRELUDE % (shq(os.path.join(work, "bin")), shq(oci), shq(published), shq("4242"))
            + vis + '\nREPO_PRIVATE="$(sed -n "s/^private=//p" "${GITHUB_OUTPUT}")"\nexport REPO_PRIVATE\n'
            + check + "\necho PASSED\n")


def run(prog):
    p = subprocess.run(["bash", "--noprofile", "--norc", "-c", prog], capture_output=True, text=True)
    return p.returncode, p.stdout + p.stderr


def judge(want_rc, rc, out, wants, absent):
    if rc != want_rc:
        return False
    if want_rc == 0 and "PASSED" not in out:
        return False
    return all(w in out for w in wants) and not any(a in out for a in absent)


# The fourth arm: in dry-run mode the step does not run AT ALL, because nothing was published. The gate is an
# Actions expression, not shell, so it is EVALUATED here, over the grammar a resolved-mode gate uses:
# `success()`, the mode, `&&`, and a string comparison. A gate outside that grammar returns None and FAILS the
# arm — it is a gate on something other than the resolved mode, which is a defect in the workflow, not a
# broken instrument, so it must not exit 2 (measured: a gate changed to `github.event_name == 'push'` used to
# exit 2 here, which would have read as "the test could not run").
def gate_runs(expr, dry_run):
    m = re.match(r"^\$\{\{(.*)\}\}$", str(expr).strip(), re.S)
    if not m:
        return None
    ctx = {"success()": True, "needs.mode.outputs.dry_run": dry_run}
    value = True
    for term in m.group(1).split("&&"):
        term = term.strip()
        if term in ctx:
            v = ctx[term]
            if not isinstance(v, bool):
                return None
        else:
            cmp_ = re.match(r"^([A-Za-z_][\w.]*(?:\(\))?)\s*(==|!=)\s*'([^']*)'$", term)
            if not cmp_:
                return None
            left, op, right = cmp_.groups()
            if left not in ctx:
                return None
            v = (ctx[left] == right) if op == "==" else (ctx[left] != right)
        value = value and v
    return value


bad = []

ARMS_RUN = 0

# The number of arms this suite runs. A suite that silently stops running an arm looks exactly like a suite that
# passed, so the count is declared here and compared with the number actually executed (arms_guard, at the end).
# Adding or removing an arm means changing this number in the same commit, on purpose. Idea: oasgen-provider.
EXPECTED_ARMS = 37


def arms_guard(ran):
    """Print the count on every outcome; a mismatch is a broken instrument (exit 2, like VOID), never a finding."""
    print("arms: %d of %d" % (ran, EXPECTED_ARMS))
    if ran != EXPECTED_ARMS:
        print("UNREADABLE SUITE: it ran %d arms but declares %d. An arm was skipped or added, so a pass or a failure "
              "here says nothing about the arms that did not run. This is a broken instrument, not a failed check: "
              "do not edit the subject code to clear it; restore the arm, or change EXPECTED_ARMS if the arm list "
              "was changed on purpose." % (ran, EXPECTED_ARMS))
        sys.exit(2)


def arms(check=CHECK, report=True, gate=None, vis=VIS):
    """Every arm's verdict. Returns the labels whose expectation does NOT hold."""
    global ARMS_RUN
    broken = []
    for case in ARMS:
        ARMS_RUN += 1 if report else 0
        label, want_rc, wants, absent = case[0], case[5], case[6], case[7]
        rc, out = run(arm_prog(case, check, vis))
        ok = judge(want_rc, rc, out, wants, absent)
        if report:
            print("%s  exit %d: %s" % ("ok  " if ok else "FAIL", want_rc, label))
            if not ok:
                print("      got exit %d" % rc)
                print(textwrap.indent(out, "      "))
        if not ok:
            broken.append(label)
    # Arm 4, the mode gate.
    if gate is None:
        gate = GATE_IF
    label = "a DRY RUN does not run the step at all (the anonymous step or the visibility step), and a publish does"
    ARMS_RUN += 1 if report else 0
    dry, publish = gate_runs(gate, "true"), gate_runs(gate, "false")
    vdry, vpub = gate_runs(VIS_GATE, "true"), gate_runs(VIS_GATE, "false")
    ok = dry is False and publish is True and vdry is False and vpub is True
    if report:
        print("%s  gate:   %s" % ("ok  " if ok else "FAIL", label))
        if not ok:
            print("      `if: %s` -> runs in a dry run: %r, runs on a publish: %r (None: not a gate on the "
                  "resolved mode)" % (gate, dry, publish))
    if not ok:
        broken.append(label)
    return broken


# Structure, read from the file. An unparseable workflow is a setup failure, not a subject failure.
try:
    wf = yaml.safe_load(TEXT)
    steps = wf["jobs"]["package-and-push"]["steps"]
except Exception as err:
    measurement_failed("cannot read package-and-push's steps out of %s: %s" % (WF, err))
names = [s.get("name", "") for s in steps]
for needed in (PUSH_STEP, APPVER_STEP, ANON_STEP):
    if needed not in names:
        measurement_failed("no %r step in package-and-push" % needed)
VIS_STEP = "Determine the repository's visibility"
if VIS_STEP not in names:
    measurement_failed("no %r step in package-and-push" % VIS_STEP)
VIS_GATE = str(steps[names.index(VIS_STEP)].get("if", ""))
ANON = steps[names.index(ANON_STEP)]
GATE_IF = str(ANON.get("if", ""))
push_script = steps[names.index(PUSH_STEP)]["run"]

bad += arms()

# Mutants, in both directions. A check that cannot go red is worse than none here: a private package is
# exactly the result that looks correct to every other check in this file.
REAL_PROBE = 'real="$(probe "${path}" "${version}")"'
CTL_PROBE = 'ctl="$(probe "${path}" "${absent}")"'
CTL_CASE = """ctl_ok=0
  case "${ctl_state}" in
    absent-version)      ctl_ok=1 ;;
    private|no-package)  if [ "${ctl_state}" = "${real_state}" ]; then ctl_ok=1; fi ;;
  esac"""
MANIFEST_OK = 'if [ "${ms}" = 200 ]; then'
TOKEN_CURL = 'ts="$(curl -sS -m 30 -o "${tmp}/tok.json" -w \'%{http_code}\' \\'
for literal, what in ((REAL_PROBE, "the chart's own probe"), (CTL_PROBE, "the absent-version control probe"),
                      (CTL_CASE, "the control's verdict"), (MANIFEST_OK, "the manifest-200 test"),
                      (TOKEN_CURL, "the token exchange")):
    if CHECK.count(literal) != 1:
        measurement_failed("%s is not written exactly once in the anonymous resolution check: %r"
                           % (what, literal))

LOOSE_CTL = """ctl_ok=1
  if [ "${ctl_state}" = present ]; then ctl_ok=0; fi"""
VIS_OUT = 'echo "private=${priv}" >> "${GITHUB_OUTPUT}"'
LEAK_START = '            if [ "${REPO_PRIVATE}" = true ] && { [ "${real_state}" = present ]'
if VIS.count(VIS_OUT) != 1:
    measurement_failed("the visibility block does not write its output exactly once")
_m = re.search(r"\n[ \t]*# THE LEAK:.*?\n[ \t]*continue\n[ \t]*fi\n", CHECK, re.S)
if not _m or LEAK_START.strip() not in _m.group(0):
    measurement_failed("the leak case is not a single block in the anonymous resolution check")
VIS_FAIL = re.search(r"\n[ \t]*if \[ \"\$\{code\}\" != 200 \].*?\n[ \t]*fi\n", VIS, re.S)
if not VIS_FAIL or VIS.count(VIS_FAIL.group(0)) != 1:
    measurement_failed("the visibility block's failure branch is not a single block")
MUTANTS = [
    # The four the brief asks for, aimed at the arms that must catch them.
    ("visibility forced to always PUBLIC",
     dict(vis=VIS.replace(VIS_OUT, 'echo "private=false" >> "${GITHUB_OUTPUT}"')),
     "repo PRIVATE + package PRIVATE"),
    ("visibility forced to always PRIVATE",
     dict(vis=VIS.replace(VIS_OUT, 'echo "private=true" >> "${GITHUB_OUTPUT}"')),
     "the chart resolves anonymously"),
    ("the LEAK case deleted (repo PRIVATE + package PUBLIC)",
     dict(check=CHECK.replace(_m.group(0), "\n")),
     "repo PRIVATE + package PUBLIC: a LEAK"),
    ("an undeterminable visibility DEFAULTS to public instead of exit 2",
     dict(vis=VIS.replace(VIS_FAIL.group(0), '\nif [ "${code}" != 200 ]; then priv=false; fi\nif [ "${priv}" != true ] && [ "${priv}" != false ]; then priv=false; fi\n')),
     "visibility UNDETERMINABLE (API refuses"),
    # Same shape, other default.
    ("an undeterminable visibility DEFAULTS to private instead of exit 2",
     dict(vis=VIS.replace(VIS_FAIL.group(0), '\nif [ "${code}" != 200 ]; then priv=true; fi\nif [ "${priv}" != true ] && [ "${priv}" != false ]; then priv=true; fi\n')),
     "visibility UNDETERMINABLE (API refuses"),

    # The three the brief asks for, in both directions plus the control removed.
    ("the anonymous resolution forced to always SUCCEED",
     dict(check=CHECK.replace(REAL_PROBE, 'real="present manifest=200"')),
     "the package is PRIVATE"),
    ("the anonymous resolution forced to always FAIL",
     dict(check=CHECK.replace(REAL_PROBE, 'real="private token=401/UNAUTHORIZED"')),
     "the chart resolves anonymously"),
    ("the absent-version control probe deleted entirely",
     dict(check=CHECK.replace(CTL_PROBE, 'ctl="no control"').replace(CTL_CASE, "ctl_ok=1")),
     "answers EVERY version"),
    # The control loosened to "the absent version did not resolve", which is what makes a broken instrument
    # read as an unreachable chart. The wrong-host arm is the only one that can tell the difference.
    ("the control accepted on ANY failure, not token-OK plus 404 MANIFEST_UNKNOWN",
     dict(check=CHECK.replace(CTL_CASE, LOOSE_CTL)),
     "the registry host is wrong"),
    # Anonymity itself: with a credential on the token exchange, a private package resolves and the step's
    # whole question goes unasked.
    ("the token exchange given a credential, so the probe is no longer anonymous",
     dict(check=CHECK.replace(TOKEN_CURL, TOKEN_CURL[:-1] + '-u "x:y" \\')),
     "the package is PRIVATE"),
    ("any manifest response read as reachable",
     dict(check=CHECK.replace(MANIFEST_OK, "if true; then")), "the version this run published is not in it"),
    ("the whole anonymous resolution check deleted", dict(check="true"), None),
    ("the mode gate inverted, so the step runs in a dry run and not on a publish",
     dict(gate="${{ success() && needs.mode.outputs.dry_run == 'true' }}"), None),
]
print()
for label, kw, aimed in MUTANTS:
    caught = arms(report=False, **kw)
    print("%s  mutant: %-70s caught by %d arm(s)" % ("ok  " if caught else "FAIL", label, len(caught)))
    for c in caught:
        print("        %s" % c)
    if not caught:
        bad.append("mutant not caught: " + label)
    # A count is not enough: the arm that is supposed to discriminate must be the one that does.
    elif aimed and not any(aimed in c for c in caught):
        bad.append("mutant %r is not caught by the arm aimed at it (%r)" % (label, aimed))

print()
checks = [
    ("the step runs AFTER the push step", names.index(ANON_STEP) > names.index(PUSH_STEP)),
    ("it runs after the authenticated appVersion read-back, the question it extends",
     names.index(ANON_STEP) > names.index(APPVER_STEP)),
    ("it is gated on the RESOLVED mode, like the appVersion step and the collect job",
     "needs.mode.outputs.dry_run != 'true'" in GATE_IF),
    ("it is not gated on the event or on an input instead",
     "github.event_name" not in GATE_IF and "inputs." not in GATE_IF),
    ("it keeps the implicit success() explicitly, so a failed push is not re-reported as an unreachable chart",
     "success()" in GATE_IF),
    ("it reads the published charts the push step emitted", "release_charts" in str(ANON.get("env", {}))),
    ("it takes NO credential of its own",
     not re.search(r"secrets\.|REGISTRY_PASSWORD|GITHUB_TOKEN", str(ANON.get("env", {})))),
    ("the block itself reaches for no credential and no auth state",
     not re.search(r"secrets\.|REGISTRY_PASSWORD|GITHUB_TOKEN|registry login|registry logout|HELM_REGISTRY_CONFIG|curl .*-u ", CODE)),
    # Comments are stripped first: the block explains WHY it is not helm, and the explanation must not read
    # as the thing it refuses.
    ("the block never shells out to helm, which cannot tell the four states apart",
     not re.search(r"(^|[^\w-])helm ", CODE)),
    ("it classifies on the registry's own error codes, all four states",
     all(c in CHECK for c in ("UNAUTHORIZED", "DENIED", "MANIFEST_UNKNOWN"))),
    ("the private message and the DENIED message both print the path they asked for",
     len(re.findall(r"::error::\$\{name\} \$\{version\}[^\n]*\$\{path\}", CHECK)) >= 2),
    ("a broken control exits 2 and a finding exits 1, so the two are distinguishable to a caller",
     "exit 2" in CHECK and "exit 1" in CHECK),
    ("the visibility step runs BEFORE the anonymous step and is gated on the resolved mode too",
     names.index(VIS_STEP) < names.index(ANON_STEP) and "needs.mode.outputs.dry_run != 'true'" in VIS_GATE),
    ("the anonymous step reads the visibility step's output, not the event payload",
     "steps.visibility.outputs.private" in str(ANON.get("env", {})) and "event.repository" not in CODE),
    ("no credentialed re-read exists: the only step with a token besides the push is the visibility read",
     "authenticated resolution check" not in TEXT),
    ("the header states the three things a pass does not establish",
     all(s in TEXT for s in ("will DEPLOY", "imagePullSecret", "OTHER IDENTITY", "visibility, not about"))
     or all(s in TEXT for s in ("will DEPLOY", "imagePullSecret", "OTHER IDENTITY", "statement\n#          about visibility"))),
    ("the check is not inside the push step", "# BEGIN anonymous resolution check" not in push_script),
    ("the header records that it reports rather than prevents",
     "it does not PREVENT" in TEXT and "Anonymous resolution, after the push" in TEXT),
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
print("all %d arms (%d registry, 1 mode gate), %d mutants and %d structural checks hold"
      % (len(ARMS) + 1, len(ARMS), len(MUTANTS), len(checks)))
