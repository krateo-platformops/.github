#!/usr/bin/env python3
"""visibility_audit.py: the rule, the two sources, the exit-code split, the baseline, the windows, and mutants.

    python3 .github/scripts/visibility_audit_test.py [repo-root]

The script is run AS WRITTEN against a fake client (the GitHub API is whatever an arm says it is). Each
mutant is a one-line textual change to the script's own source, applied to a fresh copy, and must be caught
by the arm AIMED at it, not merely by some arm. Exit 2 when the script or a fixture cannot be loaded: a
setup failure must not look like a subject failure.
"""
import datetime
import json
import os
import subprocess
import sys
import tempfile

ROOT = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else ".")
SRC_PATH = os.path.join(ROOT, ".github", "scripts", "visibility_audit.py")
try:
    SRC = open(SRC_PATH).read()
except OSError as err:
    print("FAILED MEASUREMENT: cannot read %s: %s" % (SRC_PATH, err))
    sys.exit(2)

UTC = datetime.timezone.utc
TODAY = datetime.datetime(2026, 12, 1, tzinfo=UTC)  # the audit's clock is an aware UTC datetime


def load(src):
    ns = {"__name__": "va"}
    exec(compile(src, "visibility_audit.py", "exec"), ns)
    return ns


class Fake:
    """repos/listing/probes/charts per org. `probe` maps package name -> object (absent = 404)."""

    def __init__(self, orgs):
        self.orgs, self.calls, self.Broken = orgs, 0, None

    def paginate(self, path):
        org = path.split("/")[2]
        kind = "repos" if "/repos" in path else "listing"
        v = self.orgs[org][kind]
        if isinstance(v, Exception):
            raise v
        return v

    def get(self, path):
        parts = path.split("/")
        org, name = parts[2], parts[-1].replace("%2F", "/")
        o = self.orgs[org]["probe"].get(name)
        return (200, o) if o else (404, {})

    def chart_paths(self, org, repos):
        return {r: [p for p in self.orgs[org].get("charts", {}).get(r, {})] for r in repos}

    def raw(self, org, repo, path):
        return self.orgs[org]["charts"][repo][path]


def pkg(name, vis, repo=None, count=3):
    return {"name": name, "visibility": vis, "version_count": count,
            "repository": {"name": repo} if repo else None}


def repo(name, private):
    return {"name": name, "private": private}


def org(repos, packages, listing=None, charts=None):
    probe = {p["name"]: p for p in packages}
    return {"repos": repos, "probe": probe, "charts": charts or {},
            "listing": [p for p in packages if p["name"] in (listing if listing is not None else probe)]}


def one(repos, packages, **kw):
    return Fake({"o": org(repos, packages, **kw)})


ALLOW = [{"name": "krateo-acmp", "reason": "owner-set permanent exception"}]
NOWIN = []


def go(ns, fake, allow=ALLOW, windows=NOWIN, orgs=("o",), now=TODAY):
    rep, full = ns["run_audit"](fake, list(orgs), allow, windows, now)
    return rep.rc(), rep, full


def text(rep):
    return "\n".join(rep.findings + rep.failures + rep.notes)


def window(repo_, start, end):
    # dates here are WHOLE UTC DAYS, the meaning a bare date has in a windows file
    return {"repo": repo_, "start": datetime.datetime.combine(start, datetime.time(0, 0, 0), UTC),
            "end": datetime.datetime.combine(end, datetime.time(23, 59, 59), UTC), "reason": "rename in flight"}


D = datetime.date
ARMS = []

ARMS_RUN = 0

# The number of arms this suite runs. A suite that silently stops running an arm looks exactly like a suite that
# passed, so the count is declared here and compared with the number actually executed (arms_guard, at the end).
# Adding or removing an arm means changing this number in the same commit, on purpose. Idea: oasgen-provider.
EXPECTED_ARMS = 46


def arms_guard(ran):
    """Print the count on every outcome; a mismatch is a broken instrument (exit 2, like VOID), never a finding."""
    print("arms: %d of %d" % (ran, EXPECTED_ARMS))
    if ran != EXPECTED_ARMS:
        print("UNREADABLE SUITE: it ran %d arms but declares %d. An arm was skipped or added, so a pass or a failure "
              "here says nothing about the arms that did not run. This is a broken instrument, not a failed check: "
              "do not edit the subject code to clear it; restore the arm, or change EXPECTED_ARMS if the arm list "
              "was changed on purpose." % (ran, EXPECTED_ARMS))
        sys.exit(2)



