#!/usr/bin/env python3
"""preflight-refs.yaml: the inline checker, run as written over planted repositories, with the registry stubbed.

    python3 -I .github/scripts/preflight_refs_test.py [repo-root]
    PREFLIGHT_WORKFLOW=<other file> python3 -I .github/scripts/preflight_refs_test.py   # run the suite on another copy

Nothing here touches the network: the checker is lifted out of the workflow's `python3 - <<'PYEOF'` block and
executed unmodified, and only its `registry_get` is replaced by a table of canned HTTP statuses (an unlisted
reference answers 200, a reference the table maps to 404 does not exist). Nothing is re-implemented, so the test
cannot drift from the workflow. Each verdict is paired with its opposite, so a checker that reads nothing cannot
pass: every "must fail" arm has a control that must pass over the same layout.

  bare Docker Hub image   `image: bitnami/kubectl:1.31` (and `image: busybox:1.36`) in a chart template, missing -> fails
  own charts/             a missing image under the repo's own charts/x/templates -> fails (the old checker never read it)
  vendored charts/        the same missing image under chart/charts/dep/ -> ignored
  PEND                    a 404 for this repository's own chart name AND version -> passes, printed PEND;
                          the same 404 with another version, another name, or a 500 -> fails
  prose                   `foo/bar:baz` outside an `image:` key (description, comment) -> ignored
  registry rule           a third-party image in a chart -> one ::warning:: line with the count, exit 0; ours and mirror
                          copies, images outside a chart, and the caller's extra owner -> no warning
  control                 an existing image -> passes, nothing printed as FAIL, no warning
"""
import contextlib, io, os, re, shutil, sys, tempfile, textwrap

ROOT = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else ".")
WF = os.environ.get("PREFLIGHT_WORKFLOW") or os.path.join(ROOT, ".github", "workflows", "preflight-refs.yaml")
EXPECTED_ARMS = 45
bad, ran = [], 0

text = open(WF, encoding="utf-8").read()
m = re.search(r"<<'PYEOF'\n(.*?)\n[ \t]*PYEOF", text, re.S)
if not m:
    print("VOID: no python3 heredoc in %s" % WF)
    sys.exit(2)
SRC = textwrap.dedent(m.group(1))


def arm(name, ok, detail=""):
    global ran
    ran += 1
    print("%s %s" % ("ok  " if ok else "FAIL", name))
    if not ok:
        bad.append(name)
        if detail:
            print("      " + detail.replace("\n", "\n      "))


def run(files, status=None, owners=None):
    """Plant {path: text}, run the checker over it. Returns (exit code, stdout, [refs asked of the registry])."""
    d = tempfile.mkdtemp(prefix="preflight-")
    try:
        for p, t in files.items():
            os.makedirs(os.path.dirname(os.path.join(d, p)), exist_ok=True)
            with open(os.path.join(d, p), "w") as f:
                f.write(textwrap.dedent(t))
        asked = []

        def stub(host, repo, ref):
            asked.append("%s/%s:%s" % (host, repo, ref))
            for k, v in (status or {}).items():
                if k in "%s/%s:%s" % (host, repo, ref):
                    return v
            return 200

        ns = {"__name__": "preflight_under_test"}
        exec(compile(SRC, WF, "exec"), ns)
        ns["registry_get"] = stub
        old_argv, old_env = sys.argv, os.environ.get("PREFLIGHT_ALLOWED_OWNERS")
        sys.argv = ["preflight", d]
        if owners is None:
            os.environ.pop("PREFLIGHT_ALLOWED_OWNERS", None)
        else:
            os.environ["PREFLIGHT_ALLOWED_OWNERS"] = owners
        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf):
                code = ns["main"]()
        finally:
            sys.argv = old_argv
            if old_env is None:
                os.environ.pop("PREFLIGHT_ALLOWED_OWNERS", None)
            else:
                os.environ["PREFLIGHT_ALLOWED_OWNERS"] = old_env
        return code, buf.getvalue(), asked
    finally:
        shutil.rmtree(d)


