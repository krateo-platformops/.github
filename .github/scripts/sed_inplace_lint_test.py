#!/usr/bin/env python3
"""Proof that sed_inplace_lint.py fails when it must and passes when it may, and that a broken lint cannot pass as clean.

A lint that prints "no violations" because its matcher is broken looks exactly like a clean tree, so every verdict here
is paired with its opposite: a fixture the lint must REFUSE (naming file and line), a fixture it must ACCEPT, and the
same change made to a copy of this repository's own tracked files. Fixtures are built at run time from pieces, so this
file never contains the text it searches for and needs no exclusion in the lint (the real-tree arms prove that: the
real tree is scanned with this file in it).

  python3 -I .github/scripts/sed_inplace_lint_test.py [ROOT]
"""
import os, shutil, subprocess, sys, tempfile

ROOT = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else ".")
LINT = os.path.join(ROOT, ".github/scripts/sed_inplace_lint.py")
EXPECTED_ARMS = 24

S = "se" + "d"           # the command word, assembled so this file does not contain a hit
I = "-" + "i"
bad = []
ran = 0


def arm(name, ok, detail=""):
    global ran
    ran += 1
    print("%s %s" % ("ok  " if ok else "FAIL", name))
    if not ok:
        bad.append(name)
        if detail:
            print("      " + str(detail).replace("\n", "\n      "))


def repo(files):
    """A temporary git repository holding {path: text}; returns its path."""
    d = tempfile.mkdtemp(prefix="sedlint-")
    for p, t in files.items():
        os.makedirs(os.path.dirname(os.path.join(d, p)) or d, exist_ok=True)
        with open(os.path.join(d, p), "w") as f:
            f.write(t)
    subprocess.run(["git", "-C", d, "init", "-q"], check=True)
    subprocess.run(["git", "-C", d, "add", "-A"], check=True)
    return d


def lint(d, script=LINT):
    p = subprocess.run([sys.executable, "-I", script, d], capture_output=True, text=True)
    return p.returncode, p.stdout + p.stderr


# 1. Every spelling that breaks BSD or GNU is refused, naming file and line.
refused = {
    "plain": '%s %s "s/X/Y/g" "$f"' % (S, I),
    "chained expressions": '%s %s "s/A/B/g; s/C/D/g" "$f"' % (S, I),
    "extended, flag first": "%s -E %s 's/a/b/' f" % (S, I),
    "combined cluster": "%s -n%s 'p' f" % (S, "i"),
    "tab after the flag": "%s\t%s\t's/a/b/' f" % (S, I),
    "BSD-only empty suffix": "%s %s '' 's/a/b/' f" % (S, I),
    "long option": "%s --in-place 's/a/b/' f" % S,
    "end of line": "%s -e 's/a/b/' %s" % (S, I),
    "inside a command substitution": 'x="$(%s %s "s/a/b/" f)"' % (S, I),
}
for label, line in refused.items():
    d = repo({"keep.sh": "echo hi\n", "dir/t.sh": "#!/bin/sh\nset -e\n%s\n" % line})
    rc, out = lint(d)
    arm("refuses (%s) and names dir/t.sh:3" % label, rc == 1 and "dir/t.sh:3:" in out, (rc, out))
    shutil.rmtree(d)

# 2. Forms that run on both platforms are accepted. Same fixtures' shape, opposite verdict.
accepted = [
    '%s "s/X/Y/g" "$f" > "$t" && mv "$t" "$f"' % S,
    '%s %s.bak "s/X/Y/" f && rm -f f.bak' % (S, I),
    "%s --in-place=.bak 's/a/b/' f" % S,
    "%s -n 's/a/b/p' f | grep -i x" % S,       # an -i that belongs to grep, after a pipe
    "echo unsed %s" % I,                        # a word that merely ends in the command name
    "# mentions the flag only in words: dash-i",
]
d = repo({"ok.sh": "\n".join(accepted) + "\n", "ok.py": "x = 1\n"})
rc, out = lint(d)
arm("accepts every portable form (%d lines)" % len(accepted), rc == 0 and "ok: no bare" in out, (rc, out))
shutil.rmtree(d)

# 3. Python files are scanned too.
d = repo({"a.py": "import subprocess\nsubprocess.run('%s %s s/a/b/ f', shell=True)\n" % (S, I)})
rc, out = lint(d)
arm("refuses a hit in a .py file at its line", rc == 1 and "a.py:2:" in out, (rc, out))
shutil.rmtree(d)

# 4. Files that are not .sh or .py are out of scope (workflow YAML runs on Linux).
d = repo({"wf.yaml": "run: %s %s s/a/b/ f\n" % (S, I), "ok.sh": "true\n"})
rc, out = lint(d)
arm("does not scan workflow YAML (scope is a decision, and here it is shown)", rc == 0, (rc, out))
shutil.rmtree(d)

# 5. The marker exempts its own line and no other line, in the same file.
d = repo({"t.py": "a = '%s %s x'  # sed-i-ok: asserts a workflow's text\nb = '%s %s y'\n" % (S, I, S, I)})
rc, out = lint(d)
arm("marker: the marked line passes, the unmarked next line is still refused",
    rc == 1 and "t.py:2:" in out and "t.py:1:" not in out, (rc, out))
