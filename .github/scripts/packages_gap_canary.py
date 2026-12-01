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
# The registry arm needs a chart that is PRIVATE: if the subject can pull it, the gap has closed.
# It is DISCOVERED at run time, never pinned. A pinned private chart is one repository recut away
# from being public, and a public chart makes the App succeed, which this script would read as
# "GAP CLOSED" -- a confident, wrong, reassuring answer. Discovery cannot rot that way.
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


def rest_json(token, path):
    """-> (status or None, parsed body or None). Same request shape as rest(), but returns the BODY.

    rest() deliberately returns only a COUNT, because the arms must not branch on content. Discovery
    does need the items, so it gets its own accessor rather than widening rest()'s contract.
    """
    if not token:
        return None, None
    req = urllib.request.Request("https://api.github.com" + path, headers={
        "Authorization": "Bearer " + token, "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "packages-gap-canary"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            code, body = r.status, r.read()
    except urllib.error.HTTPError as e:
        code, body = e.code, b""
    except Exception:
        return None, None
    try:
        return code, (json.loads(body) if body else None)
    except ValueError:
        return code, None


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


def discover_private_chart(token):
    """-> (org, name, version, why) for a PRIVATE chart package that has at least one tagged version.

    SEARCHED ACROSS ALL THREE ORGS, in this order, because the supply of private charts is not stable:
    krateo-platformops and krateo-blueprints are both having their last private charts recut public,
    while krateo-agentiko is private by an explicit standing decision, so its charts are the durable
    source. Searching one org would leave this arm permanently VOID the day that org runs out.

    Returning (None, None, None, reason) makes the arm VOID, which is the honest answer when no
    private chart exists anywhere -- but it should now take a policy change, not a single recut.
    """
    if not token:
        return None, None, None, "no credential to discover with"
    tried = []
    for org in ("krateo-agentiko", "krateo-platformops", "krateo-blueprints"):
        code, pkgs = rest_json(token, "/orgs/%s/packages?package_type=container&per_page=100" % org)
        if code != 200 or not isinstance(pkgs, list):
            tried.append("%s:HTTP %s" % (org, code))
            continue
        private = [x for x in pkgs
                   if x.get("visibility") == "private" and x.get("name", "").startswith("charts/")]
        if not private:
            tried.append("%s:no private charts" % org)
            continue
        for x in sorted(private, key=lambda y: y["name"]):
            short = x["name"].split("/", 1)[1]
            vcode, vers = rest_json(token, "/orgs/%s/packages/container/%s/versions?per_page=20"
                                    % (org, x["name"].replace("/", "%2F")))
            if vcode != 200 or not isinstance(vers, list):
                continue
            for v in vers:
                tags = ((v.get("metadata") or {}).get("container") or {}).get("tags") or []
                if tags:
                    return org, short, tags[0], "%s/charts/%s@%s" % (org, short, tags[0])
        tried.append("%s:no tagged version" % org)
    return None, None, None, "no private chart in any org (" + "; ".join(tried) + ")"


def rest_json(token, path):
    """-> (status or None, parsed body or None). Same request shape as rest(), but returns the BODY.

    rest() deliberately returns only a COUNT, because the arms must not branch on content. Discovery
    does need the items, so it gets its own accessor rather than widening rest()'s contract.
    """
    if not token:
        return None, None
    req = urllib.request.Request("https://api.github.com" + path, headers={
        "Authorization": "Bearer " + token, "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "packages-gap-canary"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            code, body = r.status, r.read()
    except urllib.error.HTTPError as e:
        code, body = e.code, b""
    except Exception:
        return None, None
    try:
        return code, (json.loads(body) if body else None)
    except ValueError:
        return code, None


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


def discover_private_chart(token):
    """-> (name, version, why) for a PRIVATE container package that has at least one tagged version.

    Pinning a chart here is what we are avoiding: the control must be private, and any single named
    chart can be made public by a recut without this file changing. Returning (None, None, reason)
    makes the arm VOID, which is the honest answer when no private chart can be found.
    """
    if not token:
        return None, None, "no credential to discover with"
    code, pkgs = rest_json(token, "/orgs/%s/packages?package_type=container&per_page=100" % ORG)
    if code != 200 or not isinstance(pkgs, list):
        return None, None, "package listing HTTP %s" % code
    private = [p for p in pkgs if p.get("visibility") == "private" and p.get("name", "").startswith("charts/")]
    if not private:
        return None, None, "no PRIVATE charts/* package in %s" % ORG
    for p in sorted(private, key=lambda x: x["name"]):
        short = p["name"].split("/", 1)[1]
        vcode, vers = rest_json(token, "/orgs/%s/packages/container/%s/versions?per_page=20"
                                % (ORG, p["name"].replace("/", "%2F")))
        if vcode != 200 or not isinstance(vers, list):
            continue
        for v in vers:
            tags = ((v.get("metadata") or {}).get("container") or {}).get("tags") or []
            if tags:
                return short, tags[0], "discovered private chart %s@%s" % (short, tags[0])
    return None, None, "no PRIVATE chart with a tagged version"


def helm_pull(token, org, chart, version):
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
        rc, msg = run(["helm", "pull", "oci://ghcr.io/%s/charts/%s" % (org, chart), "--version", version,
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
    corg, chart, version, why = discover_private_chart(pat)
    log("REGISTRY control chart: %s" % why)
    if not chart:
        rc_, rm = "unreachable", why
        rs_, rsm = "unreachable", "not probed: no control chart"
    else:
        rc_, rm = helm_pull(pat, corg, chart, version)
        rs_, rsm = helm_pull(app, corg, chart, version)
    reg_state = arm_state(rc_, rs_)
    log("REGISTRY control(PAT) %s | subject(App) %s -> %s" % (rc_, rs_, reg_state))
    log("  control detail: %s" % rm)
    log("  subject detail: %s" % rsm)
    verdict = overall([rest_state, reg_state])
    log("VERDICT: %s" % verdict)
    if verdict == "VOID":
        log("VOID: the question was NOT asked. This is not 'gap still open'. Fix the instrument (credential, chart "
            "%s@%s, rate limit) before trusting any later green." % (chart or "<none discovered>", version or "-"))
    with open(a.verdict_file, "w") as f:
        f.write(verdict + "\n")
    if a.detail_file:
        with open(a.detail_file, "w") as f:
            f.write("\n".join(lines) + "\n")
    return EXIT[verdict]


if __name__ == "__main__":
    sys.exit(main())