CHART = "name: demo\nversion: 0.1.0\n"
DEPLOY = "spec:\n  containers:\n    - name: c\n      image: %s\n"

# 1. a bare Docker Hub reference ------------------------------------------------------------------------------------
code, out, asked = run({"chart/Chart.yaml": CHART, "chart/templates/job.yaml": DEPLOY % "bitnami/kubectl:1.31"},
                       {"bitnami/kubectl:1.31": 404})
arm("bare org/name:tag in a chart template is asked of docker.io", "docker.io/bitnami/kubectl:1.31" in asked, str(asked))
arm("bare org/name:tag that is missing fails", code == 1 and "FAIL" in out and "bitnami/kubectl:1.31" in out, out)
code, out, asked = run({"chart/Chart.yaml": CHART, "chart/templates/job.yaml": DEPLOY % '"busybox:1.36"'}, {"busybox": 404})
arm("bare official name:tag that is missing fails", code == 1 and "docker.io/busybox:1.36" in asked, out)
code, out, asked = run({"chart/Chart.yaml": CHART, "chart/templates/job.yaml": DEPLOY % "bitnami/kubectl:1.31"})
arm("control: the same bare reference, existing, passes", code == 0 and "FAIL" not in out and "docker.io/bitnami/kubectl:1.31" in asked, out)

# 2. the repository's own charts/ ----------------------------------------------------------------------------------
own = {"charts/x/Chart.yaml": "name: x\nversion: 1.0.0\n",
       "charts/x/templates/d.yaml": DEPLOY % "ghcr.io/krateo-platformops/gone:1.0.0"}
code, out, asked = run(own, {"/gone:": 404})
arm("a missing image in the repo's own charts/x/templates fails", code == 1 and "ghcr.io/krateo-platformops/gone:1.0.0" in out, out)
code, out, asked = run(own)
arm("control: the same layout with the image present passes and is read",
    code == 0 and "ghcr.io/krateo-platformops/gone:1.0.0" in asked, out)
code, out, asked = run({"charts/x/Chart.yaml": "name: x\nversion: 1.0.0\n",
                        "charts/x/templates/d.yaml": DEPLOY % "bitnami/kubectl:1.31"}, {"kubectl": 404})
arm("a missing bare image in the repo's own charts/x/templates fails", code == 1, out)

# 3. a vendored dependency -----------------------------------------------------------------------------------------
vend = {"chart/Chart.yaml": CHART, "chart/templates/ok.yaml": DEPLOY % "ghcr.io/krateo-platformops/fine:1.0.0",
        "chart/charts/dep/Chart.yaml": "name: dep\nversion: 9.9.9\n",
        "chart/charts/dep/templates/d.yaml": DEPLOY % "ghcr.io/krateo-platformops/gone:1.0.0"}
code, out, asked = run(vend, {"/gone:": 404})
arm("an image under chart/charts/dep/ (vendored) is ignored", code == 0 and not any("gone" in a for a in asked), out + str(asked))
arm("control: the chart's own image beside it is still read", "ghcr.io/krateo-platformops/fine:1.0.0" in asked, str(asked))
vend2 = dict(vend)
del vend2["chart/Chart.yaml"], vend2["chart/charts/dep/Chart.yaml"]
code, out, asked = run(vend2, {"/gone:": 404})
arm("control: the same tree with no Chart.yaml is not a chart, so charts/ is read and fails", code == 1, out)

# 4. PEND ----------------------------------------------------------------------------------------------------------
CD = "spec:\n  chart:\n    url: oci://ghcr.io/acme/x\n    version: %s\n"


def pend(version, name="x", status=404):
    return run({"charts/%s/Chart.yaml" % name: "name: %s\nversion: 1.2.3\n" % name,
                "charts/%s/templates/compositiondefinition.yaml" % name: CD % version},
               {"acme/x": status})


