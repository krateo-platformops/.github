#!/usr/bin/env python3
"""release-oci.yaml's `creates form gate`: every chart with `krateo.io/kind: outcome` carries a
`krateo.io/creates` in the form the Marketplace reads, and the gate says so BEFORE anything is pushed.

    python3 .github/scripts/release_oci_creates_form_test.py [repo-root]

The block is read out of the workflow and run as written, over fixture charts, so these are the bytes callers
run. Its checker is fetched from krateo-blueprints/charts at the pinned commit and verified against the pinned
sha256, exactly as in a release, so the network is used.

Arms, each in both modes (the warning mode as shipped; the enforcing mode by flipping the one line that switches it):
    good count-form list of an outcome            -> silent, passes
    missing                                       -> a warning in BOTH modes, never a refusal
    malformed line, count 0, duplicate, unsorted  -> named
    the old `group/Kind: text` form               -> named, and says what it is
    a value the checker reads as two lines and the portal as one -> named (the second direction)
    a chart that is not an outcome (old form, missing, page-set)  -> never looked at
    the checker cannot be fetched / its sha256 differs -> a warning when warning, a refusal when enforcing
Then the direction test: random values; whenever the gate raises nothing, every "\\n"-cut line matches both
portal expressions (^[0-9]+ [^ ]+$ and the named-group one the compositions page uses). Then mutants: the portal
check removed, the old-form note removed, the gate's mode ignored, and the block deleted must each be caught by
an arm. Exit 2 when the setup cannot be measured (a setup failure must not look like a subject failure).
"""
import os
import random
import re
import subprocess
import sys
import tempfile
import textwrap

import yaml

ROOT = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else ".")
WF = os.path.join(ROOT, ".github", "workflows", "release-oci.yaml")
FAILS = []


def measurement_failed(msg):
    print("FAILED MEASUREMENT: " + msg)
    sys.exit(2)


try:
    TEXT = open(WF).read()
except OSError as err:
    measurement_failed("cannot read %s: %s" % (WF, err))

for tool, probe in (("yq", ["yq", "--version"]), ("curl", ["curl", "--version"]),
                    ("bash", ["bash", "-c", "echo ${BASH_VERSINFO[0]}.${BASH_VERSINFO[1]}"])):
    try:
        out = subprocess.run(probe, capture_output=True, text=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError) as err:
        measurement_failed("%s is needed and is not usable: %s" % (tool, err))
    if tool == "yq" and " v4." not in out:
        measurement_failed("yq is %r, not a v4 release" % out.strip())


def block(text=None):
    m = re.search(r"\n[ \t]*# BEGIN creates form gate\b.*?\n(.*?)\n[ \t]*# END creates form gate\b", text or TEXT, re.S)
    if not m:
        measurement_failed("the 'creates form gate' block is not marked exactly once in %s" % WF)
    return textwrap.dedent(m.group(1))


GATE = block()
if "CHECKER_COMMIT" in GATE or "CHECKER_SHA256" in GATE:
    measurement_failed("the pin placeholders are still in the block")
PINS = {k: re.search(r'^creates_checker_%s="([^"]+)"' % k, GATE, re.M) for k in ("commit", "sha256")}
if not all(PINS.values()):
    measurement_failed("the block does not pin creates_checker_commit and creates_checker_sha256")
PY_BODY = re.search(r"<<'PY'\n(.*?)\nPY\n", GATE, re.S)
if not PY_BODY:
    measurement_failed("the block has no python heredoc")

if re.search(r"\bpip\b|\bvenv\b", GATE):
    FAILS.append("the block installs a package: it holds the registry login")
    print("FAIL: the block must not pip install or create a venv")

GOOD = "1 apps/Deployment\n1 core/Service\n2 rbac.authorization.k8s.io/Role"


def chart(kind, creates, name="demo"):
    ann = {}
    if kind:
        ann["krateo.io/kind"] = kind
    if creates is not None:
        ann["krateo.io/creates"] = creates
    return yaml.safe_dump({"apiVersion": "v2", "name": name, "version": "CHART_VERSION", "annotations": ann})


def run(gate, chart_yaml, enforced=False, commit=None, sha=None):
    g = gate
    if enforced:
        g = g.replace("creates_form_enforced=false", "creates_form_enforced=true")
    if commit:
        g = re.sub(r'^creates_checker_commit="[^"]+"', 'creates_checker_commit="%s"' % commit, g, flags=re.M)
    if sha:
        g = re.sub(r'^creates_checker_sha256="[^"]+"', 'creates_checker_sha256="%s"' % sha, g, flags=re.M)
    with tempfile.TemporaryDirectory() as w:
        os.makedirs(os.path.join(w, "c"))
        open(os.path.join(w, "c", "Chart.yaml"), "w").write(chart_yaml)
        script = "set -euo pipefail\nexport LC_ALL=C\ncd %s\ncharts=(c)\n%s\necho GATE-PASSED\n" % (w, g)
        p = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
    return p.returncode, p.stdout + p.stderr


