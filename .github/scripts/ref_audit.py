#!/usr/bin/env python3
"""Audit the shared-workflow REF CONTRACT across the Krateo organisations. It reports and fails; it changes nothing.

    ref_audit.py [--orgs a,b,c] [--out-uses F]        (env: PINNED_USES_REF, REF_AUDIT_TOKEN_<ORG>)

THE CONTRACT (krateo-blueprints/charts PUBLISHING.md rule 9) has three legal forms of a reusable-workflow `uses:`:
    @<40-hex> # X.Y.Z                    default
    @<40-hex> # main YYYY-MM-DD         transitional
    @main # floating: YYYY-MM-DD <why>   a RECORDED exception; krateo orgs only; refused for the publisher and
                                         inside any `on: workflow_call` file

THIS FILE DOES NOT IMPLEMENT THAT CONTRACT. The checker is krateo-blueprints/charts' `pinned-uses.yaml`, which is a
reusable workflow and so cannot be pointed at another repository (it checks out ITS CALLER). Its logic is one inline
python heredoc. This audit FETCHES that file at the commit in PINNED_USES_REF, EXTRACTS the heredoc byte for byte,
and RUNS it once per repository, in a checkout of that repository, with CALLER=<org>/<repo> exactly as the reusable
sets it. The verdict is the checker's: its exit code and its `::error::` lines. Nothing here parses a ref. A second
parser would agree today and drift tomorrow; this one cannot drift, it moves when the pin moves.

The one thing counted here independently is the per-form tally of `uses:` lines, which the checker does not print.
It is INFORMATIONAL and never decides a verdict, but its total must equal the checker's own "reusable-workflow uses"
number for every repository, else the instruments disagree and the run is exit 2.

EXIT CODES: 0 clean, 1 findings, 2 broken measurement. 2 wins over 1. Zero repos for an org, zero workflow files
in total, an unreadable file (the checker crashes or prints no summary), a failed clone, an auth failure, a failed
fetch of the checker, a tally that disagrees with the checker: all 2. A broken audit must never read as a clean estate.
AUTH: one short-lived GitHub App installation token per org (REF_AUDIT_TOKEN_<ORG>), used for the repo listing and
for `git clone`. The App needs `contents: read` as well as metadata (see ref-audit.yaml).
SCOPE: the checker enforces more than the ref contract (bare chart push, cross-org `secrets: inherit`, pin-comment
agreement). All of it is reported, grouped by rule; the header names the counts per rule, never one rule's name.
"""
import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request

OK, FINDINGS, BROKEN = 0, 1, 2
DEFAULT_ORGS = ["krateo-platformops", "krateo-blueprints", "krateo-agentiko"]
CHECKER_REPO, CHECKER_PATH = "krateo-blueprints/charts", ".github/workflows/pinned-uses.yaml"
SUMMARY = re.compile(r"(\d+) file\(s\), (\d+) reusable-workflow uses, (\d+) not pinned .*?(\d+) floating")
# Informational only (see the module doc): the line shapes the per-form tally recognises.
TALLY_USES = re.compile(r"""^\s*(?:-\s+)?uses:\s*(['"]?)([^'"\s#]+)\1\s*(?:#\s*(.*?))?\s*$""")
FORMS = ("sha # X.Y.Z", "sha # main DATE", "floating (recorded)", "other (a finding)")


class Broken(Exception):
    pass


class AuthBroken(Broken):
    pass


def token_env(org):
    return "REF_AUDIT_TOKEN_" + org.upper().replace("-", "_")


