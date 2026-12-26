#!/usr/bin/env python3
"""root_md.py, run on throwaway trees and on this repository, then mutated.

    python3 .github/scripts/root_md_test.py [repo-root]

Each arm builds a tree holding root *.md files and a copy of this repository's lint-docs.yaml (where root_md.py
reads the ban from), runs root_md.py on it, and reads its exit code and annotations. A broken relative link, a link
that leaves the repository and a banned string each fail, naming the file and line; a marked citation passes with a
notice; links inside code, URLs and anchors are not followed; files below the root are outside the scope. Then
mutants of root_md.py, each of which must make at least one arm fail.
Exits 2 when root_md.py or lint-docs.yaml cannot be read, a mutant's text is not found exactly once, or the arm
count is wrong: a broken instrument is not a failed check.
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else ".")
CHECKER = os.path.join(ROOT, ".github", "scripts", "root_md.py")
LINT_DOCS = os.path.join(ROOT, ".github", "workflows", "lint-docs.yaml")
if not (os.path.isfile(CHECKER) and os.path.isfile(LINT_DOCS)):
    print("FAILED MEASUREMENT: root_md.py or lint-docs.yaml is missing")
    sys.exit(2)
SOURCE = open(CHECKER).read()
EXPECTED_ARMS = 18
MARK = "<!-- lint-docs: allow-banned -->"
GH = "github.com/" + "braghettos"      # assembled, so a scan of this file's text never finds them
OLD = "krateo" + "platformops"


def run(source, files, lint_docs=True, target=None):
    """files: {path: text}. Returns (rc, errors, notices, output)."""
    with tempfile.TemporaryDirectory() as w:
        tree = os.path.join(w, "repo")
        os.makedirs(os.path.join(tree, ".github", "workflows"))
        if lint_docs is True:
            shutil.copy(LINT_DOCS, os.path.join(tree, ".github", "workflows", "lint-docs.yaml"))
        elif lint_docs:
            open(os.path.join(tree, ".github", "workflows", "lint-docs.yaml"), "w").write(lint_docs)
        open(os.path.join(w, "outside.md"), "w").write("outside the repository\n")
        for path, text in files.items():
            p = os.path.join(tree, path)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            open(p, "w").write(text)
        prog = os.path.join(w, "root_md.py")
        open(prog, "w").write(source)
        p = subprocess.run([sys.executable, "-I", prog, target or tree], capture_output=True, text=True)
        out = p.stdout + p.stderr
        return (p.returncode, re.findall(r"^::error file=([^,]+),line=(\d+)::", out, re.M),
                re.findall(r"^::notice file=([^,]+),line=(\d+)::", out, re.M), out)


BASE = {"README.md": "# r\n", "docs/real.md": "x\n", "a b.md": "spaced\n"}


def tree(**md):
    t = dict(BASE)
    t.update({k.replace("_", "."): v for k, v in md.items()})
    return t


ARMS = []


def arm(name):
    def deco(fn):
        ARMS.append((name, fn))
        return fn
    return deco


@arm("this repository's own root markdown passes")
def a_real(s):
    rc, err, _, out = run(s, {}, target=ROOT)
    return rc == 0 and not err and "CONTRIBUTING.md" in out


@arm("good links pass: a file, a directory, an anchor on a file, a URL, a mailto, a bare anchor, an encoded name")
def a_good(s):
    md = ("[a](docs/real.md) [b](docs) [c](./docs/real.md#x) [d](https://example.com/x) [e](mailto:a@b.c) [f](#top) "
          "[g](a%20b.md)\n")
    rc, err, _, out = run(s, tree(CONTRIBUTING_md=md))
    return rc == 0 and not err and "4 relative link(s) checked" in out


@arm("a broken relative link in CONTRIBUTING.md fails, on its line")
def a_broken(s):
    rc, err, _, _ = run(s, tree(CONTRIBUTING_md="intro\n\nsee [x](docs/missing.md)\n"))
    return rc == 1 and err == [("CONTRIBUTING.md", "3")]


@arm("a link that leaves the repository fails, even to a file that exists there")
def a_escape(s):
    rc, err, _, out = run(s, tree(CONTRIBUTING_md="[o](../outside.md)\n"))
    return rc == 1 and err == [("CONTRIBUTING.md", "1")] and "leaves the repository" in out


@arm("a link inside inline code or a fenced block is text and is not followed")
def a_code(s):
    md = "`[x](missing.md)`\n\n```md\n[y](missing.md)\n```\n\n~~~\n[z](missing.md)\n~~~\n"
    rc, err, _, _ = run(s, tree(CONTRIBUTING_md=md))
    return rc == 0 and not err


@arm("a link after a fence closes is followed again")
def a_after_fence(s):
    rc, err, _, _ = run(s, tree(CONTRIBUTING_md="```\ncode\n```\n[x](missing.md)\n"))
    return rc == 1 and err == [("CONTRIBUTING.md", "4")]


@arm("a ``` line inside a ~~~ block does not end it")
def a_nested_fence(s):
    rc, err, _, _ = run(s, tree(CONTRIBUTING_md="~~~\n```\n[x](missing.md)\n~~~\n"))
    return rc == 0 and not err


@arm("the old organisation's path fails")
def a_banned_old(s):
    rc, err, _, _ = run(s, tree(SECURITY_md="report via https://github.com/%s/x\n" % OLD))
    return rc == 1 and err == [("SECURITY.md", "1")]


@arm("the personal predecessor's github.com path fails")
def a_banned_gh(s):
    rc, err, _, _ = run(s, tree(CONTRIBUTING_md="x\nhttps://%s/y\n" % GH))
    return rc == 1 and err == [("CONTRIBUTING.md", "2")]


@arm("a line marked as a citation passes, with a notice")
def a_marked(s):
    rc, err, notes, _ = run(s, tree(CONTRIBUTING_md="was `%s/` %s\n" % (OLD, MARK)))
    return rc == 0 and not err and notes == [("CONTRIBUTING.md", "1")]


@arm("the bare organisation name with no slash passes (the ban is the slash form)")
def a_bare(s):
    rc, err, _, _ = run(s, tree(CONTRIBUTING_md="sources are in [the old org](https://github.com/%s).\n" % OLD))
    return rc == 0 and not err


@arm("the hyphenated organisation passes")
def a_hyphen(s):
    rc, err, _, _ = run(s, tree(CONTRIBUTING_md="https://github.com/krateo-platformops/.github\n"))
    return rc == 0 and not err


@arm("a markdown file below the root is outside the scope")
def a_scope(s):
    t = tree()
    t["docs/inner.md"] = "[x](missing.md) https://%s/y\n" % GH
    rc, err, _, _ = run(s, t)
    return rc == 0 and not err


@arm("no root markdown at all is a broken measurement (exit 2), not a pass")
def a_void_empty(s):
    rc, _, _, out = run(s, {"docs/real.md": "x\n"})
    return rc == 2 and "VOID" in out


@arm("a lint-docs.yaml without the ban region is a broken measurement (exit 2)")
def a_void_ban(s):
    rc, _, _, out = run(s, tree(), lint_docs="name: lint-docs\n")
    return rc == 2 and "VOID" in out


@arm("a lint-docs.yaml whose checker holds no ban is a broken measurement (exit 2), not an empty ban")
def a_void_region(s):
    wf = "jobs:\n  x:\n    steps:\n      - run: |\n          python3 - <<'PYEOF'\n          print('no ban here')\n          PYEOF\n"
    rc, _, _, out = run(s, tree(SECURITY_md="https://%s/z\n" % GH), lint_docs=wf)
    return rc == 2 and "BANNED" in out


@arm("a missing lint-docs.yaml is a broken measurement (exit 2)")
def a_void_missing(s):
    rc, _, _, out = run(s, tree(), lint_docs=False)
    return rc == 2 and "VOID" in out


@arm("every finding in every file is reported, not only the first")
def a_all(s):
    rc, err, _, _ = run(s, tree(CONTRIBUTING_md="[a](m1.md)\n[b](m2.md)\n", SECURITY_md="https://%s/z\n" % GH))
    return rc == 1 and sorted(err) == [("CONTRIBUTING.md", "1"), ("CONTRIBUTING.md", "2"), ("SECURITY.md", "1")]


# (name, text in root_md.py, replacement): each must make at least one arm fail.
MUTANTS = [
    ("URLs are followed as files", "            if EXTERNAL.match(target):\n                continue\n", ""),
    ("links inside inline code are followed", 'LINK.finditer(CODE_SPAN.sub("", line))', "LINK.finditer(line)"),
    ("fenced blocks are not skipped", "        if fence is None and m:\n            fence = m.group(1)\n            continue\n", ""),
    ("a fence never closes", "                fence = None\n", "                pass\n"),
    ("any fence character closes a block", "set(bare) == {fence[0]}", "set(bare) <= set('`~')"),
    ("a link may leave the repository", "if resolved != root and not resolved.startswith(root + os.sep):", "if False:"),
    ("the ban is not applied", 'for n, b, exempt in ban["banned_hits"](text):', "for n, b, exempt in []:"),
    ("the marker is ignored", "            if exempt:\n", "            if False:\n"),
    ("no root markdown reads as a pass", "    if not files:\n", "    if False:\n"),
    ("a missing ban reads as no ban",
     '        void("lint-docs.yaml\'s checker has no BANNED ... check_banned region to read the ban from")',
     "        return {\"BANNED\": [], \"banned_hits\": lambda t: []}"),
    ("an encoded name is not decoded", 'urllib.parse.unquote(target.split("?", 1)[0])', 'target.split("?", 1)[0]'),
]


def run_all(source):
    return {name: bool(fn(source)) for name, fn in ARMS}


def main():
    if len(ARMS) != EXPECTED_ARMS:
        print("FAILED MEASUREMENT: %d arms, expected %d" % (len(ARMS), EXPECTED_ARMS))
        return 2
    real = run_all(SOURCE)
    bad = 0
    for name, ok in real.items():
        print("%s  %s" % ("ok  " if ok else "FAIL", name))
        bad += not ok
    if not real[ARMS[0][0]]:
        print(run(SOURCE, {}, target=ROOT)[3])
    for name, old, new in MUTANTS:
        if SOURCE.count(old) != 1:
            print("FAILED MEASUREMENT: mutant %r: its text occurs %d times in root_md.py" % (name, SOURCE.count(old)))
            return 2
        res = run_all(SOURCE.replace(old, new))
        killed = [a for a, ok in res.items() if not ok]
        print("%s  mutant: %s%s" % ("ok  " if killed else "FAIL", name,
                                    " (caught by: %s)" % killed[0] if killed else " SURVIVED"))
        bad += not killed
    print("root markdown check: %d arm(s), %d mutant(s), %d failure(s)" % (len(ARMS), len(MUTANTS), bad))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