def expect(label, got, want):
    ok = got == want
    print("%s: %s" % ("ok  " if ok else "FAIL", label))
    if not ok:
        FAILS.append(label)
        print("      wanted %r, got %r" % (want, got))
    return ok


def arm(gate, label_prefix="", only=None):
    """The arms. Returns the list of (label, pass) so mutants can ask whether ANY arm caught them."""
    res = []

    def check(label, chart_yaml, warns, enforced_rc, needle=None, **kw):
        if only is not None and label not in only:
            return
        rc, out = run(gate, chart_yaml, **kw)
        has_warn = "::warning::" in out
        res.append(("%s%s warn-mode" % (label_prefix, label), rc == 0 and has_warn == warns and "GATE-PASSED" in out
                    and (needle is None or not warns or needle in out)))
        rc2, out2 = run(gate, chart_yaml, enforced=True, **kw)
        res.append(("%s%s enforcing" % (label_prefix, label), rc2 == enforced_rc
                    and (("::error::" in out2) == (enforced_rc == 1))
                    and (needle is None or enforced_rc == 0 or needle in out2)))

    check("good outcome", chart("outcome", GOOD), False, 0)
    check("missing", chart("outcome", None), True, 0, "the portal shows 'unknown'")
    check("malformed line", chart("outcome", "1 apps/Deployment\nService"), True, 1, "malformed")
    check("count zero", chart("outcome", "0 apps/Deployment"), True, 1, "malformed")
    check("duplicate", chart("outcome", "1 apps/Deployment\n1 apps/Deployment"), True, 1, "duplicate")
    check("unsorted", chart("outcome", "1 core/Service\n1 apps/Deployment"), True, 1, "not sorted")
    check("old described form", chart("outcome", "apps/Deployment: A small web workload\ncore/Service: An address"),
          True, 1, "old 'group/Kind: description' form")
    check("one line for the portal, two for the checker", chart("outcome", "1 apps/Deployment\u20281 core/Service"),
          True, 1, "the portal drops this line")
    check("not an outcome, old form", chart("", "apps/Deployment: text"), False, 0)
    check("not an outcome, missing", chart("", None), False, 0)
    check("page-set, malformed", chart("page-set", "nonsense"), False, 0)
    check("checker cannot be fetched", chart("outcome", GOOD), True, 1, "could not fetch", commit="0" * 40)
    check("checker sha256 differs", chart("outcome", GOOD), True, 1, "differs from the pinned one", sha="0" * 64)
    pc = run(gate, chart("outcome", None, name="100%done"))
    res.append((label_prefix + "a % in a chart name is escaped in the message", "100%25done" in pc[1] and "::warning::" in pc[1]))
    ml = run(gate, chart("outcome", "1 apps/Deployment\nbad%0Aline"))
    res.append((label_prefix + "a % and a line break in the list cannot start a command", "bad%250Aline" in ml[1] and ml[1].count("::warning::") == 1))
    return res


def report(results):
    for label, ok in results:
        expect(label, ok, True)


print("== arms, as shipped")
report(arm(GATE))

print("== direction: whatever the gate accepts, the portal accepts")
# The checker, at the same pin the block uses, loaded the way the block loads it.
cdir = tempfile.mkdtemp()
cpy = os.path.join(cdir, "check_creates.py")
url = "https://raw.githubusercontent.com/krateo-blueprints/charts/%s/templates/check_creates.py" % PINS["commit"].group(1)
if subprocess.run(["curl", "-fsSL", "--retry", "3", "-o", cpy, url]).returncode != 0:
    measurement_failed("cannot fetch the pinned checker from " + url)
import hashlib  # noqa: E402
import json  # noqa: E402

if hashlib.sha256(open(cpy, "rb").read()).hexdigest() != PINS["sha256"].group(1):
    measurement_failed("the pinned checker's sha256 is not the one the block pins")
PORTAL = [re.compile(r"^[0-9]+ [^ ]+$"), re.compile(r"^(?P<count>[0-9]+) (?P<gk>[^ ]+)$")]
random.seed(20261222)
alphabet = ["1", "2", "0", "10", " ", " ", "/", "a", "b", "apps", "core", "Deployment", "\n", "\n", "\r", "\u2028", "\u0085",
            "\x0b", "\t", ":", "."]