def arm(label):
    def deco(f):
        ARMS.append((label, f))
        return f
    return deco


@arm("rule: public repo + public package passes")
def _(ns):
    rc, rep, _m = go(ns, one([repo("a", False)], [pkg("a", "public", "a")]))
    return rc == 0 and not rep.findings


@arm("rule: public repo + PRIVATE package is a finding")
def _(ns):
    rc, rep, _m = go(ns, one([repo("a", False)], [pkg("a", "private", "a")]))
    return rc == 1 and "MISMATCH o/a" in text(rep) and "LEAK" not in text(rep)


@arm("rule: private repo + private package passes")
def _(ns):
    rc, rep, _m = go(ns, one([repo("a", True)], [pkg("a", "private", "a")]))
    return rc == 0


@arm("rule: private repo + PUBLIC package is a finding labelled LEAK")
def _(ns):
    rc, rep, _m = go(ns, one([repo("a", True)], [pkg("a", "public", "a")]))
    return rc == 1 and "LEAK o/a" in text(rep)


@arm("allowlist: a named entry WITH a reason downgrades the mismatch to a note carrying the reason")
def _(ns):
    rc, rep, _m = go(ns, one([repo("krateo-acmp", True)], [pkg("krateo-acmp", "public", "krateo-acmp")]))
    return rc == 0 and "owner-set permanent exception" in "\n".join(rep.notes)


def _allow_file(ns, entry):
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
        json.dump({"exceptions": [entry]}, f)
    try:
        ns["load_allowlist"](f.name)
        return None
    except ns["Broken"] as e:
        return str(e)
    finally:
        os.unlink(f.name)


@arm("allowlist: an entry WITHOUT a reason is refused (the audit fails, exit 2 path)")
def _(ns):
    return ("NO REASON" in (_allow_file(ns, {"name": "krateo-acmp"}) or "")
            and "NO REASON" in (_allow_file(ns, {"name": "krateo-acmp", "reason": "  "}) or "")
            and _allow_file(ns, {"name": "krateo-acmp", "reason": "why"}) is None)


@arm("allowlist: an entry without a reason fails the whole run with exit 2 through main()")
def _(ns):
    d = tempfile.mkdtemp()
    al, wi, mp = [os.path.join(d, n) for n in ("a.json", "w.json", "m.json")]
    json.dump({"exceptions": [{"name": "x"}]}, open(al, "w"))
    json.dump({"windows": []}, open(wi, "w"))
    import io, contextlib
    with contextlib.redirect_stdout(io.StringIO()):
      rc = ns["main"](["audit", "--allowlist", al, "--windows", wi, "--out-map", mp], client=one([repo("a", False)], [pkg("a", "public", "a")]))
    return rc == 2


@arm("A\\B + UNLINKED package: a finding (unauditable)")
def _(ns):
    rc, rep, _m = go(ns, one([repo("a", False)], [pkg("a", "public", "a"), pkg("stray", "public", "a")], listing=["a", "stray"]))
    # `stray` is in the listing and in the probe map, but derived from nothing: make it unprobeable too.
    f = one([repo("a", False)], [pkg("a", "public", "a")])
    f.orgs["o"]["listing"].append(pkg("stray", "public", None))
    rc, rep, _m = go(ns, f)
    return rc == 1 and "SOURCE DIFF A\\B (UNLINKED) o/stray" in text(rep)


@arm("A\\B + LINKED package: a counted note, rc unchanged, and the rule is still applied through the link")
def _(ns):
    f = one([repo("a", False)], [pkg("a", "public", "a")])
    f.orgs["o"]["listing"].append(pkg("stray", "public", "a"))
    rc, rep, m = go(ns, f)
    ok_note = rc == 0 and not rep.findings and "A\\B (linked) o/stray" in "\n".join(rep.notes) and m["o/stray"]["repo_visibility"] == "public"
    f2 = one([repo("a", True)], [pkg("a", "private", "a")])
    f2.orgs["o"]["listing"].append(pkg("stray", "public", "a"))
    rc2, rep2, _m = go(ns, f2)
    return ok_note and rc2 == 1 and "LEAK o/stray" in text(rep2)


