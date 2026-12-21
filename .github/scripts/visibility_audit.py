#!/usr/bin/env python3
"""Audit package-versus-repository visibility across the Krateo organisations. It reports and fails; it changes nothing.

    visibility_audit.py audit   --allowlist F --windows F --out-map F [--orgs a,b,c] [--now ISO-TIMESTAMP | --today YYYY-MM-DD]
    visibility_audit.py changes --baseline F --current F

THE RULE (set by the repository owner): package visibility FOLLOWS repository visibility.
    public repo  + public package  -> pass
    public repo  + private package -> FAIL
    private repo + private package -> pass
    private repo + PUBLIC package  -> FAIL, labelled a LEAK

TWO INDEPENDENT SOURCES. `GET /orgs/{org}/packages?package_type=container` silently omits packages that
exist (measured 2026-12-01: agentiko-mcp-server exists, 15 versions, private, repository=null, and is
absent from the listing; cert-replay-hop appears once in the same listing, so the query works). So:
    A = the org packages listing
    B = candidate names derived from each repo's NAME and from the chart names in its Chart.yaml files
        (root, chart/, charts/, helm/, blueprints/), probed with GET /orgs/{org}/packages/container/{name} wherever the listing does not already hold the name
        (`/` encoded as %2F for charts/<name>); B is the candidates that EXIST.
B\\A is a FINDING. A\\B is a NOTE (counted) when the package is linked to a readable repo, because the rule is
still applied through the link; it is a FINDING when the package is unlinked (unauditable). No cause for the omission is asserted.

AUTH: two credentials. One short-lived GitHub App installation token per org (VISIBILITY_AUDIT_TOKEN_<ORG>),
read-only, for repositories and their contents. VISIBILITY_AUDIT_PACKAGES_TOKEN, a classic token, for
/orgs/<org>/packages ONLY: GitHub refuses App tokens there with HTTP 400 (#177). The audit never writes. A missing, rejected (401: expired/revoked) or insufficiently
scoped (403) credential is an AUTH failure: exit 2, named in the summary.

PRIVATE NAMES. This audit runs in a PUBLIC repository, so its log, summary and map are public. A row that names a
private package or repository is withheld and counted by kind; the map and the baseline identify every package
by a keyed hash and carry a name only when the package is public. For the names, run it locally with
--show-private-names (refused inside GitHub Actions).

EXIT CODES: 0 clean, 1 findings (rule breaks), 2 broken measurement or invalid input. 2 wins over 1:
a broken audit must never read as a clean estate, and an estate with findings it could not fully
measure must not read as "just findings". Zero repos, zero packages, an undeterminable visibility,
an unreadable allowlist/window file, an allowlist entry with no reason, a window with no end: all 2.
`changes`: a missing or unreadable baseline is "NO BASELINE" and exit 2, never "no changes".
"""
import argparse
import collections
import datetime
import hashlib
import hmac
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

OK, FINDINGS, BROKEN = 0, 1, 2
# Where a repo keeps charts: the root, and these directories (the directory itself, one level below, or two: blueprints/<x>/chart/).
CHART_DIRS = ["chart", "charts", "helm", "blueprints"]
DEFAULT_ORGS = ["krateo-platformops", "krateo-blueprints", "krateo-agentiko"]


class Broken(Exception):
    pass


class AuthBroken(Broken):
    """The audit could not authenticate for an org: no credential, a rejected (expired/revoked) one, or one
    too narrow to read what it must. Always exit 2, and named as AUTH in the summary: an audit that cannot
    authenticate must never look like a clean estate."""


PACKAGES_TOKEN_ENV = "VISIBILITY_AUDIT_PACKAGES_TOKEN"
PACKAGES_API = re.compile(r"/orgs/[^/?]+/packages(?:[/?]|$)")


def token_env(org):
    return "VISIBILITY_AUDIT_TOKEN_" + org.upper().replace("-", "_")


