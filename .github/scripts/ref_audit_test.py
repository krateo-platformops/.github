#!/usr/bin/env python3
"""ref_audit.py: the three legal ref forms, the refusals, the exit-code split, the counts, and mutants.

    python3 .github/scripts/ref_audit_test.py [repo-root]

The audit is run AS WRITTEN against a fake client (the organisation is whatever an arm says it is) but with the REAL
checker: krateo-blueprints/charts' pinned-uses.yaml, fetched at the commit .github/workflows/ref-audit.yaml pins
(network needed) and extracted by the audit's own code. A mutant is either a deleted marker block of THAT checker
(the checker's own `# BEGIN name` / `# END name` blocks) or a one-line change to ref_audit.py, and must be caught by
the arm AIMED at it. Exit 2 when the script, the pin or the checker cannot be loaded: a setup failure must not look
like a subject failure.
"""
import contextlib
import io
import os
import re
import sys
import tempfile

ROOT = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else ".")
try:
    SRC = open(os.path.join(ROOT, ".github", "scripts", "ref_audit.py")).read()
    WF = open(os.path.join(ROOT, ".github", "workflows", "ref-audit.yaml")).read()
except OSError as err:
    print("FAILED MEASUREMENT: cannot read the audit or its workflow: %s" % err)
    sys.exit(2)


def load(src):
    ns = {"__name__": "ra"}
    exec(compile(src, "ref_audit.py", "exec"), ns)
    return ns


try:
    pin = re.search(r"PINNED_USES_REF:\s*([0-9a-f]{40})\s+#\s+(\S.*)", WF)
    assert pin, "ref-audit.yaml has no `PINNED_USES_REF: <40-hex> # <comment>` line"
    PIN = pin.group(1)
    _ns = load(SRC)
    CHECKER = _ns["extract_checker"](_ns["Client"]({}).fetch_checker(PIN))
except Exception as err:  # noqa: BLE001
    print("FAILED MEASUREMENT: cannot obtain the pinned checker (%s): %s" % (type(err).__name__, err))
    sys.exit(2)
print("checker: %s@%s %d lines extracted" % (_ns["CHECKER_PATH"], PIN, CHECKER.count("\n")))

SHA = "a" * 40
CALL = "krateo-platformops/.github/.github/workflows/release-oci.yaml"
PUBLISHER = "krateo-blueprints/charts/.github/workflows/publish-chart.yaml"


def wf(uses, comment="", reusable=False, above=""):
    head = "on:\n  workflow_call:\n" if reusable else "on: push\n"
    return head + "jobs:\n  a:\n" + above + "    uses: %s%s\n" % (uses, " # " + comment if comment else "")


class Fake:
    """orgs: {org: {"repos": [...] | Exception, "files": {repo: {path: text|bytes}}, "cloneFail": {repo}}}"""

    def __init__(self, orgs):
        self.orgs, self.calls = orgs, 0

    def list_repos(self, org):
        v = self.orgs[org]["repos"]
        if isinstance(v, Exception):
            raise v
        return v

    def clone(self, org, repo, dest):
        if repo in self.orgs[org].get("cloneFail", ()):
            raise CUR["ns"]["Broken"]("git clone %s/%s exited 128 (fake)" % (org, repo))
        for path, content in self.orgs[org]["files"].get(repo, {}).items():
            p = os.path.join(dest, path)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            open(p, "wb").write(content if isinstance(content, bytes) else content.encode())
        os.makedirs(dest, exist_ok=True)


def R(*names, archived=()):
    return [{"name": n, "archived": n in archived} for n in names]


def one(files, repos=None):
    return Fake({"o": {"repos": repos if repos is not None else R(*files), "files": {r: {".github/workflows/w.yaml": t} for r, t in files.items()}}})


def go(ns, fake, ck=None):
    with tempfile.TemporaryDirectory() as work:
        rep = ns["run_audit"](fake, list(getattr(fake, "orgs", ["o"])), ck or CHECKER, work)
    return rep, ns["summary"](rep, 0)


def text(rep):
    return "\n".join(rep.failures + rep.findings)


ARMS = []
ARMS_RUN = 0
CUR = {"ns": _ns}  # the namespace under test: each load() makes its own exception classes
# A suite that silently stops running an arm looks exactly like a suite that passed, so the count is declared here
# and compared with the number actually executed (arms_guard, at the end). Adding or removing an arm means changing
# this number in the same commit, on purpose. Idea: oasgen-provider.
EXPECTED_ARMS = 21