@arm("B\\A non-empty: the package exists, the listing omits it (agentiko-mcp-server), reported as a finding")
def _(ns):
    f = one([repo("a", True), repo("agentiko-mcp-server", True)],
            [pkg("a", "private", "a"), pkg("agentiko-mcp-server", "private", None)], listing=["a"])
    rc, rep, _m = go(ns, f)
    return rc == 1 and "SOURCE DIFF B\\A o/agentiko-mcp-server" in text(rep) and "OMITS" in text(rep)


@arm("B\\A still gets the RULE applied: an omitted PUBLIC package of a private repo is a LEAK")
def _(ns):
    f = one([repo("a", True), repo("hidden", True)], [pkg("a", "private", "a"), pkg("hidden", "public", None)], listing=["a"])
    rc, rep, _m = go(ns, f)
    return "LEAK o/hidden" in text(rep)


@arm("charts: a charts/<name> package is derived from Chart.yaml (%2F probe) and its version enters the map")
def _(ns):
    f = one([repo("a", False)], [pkg("a", "public", "a"), pkg("charts/c", "public", "a")],
            charts={"a": {"charts/c/Chart.yaml": "apiVersion: v2\nname: c\nversion: 1.2.3\n"}})
    rc, rep, m = go(ns, f)
    return rc == 0 and m["o/charts/c"]["version"] == "1.2.3"


@arm("an org returning ZERO repos is exit 2")
def _(ns):
    rc, rep, _m = go(ns, one([], [pkg("a", "public", "a")]))
    return rc == 2 and "ZERO repos" in text(rep)


@arm("an org returning ZERO packages is exit 2")
def _(ns):
    f = one([repo("a", False)], [pkg("a", "public", "a")], listing=[])
    rc, rep, _m = go(ns, f)
    return rc == 2 and "ZERO packages" in text(rep)


@arm("a repo whose visibility cannot be determined is exit 2, not defaulted")
def _(ns):
    rc, rep, _m = go(ns, one([{"name": "a"}], [pkg("a", "public", "a")]))
    return rc == 2 and "UNDETERMINABLE" in text(rep)


@arm("measurement failure outranks findings: exit 2 even when a rule is also broken")
def _(ns):
    f = Fake({"o": org([repo("a", False)], [pkg("a", "private", "a")]), "p": org([], [])})
    rc, rep, _m = go(ns, f, orgs=("o", "p"))
    return rc == 2 and bool(rep.findings)


@arm("an unreadable API (an exception from the client) is exit 2")
def _(ns):
    f = one([repo("a", False)], [pkg("a", "public", "a")])
    f.orgs["o"]["repos"] = ns["Broken"]("HTTP 403")
    rc, rep, _m = go(ns, f)
    return rc == 2


@arm("window: an ACTIVE window downgrades the mismatch to an expected note")
def _(ns):
    f = one([repo("n-archive", True)], [pkg("n-archive", "public", "n-archive")])
    f2 = one([repo("n-archive", True)], [pkg("n", "public", "n-archive")], listing=["n"])
    rc, rep, _m = go(ns, f2, windows=[window("n-archive", D(2026, 11, 20), D(2026, 12, 20))])
    return rc == 0 and "EXPECTED (window" in "\n".join(rep.notes) and not rep.findings


@arm("window: an EXPIRED window is a finding again, and says so")
def _(ns):
    f2 = one([repo("n-archive", True)], [pkg("n", "public", "n-archive")], listing=["n"])
    rc, rep, _m = go(ns, f2, windows=[window("n-archive", D(2026, 11, 1), D(2026, 11, 30))])
    return rc == 1 and "EXPIRED" in text(rep) and "LEAK" in text(rep)


@arm("window: a window with NO END DATE fails validation")
def _(ns):
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
        json.dump({"windows": [{"repo": "n", "start": "2026-11-01", "reason": "x"}]}, f)
    try:
        ns["load_windows"](f.name)
        return False
    except ns["Broken"] as e:
        return "NO END DATE" in str(e)
    finally:
        os.unlink(f.name)


def _base(tmp, vis, ver, valid=True):
    p = os.path.join(tmp, "b.json")
    json.dump({"schema": 2, "key": "k", "packages": {"h1": {"org": "o", "name": "o/a", "visibility": vis, "version": ver}}}, open(p, "w"))
    return p