shutil.rmtree(d)

# 6. A broken measurement is VOID (2), never a pass (0).
d = tempfile.mkdtemp(prefix="sedlint-")
rc, out = lint(d)
arm("not a git checkout is VOID, not a pass", rc == 2 and "VOID" in out, (rc, out))
shutil.rmtree(d)
d = repo({"README.md": "no scripts here\n"})
rc, out = lint(d)
arm("a tree with no .sh/.py file is VOID, not a pass", rc == 2 and "VOID" in out, (rc, out))
shutil.rmtree(d)

# 7. The real tree: clean, with a scan size that proves it looked, and this suite's own files inside the scan.
rc, out = lint(ROOT)
arm("the real tree is clean (exit 0)", rc == 0 and "ok: no bare" in out, (rc, out))
n = int(out.split("scanned ")[1].split()[0]) if "scanned " in out else 0
arm("... and the scan saw files (a number, not zero)", n >= 20, out)
tracked = subprocess.run(["git", "-C", ROOT, "ls-files"], capture_output=True, text=True).stdout.split("\n")
arm("... including the lint and this test, so neither is hidden by an exclusion",
    ".github/scripts/sed_inplace_lint.py" in tracked and ".github/scripts/sed_inplace_lint_test.py" in tracked, tracked[:5])


# 8. The same real tree, with one violation planted in a copy: the lint that passed it must now refuse it. An
# unmarked line in a .py is refused; the identical line with the marker is not, so the marker does not hide real hits.
def planted(extra_file, text):
    d = tempfile.mkdtemp(prefix="sedlint-real-")
    for f in tracked:
        if f.endswith((".sh", ".py")) and os.path.isfile(os.path.join(ROOT, f)):
            os.makedirs(os.path.dirname(os.path.join(d, f)), exist_ok=True)
            shutil.copy(os.path.join(ROOT, f), os.path.join(d, f))
    with open(os.path.join(d, extra_file), "a") as fh:
        fh.write(text)
    subprocess.run(["git", "-C", d, "init", "-q"], check=True)
    subprocess.run(["git", "-C", d, "add", "-A"], check=True)
    return d


line = '%s %s "s/CHART_VERSION/${version}/g" "$src"' % (S, I)
d = planted(".github/actions/chart-version-guard/ship-cd.sh", "\n" + line + "\n")
rc, out = lint(d)
arm("a copy of the real tree with the ORIGINAL ship-cd.sh line restored is refused, naming the file",
    rc == 1 and "ship-cd.sh:" in out, (rc, out[-400:]))
shutil.rmtree(d)
d = planted(".github/scripts/release_oci_stamp_test.py", "\nx = '%s %s y'\n" % (S, I))
rc, out = lint(d)
arm("a copy with a new UNMARKED hit in a file that carries marked lines is refused",
    rc == 1 and "release_oci_stamp_test.py:" in out, (rc, out[-400:]))
shutil.rmtree(d)
d = planted(".github/scripts/release_oci_stamp_test.py", "\nx = '%s %s y'  # sed-i-ok: planted\n" % (S, I))
rc, out = lint(d)
arm("... and the identical line WITH the marker passes (control: the marker, not the file, is what exempts)",
    rc == 0, (rc, out[-400:]))
shutil.rmtree(d)

# 9. Mutation: the matcher with its must-match half replaced passes the refused fixture. If this arm failed, the
# fixtures above could not tell a working matcher from a broken one.
src = open(LINT).read()
mut = src.replace('OPT = r"(?:-[A-Za-z]*i|--in-place)(?=[ \\t]|$)"', 'OPT = r"(?:-[A-Za-z]*q)(?=[ \\t]|$)"')
arm("mutation applies to the lint source (the replace changed something)", mut != src)
md = repo({"t.sh": '%s %s "s/X/Y/" f\n' % (S, I)})
mutpath = os.path.join(md, "mutated_lint.py")
with open(mutpath, "w") as f:
    f.write(mut)
subprocess.run(["git", "-C", md, "add", "-A"], check=True)   # tracked, or the lint's own-file check makes it VOID
rc, out = lint(md, mutpath)
arm("mutation: a lint with a broken matcher exits 0 on a refused fixture (so the fixtures discriminate)",
    rc == 0 and "ok: no bare" in out, (rc, out))
rc, out = lint(md)
arm("... and the unmutated lint refuses that same fixture (control, same directory)", rc == 1 and "t.sh:1:" in out, (rc, out))
shutil.rmtree(md)

print("arms: %d of %d" % (ran, EXPECTED_ARMS))
if ran != EXPECTED_ARMS:
    print("UNREADABLE SUITE: it ran %d arms but declares %d. An arm was skipped or added, so a pass or a failure here "
          "says nothing about the arms that did not run." % (ran, EXPECTED_ARMS))
    sys.exit(2)
if bad:
    print("FAIL: %d arm(s): %s" % (len(bad), bad))
    sys.exit(1)
print("PASS")