code, out, asked = pend("1.2.3")
arm("PEND: a 404 for this repository's own chart and version passes", code == 0, out)
arm("PEND: it is printed as PEND, not OK or FAIL", "PEND" in out and "FAIL" not in out, out)
code, out, asked = pend("1.2.4")
arm("the same 404 with a non-matching version fails", code == 1 and "FAIL" in out and "PEND" not in out, out)
code, out, asked = pend("1.2.3", name="y")
arm("the same 404 with a non-matching chart name fails", code == 1 and "PEND" not in out, out)
code, out, asked = pend("1.2.3", status=500)
arm("a matching chart and version answering 500 (not 404) fails", code == 1 and "PEND" not in out, out)
code, out, asked = pend("1.2.3", status=200)
arm("control: the matching chart once published passes as OK", code == 0 and "PEND" not in out and "  OK " in out, out)

# 5. prose ---------------------------------------------------------------------------------------------------------
prose = {"chart/Chart.yaml": CHART,
         "chart/templates/notes.yaml": "description: pull foo/bar:baz first\n# image foo/bar:baz\nhelp: see org/name:1.0\n"
                                       "image_note: foo/bar:baz\n"}
code, out, asked = run(prose, {"": 404})
arm("prose foo/bar:baz outside an image: key is ignored", code == 0 and asked == [], out + str(asked))
code, out, asked = run({"chart/Chart.yaml": CHART, "chart/templates/n.yaml": DEPLOY % "foo/bar:baz"}, {"": 404})
arm("control: the same text under a real image: key is read", code == 1 and "docker.io/foo/bar:baz" in asked, out)

# 6. the registry rule ---------------------------------------------------------------------------------------------
reg = {"chart/Chart.yaml": CHART, "chart/templates/a.yaml": DEPLOY % "bitnami/kubectl:1.31",
       "chart/templates/b.yaml": DEPLOY % "ghcr.io/krateo-platformops/mirror/alpine/k8s:1.0.0",
       "chart/templates/c.yaml": DEPLOY % "ghcr.io/krateo-blueprints/own:1.0.0",
       "chart/templates/d.yaml": DEPLOY % "quay.io/curl/curl:8.0.0",
       "chart/ci/e.yaml": DEPLOY % "docker.io/ci/only:1",
       "notchart/f.yaml": DEPLOY % "docker.io/outside/chart:1"}
code, out, asked = run(reg)
w = [l for l in out.splitlines() if l.startswith("::warning::")]
arm("registry rule: exit 0 with the warning", code == 0 and len(w) == 1, out)
arm("registry rule: the line carries the count (2 third-party images)", len(w) == 1 and "2 third-party" in w[0], str(w))
arm("registry rule: a plain list names them", "docker.io/bitnami/kubectl:1.31" in out and "quay.io/curl/curl:8.0.0" in out, out)
listed = out.split("::warning::")[-1] if w else ""
arm("registry rule: ours, mirror copies, ci/ and non-chart images are not listed",
    not any(s in listed for s in ("krateo-platformops", "krateo-blueprints", "ci/only", "outside/chart")), listed)
code, out, asked = run(reg, owners="quay.io/curl, docker.io/bitnami")
arm("registry rule: the caller's allowed owners are not warned about (and the count follows)",
    code == 0 and "::warning::" not in out, out)
code, out, asked = run(reg, {"bitnami/kubectl": 404})
arm("registry rule: a failing reference still fails (the warning never hides it)", code == 1 and "::warning::" in out, out)
code, out, asked = run({"chart/Chart.yaml": CHART, "chart/templates/a.yaml": DEPLOY % "ghcr.io/krateo-platformops/x:1.0.0"})
arm("control: an existing image of ours passes with no warning",
    code == 0 and "::warning::" not in out and "all references resolve" in out, out)

# 7. a split repository:/tag: pair is a runtime image too ---------------------------------------------------------
code, out, asked = run({"chart/Chart.yaml": CHART,
                        "chart/values.yaml": "image:\n  repository: envoyproxy/envoy\n  tag: v1.30.0\n"})
arm("a repository:/tag: pair is warned about as third-party", code == 0 and "1 third-party" in out, out)