@arm("changes: a MISSING baseline is exit 2 and says NO BASELINE, not 'no changes'")
def _(ns):
    d = tempfile.mkdtemp()
    cur = _base(d, "public", "1")
    rc, lines = ns["run_changes"](os.path.join(d, "absent.json"), cur)
    out = "\n".join(lines)
    return rc == 2 and "NO BASELINE" in out and "no changes" not in out.replace("NOT 'no changes'", "")


@arm("changes: an EMPTY or corrupt baseline is also exit 2")
def _(ns):
    d = tempfile.mkdtemp()
    cur = _base(d, "public", "1")
    e = os.path.join(d, "e.json")
    open(e, "w").write("{}")
    c = os.path.join(d, "c.json")
    open(c, "w").write("not json")
    return ns["run_changes"](e, cur)[0] == 2 and ns["run_changes"](c, cur)[0] == 2


@arm("changes: visibility flipped while the chart version did not is a finding")
def _(ns):
    d = tempfile.mkdtemp()
    b = _base(d, "private", "1.0.0")
    c2 = os.path.join(d, "c2.json")
    json.dump({"schema": 2, "key": "k", "packages": {"h1": {"org": "o", "name": "o/a", "visibility": "public", "version": "1.0.0"}}}, open(c2, "w"))
    rc, lines = ns["run_changes"](b, c2)
    return rc == 1 and "FINDING o/a" in "\n".join(lines)


@arm("changes: a flip WITH a version change is a note; an identical map is exit 0 and reports what it compared")
def _(ns):
    d = tempfile.mkdtemp()
    b = _base(d, "private", "1.0.0")
    c2 = os.path.join(d, "c2.json")
    json.dump({"schema": 2, "key": "k", "packages": {"h1": {"org": "o", "name": "o/a", "visibility": "public", "version": "1.1.0"}}}, open(c2, "w"))
    rc1, _l = ns["run_changes"](b, c2)
    rc2, l2 = ns["run_changes"](b, b)
    return rc1 == 0 and rc2 == 0 and "compared 1 package" in "\n".join(l2)


@arm("summary: a PASS still states repos, packages per source and findings")
def _(ns):
    rc, rep, _m = go(ns, one([repo("a", False)], [pkg("a", "public", "a")]))
    s = ns["summary"](rep, 7)
    return rc == 0 and "1 repos audited" in s and "A-minus-B 0" in s and "B-minus-A 0" in s and "1 via the listing (A)" in s and "1 via per-name probe (B)" in s and "0 finding(s)" in s and "RESULT: exit 0" in s


def _real(ns, tokens, status=None, body=""):
    """The REAL Client, with the network replaced by a canned answer (or none: nothing is sent without a credential)."""
    class C(ns["Client"]):
        def _req(self, url, org, data=None):
            self.token_for(org)  # the real credential gate runs first, exactly as in production
            return status, body
    return C(tokens)


def _auth_run(ns, client):
    rep, _full = ns["run_audit"](client, ["o"], ALLOW, NOWIN, TODAY)
    return rep, ns["summary"](rep)


@arm("AUTH: a MISSING credential is exit 2, named AUTH, and the summary says so")
def _(ns):
    rep, s = _auth_run(ns, _real(ns, {}))
    return rep.rc() == 2 and "no credential for o" in text(rep) and "could NOT authenticate" in s and "RESULT: exit 2" in s


@arm("AUTH: an EXPIRED credential (401) is exit 2, named as rejected")
def _(ns):
    rep, s = _auth_run(ns, _real(ns, {"o": "t"}, 401, '{"message":"Bad credentials"}'))
    return rep.rc() == 2 and "REJECTED" in text(rep) and "could NOT authenticate" in s


@arm("AUTH: an INSUFFICIENTLY SCOPED credential (403) is exit 2, named as such, and a rate limit is not mistaken for it")
def _(ns):
    rep, s = _auth_run(ns, _real(ns, {"o": "t"}, 403, '{"message":"Resource not accessible by integration"}'))
    rl, _s = _auth_run(ns, _real(ns, {"o": "t"}, 403, '{"message":"API rate limit exceeded"}'))
    return rep.rc() == 2 and "INSUFFICIENTLY SCOPED" in text(rep) and "could NOT authenticate" in s and "INSUFFICIENTLY" not in text(rl) and rl.rc() == 2