class Client:
    """The network. Tests substitute a fake with the same three methods."""

    def __init__(self, tokens, api="https://api.github.com"):
        self.tokens, self.api, self.calls = tokens, api.rstrip("/"), 0

    def token_for(self, org):
        t = self.tokens.get(org)
        if not t:
            raise AuthBroken("AUTH: no credential for %s (%s is empty or unset; the App token for that org was not minted)" % (org, token_env(org)))
        return t

    def _req(self, url, org):
        r = urllib.request.Request(url, headers={"Authorization": "Bearer " + self.token_for(org), "Accept": "application/vnd.github+json", "User-Agent": "krateo-ref-audit"})
        try:
            with urllib.request.urlopen(r, timeout=60) as resp:
                return resp.status, resp.read().decode()
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode()
        except (urllib.error.URLError, OSError) as e:
            raise Broken("network failure for %s: %s" % (url, e))

    def list_repos(self, org):
        out, page = [], 1
        while True:
            self.calls += 1
            st, body = self._req("%s/orgs/%s/repos?type=all&per_page=100&page=%d" % (self.api, org, page), org)
            if st == 401:
                raise AuthBroken("AUTH: the credential for %s was REJECTED (HTTP 401: expired or revoked)" % org)
            if st == 403 and "rate limit" not in body.lower():
                raise AuthBroken("AUTH: the credential for %s is INSUFFICIENTLY SCOPED (HTTP 403: %s)" % (org, body[:100]))
            if st != 200:
                raise Broken("listing %s repos -> HTTP %s (%s)" % (org, st, body[:120]))
            try:
                rows = json.loads(body)
            except ValueError:
                raise Broken("listing %s repos -> unparseable body" % org)
            if not isinstance(rows, list):
                raise Broken("listing %s repos did not return a list" % org)
            out += [{"name": r["name"], "archived": bool(r.get("archived"))} for r in rows]
            if len(rows) < 100:
                return out
            page += 1

    def clone(self, org, repo, dest):
        """Shallow clone with the org's token. The token travels in git's environment config, never argv."""
        tok = self.token_for(org)
        import base64
        hdr = "AUTHORIZATION: basic " + base64.b64encode(("x-access-token:" + tok).encode()).decode()
        env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="http.extraheader", GIT_CONFIG_VALUE_0=hdr)
        try:
            p = subprocess.run(["git", "clone", "--quiet", "--depth", "1", "https://github.com/%s/%s.git" % (org, repo), dest],
                               capture_output=True, text=True, timeout=600, env=env)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise Broken("git clone %s/%s failed: %s" % (org, repo, e))
        if p.returncode != 0:
            err = p.stderr.replace(tok, "***").strip()[:200]
            if "403" in err or "401" in err or "Authentication" in err:
                raise AuthBroken("AUTH: git clone %s/%s refused (%s)" % (org, repo, err))
            raise Broken("git clone %s/%s exited %d (%s)" % (org, repo, p.returncode, err))

    def fetch_checker(self, sha):
        url = "https://raw.githubusercontent.com/%s/%s/%s" % (CHECKER_REPO, sha, CHECKER_PATH)
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "krateo-ref-audit"}), timeout=60) as resp:
                return resp.read().decode()
        except (urllib.error.URLError, OSError) as e:
            raise Broken("cannot fetch the checker %s: %s" % (url, e))


def extract_checker(workflow_text):
    """The inline python heredoc of pinned-uses.yaml, de-indented exactly as YAML's block scalar does."""
    lines = workflow_text.split("\n")
    starts = [i for i, l in enumerate(lines) if re.match(r"^\s*python3 -I - <<'PY'\s*$", l)]
    if len(starts) != 1:
        raise Broken("the checker file has %d `python3 -I - <<'PY'` heredocs, expected exactly 1: its layout changed, re-read it before moving the pin" % len(starts))
    i = starts[0]
    end = next((k for k in range(i + 1, len(lines)) if lines[k].strip() == "PY"), None)
    if end is None:
        raise Broken("the checker's heredoc has no PY terminator")
    ind = len(lines[end]) - len(lines[end].lstrip(" "))
    body = []
    for l in lines[i + 1:end]:
        if l.strip() and not l.startswith(" " * ind):
            raise Broken("a checker line is indented less than its terminator")
        body.append(l[ind:])
    src = "\n".join(body) + "\n"
    try:
        compile(src, "pinned-uses-heredoc", "exec")
    except SyntaxError as e:
        raise Broken("the extracted checker does not compile: %s" % e)
    if "reusable-workflow uses" not in src:
        raise Broken("the extracted checker no longer prints the summary line this audit reads")
    return src


RULES = ("ref contract (PUBLISHING.md rule 9)", "bare chart push (rule 14)", "shared chart-push action pin (rule 14)",
         "cross-org secrets inherit", "pin comment disagrees with the pin", "unclassified")


def classify(msg):
    """Which of the checker's rules produced an `::error::` line. A label for READING only: the verdict is the
    checker's exit code. Text it does not recognise lands in `unclassified`, counted and shown, never dropped."""
    if "`secrets: inherit`" in msg:
        return RULES[3]
    if re.search(r"a bare `(helm|oras) push`", msg):
        return RULES[1]
    if "shared chart-push action" in msg:
        return RULES[2]
    if re.search(r"names \S+ of \S+, but the pin at", msg):
        return RULES[4]
    if re.search(r"40-hex commit SHA|has comment|floats|floating|reusable workflow", msg):
        return RULES[0]
    return RULES[5]