# ---------------------------------------------------------------- client
class Client:
    """The only thing that touches the network. Tests substitute a fake with the same four methods."""

    def __init__(self, tokens, api="https://api.github.com", raw="https://raw.githubusercontent.com", packages_token=""):
        self.tokens, self.api, self.rawhost = tokens, api.rstrip("/"), raw.rstrip("/")
        self.packages_token = packages_token
        self.calls = 0

    def token_for(self, org):
        t = self.tokens.get(org)
        if not t:
            raise AuthBroken("AUTH: no credential for %s (%s is empty or unset; the App token for that org was not minted)" % (org, token_env(org)))
        return t

    def credential(self, url, org):
        """The packages token goes to the packages endpoint of the API host and nowhere else: it can also publish."""
        if url.startswith(self.api + "/") and PACKAGES_API.match(url[len(self.api):]):
            if not self.packages_token:
                raise AuthBroken("AUTH: no packages credential for %s (%s is empty or unset)" % (org, PACKAGES_TOKEN_ENV))
            return self.packages_token
        return self.token_for(org)

    def _auth(self, org, st, body):
        """401 = the credential was REJECTED (expired or revoked); 403 'not accessible' = INSUFFICIENT SCOPE."""
        if st == 401:
            raise AuthBroken("AUTH: the credential for %s was REJECTED (HTTP 401: expired or revoked)" % org)
        if st == 403 and "rate limit" not in body.lower():
            raise AuthBroken("AUTH: the credential for %s is INSUFFICIENTLY SCOPED (HTTP 403: %s)" % (org, body))

    def _req(self, url, org, data=None):
        h = {"Authorization": "Bearer " + self.credential(url, org), "Accept": "application/vnd.github+json",
             "User-Agent": "krateo-visibility-audit"}
        r = urllib.request.Request(url, data=data, headers=h)
        try:
            with urllib.request.urlopen(r, timeout=60) as resp:
                return resp.status, resp.read().decode()
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode()
        except (urllib.error.URLError, OSError) as e:
            raise Broken("network failure for %s: %s" % (url, e))

    def get(self, path):
        """-> (status, json). Only 200 and 404 are answers; a 403/429 is a refusal, never 'absent'."""
        self.calls += 1
        org = path.split("/")[2]
        st, body = self._req(self.api + path, org)
        self._auth(org, st, body)
        if st not in (200, 404):
            raise Broken("GET %s -> HTTP %s (%s)" % (path, st, body))
        try:
            return st, json.loads(body)
        except ValueError:
            raise Broken("GET %s -> unparseable body" % path)

    def paginate(self, path):
        out, page = [], 1
        while True:
            sep = "&" if "?" in path else "?"
            st, rows = self.get("%s%sper_page=100&page=%d" % (path, sep, page))
            if st != 200 or not isinstance(rows, list):
                raise Broken("GET %s page %d did not return a list" % (path, page))
            out += rows
            if len(rows) < 100:
                return out
            page += 1

    def graphql(self, query, org):
        st, body = self._req(self.api + "/graphql", org, json.dumps({"query": query}).encode())
        if st >= 500:  # one bounded retry for a gateway error; a second failure is a broken measurement
            time.sleep(5)
            st, body = self._req(self.api + "/graphql", org, json.dumps({"query": query}).encode())
        self._auth(org, st, body)
        if st != 200:
            raise Broken("graphql -> HTTP %s" % st)
        d = json.loads(body)
        if d.get("errors") or not d.get("data"):
            raise Broken("graphql errors: %s" % str(d.get("errors")))
        return d["data"]

    def raw(self, org, repo, path):
        st, body = self._req("%s/%s/%s/HEAD/%s" % (self.rawhost, org, repo, path), org)
        self._auth(org, st, body)
        if st != 200:
            raise Broken("raw %s/%s:%s -> HTTP %s" % (org, repo, path, st))
        return body

    # Chart.yaml discovery: names only through GraphQL (its own budget), text through the raw host.
    def chart_paths(self, org, repos):
        found = {}
        for i in range(0, len(repos), 5):
            batch = repos[i:i + 5]
            def dirq(n, d):
                return ('%s:object(expression:"HEAD:%s"){...on Tree{entries{name type object{...on Tree{entries{name type object{...on Tree{entries{name}}}}}}}}} '
                        % (n, d))
            q = "query{" + "".join(
                'r%d: repository(owner:%s,name:%s){root:object(expression:"HEAD:"){...on Tree{entries{name}}} %s}'
                % (n, json.dumps(org), json.dumps(r), "".join(dirq("d%d" % i, d) for i, d in enumerate(CHART_DIRS)))
                for n, r in enumerate(batch)) + "}"
            data = self.graphql(q, org)
            for n, r in enumerate(batch):
                node = data.get("r%d" % n)
                if node is None:
                    raise Broken("repository %s/%s not readable through graphql" % (org, r))
                paths = []
                if any(e["name"] == "Chart.yaml" for e in (node["root"] or {}).get("entries", [])):
                    paths.append("Chart.yaml")
                for i, d in enumerate(CHART_DIRS):
                    for e in (node["d%d" % i] or {}).get("entries", []):
                        if e["name"] == "Chart.yaml":
                            paths.append("%s/Chart.yaml" % d)
                        elif e.get("type") == "tree":
                            for x in (e.get("object") or {}).get("entries", []):
                                if x["name"] == "Chart.yaml":
                                    paths.append("%s/%s/Chart.yaml" % (d, e["name"]))
                                elif x.get("type") == "tree" and any(y["name"] == "Chart.yaml" for y in (x.get("object") or {}).get("entries", [])):
                                    paths.append("%s/%s/%s/Chart.yaml" % (d, e["name"], x["name"]))
                found[r] = paths
        return found


