#!/usr/bin/env python3
"""Refuses a bare in-place sed in a tracked shell or Python file.

The in-place flag (dash-i) without an attached suffix is a GNU extension. On BSD/macOS the flag takes a backup suffix, so
the substitution script is read as the suffix and the file name is then parsed as the script: "undefined label". CI
runs Linux, so CI never sees it; it only breaks a local run of the very scripts that gate releases. The spelling that
breaks the OTHER platform (dash-i followed by an empty quoted suffix) is refused too. Accepted: sed into a temp file
and mv it back (the idiom used in ship-cd.sh), or a suffix attached to the flag.

What is flagged: a sed command whose option word ends in the letter i (dash-i, dash-E-i, dash-n-i) or is the long
in-place option, with nothing glued to it. A suffix attached to the flag, or to the long option after an equals
sign, runs on both, so it passes. Known limit: the option must come before the first ; | or & on the line, so a script
containing one of those followed by the flag is not seen.

Scope: tracked *.sh and *.py. Workflow YAML is NOT scanned: its run: blocks execute on ubuntu runners, where the GNU
form works. A script a workflow calls is a .sh, so it is covered.

A line carrying the marker `sed-i-ok:` is skipped, for the few lines that only ASSERT on a workflow's text and never
run sed (release_oci_*_test.py). The marker exempts its own line only; sed_inplace_lint_test.py proves that.

Exit 0 clean, 1 FINDING (each hit printed as file:line: text), 2 VOID (the scan itself cannot be trusted: not a git
checkout, no .sh or .py file scanned, or the scan did not include this file). VOID is never a pass: a lint whose matcher
or file list is broken reports "0 violations" exactly like a clean tree, so the scan size is printed on every outcome.

  python3 -I .github/scripts/sed_inplace_lint.py [ROOT]
"""
import os, re, subprocess, sys

MARKER = "sed-i-ok:"
# `sed`, then anything up to an option word that is exactly -[letters]i or --in-place, then whitespace or end of line.
# [ \t] and not \s, and Python's re and not grep: BSD grep has no \s, and a matcher that silently matches nothing is the
# failure this file exists to rule out. The lookbehind keeps words that merely end in sed (unsed, my-sed) out.
OPT = r"(?:-[A-Za-z]*i|--in-place)(?=[ \t]|$)"
PATTERN = re.compile(r"(?<![\w.-])sed[ \t](?:[^\n|;&]*?[ \t])?" + OPT)


class Void(Exception):
    """The measurement itself is broken. Never a pass, never a finding."""


def tracked(root):
    try:
        out = subprocess.run(["git", "-C", root, "ls-files", "-z"], capture_output=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError) as e:
        raise Void("cannot list tracked files under %r: %s" % (root, e))
    return [f for f in out.decode().split("\0") if f.endswith((".sh", ".py"))]


def scan(root):
    """Return (files scanned, [(file, line number, text)])."""
    files = tracked(root)
    if not files:
        raise Void("no tracked .sh or .py file under %r, so 'no violations' would say nothing" % root)
    hits = []
    for f in files:
        try:
            text = open(os.path.join(root, f), encoding="utf-8", errors="replace").read()
        except OSError as e:
            raise Void("cannot read %s: %s" % (f, e))
        for n, line in enumerate(text.split("\n"), 1):
            if MARKER in line:
                continue
            if PATTERN.search(line):
                hits.append((f, n, line.strip()))
    return files, hits


def main():
    root = sys.argv[1] if len(sys.argv) > 1 else "."
    try:
        files, hits = scan(root)
    except Void as e:
        print("VOID (broken measurement, not a pass): %s" % e)
        sys.exit(2)
    print("scanned %d tracked .sh/.py files" % len(files))
    # Must-be-present: this lint is itself a tracked .py in the tree it checks; a file list that lacks it is not the
    # file list of this repository. (Only asserted when run on a tree that contains this file.)
    me = os.path.relpath(os.path.abspath(__file__), os.path.abspath(root))
    if not me.startswith("..") and me not in files:
        print("VOID (broken measurement, not a pass): the scan did not include %s, its own file" % me)
        sys.exit(2)
    for f, n, line in hits:
        print("%s:%d: bare in-place sed (GNU-only): %s" % (f, n, line))
    if hits:
        print("FINDING: %d bare in-place sed line(s). Write to a temp file and mv it back, or attach a suffix to the "
              "flag and remove the backup; see ship-cd.sh." % len(hits))
        sys.exit(1)
    print("ok: no bare in-place sed")


if __name__ == "__main__":
    main()