class Report:
    def __init__(self):
        self.failures, self.findings, self.notes = [], [], []
        self.orgs = {}
        self.forms = {f: 0 for f in FORMS}
        self.totals = {"repos": 0, "archived": 0, "no workflows": 0, "files": 0, "uses": 0, "floating": 0}
        self.uses = []

    def by_rule(self):
        out = {r: [] for r in RULES}
        for f in self.findings:
            out[classify(f.split(": ", 1)[1] if ": " in f else f)].append(f)
        return out

    def rc(self):
        return BROKEN if self.failures else FINDINGS if self.findings else OK


def tally(path, org, repo, rep):
    """Per-form counts of reusable-workflow uses; informational. Returns how many it counted."""
    n = 0
    for ln, line in enumerate(open(path, encoding="utf-8").read().split("\n"), 1):
        m = TALLY_USES.match(line)
        if not m or m.group(2).startswith(("./", "docker://")) or "/.github/workflows/" not in m.group(2):
            continue
        target, comment = m.group(2), (m.group(3) or "").strip()
        ref = target.rpartition("@")[2] if "@" in target else ""
        sha = re.fullmatch(r"[0-9a-f]{40}", ref) is not None
        form = ("sha # X.Y.Z" if sha and re.fullmatch(r"\d+\.\d+\.\d+", comment) else
                "sha # main DATE" if sha and re.fullmatch(r"main \d{4}-\d{2}-\d{2}", comment) else
                "floating (recorded)" if not sha and comment.startswith("floating:") else "other (a finding)")
        rep.forms[form] += 1
        rep.uses.append({"org": org, "repo": repo, "file": ".github/workflows/" + os.path.basename(path), "line": ln,
                         "target": target, "comment": comment, "form": form})
        n += 1
    return n


def run_audit(client, orgs, checker_src, work):
    rep = Report()
    for org in orgs:
        try:
            repos = client.list_repos(org)
        except Broken as e:
            rep.failures.append("%s: %s" % (org, e))
            continue
        if not repos:
            rep.failures.append("%s: ZERO repositories listed; an organisation with nothing to audit is a broken measurement, not a clean one" % org)
            continue
        live = [r["name"] for r in repos if not r["archived"]]
        rep.totals["repos"] += len(live)
        rep.totals["archived"] += len(repos) - len(live)
        rep.orgs[org] = {"repos": len(live), "archived": len(repos) - len(live), "uses": 0, "findings": 0}
        if not live:
            rep.failures.append("%s: every repository is archived; nothing was audited" % org)
            continue
        for name in sorted(live):
            dest = os.path.join(work, org, name)
            try:
                client.clone(org, name, dest)
            except Broken as e:
                rep.failures.append("%s/%s: %s" % (org, name, e))
                continue
            wf = os.path.join(dest, ".github", "workflows")
            files = sorted(os.path.join(wf, f) for f in os.listdir(wf) if f.endswith((".yaml", ".yml"))) if os.path.isdir(wf) else []
            if not files:
                rep.totals["no workflows"] += 1
                continue
            before = len(rep.uses)
            try:
                counted = sum(tally(f, org, name, rep) for f in files)
            except (OSError, UnicodeDecodeError) as e:
                rep.failures.append("%s/%s: UNREADABLE workflow file (%s)" % (org, name, e))
                del rep.uses[before:]
                continue
            p = subprocess.run([sys.executable, "-I", "-"], input=checker_src, capture_output=True, text=True, cwd=dest, timeout=600,
                               env={"PATH": os.environ.get("PATH", ""), "HOME": os.environ.get("HOME", ""), "CALLER": "%s/%s" % (org, name), "GIT_TERMINAL_PROMPT": "0"})
            m = SUMMARY.search(p.stdout)
            errs = [l[len("::error::"):] if l.startswith("::error::") else l.split("::", 2)[2] for l in p.stdout.splitlines() if l.startswith("::error")]
            if p.returncode not in (0, 1, 2) or not m:
                rep.failures.append("%s/%s: the checker exited %d with no readable summary (a crash is a broken measurement): %s" % (org, name, p.returncode, (p.stderr or p.stdout)[-200:].strip()))
                del rep.uses[before:]
                continue
            nfiles, nuses, nbad, nfloat = (int(x) for x in m.groups())
            if nuses != counted:
                rep.failures.append("%s/%s: the checker counted %d reusable-workflow uses and this audit's tally counted %d; the two instruments disagree, so neither is trusted" % (org, name, nuses, counted))
                del rep.uses[before:]
                continue
            rep.totals["files"] += nfiles
            rep.totals["uses"] += nuses
            rep.totals["floating"] += nfloat
            rep.orgs[org]["uses"] += nuses
            if p.returncode == 2:
                rep.failures.append("%s/%s: the checker reported a FAILED MEASUREMENT: %s" % (org, name, "; ".join(errs) or "no detail"))
            elif p.returncode == 1:
                rep.orgs[org]["findings"] += max(1, len(errs))
                for e in errs or ["the checker exited 1 and named nothing"]:
                    rep.findings.append("%s/%s: %s" % (org, name, e))
    if rep.totals["files"] == 0:
        rep.failures.append("ZERO workflow files were read in total; a check that read nothing has checked nothing")
    return rep