@arm("AUTH: a 403 arriving from the PACKAGES endpoint (repos listing succeeds) is exit 2 naming the scope, not a finding, not a pass")
def _(ns):
    # The expected first-run state of krateo-pin-ci before packages: read is added: the token authenticates and the
    # repos call answers 200; only /packages is refused.
    class C(ns["Client"]):
        def _req(self, url, org, data=None):
            self.token_for(org)
            if "/packages" in url:
                return 403, '{"message":"You need at least read:packages scope or packages: read permission"}'
            return 200, json.dumps([repo("a", False)])
    c = C({"o": "t"})
    rep, s = _auth_run(ns, c)
    return (rep.rc() == 2 and not rep.findings and "INSUFFICIENTLY SCOPED" in text(rep) and "HTTP 403" in text(rep)
            and "could NOT authenticate" in s and "RESULT: exit 2" in s and "every org authenticated" not in s)


@arm("AUTH: a good run says every org authenticated, so the AUTH line is not a constant")
def _(ns):
    rc, rep, _m = go(ns, one([repo("a", False)], [pkg("a", "public", "a")]))
    return rc == 0 and "every org authenticated" in ns["summary"](rep)


@arm("AUTH: the packages token goes to the packages endpoint and nowhere else")
def _(ns):
    c = ns["Client"]({"o": "app"}, packages_token="pkgs")
    api, raw = c.api, c.rawhost
    use_pkgs = [api + "/orgs/o/packages?package_type=container&per_page=100&page=1", api + "/orgs/o/packages/container/charts%2Fx"]
    use_app = [api + "/orgs/o/repos?per_page=100&page=1", api + "/graphql", api + "/repos/o/packages/contents/x",
               raw + "/o/r/HEAD/chart/Chart.yaml", raw + "/orgs/o/packages/HEAD/Chart.yaml"]
    return all(c.credential(u, "o") == "pkgs" for u in use_pkgs) and all(c.credential(u, "o") == "app" for u in use_app)


@arm("AUTH: a MISSING packages token is exit 2 naming it, and never falls back to the App token")
def _(ns):
    class C(ns["Client"]):
        def _req(self, url, org, data=None):
            self.credential(url, org)
            return 200, json.dumps([repo("a", False)])
    rep, s = _auth_run(ns, C({"o": "app"}))
    return rep.rc() == 2 and "VISIBILITY_AUDIT_PACKAGES_TOKEN" in text(rep) and "could NOT authenticate" in s


@arm("CLI: no credential in the environment is exit 2, never a pass")
def _(ns):
    d = tempfile.mkdtemp()
    al, wi = os.path.join(d, "a.json"), os.path.join(d, "w.json")
    json.dump({"exceptions": ALLOW}, open(al, "w"))
    json.dump({"windows": []}, open(wi, "w"))
    env = {k: v for k, v in os.environ.items() if not k.startswith("VISIBILITY_AUDIT_") and k != "GITHUB_STEP_SUMMARY"}
    r = subprocess.run([sys.executable, "-I", SRC_PATH, "audit", "--allowlist", al, "--windows", wi, "--out-map", os.path.join(d, "m")],
                       capture_output=True, text=True, env=env)
    return r.returncode == 2 and "no credential for" in r.stdout and "could NOT authenticate" in r.stdout


def _run_main(ns, client, env, extra=()):
    """main() with a fake client -> (rc, stdout, the map as text or None)."""
    import contextlib, io
    d = tempfile.mkdtemp()
    al, wi, mp = [os.path.join(d, n) for n in ("a.json", "w.json", "m.json")]
    json.dump({"exceptions": ALLOW}, open(al, "w"))
    json.dump({"windows": []}, open(wi, "w"))
    drop = ("GITHUB_ACTIONS", "GITHUB_STEP_SUMMARY", "VISIBILITY_AUDIT_PACKAGES_TOKEN")
    old = {k: os.environ.pop(k) for k in drop if k in os.environ}
    os.environ.update(env)
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out):
            rc = ns["main"](["audit", "--allowlist", al, "--windows", wi, "--out-map", mp, "--orgs", ",".join(client.orgs)] + list(extra), client=client)
    finally:
        for k in env:
            os.environ.pop(k, None)
        os.environ.update(old)
    return rc, out.getvalue(), open(mp).read() if os.path.exists(mp) else None