def py_problems(value):
    with tempfile.TemporaryDirectory() as w:
        # What the block hands the checker: the one annotation as JSON (yq's output), no Chart.yaml and no PyYAML.
        text = json.dumps({"annotations": {"krateo.io/creates": value}})
        p = subprocess.run([sys.executable, "-I", "-", cpy, text], input=PY_BODY.group(1), capture_output=True, text=True)
    if p.returncode != 0:
        measurement_failed("the block's python failed: " + p.stderr)
    return p.stdout.strip()


GROUPS = ["apps", "core", "rbac.authorization.k8s.io", "networking.k8s.io", "x.example.io"]
KINDS = ["Deployment", "Service", "Role", "NetworkPolicy", "Thing"]
SEPARATORS = ["\n", "\n", "\n", "\r", "\u2028", "\u0085", "\x0b", "\x1c"]


def random_value():
    """Mostly well formed: a sorted list of '<count> <group>/<Kind>' lines, joined by a line break, then corrupted."""
    keys = sorted({"%s/%s" % (random.choice(GROUPS), random.choice(KINDS)) for _ in range(random.randint(1, 4))},
                  key=lambda k: k.encode())
    parts = ["%d %s" % (random.randint(1, 12), k) for k in keys]
    if random.random() < 0.5:
        # the join may be a break the checker cuts at and the portal does not
        sep = random.choice(SEPARATORS)
        return sep.join(parts)
    value = "\n".join(parts)
    for _ in range(random.randint(0, 2)):
        i = random.randint(0, len(value))
        value = value[:i] + random.choice(alphabet) + value[i:]
    return value


accepted = 0
for _ in range(400):
    value = random_value()
    if not value.strip():
        continue
    if py_problems(value) == "":
        accepted += 1
        for line in value.split("\n"):
            if line.strip() and not all(r.match(line) for r in PORTAL):
                expect("accepted value %r has a line the portal drops: %r" % (value, line), False, True)
# the fuzz must have accepted something, or it proves nothing
expect("the direction test accepted at least one random value (%d)" % accepted, accepted > 0, True)
for good in (GOOD, "1 apps/Deployment", "12 networking.k8s.io/NetworkPolicy\n3 rbac.authorization.k8s.io/Role"):
    expect("a good value is accepted: %r" % good[:30], py_problems(good), "")
print("== mutants: each must be caught by an arm")


def mutant(label, new_gate, only):
    if new_gate == GATE:
        measurement_failed("mutant %r changed nothing" % label)
    results = arm(new_gate, "[mutant] ", only)
    if not results:
        measurement_failed("mutant %r ran no arm" % label)
    expect("mutant caught: " + label, any(not ok for _, ok in results), True)


mutant("the portal check removed",
       GATE.replace("if line.strip() and not portal.match(line):", "if False:"),
       {"one line for the portal, two for the checker"})
mutant("the old-form note removed",
       GATE.replace('if re.match(r"^[^ ]+/[^ ]+: ", line):', "if False:"),
       {"old described form"})
mutant("the mode ignored (never refuses)",
       re.sub(r'if \[ "\$\{creates_failed\}" -eq 1 \] && \[ "\$\{creates_form_enforced\}" = true \]; then\n\s*exit 1',
              'if false; then\n  exit 1', GATE),
       {"malformed line"})
mutant("a missing key refused when enforcing",
       GATE.replace('if [ "${problems}" = MISSING ]; then', 'if false; then'),
       {"missing"})
mutant("a non-outcome checked too",
       GATE.replace("!= outcome ]; then", "!= outcome ] && false; then"),
       {"not an outcome, old form", "page-set, malformed"})
mutant("the fetch failure silent",
       re.sub(r'creates_emit warning "\$\{cname\}: \$\{creates_fetch\}', 'echo "${cname}: ${creates_fetch}', GATE),
       {"checker cannot be fetched"})
mutant("the sha256 not compared",
       re.sub(r'elif \[ "\$\(sha256sum[^\n]*; then', 'elif false; then', GATE),
       {"checker sha256 differs"})
mutant("the % not escaped",
       GATE.replace('local t="${2//%/%25}"', 'local t="${2}"'),
       set())

if FAILS:
    print("\n%d failed:" % len(FAILS))
    for f in FAILS:
        print("  - " + f)
    sys.exit(1)
print("\nall arms, the direction test and the mutants passed")
