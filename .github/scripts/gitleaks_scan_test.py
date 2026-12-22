#!/usr/bin/env python3
"""The history the shared gitleaks step scans, run as written on throwaway repositories with the real gitleaks.

    python3 .github/scripts/gitleaks_scan_test.py [repo-root]

The `scan` block of security.yml is read out and executed with bash, git and gitleaks against repositories built
here, one per arm. The planted value is generated at run time, so this file contains no secret-shaped string.
Then mutants, each of which must make at least one arm fail.
Exits 2 when the block or gitleaks cannot be read, or the arm count is wrong: a broken instrument is not a failed check.
"""
import json
import os
import random
import re
import shutil
import string
import subprocess
import sys
import tempfile
import textwrap
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else ".")
TEXT = open(os.path.join(ROOT, ".github", "workflows", "security.yml")).read()
m = re.findall(r"\n[ \t]*# BEGIN scan\n(.*?)\n[ \t]*# END scan\n", TEXT, re.S)
GITLEAKS = shutil.which(os.environ.get("GITLEAKS", "gitleaks"))
if len(m) != 1 or not GITLEAKS:
    print("FAILED MEASUREMENT: the scan block is not marked exactly once, or gitleaks is not installed")
    sys.exit(2)
BLOCK = textwrap.dedent(m[0])
EXPECTED_ARMS = 10
# A GitHub-token-shaped value, assembled here so the source never matches a rule.
SECRET = "gh" + "p_" + "".join(random.choice(string.ascii_letters + string.digits) for _ in range(36))
ENV = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid", GIT_COMMITTER_NAME="t",
           GIT_COMMITTER_EMAIL="t@example.invalid", GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1")


def git(w, *a):
    return subprocess.run(["git", "-C", w, *a], env=ENV, check=True, capture_output=True, text=True).stdout.strip()


def commit(w, name, body):
    open(os.path.join(w, name), "w").write(body)
    git(w, "add", "-A")
    git(w, "commit", "-q", "-m", "change " + name)
    return git(w, "rev-parse", "HEAD")


def repo(w):
    """main: one clean commit. Returns its sha."""
    git(w, "init", "-q", "-b", "main")
    return commit(w, "README", "clean\n")


def scan(block, w, event, base="", head="", mq=False):
    tmp = os.path.join(w, ".t")
    os.makedirs(tmp, exist_ok=True)
    cfg, rep = os.path.join(tmp, "cfg.toml"), os.path.join(tmp, "report.json")
    open(cfg, "w").write("[extend]\nuseDefault = true\n")
    b = block.replace("./gitleaks", GITLEAKS).replace("/tmp/krateo-gitleaks.toml", cfg).replace("/tmp/gitleaks.json", rep)
    env = dict(ENV, EVENT=event, PR_BASE="" if mq else base, PR_HEAD="" if mq else head,
               MQ_BASE=base if mq else "", MQ_HEAD=head if mq else "")
    p = subprocess.run(["bash", "-e", "-c", b + '\necho "RC=$rc"'], cwd=w, env=env, capture_output=True, text=True)
    found = os.path.exists(rep) and os.path.getsize(rep) > 0 and len(json.load(open(rep))) > 0
    return {"rc": p.returncode, "out": p.stdout + p.stderr, "found": found,
            "gl_rc": int(re.search(r"RC=(\d+)", p.stdout).group(1)) if "RC=" in p.stdout else None}


def caught(r):      # gitleaks ran and reported the planted value
    return r["rc"] == 0 and r["gl_rc"] == 1 and r["found"] and SECRET not in r["out"]


def clean(r):       # gitleaks ran over a non-empty range and found nothing
    return r["rc"] == 0 and r["gl_rc"] == 0 and not r["found"] and "commit(s)" in r["out"]


def arm(fn):
    def run(block):
        with tempfile.TemporaryDirectory() as w:
            return fn(block, w)
    return run


@arm
def pr_own(b, w):
    base = repo(w)
    git(w, "checkout", "-q", "-b", "pr")
    head = commit(w, "app.env", "TOKEN=" + SECRET + "\n")
    return caught(scan(b, w, "pull_request", base, head))


@arm
def pr_other_branch(b, w):  # the defect: a value only on an unrelated branch failed every PR
    base = repo(w)
    git(w, "checkout", "-q", "-b", "feat/other")
    commit(w, "app.env", "TOKEN=" + SECRET + "\n")
    git(w, "checkout", "-q", "-b", "pr", base)
    head = commit(w, "app.txt", "clean change\n")
    return clean(scan(b, w, "pull_request", base, head))


@arm
def pr_added_removed(b, w):  # history, not only the end state
    base = repo(w)
    git(w, "checkout", "-q", "-b", "pr")
    commit(w, "app.env", "TOKEN=" + SECRET + "\n")
    head = commit(w, "app.env", "TOKEN=from-the-environment\n")
    return caught(scan(b, w, "pull_request", base, head))