# 8. the other behaviours the shared copy has, kept ----------------------------------------------------------------
code, out, asked = run({"chart/Chart.yaml": CHART, "chart/templates/a.yaml":
                        "a: kubernetes.example/hyperkube:1.0\nb: ghcr.io/example/x:1\n"}, {"": 404})
arm("reserved TLDs and placeholder orgs are still skipped", code == 0 and asked == [], out + str(asked))
code, out, asked = run({"chart/Chart.yaml": CHART, "chart/templates/a.yaml": "a: https://wiki.xen.org/wiki/Bus:Device\n"}, {"": 404})
arm("a web link is still not an image", code == 0 and asked == [], out + str(asked))
code, out, asked = run({"chart/Chart.yaml": CHART, "chart/templates/a.yaml": DEPLOY % "{{ .Values.image }}:1.0"}, {"": 404})
arm("a templated image is still skipped", code == 0 and asked == [], out + str(asked))

code, out, asked = run({"chart/Chart.yaml": CHART, "chart/templates/a.yaml": DEPLOY % '"nginx:latest"'}, {"": 404})
arm("a bare :latest image is skipped like every other :latest", code == 0 and asked == [], out + str(asked))
code, out, asked = run({"chart/Chart.yaml": CHART, "chart/templates/a.yaml": DEPLOY % "authn:e2e"}, {"": 404})
arm("a bare name with a test-local tag (authn:e2e) is not looked up", code == 0 and asked == [], out + str(asked))
code, out, asked = run({"chart/Chart.yaml": CHART, "chart/templates/_x.tpl":
                        "{{/*\nExample:\n  images:\n    tags:\n      a: my-repo.io/apparmor-loader:1.0.0\n*/}}\n"}, {"": 404})
arm("a reference inside a Helm {{/* */}} comment is ignored", code == 0 and asked == [], out + str(asked))
code, out, asked = run({"chart/Chart.yaml": CHART + "dependencies:\n  - name: op-helm\n    alias: operator\n    version: \"0.0.7\"\n"
                        "    repository: oci://ghcr.io/acme-org\n"})
arm("a Chart.yaml dependency is resolved as repository/name, not as the repository root",
    code == 0 and "ghcr.io/acme-org/op-helm:0.0.7" in asked and "ghcr.io/acme-org:0.0.7" not in asked, out + str(asked))

code, out, asked = run({"chart/Chart.yaml": CHART + "dependencies:\n- condition: x.enabled\n  name: op-helm\n  repository: oci://ghcr.io/acme-org/charts\n  version: 0.0.7\n"})
arm("control: a dependency on a .../charts repository keeps its single name", code == 0 and "ghcr.io/acme-org/charts/op-helm:0.0.7" in asked, out + str(asked))

code, out, asked = run({"chart/Chart.yaml": CHART, "chart/templates/a.yaml": "# see {{/* in helpers\n" + DEPLOY % "bitnami/kubectl:1.31"},
                       {"bitnami/kubectl": 404})
arm("an opener that is never closed does not hide the rest of the file", code == 1 and "docker.io/bitnami/kubectl:1.31" in asked, out)
code, out, asked = run({"chart/Chart.yaml": CHART, "chart/templates/a.yaml":
                        "# see {{/* in helpers\n" + DEPLOY % "bitnami/kubectl:1.31" + "{{- /* a real one */ -}}\n"}, {"bitnami/kubectl": 404})
arm("nor does it swallow lines up to a later, real comment", code == 1 and "bitnami/kubectl:1.31" in out and "a.yaml:5" in out, out)

# nothing examined ----------------------------------------------------------------------------------------------------
code, out, asked = run({"chart/Chart.yaml": CHART, "chart/values.yaml": "image:\n  registry: ghcr.io\n  repository: acme/x\n"})
arm("a scan that found no reference says so in a warning, exit 0", code == 0 and asked == [] and "::warning::" in out and "proves nothing" in out, out)
code, out, asked = run({"chart/Chart.yaml": CHART, "chart/templates/a.yaml": DEPLOY % "ghcr.io/krateo-platformops/x:1.0.0"})
arm("control: one reference examined, no such warning", code == 0 and len(asked) == 1 and "proves nothing" not in out, out)