def arms_guard(ran):
    """Print the count on every outcome; a mismatch is a broken instrument (exit 2, like VOID), never a finding."""
    print("arms: %d of %d" % (ran, EXPECTED_ARMS))
    if ran != EXPECTED_ARMS:
        print("UNREADABLE SUITE: it ran %d arms but declares %d. An arm was skipped or added, so a pass or a failure "
              "here says nothing about the arms that did not run. This is a broken instrument, not a failed check: "
              "do not edit the subject code to clear it; restore the arm, or change EXPECTED_ARMS if the arm list "
              "was changed on purpose." % (ran, EXPECTED_ARMS))
        sys.exit(2)


def arm(label):
    def deco(f):
        ARMS.append((label, f))
        return f
    return deco


def refused(ns, ck, files, needle):
    rep, s = go(ns, one(files), ck)
    return rep.rc() == 1 and needle in text(rep) and "RESULT: exit 1" in s


@arm("form 1: @<40-hex> # X.Y.Z is accepted")
def _(ns, ck):
    rep, _s = go(ns, one({"a": wf("%s@%s" % (CALL, SHA), "1.0.0")}), ck)
    return rep.rc() == 0 and rep.forms["sha # X.Y.Z"] == 1


@arm("form 2: @<40-hex> # main YYYY-MM-DD is accepted")
def _(ns, ck):
    rep, _s = go(ns, one({"a": wf("%s@%s" % (CALL, SHA), "main 2026-12-01")}), ck)
    return rep.rc() == 0 and rep.forms["sha # main DATE"] == 1


@arm("form 3: a recorded float (date AND reason) is accepted and counted")
def _(ns, ck):
    rep, _s = go(ns, one({"a": wf("%s@main" % CALL, "floating: 2026-12-01 follows main on purpose")}), ck)
    return rep.rc() == 0 and rep.forms["floating (recorded)"] == 1 and rep.totals["floating"] == 1


@arm("a bare @main with NO record at all is a finding")
def _(ns, ck):
    return refused(ns, ck, {"a": wf("%s@main" % CALL)}, "krateo-platformops/.github/.github/workflows/release-oci.yaml")


@arm("@main under a version-looking comment (not a pin) is a finding")
def _(ns, ck):
    return refused(ns, ck, {"a": wf("%s@main" % CALL, "1.0.0")}, "not a 40-hex commit SHA")


@arm("a recorded float INSIDE a workflow_call file is a finding")
def _(ns, ck):
    return refused(ns, ck, {"a": wf("%s@main" % CALL, "floating: 2026-12-01 because", reusable=True)}, "inside a reusable workflow")


@arm("a recorded float for the PUBLISHER is a finding")
def _(ns, ck):
    return refused(ns, ck, {"a": wf("%s@main" % PUBLISHER, "floating: 2026-12-01 because")}, "floats the publisher")


@arm("a float with a date but NO reason is a finding")
def _(ns, ck):
    return refused(ns, ck, {"a": wf("%s@main" % CALL, "floating: 2026-12-01")}, "floats with no reason")


@arm("ZERO repos is exit 2, never a pass")
def _(ns, ck):
    rep, s = go(ns, one({}, repos=[]), ck)
    return rep.rc() == 2 and "ZERO repositories" in text(rep) and "RESULT: exit 2" in s


@arm("ZERO workflow files in total is exit 2")
def _(ns, ck):
    rep, s = go(ns, Fake({"o": {"repos": R("a", "b"), "files": {}}}), ck)
    return rep.rc() == 2 and "ZERO workflow files" in text(rep) and "RESULT: exit 2" in s


@arm("AUTH: a MISSING credential is exit 2, named AUTH")
def _(ns, ck):
    rep, s = go(ns, ns["Client"]({}), ck)
    return rep.rc() == 2 and "AUTH: no credential for o" in text(rep) and "RESULT: exit 2" in s


@arm("AUTH: a REJECTED credential (401) is exit 2")
def _(ns, ck):
    class C(ns["Client"]):
        def _req(self, url, org):
            self.token_for(org)
            return 401, '{"message":"Bad credentials"}'
    rep, s = go(ns, C({"o": "t"}), ck)
    return rep.rc() == 2 and "REJECTED" in text(rep) and "could NOT" not in s and "1 failure(s) were AUTH" in s


