#!/usr/bin/env python3
"""release-notes.yaml: private repositories don't post to a public feed.

    python3 -I .github/scripts/release_notes_feed_visibility_test.py [repo-root]

The `feed` block of the "Send to the cross-org feed" step is read out of the workflow and run as written, with
`gh` stubbed: the stub answers `gh api repos/<x> --jq .visibility` with the visibility the arm gives that
repository, records which token asked, and records every dispatch. So the arms measure the workflow's own
block, not a re-implementation of it.

Arms (repository visibility -> feed visibility):
    1  private  -> public    no dispatch, exit 0, a ::notice:: and a step-summary line saying why
    2  private  -> private   dispatched (krateo-agentiko's case: must keep working)
    3  public   -> public    dispatched
    4  public   -> private   dispatched
    5  internal -> public    no dispatch, exit 0
    6  private  -> internal  no dispatch, exit 0 (an internal feed is readable by the whole enterprise)
    7  internal -> private   dispatched
    8  repository visibility unreadable (gh fails, prints nothing)            no dispatch, exit 0, says "could not be read"
    9  feed visibility unreadable (gh fails, prints an error body on stdout)  no dispatch, exit 0, says "could not be read"
    10 tokens: the repository is read with the run's own token, the feed with the feed token
    11 feed_repo override: the overriding feed's visibility is the one read

Mutants, each of which must make the named arm fail: the guard removed (1), private->public added to the allowed
list (1), the repository read with the feed token (10), the refusal exiting 1 (1), any unreadable value allowed (8),
and the override ignored when reading (11).

Exits 2 when the workflow or the block cannot be read, or when the suite ran a different number of arms than it
declares: a broken instrument must not look like a pass or a finding.
"""
import os
import re
import subprocess
import sys
import tempfile
import textwrap

ROOT = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else ".")
WF = os.path.join(ROOT, ".github", "workflows", "release-notes.yaml")
EXPECTED_ARMS = 11


def measurement_failed(msg):
    print("MEASUREMENT FAILED: " + msg)
    sys.exit(2)


try:
    TEXT = open(WF, encoding="utf-8").read()
except OSError as err:
    measurement_failed("cannot read %s: %s" % (WF, err))
_m = re.findall(r"\n[ \t]*# BEGIN feed\b.*?\n(.*?)\n[ \t]*# END feed\b", TEXT, re.S)
if len(_m) != 1:
    measurement_failed("the 'feed' block is marked %d times in %s, not once" % (len(_m), WF))
BLOCK = textwrap.dedent(_m[0])

GH_STUB = r"""#!/bin/bash
# api repos/<x> --jq .visibility  -> the visibility the arm gave <x>; "FAIL" prints nothing and exits 1,
# "FAILBODY" prints an error body on stdout and exits 1. api repos/<x>/dispatches -> recorded.
if [ "$1" = api ] && [[ "$2" == */dispatches ]]; then echo "dispatch $2" >> "$STUB_LOG"; exit 0; fi
if [ "$1" = api ] && [ "$3" = --jq ]; then
  repo=${2#repos/}; echo "read $repo token=$GH_TOKEN" >> "$STUB_LOG"
  key=VIS_$(echo "$repo" | tr '/.-' '___'); v=${!key:-FAIL}
  case "$v" in
    FAIL) echo "HTTP 404: Not Found" >&2; exit 1 ;;
    FAILBODY) echo '{"message":"Not Found","status":"404"}'; echo "gh: Not Found (HTTP 404)" >&2; exit 1 ;;
    *) echo "$v"; exit 0 ;;
  esac
fi
echo "unexpected gh $*" >> "$STUB_LOG"; exit 3
"""


def run(block, src, feed, feed_in="", feed_repo="org/release-feed"):
    with tempfile.TemporaryDirectory() as work:
        os.makedirs(os.path.join(work, "bin"))
        os.makedirs(os.path.join(work, ".release-notes"))
        open(os.path.join(work, ".release-notes", "notes.md"), "w").write("### Added\n\n- a thing\n")
        gh = os.path.join(work, "bin", "gh")
        open(gh, "w").write(GH_STUB)
        os.chmod(gh, 0o755)
        log, summary = os.path.join(work, "stub.log"), os.path.join(work, "summary.md")
        open(log, "w").close()
        env = {
            "PATH": os.path.join(work, "bin") + os.pathsep + os.environ.get("PATH", "/usr/bin:/bin"),
            "STUB_LOG": log, "GITHUB_STEP_SUMMARY": summary, "RUNNER_TEMP": work,
            "GITHUB_REPOSITORY_OWNER": "org", "REPO": "org/app", "TAG": "1.2.3", "FEED_IN": feed_in,
            "GH_TOKEN": "feed-token", "OWN_TOKEN": "own-token",
            "VIS_org_app": src, "VIS_" + re.sub(r"[/.-]", "_", feed_repo): feed,
        }
        p = subprocess.run(["bash", "-c", "set -euo pipefail\n" + block], cwd=work, env=env, capture_output=True,
                           text=True, timeout=60)
        out = p.stdout + p.stderr
        summ = open(summary).read() if os.path.exists(summary) else ""
        return p.returncode, out, open(log).read(), summ


