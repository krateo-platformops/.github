#!/usr/bin/env python3
"""Every internal call of a reusable workflow names the newest commit on main that touched that workflow.

    python3 .github/scripts/internal_pin_currency.py [repo-root]

internal_pins.py proves a pin's FORM (40-hex, dated, on this history); it cannot prove its CURRENCY. Delivering a
change to a leaf (a workflow another workflow here calls) takes four beats: merge the leaf, bump the pin that calls
it to the merge commit, cut a tag, callers bump. Tag 3.10.0 shipped with beat two skipped: release-oci.yaml still
called chart-images.yaml at the commit before the one that changed it, so none of the new behaviour ran anywhere.

For each `uses: krateo-platformops/.github/.github/workflows/<leaf>@<sha>` in this repository's workflow files, the
newest commit on main touching .github/workflows/<leaf> is asked of the GitHub API
(GET /repos/{owner}/{repo}/commits?path=<file>&sha=main&per_page=1), never of a local clone (a shallow clone has
the wrong history), and <sha> must equal it.

Exit codes, kept apart on purpose:
  0  every pin is current;
  1  STALE: a pin is well formed and is not the newest commit (names the leaf, the pinned and the expected SHA);
  2  UNCHECKABLE: a pin is malformed, the API failed or returned an empty list, or no pin was found. "Could not
     check" is never "current", and it is never reported as "stale" either: different cause, different fix.
Both 1 and 2 beat 0 when a repository has a mix.

WHERE IT MAY RUN, and why it must not be a pull-request check. On a PR that changes a leaf, the pin cannot yet name
the merge commit, because that commit does not exist until the PR merges. A required currency check there makes
every leaf change unmergeable (pin before merge is impossible, merge before pin is blocked). So the gate runs on
push to main (main itself is stale after a leaf merge until the bump lands) and on a pushed tag, and when it is
run with GITHUB_EVENT_NAME=pull_request it says NOT CHECKED and exits 0, deliberately and loudly, so a later
change that wires it into a PR trigger cannot make leaf changes unmergeable.
"""
import json
import os
import re
import sys
import urllib.error
import urllib.request

OWNER_REPO = "krateo-platformops/.github"
BRANCH = "main"
WORKFLOWS = ".github/workflows/"
USES = re.compile(r"""^\s*(?:-\s+)?uses:\s*(['"]?)([^'"\s#]+)\1\s*(?:#\s*(.*?))?\s*$""")
LEAF = re.compile(r"^" + re.escape(OWNER_REPO) + r"/\.github/workflows/([^@/\s]+\.ya?ml)(?:@(.*))?$", re.I)
SHA = re.compile(r"^[0-9a-f]{40}$")

STALE, UNCHECKABLE = "STALE", "UNCHECKABLE"


def pins(lines):
    """(line number, leaf file name, ref or None) for every internal reusable-workflow `uses:`."""
    out = []
    for n, line in enumerate(lines, 1):
        if line.lstrip().startswith("#"):
            continue
        m = USES.match(line)
        if not m:
            continue
        leaf = LEAF.match(m.group(2))
        if leaf:
            out.append((n, leaf.group(1), leaf.group(2)))
    return out


def check(found, newest):
    """found: [(where, leaf, ref)]; newest(leaf) -> sha or raises LookupError. Returns [(STALE|UNCHECKABLE, message)]."""
    out, cache = [], {}
    for where, leaf, ref in found:
        if not ref or not SHA.match(ref):
            out.append((UNCHECKABLE, "%s: %s is pinned at %r, not a 40-hex commit, so its currency cannot be checked "
                        "(internal_pins.py reports the form)" % (where, leaf, ref or "")))
            continue
        if leaf not in cache:
            try:
                cache[leaf] = newest(leaf)
            except LookupError as e:
                cache[leaf] = e
        expected = cache[leaf]
        if isinstance(expected, LookupError):
            out.append((UNCHECKABLE, "%s: could not find the newest commit touching %s: %s" % (where, leaf, expected)))
        elif expected != ref:
            out.append((STALE, "%s: %s is pinned at %s but the newest commit on %s touching it is %s: bump the pin "
                        "to it" % (where, leaf, ref, BRANCH, expected)))
    return out


def api_newest(token):
    def f(leaf):
        url = "https://api.github.com/repos/%s/commits?path=%s&sha=%s&per_page=1" % (OWNER_REPO, WORKFLOWS + leaf, BRANCH)
        req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json", "User-Agent": "internal-pin-currency"})
        if token:
            req.add_header("Authorization", "Bearer " + token)
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                body = json.load(r)
        except (urllib.error.URLError, OSError, ValueError) as e:
            raise LookupError("GET %s failed: %s" % (url, e))
        return parse_commits(body, leaf)
    return f


def parse_commits(body, leaf):
    """The newest commit's SHA from a commits-list response; an empty or odd response is an error, never 'current'."""
    if not isinstance(body, list):
        raise LookupError("the API answered with %s, not a list of commits" % type(body).__name__)
    if not body:
        raise LookupError("the API returned an empty commit list for %s on %s (no history: the path is wrong or the "
                          "file is new), so there is nothing to compare with" % (WORKFLOWS + leaf, BRANCH))
    sha = body[0].get("sha") if isinstance(body[0], dict) else None
    if not isinstance(sha, str) or not SHA.match(sha):
        raise LookupError("the first commit has no 40-hex sha: %r" % (sha,))
    return sha


def scan(root):
    found, files = [], []
    wf = os.path.join(root, ".github", "workflows")
    if os.path.isdir(wf):
        files = sorted(os.path.join(wf, f) for f in os.listdir(wf) if f.endswith((".yaml", ".yml")))
    for f in files:
        rel = os.path.relpath(f, root)
        for n, leaf, ref in pins(open(f, encoding="utf-8").read().split("\n")):
            found.append(("%s:%d" % (rel, n), leaf, ref))
    return found, len(files)


def run(root, newest, event=""):
    if event in ("pull_request", "pull_request_target"):
        print("NOT CHECKED: on a pull request the pin cannot name a commit that does not exist until the PR merges; "
              "this gate runs on push to main and on tags (see the header). This is a deliberate skip, not a pass.")
        return 0
    found, nfiles = scan(root)
    if not found:
        print("UNCHECKABLE: no internal reusable-workflow `uses:` found in %d file(s) under %s, so nothing was "
              "checked" % (nfiles, root))
        return 2
    problems = check(found, newest)
    for kind, msg in problems:
        print("::error::%s: %s" % (kind, msg))
    kinds = {k for k, _ in problems}
    print("%d internal pin(s) in %d file(s): %d stale, %d uncheckable" % (
        len(found), nfiles, sum(1 for k, _ in problems if k == STALE), sum(1 for k, _ in problems if k == UNCHECKABLE)))
    return 2 if UNCHECKABLE in kinds else 1 if STALE in kinds else 0


if __name__ == "__main__":
    sys.exit(run(os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else "."),
                 api_newest(os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")),
                 os.environ.get("GITHUB_EVENT_NAME", "")))
