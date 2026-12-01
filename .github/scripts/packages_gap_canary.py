#!/usr/bin/env python3
"""Packages-gap canary: has GitHub closed the gap that keeps a classic PAT alive here?

GitHub Packages accepts only classic personal access tokens; a GitHub App installation token cannot reach it.
GitHub documents this as a gap that is "not permanent". This script re-asks the question daily.

Two ARMS (REST listing, registry pull), each probed with two credentials:
  SUBJECT  the krateo-pin-ci App token      (expected: REFUSED)
  CONTROL  the classic PAT                  (expected: SUCCEEDS)

Per-arm state, then overall verdict (pure functions, see --self-test):
  arm "open"    control OK, subject REFUSED, and the App token is proven alive (REST arm: /orgs/{org}/repos 200)
  arm "closed"  control OK and subject got content
  arm "void"    anything else: control failed, a credential was missing/unreachable, 5xx/429/network error,
                a 200 with an empty list, or the App token's own sanity probe failed
  overall       GAP CLOSED if any arm is closed; else VOID if any arm is void; else GAP OPEN.

A refusal only counts as "open" when the control succeeded in the same run: a reassuring answer and a
broken-instrument answer must not be the same string. Credentials are read from the environment, handed to
curl-less urllib headers or helm's stdin, and never printed; captured output is scrubbed of their values.

Exit: 0 gap open, 1 GAP CLOSED, 2 VOID (question not asked), 3 usage. Writes the verdict word to --verdict-file.
"""
import argparse
import json
import os
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request

ORG = "krateo-platformops"
CHART = "krateo-oas-gitops"   # PRIVATE chart; names are slash-containing, helm path is charts/<name>
CHART_VERSION = "0.1.2"
LIST_PATH = "/orgs/%s/packages?package_type=container&per_page=1" % ORG
REPOS_PATH = "/orgs/%s/repos?per_page=1" % ORG


def classify_http(code, n_items):
    """(HTTP status or None, item count or None) -> content | refused | unreachable."""
    if code == 200:
        return "content" if (n_items or 0) >= 1 else "unreachable"   # empty 200 proves nothing
    if code in (400, 401, 403, 404):
        return "refused"
    return "unreachable"          # None (network), 429, 5xx, anything unexpected


def classify_pull(rc, out):
    """helm pull (exit code, FULL combined output) -> content | refused | unreachable.

    CLASSIFY ON THE REGISTRY'S RESPONSE, NOT ON THE EXIT CODE. helm prints `Pulled:` and a `Digest:` once the
    registry has served the manifest; what it does with the bytes afterwards (writing the .tgz) is irrelevant to
    the question this arm asks, and a local disk error exits non-zero after a SUCCESSFUL authenticated fetch.
    """
    if "Pulled:" in out and "Digest:" in out:
        return "content"
    low = out.lower()
    if rc != 0 and any(w in low for w in ("403", "401", "denied", "unauthorized", "forbidden")):
        return "refused"
    return "content" if rc == 0 else "unreachable"


def arm_state(control, subject, sanity="ok"):
    """control/subject in {content, refused, unreachable}; sanity = subject credential is alive (ok|bad)."""
    if control != "content":
        return "void"
    if subject == "content":
        return "closed"
    if subject == "refused" and sanity == "ok":
        return "open"
    return "void"


def overall(states):
    if "closed" in states:
        return "GAP CLOSED"
    if "void" in states or not states:
        return "VOID"
    return "GAP OPEN"


EXIT = {"GAP OPEN": 0, "GAP CLOSED": 1, "VOID": 2}


def self_test():
    c = classify_http
    cases = [
        (c(200, 1) == "content", "200 with items"),
        (c(200, 0) == "unreachable", "200 empty is not content"),
        (c(400, None) == "refused", "400 refused"),
        (c(403, None) == "refused", "403 refused"),
        (c(None, None) == "unreachable", "network error"),
        (c(502, None) == "unreachable", "5xx"),
        (c(429, None) == "unreachable", "rate limit"),
        (classify_pull(1, "Pulled: ghcr.io/o/charts/x:1\nDigest: sha256:ab\nError: open /tmp/x.tgz: no such file or directory") == "content",
         "Pulled+Digest with a non-zero exit (local write error) is content"),
        (classify_pull(1, "Error: ... response status code 403: denied") == "refused", "denied is refused"),
        (classify_pull(1, "Error: dial tcp: i/o timeout") == "unreachable", "network error"),
        (classify_pull(1, "Error: open /tmp/x.tgz: no such file or directory") == "unreachable", "disk error without Pulled"),
        (classify_pull(0, "") == "content", "clean exit"),
        (arm_state("content", "refused") == "open", "normal"),
        (arm_state("content", "content") == "closed", "gap closed"),
        (arm_state("refused", "refused") == "void", "control refused -> VOID, not open"),
        (arm_state("unreachable", "refused") == "void", "control unreachable -> VOID"),
        (arm_state("content", "unreachable") == "void", "subject unreachable -> VOID"),
        (arm_state("content", "refused", "bad") == "void", "dead App token -> VOID, not open"),
        (arm_state("refused", "content") == "void", "subject content but control failed -> VOID"),
        (overall(["open", "open"]) == "GAP OPEN", "all open"),
        (overall(["open", "void"]) == "VOID", "one void"),
        (overall(["closed", "void"]) == "GAP CLOSED", "closed wins over void"),
        (overall([]) == "VOID", "no arms"),
    ]
    bad = [name for ok, name in cases if not ok]
    for name in bad:
        print("self-test FAIL: " + name)
    print("self-test: %d/%d" % (len(cases) - len(bad), len(cases)))
    return 1 if bad else 0