def checker_identity(ref, checker_src):
    """Which checker produced the verdict: the charts commit fetched, and the sha256 of the exact bytes handed to the
    interpreter (checker_src encoded as UTF-8, which is what subprocess.run(text=True) writes to its stdin)."""
    return "checker: %s@%s %s heredoc sha256:%s" % (CHECKER_REPO, ref, os.path.basename(CHECKER_PATH),
                                                    hashlib.sha256(checker_src.encode("utf-8")).hexdigest())


def summary(rep, calls=None, identity=None):
    rc = rep.rc()
    head = {0: "PASS", 1: "FINDINGS", 2: "MEASUREMENT FAILURE (exit 2: the audit itself is broken)"}[rc]
    t = rep.totals
    L = ["## Ref audit: %s" % head, "",
         "Evidence the audit ran: %d repos scanned (%d archived and skipped, %d with no workflow files), %d workflow files read, %d reusable-workflow `uses:` lines examined, "
         "%d recorded float(s), %d finding(s), %d measurement failure(s)%s." % (t["repos"], t["archived"], t["no workflows"], t["files"], t["uses"], t["floating"],
                                                                                 len(rep.findings), len(rep.failures), "" if calls is None else "; %d REST call(s)" % calls), "",
         ] + ([identity, ""] if identity else []) + [
         "Per form (informational tally; the verdict is the checker's): " + ", ".join("%s %d" % (f, rep.forms[f]) for f in FORMS), "",
         "| org | repos | uses | findings |", "|---|---|---|---|"]
    for o, c in rep.orgs.items():
        L.append("| %s | %d | %d | %d |" % (o, c["repos"], c["uses"], c["findings"]))
    auth = [f for f in rep.failures if "AUTH:" in f]
    L.insert(2, "Authentication: %s." % ("%d failure(s) were AUTH (no, rejected or insufficiently scoped credential); this is exit 2, not a clean estate" % len(auth) if auth else "no authentication failure"))
    if rep.findings:
        groups = rep.by_rule()
        L.insert(3, "Scope: this audit reports EVERYTHING the pinned checker enforces, not only the ref contract. Findings by rule: %s." % ", ".join(
            "%s %d" % (r, len(groups[r])) for r in RULES if groups[r]))
    if rep.failures:
        L += ["", "### Measurement failures (exit 2)"] + ["- " + r for r in rep.failures]
    if rep.findings:
        for r in RULES:
            if groups[r]:
                L += ["", "### Findings (exit 1): %s, %d" % (r, len(groups[r]))] + ["- " + x for x in groups[r]]
    L += ["", "RESULT: exit %d" % rc]
    return "\n".join(L)


def main(argv=None, client=None, checker_src=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--orgs", default=",".join(DEFAULT_ORGS))
    ap.add_argument("--out-uses", default=None, help="write every examined uses: line with its form (JSON)")
    args = ap.parse_args(argv)
    orgs = [o for o in args.orgs.split(",") if o]
    try:
        if client is None:
            client = Client({o: os.environ.get(token_env(o), "") for o in orgs}, os.environ.get("GITHUB_API_URL", "https://api.github.com"))
        identity = None
        if checker_src is None:
            ref = os.environ.get("PINNED_USES_REF", "").strip()
            if not re.fullmatch(r"[0-9a-f]{40}", ref):
                raise Broken("PINNED_USES_REF is %r, not a 40-hex commit of %s" % (ref, CHECKER_REPO))
            checker_src = extract_checker(client.fetch_checker(ref))
            identity = checker_identity(ref, checker_src)
        if not orgs:
            raise Broken("no organisations to audit")
        with tempfile.TemporaryDirectory() as work:
            rep = run_audit(client, orgs, checker_src, work)
    except Broken as e:
        rep = Report()
        rep.failures.append(str(e))
    if args.out_uses and rep.uses:
        with open(args.out_uses, "w") as f:
            json.dump(rep.uses, f, indent=1)
    text = summary(rep, getattr(client, "calls", None), identity)
    print(text)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as f:
            f.write(text + "\n")
    return rep.rc()


if __name__ == "__main__":
    sys.exit(main())
