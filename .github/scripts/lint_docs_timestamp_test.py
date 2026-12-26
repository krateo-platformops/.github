#!/usr/bin/env python3
"""The timestamp-freshness rule in lint-docs.yaml, run as written on throwaway git repositories.

    python3 .github/scripts/lint_docs_timestamp_test.py [repo-root]

The inline checker is read out of lint-docs.yaml and executed, as a caller's job runs it, in git repositories built
from docs-template/ with commits at chosen dates and time zones. A top-level docs file warns only when its OWN last
commit falls on a later calendar date than its `timestamp` (the stamp's date as written, the commit's date in its
committer's zone). A release tag does not re-arm it. An unreadable timestamp is an error only in a tagged repository,
as before. Then mutants of the checker, each of which must make at least one arm fail.
Exits 2 when the checker or git cannot be read, a mutant's text is not found exactly once, or the arm count is wrong:
a broken instrument is not a failed check.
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
if len(found) != 1 or not shutil.which("git") or not os.path.isfile(os.path.join(TEMPLATE, "docs", "usage.md")):
    print("FAILED MEASUREMENT: lint-docs.yaml does not hold exactly one PYEOF block, git is missing, or docs-template/ is")
    sys.exit(2)
SCRIPT = textwrap.dedent(found[0])
EXPECTED_ARMS = 13
STAMP = "timestamp: 2026-08-06T00:00:00Z"   # every docs-template file carries this stamp
BASE = "2026-08-06T10:00:00+00:00"          # same calendar day as the stamp, ten hours later
U = "docs/usage.md"


class Repo:
    def __init__(self, w, git=True):
        self.t = os.path.join(w, "repo")
        shutil.copytree(TEMPLATE, self.t)
        self.env = dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1", GIT_CEILING_DIRECTORIES=w,
                        GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid", GIT_COMMITTER_NAME="t",
                        GIT_COMMITTER_EMAIL="t@example.invalid", DOCS_DIR="docs")
        if git:
            self.git("init", "-q", "-b", "main")
            self.commit(BASE)

    def git(self, *a, date=None):
        env = dict(self.env, **({"GIT_AUTHOR_DATE": date, "GIT_COMMITTER_DATE": date} if date else {}))
        subprocess.run(["git", "-C", self.t, *a], env=env, check=True, capture_output=True, text=True)

    def edit(self, path, append="", stamp=None):
        p = os.path.join(self.t, path)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        body = open(p).read() if os.path.exists(p) else ""
        if stamp is not None:
            body = body.replace(STAMP, "timestamp: " + stamp)
        open(p, "w").write(body + append)

    def commit(self, date, msg="change"):
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", msg, date=date)

    def lint(self, script):
        p = subprocess.run([sys.executable, "-"], input=script, cwd=self.t, env=self.env, capture_output=True, text=True)
        out = p.stdout + p.stderr
        return p.returncode, re.findall(r"^::error::(.*)$", out, re.M), re.findall(r"^::warning::(.*)$", out, re.M), out


def stale(warns):
    return [w for w in warns if "older than this file's last commit" in w]


ARMS = []


def arm(name):
    def deco(fn):
        ARMS.append((name, fn))
        return fn
    return deco


def fresh(fn):
    def run(script):
        with tempfile.TemporaryDirectory() as w:
            return fn(script, w)
    return run


@arm("every file committed on its stamp's day, hours after a bare-date stamp: no warning")
@fresh
def a_same_day(s, w):
    rc, err, warns, _ = Repo(w).lint(s)
    return rc == 0 and not err and not stale(warns)


@arm("a file edited on a later day warns, naming the file and the commit's date")
@fresh
def a_later(s, w):
    r = Repo(w)
    r.edit(U, "\nmore\n")
    r.commit("2026-08-07T09:00:00+00:00")
    rc, err, warns, _ = r.lint(s)
    st = stale(warns)
    return rc == 0 and not err and len(st) == 1 and st[0].startswith(U + ":") and "(2026-08-07)" in st[0]


@arm("the same edit with the stamp moved to that day: no warning")
@fresh
def a_restamped(s, w):
    r = Repo(w)
    r.edit(U, "\nmore\n", stamp="2026-08-07T00:00:00Z")
    r.commit("2026-08-07T09:00:00+00:00")
    rc, err, warns, _ = r.lint(s)
    return rc == 0 and not stale(warns)


@arm("a later release tag on a commit that touches no doc re-arms nothing")
@fresh
def a_tag(s, w):
    r = Repo(w)
    r.edit("README.md", "\nnews\n")
    r.commit("2026-12-01T09:00:00+00:00")
    r.git("tag", "1.0.0")
    rc, err, warns, _ = r.lint(s)
    return rc == 0 and not err and not stale(warns)


@arm("a commit late in the evening west of UTC counts on its committer's date (no warning)")
@fresh
def a_west(s, w):
    r = Repo(w)
    r.edit(U, "\nmore\n")
    r.commit("2026-08-06T22:00:00-05:00")   # 2026-08-07 03:00 UTC
    rc, err, warns, _ = r.lint(s)
    return rc == 0 and not stale(warns)


@arm("a commit just after midnight east of UTC counts on its committer's date (warns)")
@fresh
def a_east(s, w):
    r = Repo(w)
    r.edit(U, "\nmore\n")
    r.commit("2026-08-07T00:30:00+02:00")   # 2026-08-06 22:30 UTC
    rc, err, warns, _ = r.lint(s)
    return len(stale(warns)) == 1


@arm("a stamp later than the last commit: no warning")
@fresh
def a_newer_stamp(s, w):
    r = Repo(w)
    r.edit(U, "", stamp="2026-08-20T00:00:00Z")
    r.commit("2026-08-07T09:00:00+00:00")
    r.edit("README.md", "\nx\n")
    r.commit("2026-08-25T09:00:00+00:00")
    rc, err, warns, _ = r.lint(s)
    return rc == 0 and not stale(warns)


@arm("each file is judged by its own history: one edited file warns, its untouched neighbours do not")
@fresh
def a_per_file(s, w):
    r = Repo(w)
    r.edit("docs/api.md", "\nmore\n")
    r.commit("2026-09-01T09:00:00+00:00")
    rc, err, warns, _ = r.lint(s)
    st = stale(warns)
    return len(st) == 1 and st[0].startswith("docs/api.md:")


@arm("a docs file in a subdirectory is outside the rule, as before")
@fresh
def a_subdir(s, w):
    r = Repo(w)
    r.edit("docs/crds/thing.md", "---\ntype: CRD\ntitle: t\ndescription: d\n" + STAMP + "\n---\n\n# Thing\n")
    r.commit("2026-09-01T09:00:00+00:00")
    rc, err, warns, _ = r.lint(s)
    return rc == 0 and not err and not stale(warns)


@arm("an unreadable timestamp in a tagged repository is an error, as before")
@fresh
def a_bad_tagged(s, w):
    r = Repo(w)
    r.edit(U, "", stamp="last tuesday")
    r.commit("2026-08-07T09:00:00+00:00")
    r.git("tag", "1.0.0")
    rc, err, warns, _ = r.lint(s)
    return rc == 1 and err == ["%s: timestamp not ISO 8601" % U]


@arm("an unreadable timestamp in an untagged repository is a warning, as it was never an error there")
@fresh
def a_bad_untagged(s, w):
    r = Repo(w)
    r.edit(U, "", stamp="last tuesday")
    r.commit("2026-08-07T09:00:00+00:00")
    rc, err, warns, _ = r.lint(s)
    return rc == 0 and not err and "%s: timestamp not ISO 8601" % U in warns


@arm("without git history the rule says it compared nothing, and does not fail")
@fresh
def a_no_git(s, w):
    rc, err, warns, _ = Repo(w, git=False).lint(s)
    return rc == 0 and not err and any("no git history" in x for x in warns) and not stale(warns)


@arm("a full timestamp with an offset is read by the date written in it")
@fresh
def a_offset_stamp(s, w):
    r = Repo(w)
    r.edit(U, "\nmore\n", stamp="2026-08-07T01:00:00+02:00")   # 2026-08-06 23:00 UTC, written as the 7th
    r.commit("2026-08-07T09:00:00+00:00")
    rc, err, warns, _ = r.lint(s)
    return rc == 0 and not stale(warns)


# (name, [(text in the checker, replacement), ...]): each must make at least one arm fail.
MUTANTS = [
    ("a commit on the stamp's own day warns", [("day > stamp_day", "day >= stamp_day")]),
    ("the time of day is compared, not the date",
     [('.fromisoformat(ts.replace("Z","+00:00")).date()', '.fromisoformat(ts.replace("Z","+00:00"))'),
      ("datetime.datetime.fromisoformat(iso).date() if iso", "datetime.datetime.fromisoformat(iso) if iso")]),
    ("the commit's date is taken in UTC",
     [("datetime.datetime.fromisoformat(iso).date() if iso",
       "datetime.datetime.fromisoformat(iso).astimezone(datetime.timezone.utc).date() if iso")]),
    ("the repository's last commit is used, not the file's", [('"--", str(path)', '"HEAD"')]),
    ("the rule reaches docs subdirectories", [("if has_git and f.parent == DOCS else None", "if has_git else None")]),
    ("an unreadable timestamp is an error everywhere", [("(errors if tagged else warns).append", "errors.append")]),
    ("the latest tag's date is compared again, as before",
     [("day = last_commit_day(f) if",
       'day = (datetime.datetime.fromisoformat(git("log", "-1", "--format=%cI", git("describe", "--tags", "--abbrev=0"))).date()'
       ' if tagged else last_commit_day(f)) if')]),
]


def run_all(script):
    return {name: bool(fn(script)) for name, fn in ARMS}


def main():
    if len(ARMS) != EXPECTED_ARMS:
        print("FAILED MEASUREMENT: %d arms, expected %d" % (len(ARMS), EXPECTED_ARMS))
        return 2
    real = run_all(SCRIPT)
    bad = 0
    for name, ok in real.items():
        print("%s  %s" % ("ok  " if ok else "FAIL", name))
        bad += not ok
    for name, subs in MUTANTS:
        mutated = SCRIPT
        for old, new in subs:
            if mutated.count(old) != 1:
                print("FAILED MEASUREMENT: mutant %r: %r occurs %d times in the checker" % (name, old, mutated.count(old)))
                return 2
            mutated = mutated.replace(old, new)
        res = run_all(mutated)
        killed = [a for a, ok in res.items() if not ok]
        print("%s  mutant: %s%s" % ("ok  " if killed else "FAIL", name,
                                    " (caught by: %s)" % killed[0] if killed else " SURVIVED"))
        bad += not killed
    print("lint-docs timestamp freshness: %d arm(s), %d mutant(s), %d failure(s)" % (len(ARMS), len(MUTANTS), bad))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