# ---------------------------------------------------------------- inputs
def read_json(path, what):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError) as e:
        raise Broken("%s %s is unreadable: %s" % (what, path, e))


def load_allowlist(path):
    d = read_json(path, "allowlist")
    ents = d.get("exceptions") if isinstance(d, dict) else None
    if not isinstance(ents, list):
        raise Broken("allowlist %s has no `exceptions` list" % path)
    for e in ents:
        if not isinstance(e, dict) or not isinstance(e.get("name"), str) or not e["name"].strip():
            raise Broken("allowlist entry without a name: %r" % (e,))
        r = e.get("reason")
        if not isinstance(r, str) or not r.strip():
            raise Broken("allowlist entry %r has NO REASON; an exception must say why" % e["name"])
    return ents


UTC = datetime.timezone.utc
_BARE_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def parse_when(s, what, is_end=False):
    """A window bound or a clock reading, as an aware UTC datetime. Everything is compared in UTC.

    Accepted: a bare date YYYY-MM-DD, or an ISO 8601 timestamp WITH a zone (2026-12-02T09:00Z,
    2026-12-02T09:00:00+00:00). A timestamp with no zone is Broken: an assumed zone is a silent default.

    A BARE DATE keeps the meaning it always had, the whole UTC day: as a start it is 00:00:00 of that day,
    as an end it is 23:59:59 of that day (both inclusive).
    """
    if not isinstance(s, str):
        raise Broken("%s is not an ISO date or timestamp: %r" % (what, s))
    if _BARE_DATE.match(s):
        try:
            d = datetime.date.fromisoformat(s)
        except ValueError:
            raise Broken("%s is not an ISO date or timestamp: %r" % (what, s))
        return datetime.datetime.combine(d, datetime.time(23, 59, 59) if is_end else datetime.time(0, 0, 0), UTC)
    try:
        dt = datetime.datetime.fromisoformat(s[:-1] + "+00:00" if s.endswith(("Z", "z")) else s)
    except ValueError:
        raise Broken("%s is not an ISO date or timestamp: %r" % (what, s))
    if dt.tzinfo is None:
        raise Broken("%s %r has NO TIMEZONE; write Z or an offset, a zone is never assumed" % (what, s))
    return dt.astimezone(UTC)


def load_windows(path):
    d = read_json(path, "windows file")
    ws = d.get("windows") if isinstance(d, dict) else None
    if not isinstance(ws, list):
        raise Broken("windows file %s has no `windows` list" % path)
    out = []
    for w in ws:
        if not isinstance(w, dict) or not isinstance(w.get("repo"), str) or not w["repo"].strip():
            raise Broken("window without a repo: %r" % (w,))
        if not w.get("end"):
            raise Broken("window for %s has NO END DATE; an open-ended window is a permanent exception" % w["repo"])
        if not isinstance(w.get("reason"), str) or not w["reason"].strip():
            raise Broken("window for %s has no reason" % w["repo"])
        s = parse_when(w.get("start"), "window start of " + w["repo"])
        e = parse_when(w["end"], "window end of " + w["repo"], is_end=True)
        if e < s:
            raise Broken("window for %s ends before it starts" % w["repo"])
        out.append({"repo": w["repo"], "start": s, "end": e, "reason": w["reason"]})
    return out


def chart_fields(text):
    n = re.search(r"^name:\s*['\"]?([^\s'\"#]+)", text, re.M)
    v = re.search(r"^version:\s*['\"]?([^\s'\"#]+)", text, re.M)
    return (n.group(1) if n else None), (v.group(1) if v else None)


