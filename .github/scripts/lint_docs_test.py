#!/usr/bin/env python3
"""The dead-org ban in lint-docs.yaml, run as written on throwaway docs bundles built from docs-template/.

    python3 .github/scripts/lint_docs_test.py [repo-root]

The inline checker is read out of lint-docs.yaml and executed, the way a caller's job runs it, against copies of
docs-template/ with one plant each. A banned string fails the bundle; a line that carries the
`<!-- lint-docs: allow-banned -->` marker, or a fenced block whose fence the marker immediately precedes, passes
with a notice; nothing else is exempt. Then mutants of the checker, each of which must make at least one arm fail.
Exits 2 when the checker cannot be read, the untouched template does not pass, a mutant's text is not found exactly
once, or the arm count is wrong: a broken instrument is not a failed check.
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap

ROOT = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else ".")
WORKFLOW = open(os.path.join(ROOT, ".github", "workflows", "lint-docs.yaml")).read()
TEMPLATE = os.path.join(ROOT, "docs-template")
found = re.findall(r"python3 - <<'PYEOF'\n(.*?)\n[ \t]*PYEOF\n", WORKFLOW, re.S)
if len(found) != 1 or not os.path.isfile(os.path.join(TEMPLATE, "README.md")):
    print("FAILED MEASUREMENT: lint-docs.yaml does not hold exactly one PYEOF block, or docs-template/ is missing")
    sys.exit(2)
SCRIPT = textwrap.dedent(found[0])
EXPECTED_ARMS = 14
MARK = "<!-- lint-docs: allow-banned -->"
GH = "github.com/" + "braghettos"          # assembled, so this file never trips a scan of its own text
OLD = "krateoplatformops" + "/"


def lint(script, plants):
    """Run the checker on a copy of the template with `plants` ({path: text appended}); (rc, errors, notices)."""
    with tempfile.TemporaryDirectory() as w:
        tree = os.path.join(w, "repo")
        shutil.copytree(TEMPLATE, tree)
        for path, text in plants.items():
            with open(os.path.join(tree, path), "a") as f:
                f.write("\n" + text + "\n")
        env = dict(os.environ, DOCS_DIR="docs", GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1",
                   GIT_CEILING_DIRECTORIES=w)
        p = subprocess.run([sys.executable, "-"], input=script, cwd=tree, env=env, capture_output=True, text=True)
        out = p.stdout + p.stderr
        return (p.returncode, re.findall(r"^::error::(.*)$", out, re.M), re.findall(r"^::notice::(.*)$", out, re.M),
                out)


def banned(errors):
    return [e for e in errors if "banned reference" in e]


def lines_of(path, plant):
    """1-based line numbers the appended plant occupies, computed from the same text lint() writes."""
    base = open(os.path.join(TEMPLATE, path)).read()
    start = len((base + "\n").splitlines()) + 1
    return {start + i: l for i, l in enumerate(plant.splitlines())}


def at(path, plant, needle):
    """`path:<n>` of the first plant line containing needle."""
    for n, l in lines_of(path, plant).items():
        if needle in l:
            return "%s:%d:" % (path, n)
    raise AssertionError("needle not in plant")


U, R, E = "docs/usage.md", "README.md", "examples/minimal/README.md"
FENCED = "```console\n$ git remote -v\nupstream  https://%s/old (fetch)\n```" % GH

ARMS = []


def arm(name):
    def deco(fn):
        ARMS.append((name, fn))
        return fn
    return deco


@arm("the untouched template passes (the control the other arms stand on)")
def a_clean(s):
    rc, err, notes, _ = lint(s, {})
    return rc == 0 and not err and not notes


@arm("a banned URL in a docs file fails, on its own line number")
def a_docs(s):
    p = "See https://%s/thing for the source." % GH
    rc, err, _, _ = lint(s, {U: p})
    return rc == 1 and len(banned(err)) == 1 and banned(err)[0].startswith(at(U, p, GH))


@arm("the unhyphenated org path in README.md fails")
def a_readme(s):
    p = "Image: ghcr.io/%simage" % OLD
    rc, err, _, _ = lint(s, {R: p})
    return rc == 1 and len(banned(err)) == 1 and banned(err)[0].startswith(at(R, p, OLD))


@arm("an example README is scanned too")
def a_example(s):
    rc, err, _, _ = lint(s, {E: "from https://%s/x" % GH})
    return rc == 1 and len(banned(err)) == 1 and banned(err)[0].startswith(E + ":")


@arm("the marker on the same line allows it, with a notice")
def a_inline(s):
    p = "The chart's `sources` names https://%s/x, the predecessor. %s" % (GH, MARK)
    rc, err, notes, _ = lint(s, {U: p})
    return rc == 0 and not banned(err) and len(notes) == 1 and notes[0].startswith(at(U, p, GH))


@arm("the marker may carry a reason")
def a_reason(s):
    p = "%s %s" % (GH, "<!-- lint-docs: allow-banned: the transcript is the evidence -->")
    rc, err, notes, _ = lint(s, {U: p})
    return rc == 0 and not banned(err) and len(notes) == 1


@arm("the marker in README.md is honoured")
def a_readme_mark(s):
    rc, err, notes, _ = lint(s, {R: "was `%sx` %s" % (OLD, MARK)})
    return rc == 0 and not banned(err) and len(notes) == 1


@arm("a marker alone immediately before a fence covers that block")
def a_fence(s):
    rc, err, notes, _ = lint(s, {U: MARK + "\n" + FENCED})
    return rc == 0 and not banned(err) and len(notes) == 1


@arm("a ``` line inside a ~~~ block does not end the covered block")
def a_tilde(s):
    p = MARK + "\n~~~text\n```\n%s/inner\n~~~" % GH
    rc, err, notes, _ = lint(s, {U: p})
    return rc == 0 and not banned(err) and len(notes) == 1


@arm("a marker alone does not carry to the next ordinary line")
def a_next_line(s):
    p = MARK + "\nSee https://%s/thing." % GH
    rc, err, notes, _ = lint(s, {U: p})
    return rc == 1 and len(banned(err)) == 1 and banned(err)[0].startswith(at(U, p, "See ")) and not notes


@arm("the covered block ends at its closing fence")
def a_after_fence(s):
    p = MARK + "\n" + FENCED + "\nAnd later https://%s/live." % GH
    rc, err, notes, _ = lint(s, {U: p})
    return rc == 1 and len(banned(err)) == 1 and banned(err)[0].startswith(at(U, p, "later")) and len(notes) == 1


@arm("a blank line between the marker and the fence breaks it")
def a_gap(s):
    rc, err, notes, _ = lint(s, {U: MARK + "\n\n" + FENCED})
    return rc == 1 and len(banned(err)) == 1 and not notes


@arm("one marked line does not exempt the rest of the file")
def a_not_filewide(s):
    p = "cited %s/a %s\npointer https://%s/b" % (GH, MARK, GH)
    rc, err, notes, _ = lint(s, {U: p})
    return rc == 1 and len(banned(err)) == 1 and banned(err)[0].startswith(at(U, p, "pointer")) and len(notes) == 1


@arm("an unterminated marker is not a marker")
def a_open_comment(s):
    rc, err, notes, _ = lint(s, {U: "%s/x <!-- lint-docs: allow-banned" % GH})
    return rc == 1 and len(banned(err)) == 1 and not notes


# (name, text in the checker, replacement): each must make at least one arm fail.
MUTANTS = [
    ("the marker is ignored",
     "exempt = bool(ALLOW.search(line)) or (fence is not None and covered)", "exempt = False"),
    ("one marker exempts the whole file",
     "exempt = bool(ALLOW.search(line))", "exempt = bool(ALLOW.search(text))"),
    ("a marker carries to the next line",
     "exempt = bool(ALLOW.search(line)) or", "exempt = bool(ALLOW.search(line)) or prev_marker or"),
    ("a covered block never closes", "if closing:", "if False:"),
    ("the marker reaches the fence across a blank line",
     "prev_marker = fence is None and ALLOW.fullmatch(line.strip()) is not None",
     "prev_marker = (prev_marker and not line.strip()) or (fence is None and ALLOW.fullmatch(line.strip()) is not None)"),
    ("README.md is not checked", 'check_banned("README.md", text)', "pass"),
    ("any fence character closes the block", "closing = set(bare) == {fence[0]}", "closing = set(bare) <= set('`~')"),
    ("an exemption prints no notice", "notices.append(", "(lambda *a: None)("),
]


def run_all(script):
    return {name: bool(fn(script)) for name, fn in ARMS}


def main():
    if len(ARMS) != EXPECTED_ARMS:
        print("FAILED MEASUREMENT: %d arms, expected %d" % (len(ARMS), EXPECTED_ARMS))
        return 2
    real = run_all(SCRIPT)
    if not real[ARMS[0][0]]:
        print("FAILED MEASUREMENT: the untouched docs-template/ does not pass lint-docs, so no arm can be read")
        print(lint(SCRIPT, {})[3])
        return 2
    bad = 0
    for name, ok in real.items():
        print("%s  %s" % ("ok  " if ok else "FAIL", name))
        bad += not ok
    for name, old, new in MUTANTS:
        if SCRIPT.count(old) != 1:
            print("FAILED MEASUREMENT: mutant %r: its text occurs %d times in the checker" % (name, SCRIPT.count(old)))
            return 2
        res = run_all(SCRIPT.replace(old, new))
        killed = [a for a, ok in res.items() if not ok]
        print("%s  mutant: %s%s" % ("ok  " if killed else "FAIL", name,
                                    " (caught by: %s)" % killed[0] if killed else " SURVIVED"))
        bad += not killed
    print("lint-docs dead-org ban: %d arm(s), %d mutant(s), %d failure(s)" % (len(ARMS), len(MUTANTS), bad))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