KEY = {"VISIBILITY_AUDIT_PACKAGES_TOKEN": "s3cret"}


def _mixed():
    """Org `o` holds private and public things in every row kind; org `q` has a PUBLIC repo named like a private one."""
    f = Fake({"o": org([repo("hush", True), repo("open", False), repo("quiet", True)],
                       [pkg("hush", "private", "hush"), pkg("open", "public", "open"), pkg("quiet", "private", "quiet"),
                        pkg("linked-x", "private", "hush"), pkg("seen-y", "public", "open")], listing=["hush", "open"]),
              "q": org([repo("hush", False)], [pkg("hush", "public", "hush"), pkg("hush-tool", "public", "hush")], listing=["hush"])})
    f.orgs["o"]["listing"] += [pkg("linked-x", "private", "hush"), pkg("stray-z", "private", None), pkg("seen-y", "public", "open")]
    f.orgs["q"]["listing"] += [pkg("hush-tool", "public", "hush")]
    return f


@arm("PRIVATE: no private package or repository name reaches the output or the map; counts and public rows do")
def _(ns):
    rc, out, mp = _run_main(ns, _mixed(), KEY)
    o_part = out.replace("q/hush-tool -> repo hush", "")
    return (rc == 1 and not any(n in o_part + mp.replace('"q/hush', "") for n in ("hush", "quiet", "linked-x", "stray-z"))
            and "o/seen-y -> repo open" in out and "q/hush-tool -> repo hush" in out and '"o/open"' in mp
            and "SOURCE DIFF A\\B (UNLINKED) o: 1 private, names withheld" in out and "SOURCE DIFF B\\A o: 1 private, names withheld" in out)


@arm("PRIVATE: a LEAK is still a finding, counted by kind, without naming the private repository")
def _(ns):
    rc, out, _m = _run_main(ns, one([repo("hush", True)], [pkg("hush", "public", "hush")]), KEY)
    return rc == 1 and "LEAK o: 1 private, names withheld" in out and "o/hush" not in out


@arm("PRIVATE: an API error that quotes a private name is withheld, percent-encoded or long, and stays exit 2")
def _(ns):
    f = one([repo("hush", True), repo("open", False)], [pkg("open", "public", "open")],
            charts={"hush": {"Chart.yaml": "name: veiled\nversion: 1.0.0\n"}})
    f.get = lambda path: (_ for _ in ()).throw(ns["Broken"]("GET %s -> HTTP 500 (%s)" % (path, "x" * 700)))
    rc, out, mp = _run_main(ns, f, KEY)
    return rc == 2 and mp is None and "names withheld" in out and "hush" not in out and "veiled" not in out


@arm("PRIVATE: --show-private-names prints them locally and is refused inside GitHub Actions")
def _(ns):
    _rc, local, _m = _run_main(ns, _mixed(), KEY, ["--show-private-names"])
    rc, ci, mp = _run_main(ns, _mixed(), dict(KEY, GITHUB_ACTIONS="true"), ["--show-private-names"])
    return "o/stray-z" in local and rc == 2 and mp is None and "refused inside GitHub Actions" in ci and "stray-z" not in ci


@arm("PRIVATE: with no key to hash names, no map is written and the run is exit 2")
def _(ns):
    rc, out, mp = _run_main(ns, _mixed(), {})
    return rc == 2 and mp is None and "no key to hash" in out


@arm("PRIVATE: a private package turning public still lines up with the baseline and is named once public")
def _(ns):
    d = tempfile.mkdtemp()
    def m(vis, secret="s"):
        p = os.path.join(d, vis + secret)
        json.dump(ns["public_map"]({"o/hush": {"visibility": vis, "version": "1", "repo": "hush", "repo_visibility": vis}}, secret), open(p, "w"))
        return p
    rc1, l1 = ns["run_changes"](m("private"), m("public"))
    rc2, l2 = ns["run_changes"](m("public"), m("private"))
    rc3, l3 = ns["run_changes"](m("private"), m("private", "rotated"))
    return (rc1 == 1 and "FINDING o/hush" in l1[0] and rc2 == 1 and "FINDING a private package in o" in l2[0] and "hush" not in "".join(l2)
            and rc3 == 2 and "NOT COMPARABLE" in l3[0])


