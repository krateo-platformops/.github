#!/usr/bin/env python3
"""lint-docs.yaml's docs/llms.txt rules, run as written on throwaway docs bundles built from docs-template/.

    python3 -I .github/scripts/lint_docs_llms_test.py [repo-root]

The inline checker is read out of lint-docs.yaml and executed, the way a caller's job runs it, against a copy of
docs-template/ whose docs/llms.txt is replaced by each arm's text. Only errors about llms.txt are counted, so the
arms measure these two rules: the first line names no version, and every entry resolves from the repository root.

Arms:
    1  the template, untouched, passes (the control)
    2  a first line naming a version ("(pinned: 1.4.3)") fails on line 1
    3  a first line naming a v-prefixed version ("v0.3.1") fails on line 1
    4  the old template's first line ("pinned: <release-tag>") fails on line 1
    5  a bare `index.md` entry that exists only under docs/ fails, naming `docs/index.md`
    6  root files `README.md` and `SECURITY.md` pass when they exist at the root
    7  `docs/missing.md` fails, with no suggestion
    8  a bare `missing.md` that exists nowhere fails, with no suggestion
    9  a bulleted entry (`- docs/index.md: ...`) passes; a bulleted bare `- index.md` fails
    10 comments, blank lines and URL lines are not entries
    11 an entry without a description (`docs/index.md`) passes
    12 an entry with a leading dot (`.github/CODEOWNERS.md`) is checked from the root

Mutants, each of which must make the named arm fail: the first-line check removed (2), the old slash-only entry
pattern restored (5), the suggestion removed (5), entries resolved from docs/ instead of the root (6), and
`pinned` dropped from the version pattern (4).

Exits 2 when the checker cannot be read, a mutant's text is not found exactly once, or the arm count is wrong: a
broken instrument is not a failed check.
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
if len(found) != 1 or not os.path.isfile(os.path.join(TEMPLATE, "docs", "llms.txt")):
    print("FAILED MEASUREMENT: lint-docs.yaml does not hold exactly one PYEOF block, or docs-template/docs/llms.txt "
          "is missing")
    sys.exit(2)
SCRIPT = textwrap.dedent(found[0])
TEMPLATE_LLMS = open(os.path.join(TEMPLATE, "docs", "llms.txt")).read()
EXPECTED_ARMS = 12
GOOD_FIRST = "# demo: LLM doc index. Read the files at the tag you run.\n"


def lint(script, llms, extra=()):
    """Run the checker on a copy of the template with docs/llms.txt = llms and `extra` files created at the root;
    return (rc, the errors that are about llms.txt)."""
    with tempfile.TemporaryDirectory() as w:
        tree = os.path.join(w, "repo")
        shutil.copytree(TEMPLATE, tree)
        with open(os.path.join(tree, "docs", "llms.txt"), "w") as f:
            f.write(llms)
        for path in extra:
            os.makedirs(os.path.dirname(os.path.join(tree, path)) or tree, exist_ok=True)
            with open(os.path.join(tree, path), "w") as f:
                f.write("x\n")
        env = dict(os.environ, DOCS_DIR="docs", GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1",
                   GIT_CEILING_DIRECTORIES=w)
        p = subprocess.run([sys.executable, "-"], input=script, cwd=tree, env=env, capture_output=True, text=True)
        out = p.stdout + p.stderr
        errs = [e for e in re.findall(r"^::error::(.*)$", out, re.M) if "llms.txt" in e]
        return p.returncode, errs


ARMS = []


def arm(name):
    def deco(fn):
        ARMS.append((name, fn))
        return fn
    return deco


def first_line_fails(s, first):
    rc, errs = lint(s, first + "docs/index.md: the map\n")
    return rc == 1 and len(errs) == 1 and errs[0].startswith("docs/llms.txt:1:") and "names no version" in errs[0]


@arm("1 the template passes")
def a1(s):
    rc, errs = lint(s, TEMPLATE_LLMS)
    return not errs


@arm("2 a version in the first line fails")
def a2(s):
    return first_line_fails(s, "# demo — LLM doc index (pinned: 1.4.3)\n")


@arm("3 a v-prefixed version in the first line fails")
def a3(s):
    return first_line_fails(s, "# demo v0.3.1: LLM doc index\n")


@arm("4 the old template's first line fails")
def a4(s):
    return first_line_fails(s, "# demo — LLM doc index (pinned: <release-tag>)\n")


@arm("5 a bare index.md fails and names docs/index.md")
def a5(s):
    rc, errs = lint(s, GOOD_FIRST + "index.md: the map\n")
    return rc == 1 and len(errs) == 1 and errs[0].startswith("docs/llms.txt:2:") and "'docs/index.md'" in errs[0]


@arm("6 README.md and SECURITY.md at the root pass")
def a6(s):
    rc, errs = lint(s, GOOD_FIRST + "README.md: what it is\nSECURITY.md: how to report\n", extra=["SECURITY.md"])
    return not errs


@arm("7 docs/missing.md fails without a suggestion")
def a7(s):
    rc, errs = lint(s, GOOD_FIRST + "docs/missing.md: nothing\n")
    return rc == 1 and len(errs) == 1 and "'docs/missing.md' does not exist" in errs[0] and "write" not in errs[0]


@arm("8 a bare missing.md fails without a suggestion")
def a8(s):
    rc, errs = lint(s, GOOD_FIRST + "missing.md: nothing\n")
    return rc == 1 and len(errs) == 1 and "'missing.md' does not exist" in errs[0] and "write" not in errs[0]


@arm("9 bullets: docs/index.md passes, bare index.md fails")
def a9(s):
    ok = not lint(s, GOOD_FIRST + "- docs/index.md: the map\n")[1]
    rc, errs = lint(s, GOOD_FIRST + "- index.md: the map\n")
    return ok and rc == 1 and len(errs) == 1 and "'docs/index.md'" in errs[0]


@arm("10 comments, blank lines and URLs are not entries")
def a10(s):
    rc, errs = lint(s, GOOD_FIRST + "# index.md is the map\n\nhttps://example.com/x.md\ndocs/index.md: the map\n")
    return not errs


@arm("11 an entry without a description passes")
def a11(s):
    return not lint(s, GOOD_FIRST + "docs/index.md\n")[1]


@arm("12 a leading-dot path is checked from the root")
def a12(s):
    ok = not lint(s, GOOD_FIRST + ".github/CODEOWNERS.md: owners\n", extra=[".github/CODEOWNERS.md"])[1]
    rc, errs = lint(s, GOOD_FIRST + ".github/CODEOWNERS.md: owners\n")
    return ok and rc == 1 and len(errs) == 1


def mutate(old, new):
    if SCRIPT.count(old) != 1:
        print("FAILED MEASUREMENT: mutant text not found exactly once: %r" % old)
        sys.exit(2)
    return SCRIPT.replace(old, new)


MUTANTS = [
    ("first-line check removed", mutate("if not first.startswith(\"#\") or LLMS_VERSION.search(first):", "if False:"),
     "2 a version in the first line fails"),
    ("slash-only entries", mutate(r'LLMS_ENTRY = re.compile(r"^(?:[-*]\s+)?([A-Za-z0-9_.][A-Za-z0-9_./-]*\.[A-Za-z0-9]+)(?::|\s|$)")',
                                  r'LLMS_ENTRY = re.compile(r"^([A-Za-z0-9_./-]+/[A-Za-z0-9_./-]+\.[a-z]+)(?::|\s|$)")'),
     "5 a bare index.md fails and names docs/index.md"),
    ("suggestion removed", mutate("if (DOCS/entry).exists():", "if False:"), "5 a bare index.md fails and names docs/index.md"),
    ("resolved from docs/", mutate("if not m or pathlib.Path(m.group(1)).exists():", "if not m or (DOCS/m.group(1)).exists():"),
     "6 README.md and SECURITY.md at the root pass"),
    ("pinned not refused", mutate(r"|<release-tag>|\bpinned\b", ""), "4 the old template's first line fails"),
]


def run_arms(script):
    failed = []
    for name, fn in ARMS:
        if not fn(script):
            failed.append(name)
    return failed


def main():
    if len(ARMS) != EXPECTED_ARMS:
        print("UNREADABLE SUITE: %d arms defined, %d declared" % (len(ARMS), EXPECTED_ARMS))
        return 2
    failed = run_arms(SCRIPT)
    print("arms: %d of %d" % (len(ARMS), EXPECTED_ARMS))
    for f in failed:
        print("FAIL arm " + f)
    survived = [name for name, script, arm_name in MUTANTS if arm_name not in run_arms(script)]
    for m in survived:
        print("MUTANT SURVIVED: " + m)
    print("mutants: %d, survived %d" % (len(MUTANTS), len(survived)))
    if failed or survived:
        return 1
    print("OK: llms.txt names no version and resolves every entry from the root; %d arms, %d mutants killed"
          % (len(ARMS), len(MUTANTS)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
