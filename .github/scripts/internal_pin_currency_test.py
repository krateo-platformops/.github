#!/usr/bin/env python3
"""internal_pin_currency.py: stale, current, uncheckable and the pull-request skip are told apart, offline.

    python3 .github/scripts/internal_pin_currency_test.py [repo-root]

No network: the API is a fake `newest(leaf)`. Arms: the fixed state passes; a stale pin fails naming the leaf, the
pinned and the expected SHA; a current pin passes whatever the leaf's history (the fake serves a many-commit list and
only the first counts); a malformed or missing pin is UNCHECKABLE (exit 2), never STALE or current; the deadlock arm
(a PR that changes a leaf and leaves the pin stale is not failed, and the gate workflow has no pull_request trigger);
an empty or odd API response is UNCHECKABLE; and this repository's own files contain a pin the scan can see.
Composite actions (#184): a pin at a later commit holding the newest change passes; a pin before it is STALE (the
must-fail arm); a pin at the newest change asks no ancestry; an unreadable ancestry is UNCHECKABLE; the compare
statuses map as documented; a workflow pin keeps strict equality; and the real tree has action pins to check.
"""
import contextlib
import importlib.util
import io
import os
import sys
import tempfile

import yaml

ROOT = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else ".")
HERE = os.path.dirname(os.path.abspath(__file__))