# ---- hour-granular windows (the audit runs at 03:47 UTC; a maintenance window is a few daytime hours)
def load_win(ns, entries):
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
        json.dump({"windows": entries}, f)
    try:
        return ns["load_windows"](f.name)
    finally:
        os.unlink(f.name)


def W(start, end):
    return {"repo": "n-archive", "start": start, "end": end, "reason": "recut"}


def at(h, m=0, day=2):
    return datetime.datetime(2026, 12, day, h, m, tzinfo=UTC)


def mismatch_at(ns, entries, now):
    f2 = one([repo("n-archive", True)], [pkg("n", "public", "n-archive")], listing=["n"])
    return go(ns, f2, windows=load_win(ns, entries), now=now)


HOURS = [W("2026-12-02T09:00Z", "2026-12-02T15:00:00+00:00")]


@arm("hours: a window 09:00Z..15:00Z is ACTIVE at 12:00Z and downgrades the mismatch to a note")
def _(ns):
    rc, rep, _m = mismatch_at(ns, HOURS, at(12))
    return rc == 0 and "EXPECTED (window" in "\n".join(rep.notes) and not rep.findings


@arm("hours: the same window at 03:47Z, BEFORE it opens, is a FINDING (NOT YET STARTED)")
def _(ns):
    rc, rep, _m = mismatch_at(ns, HOURS, at(3, 47))
    return rc == 1 and "NOT YET STARTED" in text(rep) and "LEAK" in text(rep) and "EXPECTED" not in text(rep)


@arm("hours: the same window at 15:01Z, AFTER it closes, is a FINDING (EXPIRED)")
def _(ns):
    rc, rep, _m = mismatch_at(ns, HOURS, at(15, 1))
    return rc == 1 and "EXPIRED" in text(rep) and "EXPECTED" not in text(rep)


@arm("hours: a BARE-DATE window still covers its whole UTC day, 00:00:00 and 23:59:59, and not the day around it")
def _(ns):
    day = [W("2026-12-02", "2026-12-02")]
    edge = datetime.datetime(2026, 12, 2, 23, 59, 59, tzinfo=UTC)
    ins = [mismatch_at(ns, day, n)[0] for n in (at(0, 0), at(3, 47), edge)]
    out = [mismatch_at(ns, day, n)[0] for n in (at(23, 59, 1) - datetime.timedelta(days=1), edge + datetime.timedelta(seconds=1))]
    return ins == [0, 0, 0] and out == [1, 1]


@arm("hours: a timestamp with NO TIMEZONE is Broken, never an assumed zone, and the CLI exits 2")
def _(ns):
    try:
        load_win(ns, [W("2026-12-02T09:00", "2026-12-02T15:00Z")])
        return False
    except ns["Broken"] as e:
        broken = "NO TIMEZONE" in str(e)
    d = tempfile.mkdtemp()
    al, wi = os.path.join(d, "a.json"), os.path.join(d, "w.json")
    json.dump({"exceptions": []}, open(al, "w"))
    json.dump({"windows": [W("2026-12-02T09:00Z", "2026-12-02T15:00")]}, open(wi, "w"))
    rc = ns["main"](["audit", "--allowlist", al, "--windows", wi, "--out-map", os.path.join(d, "m"),
                     "--now", "2026-12-02T12:00:00Z"], client=one([repo("a", False)], [pkg("a", "public", "a")]))
    return broken and rc == 2


@arm("hours: a timestamp window whose end is before its start is Broken")
def _(ns):
    try:
        load_win(ns, [W("2026-12-02T15:00Z", "2026-12-02T09:00Z")])
        return False
    except ns["Broken"] as e:
        return "ends before it starts" in str(e)


@arm("hours: a +02:00 offset is compared in UTC (11:00+02:00 is 09:00Z, so active at 09:30Z, not at 08:59Z)")
def _(ns):
    w = [W("2026-12-02T11:00+02:00", "2026-12-02T13:00+02:00")]
    return mismatch_at(ns, w, at(9, 30))[0] == 0 and mismatch_at(ns, w, at(8, 59))[0] == 1



def arms(src, report=False):
    global ARMS_RUN
    ns = load(src)
    caught = []
    for label, f in ARMS:
        ARMS_RUN += 1 if report else 0
        try:
            ok = bool(f(ns))
        except Exception as e:  # an arm that crashes is a failed arm
            ok = False
            if report:
                print("      (%s: %r)" % (label, e))
        if report:
            print("%s  %s" % ("ok  " if ok else "FAIL", label))
        if not ok:
            caught.append(label)
    return caught