# ---------------------------------------------------------------- the audit
class Report:
    def __init__(self):
        self.findings, self.notes, self.failures = [], [], []
        self.counts = {}
        # org -> names that must not be printed: anything not KNOWN to be public, recorded before it can reach a message.
        self.private = {}

    def hide(self, org, name):
        if name:
            self.private.setdefault(org, set()).add(name)

    def rc(self):
        return BROKEN if self.failures else (FINDINGS if self.findings else OK)


def audit_org(client, org, allow, windows, now, rep):
    c = rep.counts[org] = {"repos": 0, "A": 0, "B": 0, "A-B": 0, "A-B unlinked": 0, "B-A": 0}
    repos = client.paginate("/orgs/%s/repos?type=all" % org)
    if not repos:
        rep.failures.append("%s: the org returned ZERO repos; that is a measurement failure, not a clean org" % org)
        return {}
    rv = {}
    for r in repos:
        if isinstance(r.get("private"), bool):
            rv[r["name"]] = "private" if r["private"] else "public"
        else:
            rep.hide(org, r.get("name"))
            rep.failures.append("%s/%s: repository visibility is UNDETERMINABLE (no boolean `private`); not defaulted" % (org, r.get("name")))
        if rv.get(r["name"]) != "public":
            rep.hide(org, r["name"])
    c["repos"] = len(repos)

    listing = client.paginate("/orgs/%s/packages?package_type=container" % org)
    if not listing:
        rep.failures.append("%s: the packages listing returned ZERO packages; a measurement failure, not a clean org" % org)
        return {}
    A = {p["name"]: p for p in listing}
    c["A"] = len(A)

    def hide_package(p):
        if p.get("visibility") != "public":
            rep.hide(org, p["name"])
        link = (p.get("repository") or {}).get("name")
        if link and rv.get(link) != "public":
            rep.hide(org, link)
    for p in listing:
        hide_package(p)

    # Source B: candidates from repo names and Chart.yaml chart names.
    cand = {}  # package name -> (derived repo, chart version or None)
    for r in rv:
        cand.setdefault(r, (r, None))
    for r, paths in client.chart_paths(org, sorted(rv)).items():
        for p in paths:
            name, ver = chart_fields(client.raw(org, r, p))
            if name:
                cand["charts/" + name] = (r, ver)
                if rv[r] != "public" and (A.get("charts/" + name) or {}).get("visibility") != "public":
                    rep.hide(org, "charts/" + name)
    # B is probed only where A cannot vouch: a derived name the listing already holds exists by the listing's
    # own testimony, and the diff only needs a GET for a derived name the listing does NOT hold (that GET is
    # the whole point of B). This keeps a run to hundreds of calls, not one per chart.
    B = {n: A[n] for n in cand if n in A}
    for name in sorted(set(cand) - set(A)):
        st, obj = client.get("/orgs/%s/packages/container/%s" % (org, urllib.parse.quote(name, safe="")))
        if st == 200:
            B[name] = obj
            hide_package(dict(obj, name=name))
    c["B"] = len(B)

    a_minus_b, b_minus_a = sorted(set(A) - set(B)), sorted(set(B) - set(A))
    c["A-B"], c["B-A"] = len(a_minus_b), len(b_minus_a)

    def allowed(pkg, repo):
        for e in allow:
            if e.get("org") in (None, org) and e["name"] in (pkg, repo, pkg.replace("charts/", "", 1)):
                return e
        return None

    def rule_state(name):
        p = B.get(name) or A[name]
        link = (p.get("repository") or {}).get("name")
        derived = cand.get(name, (None, None))[0]
        return p, link, link or derived, derived

    for name in a_minus_b:
        p, link, repo, _ = rule_state(name)
        ex = allowed(name, repo or "")
        w = next((w for w in windows if w["repo"] == link), None)
        if ex:
            rep.notes.append("ALLOWED %s/%s (A\\B): %s" % (org, name, ex["reason"]))
        elif w and w["start"] <= now <= w["end"]:
            rep.notes.append("EXPECTED (window %s..%s) %s/%s (A\\B): %s" % (w["start"].isoformat(), w["end"].isoformat(), org, name, w["reason"]))
        elif link and link in rv:
            # LINKED: rule B missed the name, but the rule still applies to this package through its repo link
            # (the loop below), so nothing is unaudited. A note, counted; red here would make the audit
            # permanently red over a gap in the derivation, and an always-red check gets ignored.
            rep.notes.append("A\\B (linked) %s/%s -> repo %s: derivation rule B missed the name; the rule is still applied via the link" % (org, name, link))
        else:
            # UNLINKED (or linked to a repo this audit cannot read): nothing accounts for it and its visibility
            # cannot be checked against any repo. Unauditable by construction.
            c["A-B unlinked"] += 1
            rep.findings.append("SOURCE DIFF A\\B (UNLINKED) %s/%s: in the listing, derivable from no repo name or Chart.yaml, and %s; its visibility cannot be checked against any repo" % (
                org, name, "linked to %r which this audit cannot read" % link if link else "linked to no repository"))
    for name in b_minus_a:
        ex = allowed(name, rule_state(name)[2] or "")
        if ex:
            rep.notes.append("ALLOWED %s/%s (B\\A): %s" % (org, name, ex["reason"]))
        else:
            rep.findings.append("SOURCE DIFF B\\A %s/%s: the package EXISTS (GET 200) and the listing OMITS it; the listing alone would have hidden it" % (org, name))

    pmap = {}
    for name in sorted(set(A) | set(B)):
        p, link, repo, derived = rule_state(name)
        vis = p.get("visibility")
        if vis not in ("public", "private"):
            rep.failures.append("%s/%s: package visibility %r is not public/private; not defaulted" % (org, name, vis))
            continue
        ver = cand.get(name, (None, None))[1] or "count:%s" % p.get("version_count")
        if repo is None or repo not in rv:
            pmap[name] = {"visibility": vis, "version": ver, "repo": repo, "repo_visibility": None}
            if name in A and name not in B:
                continue  # already reported as A\B: no repository to compare against
            rep.failures.append("%s/%s: its repository %r has no determinable visibility; not defaulted" % (org, name, repo))
            continue
        rvis = rv[repo]
        pmap[name] = {"visibility": vis, "version": ver, "repo": repo, "repo_visibility": rvis}
        if rvis == vis:
            continue
        label = "LEAK" if (rvis == "private" and vis == "public") else "MISMATCH"
        msg = "%s %s/%s: %s package in a %s repo (%s)" % (label, org, name, vis, rvis, repo)
        ex = allowed(name, repo)
        if ex:
            rep.notes.append("ALLOWED %s -- %s" % (msg, ex["reason"]))
            continue
        w = next((w for w in windows if w["repo"] in (repo, derived)), None)
        if w and w["start"] <= now <= w["end"]:
            rep.notes.append("EXPECTED (window %s..%s) %s -- %s" % (w["start"].isoformat(), w["end"].isoformat(), msg, w["reason"]))
        elif w:
            rep.findings.append("%s -- the declared window %s..%s is %s, so this is a finding again (%s)" % (
                msg, w["start"].isoformat(), w["end"].isoformat(), "EXPIRED" if now > w["end"] else "NOT YET STARTED", w["reason"]))
        else:
            rep.findings.append(msg)
    return pmap