@arm("AUTH: an INSUFFICIENTLY SCOPED credential (403) is exit 2")
def _(ns, ck):
    class C(ns["Client"]):
        def _req(self, url, org):
            self.token_for(org)
            return 403, '{"message":"Resource not accessible by integration"}'
    rep, _s = go(ns, C({"o": "t"}), ck)
    return rep.rc() == 2 and "INSUFFICIENTLY SCOPED" in text(rep)


@arm("an UNREADABLE workflow file is exit 2")
def _(ns, ck):
    rep, _s = go(ns, one({"a": b"\xff\xfe\x00 not utf-8"}), ck)
    return rep.rc() == 2 and "UNREADABLE" in text(rep)


@arm("a checker that crashes (no summary) is exit 2")
def _(ns, ck):
    rep, _s = go(ns, one({"a": wf("%s@%s" % (CALL, SHA), "1.0.0")}), "import sys\nsys.exit(1)\n")
    return rep.rc() == 2 and "no readable summary" in text(rep)


@arm("exit 2 OUTRANKS exit 1: a finding plus a failed clone is 2")
def _(ns, ck):
    f = one({"a": wf("%s@main" % CALL), "b": wf("%s@%s" % (CALL, SHA), "1.0.0")})
    f.orgs["o"]["cloneFail"] = {"b"}
    rep, _s = go(ns, f, ck)
    return rep.rc() == 2 and len(rep.findings) >= 1 and len(rep.failures) == 1


@arm("the counts are printed on a PASS: repos, uses, per form, findings")
def _(ns, ck):
    rep, s = go(ns, one({"a": wf("%s@%s" % (CALL, SHA), "1.0.0"), "b": wf("%s@main" % CALL, "floating: 2026-12-01 why")}, repos=R("a", "b", "c", "d", archived=("d",))), ck)
    return (rep.rc() == 0 and "RESULT: exit 0" in s and "3 repos scanned (1 archived and skipped, 1 with no workflow files)" in s
            and "2 reusable-workflow `uses:` lines examined" in s and "1 recorded float(s), 0 finding(s)" in s
            and "sha # X.Y.Z 1, sha # main DATE 0, floating (recorded) 1, other (a finding) 0" in s)


@arm("findings are GROUPED by rule and the header names counts per rule, not one rule's name")
def _(ns, ck):
    push = "on: push\njobs:\n  a:\n    steps:\n      - run: helm push x.tgz oci://r\n"
    rep, s = go(ns, one({"a": wf("%s@main" % CALL), "b": push}), ck)
    g = rep.by_rule()
    return (rep.rc() == 1 and len(g[ns["RULES"][0]]) == 1 and len(g[ns["RULES"][1]]) == 1 and len(g[ns["RULES"][5]]) == 0
            and "EVERYTHING the pinned checker enforces" in s and "ref contract (PUBLISHING.md rule 9) 1, bare chart push (rule 14) 1" in s
            and "ref contract broken" not in s)


@arm("an archived repository is skipped and COUNTED, not cloned")
def _(ns, ck):
    f = one({"a": wf("%s@%s" % (CALL, SHA), "1.0.0"), "old": wf("%s@main" % CALL)}, repos=R("a", "old", archived=("old",)))
    f.orgs["o"]["cloneFail"] = {"old"}
    rep, _s = go(ns, f, ck)
    return rep.rc() == 0 and rep.totals["archived"] == 1


@arm("the pin must be a 40-hex commit; a branch name is exit 2")
def _(ns, ck):
    os.environ["PINNED_USES_REF"] = "main"
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            rc = ns["main"](["--orgs", "o"], client=Fake({"o": {"repos": R("a"), "files": {}}}))
    finally:
        os.environ.pop("PINNED_USES_REF")
    return rc == 2


@arm("the output names the checker commit and the sha256 of the exact bytes run")
def _(ns, ck):
    import hashlib
    wrapped = "jobs:\n  a:\n    steps:\n      - run: |\n          python3 -I - <<'PY'\n" + "".join(("          " + l if l else l) + "\n" for l in ck.rstrip("\n").split("\n")) + "          PY\n"

    class Serving(Fake):
        def fetch_checker(self, sha):
            return wrapped
    os.environ["PINNED_USES_REF"] = SHA
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            rc = ns["main"](["--orgs", "o"], client=Serving({"o": {"repos": R("a"), "files": {"a": {".github/workflows/w.yaml": wf("%s@%s" % (CALL, SHA), "1.0.0")}}}}))
    finally:
        os.environ.pop("PINNED_USES_REF")
    want = "checker: krateo-blueprints/charts@%s pinned-uses.yaml heredoc sha256:%s" % (SHA, hashlib.sha256(ck.encode("utf-8")).hexdigest())
    other = want.replace(want[-1], "0" if want[-1] != "0" else "1")
    out = buf.getvalue().split("\n")
    return rc == 0 and want in out and other not in out