def arms(block):
    """Run every arm against `block`; return the list of (arm, failure) for arms that fail."""
    bad, ran = [], 0

    def expect(arm, ok, why):
        nonlocal ran
        ran += 1
        if not ok:
            bad.append((arm, why))

    def refused(arm, src, feed, words, **kw):
        rc, out, log, summ = run(block, src, feed, **kw)
        expect(arm, rc == 0 and "dispatch" not in log and "::notice" in out and words in out and words in summ,
               "rc=%d dispatched=%s notice=%s summary=%r out=%r" % (rc, "dispatch" in log, "::notice" in out,
                                                                   summ[:120], out[-200:]))

    def sent(arm, src, feed, **kw):
        rc, out, log, summ = run(block, src, feed, **kw)
        expect(arm, rc == 0 and "dispatch repos/org/release-feed/dispatches" in log and "not used" not in out,
               "rc=%d log=%r out=%r" % (rc, log, out[-200:]))

    refused("1 private->public", "private", "public", "private repositories don't post to a public feed")
    sent("2 private->private", "private", "private")
    sent("3 public->public", "public", "public")
    sent("4 public->private", "public", "private")
    refused("5 internal->public", "internal", "public", "private repositories don't post to a public feed")
    refused("6 private->internal", "private", "internal", "private repositories don't post to an internal feed")
    sent("7 internal->private", "internal", "private")
    refused("8 repository unreadable", "FAIL", "public", "the visibility of org/app could not be read")
    refused("9 feed unreadable, error body", "private", "FAILBODY", "the visibility of org/release-feed could not be read")
    _, _, log, _ = run(block, "public", "public")
    expect("10 tokens", "read org/app token=own-token" in log and "read org/release-feed token=feed-token" in log,
           "reads: %r" % log)
    rc, out, log, _ = run(block, "private", "private", feed_in="org/other-feed", feed_repo="org/other-feed")
    expect("11 override", rc == 0 and "read org/other-feed" in log and "dispatch repos/org/other-feed/dispatches" in log
           and "read org/release-feed" not in log, "rc=%d log=%r" % (rc, log))
    return bad, ran


def mutate(old, new):
    if BLOCK.count(old) != 1:
        measurement_failed("mutant anchor not found exactly once: %r" % old)
    return BLOCK.replace(old, new)


MUTANTS = [
    ("guard removed", mutate('case "$SRC_VIS/$FEED_VIS" in', 'case "public/public" in'), "1 private->public"),
    ("private->public allowed", mutate("| private/private |", "| private/private | private/public |"),
     "1 private->public"),
    ("repository read with the feed token", mutate('SRC_VIS=$(GH_TOKEN="$OWN_TOKEN" gh api', 'SRC_VIS=$(gh api'),
     "10 tokens"),
    ("refusal exits 1", mutate("exit 0\n", "exit 1\n"), "1 private->public"),
    ("unreadable allowed", mutate("| internal/internal)", "| internal/internal | /public)"), "8 repository unreadable"),
    ("override ignored when reading", mutate('FEED_VIS=$(gh api "repos/$FEED"',
                                             'FEED_VIS=$(gh api "repos/$GITHUB_REPOSITORY_OWNER/release-feed"'),
     "11 override"),
]


def main():
    bad, ran = arms(BLOCK)
    print("arms: %d of %d" % (ran, EXPECTED_ARMS))
    if ran != EXPECTED_ARMS:
        measurement_failed("the suite ran %d arms but declares %d" % (ran, EXPECTED_ARMS))
    for arm, why in bad:
        print("FAIL arm %s: %s" % (arm, why))
    survived = []
    for name, block, arm in MUTANTS:
        mbad, _ = arms(block)
        if arm not in [a for a, _ in mbad]:
            survived.append("%s (arm %s still passes)" % (name, arm))
    for s in survived:
        print("MUTANT SURVIVED: " + s)
    print("mutants: %d, survived %d" % (len(MUTANTS), len(survived)))
    if bad or survived:
        return 1
    print("OK: private repositories don't post to a public feed; %d arms, %d mutants killed" % (ran, len(MUTANTS)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