def run_audit(client, orgs, allow, windows, now):
    rep, full = Report(), {}
    for org in orgs:
        try:
            for k, v in audit_org(client, org, allow, windows, now, rep).items():
                full["%s/%s" % (org, k)] = v
        except Broken as e:
            rep.failures.append("%s: %s" % (org, e))
    used = {e["name"] for e in allow}
    for e in allow:
        if not any(e["name"] in (k.split("/", 1)[1], (v["repo"] or "")) or e["name"] == k.split("/", 1)[1].replace("charts/", "", 1) for k, v in full.items()):
            rep.notes.append("allowlist entry %r matched nothing this run" % e["name"])
    return rep, full


NAME = re.compile(r"[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)*")
# The only labels a withheld row may keep. Anything else is "failure": a label must not be able to carry a name.
KIND = re.compile(r"SOURCE DIFF A\\B \(UNLINKED\)|SOURCE DIFF B\\A|A\\B \(linked\)|LEAK|MISMATCH|ALLOWED|EXPECTED")


def names_private(rep, row):
    """The org whose private name this row carries, or None. Whole path segments, percent-decoded (API URLs)."""
    segs = [t.strip(".").split("/") for t in NAME.findall(urllib.parse.unquote(row))]
    for org, names in rep.private.items():
        if any(org in seg for seg in segs) and any("/".join(seg[i:j]) in names for seg in segs
                                                  for i in range(len(seg)) for j in range(i + 1, len(seg) + 1)):
            return org
    return None