def rest(token, path):
    """-> (status or None, items or None, request id). Never raises, never prints the token."""
    if not token:
        return None, None, "-"
    req = urllib.request.Request("https://api.github.com" + path, headers={
        "Authorization": "Bearer " + token, "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "packages-gap-canary"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            code, body, rid = r.status, r.read(), r.headers.get("X-GitHub-Request-Id", "-")
    except urllib.error.HTTPError as e:
        code, body, rid = e.code, b"", e.headers.get("X-GitHub-Request-Id", "-")
    except Exception:
        return None, None, "-"
    try:
        j = json.loads(body) if body else None
    except ValueError:
        j = None
    return code, (len(j) if isinstance(j, list) else None), rid


def helm_pull(token):
    """-> content | refused | unreachable. FAIL is 'refused' only when the output names an authorization failure."""
    if not token:
        return "unreachable", "no credential"
    d = tempfile.mkdtemp()
    env = dict(os.environ, HELM_REGISTRY_CONFIG=os.path.join(d, "reg.json"), LC_ALL="C")
    for k in ("CANARY_APP_TOKEN", "CANARY_PAT"):
        env.pop(k, None)

    os.makedirs(os.path.join(d, "out"), exist_ok=True)   # tidiness only: classification does not depend on it

    def run(cmd, stdin=None):
        p = subprocess.run(cmd, input=stdin, capture_output=True, text=True, env=env, timeout=180)
        return p.returncode, (p.stdout + p.stderr).replace(token, "***")

    try:
        rc, msg = run(["helm", "registry", "login", "ghcr.io", "-u", "x-access-token", "--password-stdin"], token)
        if rc != 0:
            return "unreachable", "login: " + msg.replace("\n", " ")[:300]
        rc, msg = run(["helm", "pull", "oci://ghcr.io/%s/charts/%s" % (ORG, CHART), "--version", CHART_VERSION,
                       "-d", os.path.join(d, "out")])
        return classify_pull(rc, msg), msg.replace("\n", " ")[:300]
    except Exception as e:
        return "unreachable", type(e).__name__


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--verdict-file")
    ap.add_argument("--detail-file")
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    if not a.verdict_file:
        print("usage: --verdict-file required")
        return 3
    app, pat = os.environ.get("CANARY_APP_TOKEN", ""), os.environ.get("CANARY_PAT", "")
    lines = []

    def log(s):
        print(s)
        lines.append(s)

    # REST arm
    ca, ia, ra = rest(pat, LIST_PATH)
    sa, isub, rs = rest(app, LIST_PATH)
    sc, _, _ = rest(app, REPOS_PATH)
    ctl, sub = classify_http(ca, ia), classify_http(sa, isub)
    san = "ok" if sc == 200 else "bad"
    rest_state = arm_state(ctl, sub, san)
    log("REST     control(PAT) HTTP %s %s | subject(App) HTTP %s %s | App token sanity (/repos) HTTP %s -> %s"
        % (ca, ctl, sa, sub, sc, rest_state))
    # Registry arm
    rc_, rm = helm_pull(pat)
    rs_, rsm = helm_pull(app)
    reg_state = arm_state(rc_, rs_)
    log("REGISTRY control(PAT) %s | subject(App) %s -> %s" % (rc_, rs_, reg_state))
    log("  control detail: %s" % rm)
    log("  subject detail: %s" % rsm)
    verdict = overall([rest_state, reg_state])
    log("VERDICT: %s" % verdict)
    if verdict == "VOID":
        log("VOID: the question was NOT asked. This is not 'gap still open'. Fix the instrument (credential, chart "
            "%s@%s, rate limit) before trusting any later green." % (CHART, CHART_VERSION))
    with open(a.verdict_file, "w") as f:
        f.write(verdict + "\n")
    if a.detail_file:
        with open(a.detail_file, "w") as f:
            f.write("\n".join(lines) + "\n")
    return EXIT[verdict]


if __name__ == "__main__":
    sys.exit(main())