@arm
def pr_fork(b, w):  # a fork's head is on no branch here: only the merge commit checkout made reaches it
    base = repo(w)
    git(w, "checkout", "-q", "-b", "fork")
    head = commit(w, "app.env", "TOKEN=" + SECRET + "\n")
    git(w, "checkout", "-q", "main")
    git(w, "commit", "-q", "--allow-empty", "-m", "main moves on")
    git(w, "merge", "-q", "--no-ff", "-m", "refs/pull/1/merge", "fork")
    git(w, "checkout", "-q", "--detach")
    git(w, "branch", "-q", "-D", "fork")
    return caught(scan(b, w, "pull_request", base, head))


@arm
def push_main_history(b, w):  # main is scanned in full: a value fixed forward is still found
    repo(w)
    commit(w, "app.env", "TOKEN=" + SECRET + "\n")
    commit(w, "app.env", "TOKEN=from-the-environment\n")
    return caught(scan(b, w, "push"))


@arm
def push_other_branch(b, w):  # krateo-keycloak-theme 2026-12-22: main went red on another branch's commit
    base = repo(w)
    git(w, "checkout", "-q", "-b", "feat/other")
    commit(w, "app.env", "TOKEN=" + SECRET + "\n")
    git(w, "checkout", "-q", "main")
    commit(w, "app.txt", "clean change\n")
    return clean(scan(b, w, "push"))


@arm
def merge_group(b, w):  # a group is held to its own commits: found in them, not in main's older history
    repo(w)
    commit(w, "old.env", "TOKEN=" + SECRET + "\n")
    base = commit(w, "old.env", "TOKEN=from-the-environment\n")
    git(w, "checkout", "-q", "-b", "gh-readonly-queue/main/pr-1")
    clean_head = commit(w, "app.txt", "clean change\n")
    git(w, "checkout", "-q", "-b", "gh-readonly-queue/main/pr-2")
    dirty_head = commit(w, "app.env", "TOKEN=" + SECRET[::-1] + "\n")
    return (clean(scan(b, w, "merge_group", base, clean_head, mq=True))
            and caught(scan(b, w, "merge_group", base, dirty_head, mq=True)))


@arm
def missing_sha(b, w):  # never a silent fall-back
    base = repo(w)
    r = scan(b, w, "pull_request", base, "0" * 40)
    return r["rc"] == 1 and r["gl_rc"] is None and "failed MEASUREMENT" in r["out"]


@arm
def not_a_sha(b, w):  # a name that git resolves is still not the event's commit; only a 40-hex sha forms the range
    base = repo(w)
    r = scan(b, w, "pull_request", base, "HEAD")
    return r["rc"] == 1 and r["gl_rc"] is None and "failed MEASUREMENT" in r["out"]


@arm
def zero_commits(b, w):  # an empty range is said, not passed off as a clean scan
    base = repo(w)
    r = scan(b, w, "pull_request", base, base)
    return r["rc"] == 0 and "scans 0 commits" in r["out"]


ARMS = {"pr own": pr_own, "pr other branch": pr_other_branch, "pr added+removed": pr_added_removed, "pr fork": pr_fork,
        "push main history": push_main_history, "push other branch": push_other_branch, "merge group": merge_group,
        "missing sha": missing_sha, "not a sha": not_a_sha, "zero commits": zero_commits}
MUTANTS = [
    ("every branch is scanned again", '--log-opts="--full-history $RANGE"', '--log-opts="--full-history --all"'),
    ("a PR scans only its last commit", 'RANGE="$BASE..$HEAD_SHA"', 'RANGE="$HEAD_SHA^!"'),
    ("a push scans only its last commit", 'RANGE="HEAD"', 'RANGE="HEAD^!"'),
    ("a missing sha is not detected", '! git cat-file -e "$s^{commit}" 2>/dev/null', "false"),
    ("any string passes as a sha", '! [[ "$s" =~ ^[0-9a-f]{40}$ ]]', "false"),
    ("merge-queue events scan everything", "merge_group) BASE=", "merge_groupX) BASE="),
]

with ThreadPoolExecutor(4) as ex:
    res = dict(zip(ARMS, ex.map(lambda n: ARMS[n](BLOCK), ARMS)))
    for n, good in res.items():
        print("arm %-18s %s" % (n, "ok" if good else "FAIL"))
    print("arms: %d of %d" % (len(res), EXPECTED_ARMS))
    if len(res) != EXPECTED_ARMS or any(BLOCK.count(o) != 1 for _n, o, _w in MUTANTS):
        print("UNREADABLE SUITE: wrong arm count, or a mutant no longer matches the block")
        sys.exit(2)

    def killed(mu):
        mb = BLOCK.replace(mu[1], mu[2])
        return [n for n in ARMS if not ARMS[n](mb)]
    kills = list(ex.map(killed, MUTANTS))
for mu, k in zip(MUTANTS, kills):
    print("mutant %-38s %s" % (mu[0], ("CAUGHT by " + ", ".join(k)) if k else "SURVIVED"))
sys.exit(0 if all(res.values()) and all(kills) else 1)