def load(name):
    spec = importlib.util.spec_from_file_location(name, os.path.join(HERE, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


C = load("internal_pin_currency")
OLD = "da911869c0e7b4ce69978354e7902755297c5289"
NEW = "070e0ccaded2ca2e573d4e246d4a4bf105dddd95"
LEAF = "chart-images.yaml"
CALL = "    uses: krateo-platformops/.github/.github/workflows/%s@%s # main 2026-12-06"

# The number of arms this suite runs; a suite that silently drops an arm looks like one that passed (arms guard).
EXPECTED_ARMS = 16
ran = 0
failures = []


def arm(name, ok, detail=""):
    global ran
    ran += 1
    print("%s: %s%s" % ("ok  " if ok else "FAIL", name, "" if ok else " -- " + detail))
    if not ok:
        failures.append(name)


def tree(line, extra=None):
    d = tempfile.mkdtemp()
    os.makedirs(os.path.join(d, ".github", "workflows"))
    files = {"release-oci.yaml": "jobs:\n  v:\n" + line + "\n"}
    files.update(extra or {})
    for k, v in files.items():
        open(os.path.join(d, ".github", "workflows", k), "w").write(v)
    return d


def go(root, newest, event="", contains=None):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = C.run(root, newest, event, contains)
    return rc, buf.getvalue()


def serves(sha):
    """A leaf with a long history: the API's first element is the newest, as per_page=1 would return."""
    return lambda leaf: C.parse_commits([{"sha": sha}, {"sha": OLD}, {"sha": "1" * 40}], leaf)


# 1. the fixed state: pinned at the newest commit
rc, out = go(tree(CALL % (LEAF, NEW)), serves(NEW))
arm("the fixed state passes", rc == 0 and "0 stale, 0 uncheckable" in out, "rc=%s %s" % (rc, out))

# 2. stale pin: the 3.10.0 state, injected
rc, out = go(tree(CALL % (LEAF, OLD)), serves(NEW))
arm("a stale pin fails, naming leaf, pinned and expected SHA",
    rc == 1 and LEAF in out and OLD in out and NEW in out and "STALE" in out, "rc=%s %s" % (rc, out))

# 3. newest wins: the history has older commits; a pin at the newest is current, a pin at an older one is not
rc, _ = go(tree(CALL % (LEAF, NEW)), serves(NEW))
rc_old, _ = go(tree(CALL % (LEAF, OLD)), serves(NEW))
arm("the newest commit wins over any commit that touched the leaf", rc == 0 and rc_old == 1, "rc=%s old=%s" % (rc, rc_old))

# 4. malformed and missing pins are UNCHECKABLE (2), distinct from STALE (1) and from current (0)
cases = {"abbreviated": CALL % (LEAF, OLD[:12]), "branch": CALL % (LEAF, "main"), "upper": CALL % (LEAF, OLD.upper()),
         "missing": "    uses: krateo-platformops/.github/.github/workflows/%s" % LEAF}
res = {k: go(tree(v), serves(NEW)) for k, v in cases.items()}
arm("a malformed or missing pin is UNCHECKABLE, never stale or current",
    all(rc == 2 and "UNCHECKABLE" in out and "STALE" not in out for rc, out in res.values()),
    repr({k: v[0] for k, v in res.items()}))

# 5. a pin of the wrong length cannot pass by prefix match
rc, _ = go(tree(CALL % (LEAF, NEW + "0")), serves(NEW))
arm("a padded SHA is not current", rc == 2, "rc=%s" % rc)

# 6. the deadlock arms. A PR changes a leaf, the pin cannot name the merge commit yet, so it is stale by construction
pr_tree = tree(CALL % (LEAF, OLD), {LEAF: "# changed in this PR\n"})
rc_pr, out_pr = go(pr_tree, serves(NEW), event="pull_request")
rc_push, _ = go(pr_tree, serves(NEW), event="push")
arm("DEADLOCK: a PR that changes a leaf and leaves the pin stale is not failed (the same tree on push is red)",
    rc_pr == 0 and "NOT CHECKED" in out_pr and rc_push == 1, "pr=%s push=%s %s" % (rc_pr, rc_push, out_pr))
gate = yaml.safe_load(open(os.path.join(ROOT, ".github", "workflows", "internal-pin-currency.yaml")))
triggers = gate.get(True) or gate.get("on") or {}
arm("DEADLOCK: the gate workflow has no pull_request trigger, and runs on push to main and on tags",
    not ({"pull_request", "pull_request_target", "merge_group"} & set(triggers))
    and triggers.get("push", {}).get("branches") == ["main"] and bool(triggers.get("push", {}).get("tags")),
    repr(triggers))

# 7. empty and odd API answers are errors
bad = {"empty list": lambda l: C.parse_commits([], l), "not a list": lambda l: C.parse_commits({"message": "Not Found"}, l),
       "no sha": lambda l: C.parse_commits([{}], l)}
res = {k: go(tree(CALL % (LEAF, NEW)), v) for k, v in bad.items()}
arm("an empty or malformed API response is an error, not current",
    all(rc == 2 and "UNCHECKABLE" in out for rc, out in res.values()), repr({k: v[0] for k, v in res.items()}))

# 8. the scan's USES agrees with internal_pins.py, and this repository has a pin the scan can see
P = load("internal_pins")
real, nfiles = C.scan(ROOT)
arm("USES matches internal_pins.py's, and the real tree has a pin to check",
    C.USES.pattern == P.USES.pattern and C.SHA.pattern == P.SHA.pattern and any(l == LEAF for _, l, _ in real),
    "pins=%r" % real)

# 9-15. composite actions (#184 (a)): the newest commit touching the action's directory must be the pin or an ancestor
# of it. LATER is a main commit after NEW that did not touch the action; the fake ancestry knows NEW <= LATER only.
LATER = "2" * 40
ACT = "chart-push"
ACALL = "        uses: krateo-platformops/.github/.github/actions/%s@%s # main 2026-11-18"


def holds(ref, sha):
    """The fake ancestry: a commit holds itself, and LATER holds NEW."""
    return ref == sha or (ref, sha) == (LATER, NEW)


def never(ref, sha):
    raise AssertionError("ancestry asked for %s...%s" % (sha, ref))


rc, out = go(tree(ACALL % (ACT, LATER)), serves(NEW), contains=holds)
arm("an action pinned at a later commit that holds the newest change to it is current",
    rc == 0 and "1 action" in out and "0 stale, 0 uncheckable" in out, "rc=%s %s" % (rc, out))

rc, out = go(tree(ACALL % (ACT, OLD)), serves(NEW), contains=holds)
arm("MUST FAIL: an action pinned before the newest change to it is STALE, naming the action, pin, expected and path",
    rc == 1 and "STALE" in out and "actions/" + ACT in out and OLD in out and NEW in out
    and ".github/actions/" + ACT in out, "rc=%s %s" % (rc, out))

rc, out = go(tree(ACALL % (ACT, NEW)), serves(NEW), contains=never)
arm("an action pinned at the newest change itself is current without asking the ancestry", rc == 0, "rc=%s %s" % (rc, out))


def broken(ref, sha):
    return C.parse_compare({"message": "Not Found"})


res = {k: go(tree(ACALL % (ACT, LATER)), serves(NEW), contains=v) for k, v in
       {"compare failed": broken, "no ancestry given": None}.items()}
arm("an ancestry that cannot be read is UNCHECKABLE, never current or stale",
    all(rc == 2 and "UNCHECKABLE" in out and "STALE" not in out for rc, out in res.values()),
    repr({k: v[0] for k, v in res.items()}))

statuses = {"identical": True, "ahead": True, "behind": False, "diverged": False}
got = {s: C.parse_compare({"status": s}) for s in statuses}
odd = []
for body in ({"status": "unknown"}, {}, [], None):
    try:
        C.parse_compare(body)
        odd.append(body)
    except LookupError:
        pass
arm("the compare answer: identical/ahead hold, behind/diverged do not, anything else is an error",
    got == statuses and not odd, "got=%r odd=%r" % (got, odd))

rc, out = go(tree(CALL % (LEAF, LATER)), serves(NEW), contains=lambda ref, sha: True)
arm("a WORKFLOW pin is still compared by equality: a descendant of its newest commit is STALE",
    rc == 1 and "STALE" in out, "rc=%s %s" % (rc, out))

arm("the real tree has an internal action pin the scan can see",
    any(l == "actions/" + ACT for _, l, _ in real) and any(l.startswith("actions/") and l != "actions/" + ACT
                                                          for _, l, _ in real), "pins=%r" % real)

print("arms: %d of %d" % (ran, EXPECTED_ARMS))
if ran != EXPECTED_ARMS:
    print("UNREADABLE SUITE: it ran %d arms but declares %d; restore the arm or change EXPECTED_ARMS on purpose." % (ran, EXPECTED_ARMS))
    sys.exit(2)
sys.exit(1 if failures else 0)