# the anonymous token handshake: the real registry_get, with only urlopen replaced ---------------------------------------
import io as _io, json as _json, urllib.error, urllib.request


methods = []


def handshake(challenge, accepts):
    """registry_get against a registry that answers 401 + `challenge` until the request carries `accepts`."""
    ns = {"__name__": "preflight_under_test"}
    exec(compile(SRC, WF, "exec"), ns)
    seen = []
    methods.clear()

    class Resp(_io.BytesIO):
        status = 200

    def fake(req, timeout=None):
        url = req if isinstance(req, str) else req.full_url
        seen.append(url)
        if "/manifests/" not in url:
            return Resp(_json.dumps({"token": "anon"}).encode())
        methods.append(req.get_method())
        if req.get_header("Authorization") == accepts:
            return Resp(b"{}")
        raise urllib.error.HTTPError(url, 401, "no", {"WWW-Authenticate": challenge}, None)

    real, urllib.request.urlopen = urllib.request.urlopen, fake
    try:
        return ns["registry_get"]("reg.acme.io", "a/b", "1.0"), seen
    finally:
        urllib.request.urlopen = real


BEARER = 'Bearer realm="https://auth.acme.io/token",service="acme",scope="repository:a/b:pull"'
code, seen = handshake(BEARER, "Bearer anon")
arm("a registry that hands out anonymous tokens is asked for one, then answers 200", code == 200 and len(seen) == 3, "%s %s" % (code, seen))
arm("manifests are asked for with HEAD, which Docker Hub does not count as a pull", methods == ["HEAD", "HEAD"], str(methods))
code, seen = handshake(BEARER, "Bearer someone-else")
arm("control: still 401 with the anonymous token (a private image) is a failure", code == 401 and len(seen) == 3, "%s %s" % (code, seen))
code, seen = handshake(BEARER.replace("https://auth", "http://auth"), "Bearer anon")
arm("a token address that is not https is not followed", code == 401 and len(seen) == 1, "%s %s" % (code, seen))


def ghcr(token_status):
    """registry_get for a ghcr.io path whose token request is refused with `token_status`."""
    ns = {"__name__": "preflight_under_test"}
    exec(compile(SRC, WF, "exec"), ns)

    def fake(req, timeout=None):
        url = req if isinstance(req, str) else req.full_url
        raise urllib.error.HTTPError(url, token_status if "/token" in url else 401, "no", {}, None)

    real, urllib.request.urlopen = urllib.request.urlopen, fake
    try:
        return ns["registry_get"]("ghcr.io", "acme/charts/new", "0.1.0")
    finally:
        urllib.request.urlopen = real


arm("ghcr.io refusing a token with 403 means no such package: 404, so a chart's first release can be PEND", ghcr(403) == 404)
arm("control: ghcr.io refusing with 401 (a private package) stays a 401 and fails", ghcr(401) == 401)

code, out, asked = run({"chart/Chart.yaml": CHART, "chart/templates/a.yaml": DEPLOY % "quay.io/acme/x:1.0.0",
                        "chart/templates/b.yaml": DEPLOY % "quay.io/acme/x:1.0.0"}, {"quay.io/acme/x": 404})
arm("one image named in two files is asked for once, and reported in both", code == 1 and len(asked) == 1 and "a.yaml:4" in out and "b.yaml:4" in out, out + str(asked))

print("arms: %d of %d" % (ran, EXPECTED_ARMS))
if ran != EXPECTED_ARMS:
    print("UNREADABLE SUITE: it ran %d arms but declares %d; change EXPECTED_ARMS only on purpose." % (ran, EXPECTED_ARMS))
    sys.exit(2)
if bad:
    print("FAILED: %d arm(s)" % len(bad))
    sys.exit(1)
print("all arms pass")