def cut(row):
    """Shorten only when printing: a name cut in half would no longer be recognised as private."""
    return row if len(row) <= 600 else row[:600] + " ..."


def public_rows(rep, rows):
    out, held = [], collections.Counter()
    for r in rows:
        org = names_private(rep, r)
        if org is None:
            out.append(r)
        else:
            kind = KIND.match(r)
            held[(kind.group(0) if kind else "failure", org)] += 1
    return out + ["%s %s: %d private, names withheld (run the audit locally with --show-private-names)" % (k, o, n)
                  for (k, o), n in sorted(held.items())]


def summary(rep, calls=None, show_private=False):
    t = {k: sum(c[k] for c in rep.counts.values()) for k in ("repos", "A", "B", "A-B", "A-B unlinked", "B-A")}
    rc = rep.rc()
    head = {0: "PASS", 1: "FINDINGS (rule breaks)", 2: "MEASUREMENT FAILURE (exit 2: the audit itself is broken)"}[rc]
    L = ["## Visibility audit: %s" % head, "",
         "Evidence the audit ran: %d repos audited; packages audited %d via the listing (A) and %d via per-name probe (B); "
         "A-minus-B %d (%d unlinked = findings, %d linked = notes), B-minus-A %d (findings); %d finding(s), %d measurement failure(s), %d note(s)%s." % (
             t["repos"], t["A"], t["B"], t["A-B"], t["A-B unlinked"], t["A-B"] - t["A-B unlinked"], t["B-A"], len(rep.findings), len(rep.failures), len(rep.notes),
             "" if calls is None else "; %d REST call(s)" % calls), "",
         "| org | repos | A listing | B probe | A-B | of which unlinked | B-A |", "|---|---|---|---|---|---|---|"]
    for o, c in rep.counts.items():
        L.append("| %s | %d | %d | %d | %d | %d | %d |" % (o, c["repos"], c["A"], c["B"], c["A-B"], c["A-B unlinked"], c["B-A"]))
    for title, rows in (("Measurement failures (exit 2)", rep.failures), ("Findings (exit 1)", rep.findings), ("Notes", rep.notes)):
        if rows:
            L += ["", "### " + title] + ["- " + cut(r) for r in (rows if show_private else public_rows(rep, rows))]
    auth = [f for f in rep.failures if f.find("AUTH:") >= 0]
    L.insert(2, "Authentication: %s." % ("%d org(s) could NOT authenticate (no, rejected or insufficiently scoped credential); this is exit 2, not a clean estate" % len(auth)
                                         if auth else "every org authenticated"))
    L += ["", "RESULT: exit %d" % rc]
    return "\n".join(L)


# ---------------------------------------------------------------- the map that leaves this process
def public_map(full, secret):
    """`full` without private names. Every package is identified by a keyed hash, so a visibility flip still lines up."""
    if not secret:
        raise Broken("no key to hash package names with (%s is empty); the map is not written" % PACKAGES_TOKEN_ENV)
    key = hmac.new(secret.encode(), b"visibility-audit names v1", hashlib.sha256).digest()

    def h(s):
        return hmac.new(key, s.encode(), hashlib.sha256).hexdigest()[:20]
    pk = {}
    for name, v in full.items():
        e = {"org": name.split("/", 1)[0], "visibility": v["visibility"], "version": v["version"]}
        if v["visibility"] == "public":
            e["name"] = name
        pk[h(name)] = e
    return {"schema": 2, "key": h("key id"), "packages": pk}


