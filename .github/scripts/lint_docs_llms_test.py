#!/usr/bin/env python3
"""lint-docs.yaml's docs/llms.txt rules, run as written on throwaway docs bundles built from docs-template/.

    python3 -I .github/scripts/lint_docs_llms_test.py [repo-root]

The inline checker is read out of lint-docs.yaml and executed, the way a caller's job runs it, against a copy of
docs-template/ whose docs/llms.txt is replaced by each arm's text. Only errors about llms.txt are counted, so the
arms measure these two rules: the first line names no version, and every entry resolves from the repository root.

Arms (in this release the new findings are warnings, exit 0; a missing entry with a slash stays an error, as before):
    1  the template, untouched, passes (the control)
    2  a first line naming a version ("(pinned: 1.4.3)") warns on line 1, exit 0
    3  a first line naming a v-prefixed version ("v0.3.1") warns on line 1
    4  the old template's first line ("pinned: <release-tag>") warns on line 1
    5  a bare `index.md` entry that exists only under docs/ warns, naming `docs/index.md`
    6  root files `README.md` and `SECURITY.md` pass when they exist at the root
    7  `docs/missing.md` is an error (exit 1), with no suggestion, as before this change
    8  a bare `missing.md` that exists nowhere warns, with no suggestion
    9  a bulleted entry (`- docs/index.md: ...`) passes; a bulleted bare `- index.md: ...` warns
    10 comments, blank lines and URL lines are not entries
    11 a path alone on its line (`docs/index.md`) passes
    12 an entry with a leading dot (`.github/CODEOWNERS.md`) is checked from the root
    13 prose is not an entry: "- values.schema.json is closed ...", "- Chart.lock committed; ...", "volume.type is
       an enum", "Alert.status.okSince: when ...", "docs.krateo.io: the site", "Node.js is required", "v1.2 notes"
    14 more version forms warn ("docs for 1.4.3.", "v0-6-3", "1.x"); names with digits and "pinned-uses" do not
    15 a first line that does not start with "#" (a blank line) warns for that reason, not for a version
    16 with LLMS_STRICT on, the same findings are errors (exit 1): the switch the next release turns

Mutants, each of which must make the named arm fail: the first-line version check removed (2), entries without a
slash never matched (5), the suggestion removed (5), entries resolved from docs/ instead of the root (6), `pinned`
and `<release-tag>` dropped from the version pattern (4), the colon after the path not required (13), and the new
findings made errors in this release (2).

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
EXPECTED_ARMS = 16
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
        warns = [e for e in re.findall(r"^::warning::(.*)$", out, re.M) if "llms.txt" in e]
        return p.returncode, errs, warns


ARMS = []


def arm(name):
    def deco(fn):
        ARMS.append((name, fn))
        return fn
    return deco


def found(r):
    return r[1] + r[2]


def one_warning(r, start, needle):
    rc, errs, warns = r
    return rc == 0 and not errs and len(warns) == 1 and warns[0].startswith(start) and needle in warns[0]


def first_line_warns(s, first):
    return one_warning(lint(s, first + "docs/index.md: the map\n"), "docs/llms.txt:1:", "names no version")


@arm("1 the template passes")
def a1(s):
    return not found(lint(s, TEMPLATE_LLMS))


@arm("2 a version in the first line warns")
def a2(s):
    return first_line_warns(s, "# demo — LLM doc index (pinned: 1.4.3)\n")


@arm("3 a v-prefixed version in the first line warns")
def a3(s):
    return first_line_warns(s, "# demo v0.3.1: LLM doc index\n")


@arm("4 the old template's first line warns")
def a4(s):
    return first_line_warns(s, "# demo — LLM doc index (pinned: <release-tag>)\n")


@arm("5 a bare index.md warns and names docs/index.md")
def a5(s):
    return one_warning(lint(s, GOOD_FIRST + "index.md: the map\n"), "docs/llms.txt:2:", "'docs/index.md'")


@arm("6 README.md and SECURITY.md at the root pass")
def a6(s):
    return not found(lint(s, GOOD_FIRST + "README.md: what it is\nSECURITY.md: how to report\n", extra=["SECURITY.md"]))


@arm("7 docs/missing.md is an error, as before")
def a7(s):
    rc, errs, warns = lint(s, GOOD_FIRST + "docs/missing.md: nothing\n")
    return rc == 1 and len(errs) == 1 and "'docs/missing.md' does not exist" in errs[0] and "write" not in errs[0] \
        and not warns


@arm("8 a bare missing.md warns without a suggestion")
def a8(s):
    r = lint(s, GOOD_FIRST + "missing.md: nothing\n")
    return one_warning(r, "docs/llms.txt:2:", "'missing.md' does not exist") and "write" not in r[2][0]


@arm("9 bullets: docs/index.md passes, bare index.md warns")
def a9(s):
    ok = not found(lint(s, GOOD_FIRST + "- docs/index.md: the map\n"))
    return ok and one_warning(lint(s, GOOD_FIRST + "- index.md: the map\n"), "docs/llms.txt:2:", "'docs/index.md'")


@arm("10 comments, blank lines and URLs are not entries")
def a10(s):
    return not found(lint(s, GOOD_FIRST + "# index.md is the map\n\nhttps://example.com/x.md\ndocs/index.md: the map\n"))


@arm("11 a path alone passes")
def a11(s):
    return not found(lint(s, GOOD_FIRST + "docs/index.md\n"))


@arm("12 a leading-dot path is checked from the root")
def a12(s):
    ok = not found(lint(s, GOOD_FIRST + ".github/CODEOWNERS.md: owners\n", extra=[".github/CODEOWNERS.md"]))
    return ok and len(found(lint(s, GOOD_FIRST + ".github/CODEOWNERS.md: owners\n"))) == 1


@arm("13 prose is not an entry")
def a13(s):
    prose = ("- values.schema.json is closed at every level\n- Chart.lock committed; nothing floats\n"
             "volume.type is an enum\nAlert.status.okSince: when the alert last cleared\n"
             "docs.krateo.io: the site\nNode.js is required\nv1.2 notes\n")
    return not found(lint(s, GOOD_FIRST + prose))


@arm("14 more version forms warn; digits in names and pinned-uses do not")
def a14(s):
    bad = all(first_line_warns(s, f) for f in ("# demo: docs for 1.4.3.\n", "# demo v0-6-3\n", "# demo 1.x\n"))
    good = not found(lint(s, "# openstack-2026.1-kog: LLM doc index. Read the files at the tag you run.\n"
                             "docs/index.md: the map\n")) and \
        not found(lint(s, "# pinned-uses: LLM doc index. Read the files at the tag you run.\ndocs/index.md: x\n"))
    return bad and good


@arm("15 a first line without # warns for that reason")
def a15(s):
    return one_warning(lint(s, "\n" + GOOD_FIRST + "docs/index.md: the map\n"), "docs/llms.txt:1:", "starting with '#'")


@arm("16 strict: the same findings are errors")
def a16(s):
    st = s.replace("LLMS_STRICT = False", "LLMS_STRICT = True")
    rc, errs, warns = lint(st, "# demo (pinned: 1.4.3)\nindex.md: the map\n")
    return rc == 1 and len(errs) == 2 and not warns


def mutate(old, new):
    if SCRIPT.count(old) != 1:
        print("FAILED MEASUREMENT: mutant text not found exactly once: %r" % old)
        sys.exit(2)
    return SCRIPT.replace(old, new)


MUTANTS = [
    ("first-line version check removed", mutate("elif LLMS_VERSION.search(first):", "elif False:"),
     "2 a version in the first line warns"),
    ("entries without a slash never matched", mutate("([A-Za-z0-9_.][A-Za-z0-9_./-]*\\.(?:md", "(NEVER[A-Za-z0-9_./-]*\\.(?:md"),
     "5 a bare index.md warns and names docs/index.md"),
    ("suggestion removed", mutate("if (DOCS/entry).exists():", "if False:"), "5 a bare index.md warns and names docs/index.md"),
    ("resolved from docs/", mutate("if not m or pathlib.Path(m.group(1)).exists():", "if not m or (DOCS/m.group(1)).exists():"),
     "6 README.md and SECURITY.md at the root pass"),
    ("pinned not refused", mutate(r"|<release-tag>|(?<![\w-])pinned(?![\w-])", ""), "4 the old template's first line warns"),
    ("colon not required", mutate(r"toml))(?::\s|:$|$)", r"toml))(?::|\s|$)"), "13 prose is not an entry"),
    ("errors at once", mutate("LLMS_STRICT = False", "LLMS_STRICT = True"), "2 a version in the first line warns"),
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
    print("OK: llms.txt: no version in line 1, every entry from the root (warnings this release); %d arms, %d mutants killed"
          % (len(ARMS), len(MUTANTS)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