def arms(src, ck, report=False):
    global ARMS_RUN
    ns = load(src)
    CUR["ns"] = ns
    caught = []
    for label, f in ARMS:
        ARMS_RUN += 1 if report else 0
        try:
            ok = bool(f(ns, ck))
        except Exception as e:  # an arm that crashes is a failed arm
            ok = False
            if report:
                print("      (%s: %r)" % (label, e))
        if report:
            print("%s  %s" % ("ok  " if ok else "FAIL", label))
        if not ok:
            caught.append(label)
    return caught


def drop(src, name):
    """Delete the checker's own `# BEGIN name` .. `# END name` block (its authors' mutation seam)."""
    out, skip, n = [], False, 0
    for l in src.split("\n"):
        if re.match(r"^\s*# BEGIN %s\b" % re.escape(name), l):
            skip, n = True, n + 1
        if not skip:
            out.append(l)
        if skip and re.match(r"^\s*# END %s\b" % re.escape(name), l):
            skip = False
    return "\n".join(out) if n == 1 else None


bad = []
for c in arms(SRC, CHECKER, report=True):
    bad.append("arm failed: " + c)

CHECKER_MUTANTS = [
    ("the checker accepts a bare @main (sha-check dropped)", "sha-check", "@main under a version-looking comment"),
    ("the checker accepts a float with no reason (float-reason dropped)", "float-reason", "a date but NO reason"),
    ("the checker allows a float inside workflow_call (float-reusable dropped)", "float-reusable", "INSIDE a workflow_call file"),
    ("the checker allows a float for the publisher (float-publisher dropped)", "float-publisher", "for the PUBLISHER"),
]
SCRIPT_MUTANTS = [
    ("ZERO repos passes", "        if not repos:\n", "        if False:\n", "ZERO repos is exit 2"),
    ("ZERO workflow files passes", 'if rep.totals["files"] == 0:', "if False:", "ZERO workflow files"),
    ("a missing credential is swallowed", "    def token_for(self, org):\n        t = self.tokens.get(org)\n        if not t:", "    def token_for(self, org):\n        t = self.tokens.get(org) or 'x'\n        if not t:", "a MISSING credential"),
]
print()
for label, block, aimed in CHECKER_MUTANTS:
    m = drop(CHECKER, block)
    if m is None:
        print("FAIL  mutant %r: block %r is not in the checker exactly once" % (label, block))
        bad.append("mutant not applicable: " + label)
        continue
    caught = arms(SRC, m)
    print("%s  mutant: %-70s caught by %d arm(s)" % ("ok  " if caught else "FAIL", label, len(caught)))
    for c in caught:
        print("        " + c)
    if not caught:
        bad.append("mutant not caught: " + label)
    elif not any(aimed in c for c in caught):
        bad.append("mutant %r not caught by the arm aimed at it (%r)" % (label, aimed))
for label, old, new, aimed in SCRIPT_MUTANTS:
    if SRC.count(old) != 1:
        print("FAIL  mutant %r does not apply exactly once (%d)" % (label, SRC.count(old)))
        bad.append("mutant not applicable: " + label)
        continue
    caught = arms(SRC.replace(old, new), CHECKER)
    print("%s  mutant: %-70s caught by %d arm(s)" % ("ok  " if caught else "FAIL", label, len(caught)))
    for c in caught:
        print("        " + c)
    if not caught:
        bad.append("mutant not caught: " + label)
    elif not any(aimed in c for c in caught):
        bad.append("mutant %r not caught by the arm aimed at it (%r)" % (label, aimed))

print()
arms_guard(ARMS_RUN)
if bad:
    print("%d expectation(s) failed" % len(bad))
    for b in bad:
        print("  " + b)
    sys.exit(1)
print("all %d arms and %d mutants hold" % (len(ARMS), len(CHECKER_MUTANTS) + len(SCRIPT_MUTANTS)))