# ---------------------------------------------------------------- change over time
def run_changes(baseline_path, current_path):
    """-> (rc, lines)."""
    def load(path, what):
        d = read_json(path, what)
        m = d.get("packages") if isinstance(d, dict) else None
        if not isinstance(m, dict) or not m:
            raise Broken("%s %s has no packages" % (what, path))
        if d.get("schema") != 2 or not d.get("key"):
            raise Broken("%s %s is not a schema 2 map" % (what, path))
        return d["key"], m
    try:
        bkey, base = load(baseline_path, "baseline")
    except Broken as e:
        return BROKEN, ["NO BASELINE: %s. This is NOT 'no changes'; seed one with the dispatch input." % e]
    try:
        ckey, cur = load(current_path, "current map")
    except Broken as e:
        return BROKEN, ["MEASUREMENT FAILED: %s" % e]
    if bkey != ckey:
        return BROKEN, ["NOT COMPARABLE: PACKAGES_TOKEN changed since the baseline, so package hashes no longer match. "
                        "This is NOT 'no changes'; seed the baseline again with the dispatch input."]

    def shown(e):
        return e["name"] if e.get("name") else "a private package in %s" % e["org"]
    lines, bad = [], 0
    for k in sorted(set(base) & set(cur), key=lambda k: (shown(cur[k]), k)):
        b, c = base[k], cur[k]
        if b["visibility"] != c["visibility"]:
            if b["version"] == c["version"]:
                bad += 1
                lines.append("FINDING %s: visibility %s -> %s while the chart version stayed %s" % (shown(c), b["visibility"], c["visibility"], c["version"]))
            else:
                lines.append("note %s: visibility %s -> %s with version %s -> %s" % (shown(c), b["visibility"], c["visibility"], b["version"], c["version"]))
    for word, x, y in (("new", cur, base), ("gone", base, cur)):
        for name, n in sorted(collections.Counter(shown(x[k]) for k in set(x) - set(y)).items()):
            lines.append("note %s: %s since the baseline%s" % (name, word, " (%d)" % n if n > 1 else ""))
    lines.append("compared %d package(s) present in both; %d finding(s)" % (len(set(base) & set(cur)), bad))
    return (FINDINGS if bad else OK), lines


def main(argv=None, client=None):
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("audit")
    a.add_argument("--allowlist", required=True)
    a.add_argument("--windows", required=True)
    a.add_argument("--out-map", required=True)
    a.add_argument("--orgs", default=",".join(DEFAULT_ORGS))
    a.add_argument("--now", default=None, help="the instant the run decides windows against (ISO timestamp with a zone); default: the wall clock")
    a.add_argument("--today", default=None, help="a bare date YYYY-MM-DD: the run's clock is 00:00:00 UTC of that day; mutually exclusive with --now")
    a.add_argument("--show-private-names", action="store_true", help="print private names; for a local run only")
    c = sub.add_parser("changes")
    c.add_argument("--baseline", required=True)
    c.add_argument("--current", required=True)
    args = ap.parse_args(argv)
    out = []
    if args.cmd == "changes":
        rc, lines = run_changes(args.baseline, args.current)
        text = "## Visibility change audit: exit %d\n\n" % rc + "\n".join("- " + l for l in lines)
    else:
        show = args.show_private_names
        try:
            if show and os.environ.get("GITHUB_ACTIONS"):
                show = False
                raise Broken("--show-private-names is refused inside GitHub Actions: the log there is public")
            allow, windows = load_allowlist(args.allowlist), load_windows(args.windows)
            if args.now and args.today:
                raise Broken("--now and --today are mutually exclusive")
            # How a run decides "now": --now, else --today (00:00:00 UTC of that date), else the wall clock in UTC,
            # truncated to the second so a bare-date end of 23:59:59 has no sub-second gap after it.
            now = (parse_when(args.now, "--now") if args.now else parse_when(args.today, "--today") if args.today
                   else datetime.datetime.now(UTC).replace(microsecond=0))
            if client is None:
                client = Client({o: os.environ.get(token_env(o), "") for o in DEFAULT_ORGS + [x for x in args.orgs.split(",") if x]},
                                os.environ.get("GITHUB_API_URL", "https://api.github.com"),
                                packages_token=os.environ.get(PACKAGES_TOKEN_ENV, ""))
            rep, full = run_audit(client, [o for o in args.orgs.split(",") if o], allow, windows, now)
        except Broken as e:
            rep = Report()
            rep.failures.append(str(e))
            full = {}
        if full and rep.rc() != BROKEN:
            try:
                m = public_map(full, os.environ.get(PACKAGES_TOKEN_ENV, ""))
                m["generated"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
                with open(args.out_map, "w") as f:
                    json.dump(m, f, indent=1, sort_keys=True)
            except Broken as e:
                rep.failures.append(str(e))
        rc = rep.rc()
        text = summary(rep, getattr(client, "calls", None), show)
    print(text)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as f:
            f.write(text + "\n")
    return rc


if __name__ == "__main__":
    sys.exit(main())