bad = []
for c in arms(SRC, report=True):
    bad.append("arm failed: " + c)

MUTANTS = [
    ("private rows are printed", "        if org is None:\n            out.append(r)", "        if True:\n            out.append(r)", "PRIVATE: no private package"),
    ("the map names private packages", 'if v["visibility"] == "public":', 'if True:', "PRIVATE: no private package"),
    ("API paths are not percent-decoded", "NAME.findall(urllib.parse.unquote(row))", "NAME.findall(row)", "PRIVATE: an API error"),
    ("a rotated key is ignored", "if bkey != ckey:", "if False:", "PRIVATE: a private package turning public"),
    ("private names can be shown in Actions", 'if show and os.environ.get("GITHUB_ACTIONS"):', "if False:", "PRIVATE: --show-private-names"),
    ("the packages token is sent everywhere", "if url.startswith(self.api + \"/\") and PACKAGES_API.match(url[len(self.api):]):", "if True:", "the packages token goes"),
    ("a missing packages token falls back to the App", "if not self.packages_token:\n                raise", "if not self.packages_token:\n                return self.token_for(org)\n                raise", "MISSING packages token"),
    ("an empty org passes", "if not repos:\n        rep.failures.append", "if False:\n        rep.failures.append", "ZERO repos"),
    ("a missing baseline reads as no changes", 'return BROKEN, ["NO BASELINE', 'return OK, ["NO BASELINE', "MISSING baseline"),
    ("the A\\B diff is deleted", "for name in a_minus_b:", "for name in []:", "A\\B + UNLINKED"),
    ("an expired window stays suppressed", '\n        if w and w["start"] <= now <= w["end"]:', '\n        if w and w["start"] <= now:', "EXPIRED window"),
    ("A\\B collapsed: every one a finding", 'elif link and link in rv:', 'elif False:', "A\\B + LINKED"),
    ("A\\B collapsed: every one a note", 'elif link and link in rv:', 'elif True:', "A\\B + UNLINKED"),
    ("a missing credential exits 0", '        except Broken as e:\n            rep.failures.append("%s: %s" % (org, e))',
     '        except AuthBroken:\n            pass\n        except Broken as e:\n            rep.failures.append("%s: %s" % (org, e))', "AUTH: a MISSING"),
    ("a bare date's end is 00:00 not 23:59:59", "datetime.time(23, 59, 59) if is_end", "datetime.time(0, 0, 0) if is_end", "BARE-DATE window"),
    ("the time part is ignored (dates compared)", "    return dt.astimezone(UTC)\n",
     "    d = dt.astimezone(UTC)\n    return d.replace(hour=23, minute=59, second=59) if is_end else d.replace(hour=0, minute=0, second=0)\n", "BEFORE it opens"),
    ("a zoneless timestamp is assumed UTC", '        raise Broken("%s %r has NO TIMEZONE; write Z or an offset, a zone is never assumed" % (what, s))',
     "        dt = dt.replace(tzinfo=UTC)", "NO TIMEZONE"),
    ("the allowlist reason requirement is dropped", "if not isinstance(r, str) or not r.strip():", "if False:", "WITHOUT a reason"),
]
print()
for label, old, new, aimed in MUTANTS:
    if SRC.count(old) != 1:
        print("FAIL  mutant %r does not apply exactly once (%d)" % (label, SRC.count(old)))
        bad.append("mutant not applicable: " + label)
        continue
    caught = arms(SRC.replace(old, new))
    print("%s  mutant: %-45s caught by %d arm(s)" % ("ok  " if caught else "FAIL", label, len(caught)))
    for c in caught:
        print("        " + c)
    if not caught:
        bad.append("mutant not caught: " + label)
    elif not any(aimed in c for c in caught):
        bad.append("mutant %r not caught by the arm aimed at it (%r)" % (label, aimed))

print()
arms_guard(ARMS_RUN)
if bad:
    print("%d expectation(s) failed" % len(bad))
    for b in bad:
        print("  " + b)
    sys.exit(1)
print("all %d arms and %d mutants hold" % (len(ARMS), len(MUTANTS)))
