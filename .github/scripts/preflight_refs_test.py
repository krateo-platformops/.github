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
  split keys              `registry` + `repository` + `tag`/`version`/`digest` in one mapping, in any order, with comments,
                          template lines and other keys between them; a digest is looked up instead of the tag; list items and
                          sibling mappings are not mixed up; no literal tag, or a templated one -> listed as not checked, exit 0
  image: with a digest    `host/path:tag@sha256:...` and `host/path@sha256:...` (with or without a host) look up the digest
  chart references        `repository: oci://...` and https:// are not images
  registry silent         429, 5xx or no response is retried (4 attempts, Retry-After or backoff, each wait <= 60 s, 600 s per host), on
                          every request incl. the token services; 401/403/404 are not; time.sleep is replaced, nothing waits
  body breaks off         a 200 whose body times out or is not JSON is no answer (quay and each token service), not an empty token
  host budget             counts the seconds the unanswered attempts took, too (time.monotonic replaced)
  not checked             a reference still unanswered: SKIP and its own section, exit 2, never UNRESOLVABLE; with a real 404, exit 1
  minimums                min-charts / min-images (distinct references): below -> exit 1 before any registry call
  quay.io digest          the /v2 manifest path with the anonymous token; an absent digest fails; a tag still uses the tag API
"""
import contextlib, email.utils, io, os, re, shutil, sys, tempfile, textwrap, time

ROOT = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else ".")
WF = os.environ.get("PREFLIGHT_WORKFLOW") or os.path.join(ROOT, ".github", "workflows", "preflight-refs.yaml")
EXPECTED_ARMS = 133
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


def run(files, status=None, owners=None, env=None):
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
        saved = {k: os.environ.pop(k, None) for k in ("PREFLIGHT_MIN_CHARTS", "PREFLIGHT_MIN_IMAGES")}
        os.environ.update(env or {})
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
            for k, v in saved.items():
                os.environ.pop(k, None)
                if v is not None:
                    os.environ[k] = v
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
arm("a matching chart and version that keeps answering 500 is not checked: SKIP, exit 2, no PEND, no UNRESOLVABLE",
    code == 2 and "SKIP" in out and "PEND" not in out and "UNRESOLVABLE" not in out, out)
code, out, asked = pend("1.2.3", status=401)
arm("a matching chart and version answering 401 (a real answer, not a 404) fails: exit 1, UNRESOLVABLE, no PEND",
    code == 1 and "FAIL" in out and "UNRESOLVABLE REFERENCES: 1" in out and "PEND" not in out, out)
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

# 9. images written as separate keys: any order, anything between them, a digest ---------------------------------------
D1, D2 = "sha256:" + "a" * 64, "sha256:" + "b" * 64
CH = {"chart/Chart.yaml": CHART}


def values(text, name="chart/values.yaml"):
    d = dict(CH)
    d[name] = text
    return d


FAR = """\
    image:
      # the registry is written last, the tag first, with other keys and comments between
      tag: "1.0.0"
      pullPolicy: IfNotPresent
      # a comment
      {{- if .Values.x }}
      repository: org/name

      pullSecrets: []
      a: 1
      b: 2
      c: 3
      d: 4
      registry: quay.io
    """
code, out, asked = run(values(FAR), {"quay.io/org/name": 404})
arm("split keys far apart and in any order: registry + repository + tag are read as quay.io/org/name:1.0.0",
    code == 1 and "quay.io/org/name:1.0.0" in asked and "quay.io/org/name:1.0.0" in out, out + str(asked))
code, out, asked = run(values(FAR))
arm("control: the same keys, image existing, pass and are asked once", code == 0 and asked == ["quay.io/org/name:1.0.0"], out + str(asked))
code, out, asked = run(values("image:\n  repository: ghcr.io/org/name\n  a: 1\n  b: 2\n  c: 3\n  d: 4\n  e: 5\n  f: 6\n  tag: 1\n"), {"org/name": 404})
arm("six keys between repository and tag still pair (the old window was four lines)", code == 1 and "ghcr.io/org/name:1" in asked, out + str(asked))
code, out, asked = run(values("image:\n  repository: org/name\n  version: 2.0.1\n"), {"org/name": 404})
arm("`version:` is the tag when there is no `tag:`; no registry and no dotted host is docker.io",
    code == 1 and "docker.io/org/name:2.0.1" in asked, out + str(asked))
code, out, asked = run(values("image:\n  repository: nginx\n  tag: 1.27\n  version: 9.9.9\n"))
arm("control: `tag:` wins over `version:` when both are there", asked == ["docker.io/nginx:1.27"], str(asked))
code, out, asked = run(values("image:\n  registry: reg.acme.io\n  repository: org/name\n  digest: %s\n" % D1), {"reg.acme.io/org/name": 404})
arm("registry + repository + digest: the digest is what is looked up, and a missing one fails",
    code == 1 and asked == ["reg.acme.io/org/name:" + D1] and "org/name@" + D1 in out, out + str(asked))
code, out, asked = run(values("image:\n  registry: reg.acme.io\n  repository: org/name\n  digest: %s\n" % D1))
arm("control: the same digest, existing, passes", code == 0 and "FAIL" not in out and asked == ["reg.acme.io/org/name:" + D1], out + str(asked))
code, out, asked = run(values("image:\n  repository: reg.acme.io/org/name\n  digest: %s\n  tag: 1.0.0\n" % D1), {"1.0.0": 404})
arm("tag and digest together: the digest is looked up and the tag is not (a tag that moved is not a missing image)",
    code == 0 and asked == ["reg.acme.io/org/name:" + D1], out + str(asked))
code, out, asked = run(values("image:\n  repository: reg.acme.io/org/name\n  digest: %s\n  tag: 1.0.0\n" % D1), {D1: 404})
arm("control: with tag and digest together, an absent digest fails", code == 1, out)
code, out, asked = run(values("image:\n  repository: busybox\n  digest: %s\n" % D1), {"busybox": 404})
arm("a bare official name with a digest is looked up on docker.io", code == 1 and asked == ["docker.io/busybox:" + D1], out + str(asked))
code, out, asked = run(values("image:\n  repository: busybox\n  tag: 1.36\n  digest: {{ .Values.d }}\n"), {"": 404})
arm("a templated digest is not looked up, and the tag beside it is not used in its place", code == 0 and asked == [], out + str(asked))

code, out, asked = run(values("image:\n  repository: reg.acme.io/org/name\n  tag: v1.0.0@%s\n" % D1), {"v1.0.0": 404})
arm("`tag: v1.0.0@sha256:...` looks up the digest, not a tag that contains an @", code == 0 and asked == ["reg.acme.io/org/name:" + D1], out + str(asked))
code, out, asked = run(values("image:\n  repository: reg.acme.io/org/name\n  tag: v1.0.0@%s\n" % D1), {D1: 404})
arm("control: with `tag: v1.0.0@sha256:...` an absent digest fails, and is shown as repo@digest", code == 1 and "org/name@" + D1 in out, out)

# one mapping is not another
LISTED = """\
    sidecars:
      - repository: reg.acme.io/a/one
        tag: "1"
      - repository: reg.acme.io/a/two
        pullPolicy: Always
      - tag: "3"
        repository: reg.acme.io/a/three
    """
code, out, asked = run(values(LISTED))
arm("list items are separate mappings: each takes its own tag, in either order, and none borrows its neighbour's",
    sorted(asked) == ["reg.acme.io/a/one:1", "reg.acme.io/a/three:3"], str(asked))
arm("control: the item with no tag of its own is listed as not checked, with file:line", "chart/values.yaml:4" in out and "not checked (1)" in out, out)
SIBLINGS = """\
    a:
      repository: reg.acme.io/a/one
    b:
      tag: "3"
    """
code, out, asked = run(values(SIBLINGS))
arm("a repository and a tag under different parents are not paired", asked == [] and "chart/values.yaml:2" in out, out + str(asked))
code, out, asked = run(values("a:\n  repository: reg.acme.io/a/one\n  b:\n    c: 1\n  tag: \"3\"\n"))
arm("control: a tag after a deeper child of the same mapping is paired", asked == ["reg.acme.io/a/one:3"], str(asked))

# full image: values with a digest
code, out, asked = run({**CH, "chart/templates/a.yaml": DEPLOY % ("ghcr.io/acme/x:1.0.0@" + D1)}, {"acme/x": 404})
arm("image: host/path:tag@sha256 looks up the digest, not the tag", code == 1 and asked == ["ghcr.io/acme/x:" + D1], out + str(asked))
code, out, asked = run({**CH, "chart/templates/a.yaml": DEPLOY % ("ghcr.io/acme/x:1.0.0@" + D1)}, {"1.0.0": 404})
arm("control: image: host/path:tag@sha256 passes when only the tag is gone", code == 0 and asked == ["ghcr.io/acme/x:" + D1], out + str(asked))
code, out, asked = run({**CH, "chart/templates/a.yaml": DEPLOY % ("ghcr.io/acme/x@" + D1)}, {D1: 404})
arm("image: host/path@sha256 looks up the digest, and a missing one fails", code == 1 and asked == ["ghcr.io/acme/x:" + D1] and "x@" + D1 in out, out + str(asked))
code, out, asked = run({**CH, "chart/templates/a.yaml": DEPLOY % ("ghcr.io/acme/x@" + D1)})
arm("control: image: host/path@sha256, existing, passes", code == 0 and "FAIL" not in out, out)
code, out, asked = run({**CH, "chart/templates/a.yaml": DEPLOY % ('"bitnami/kubectl@%s"' % D1)}, {"bitnami/kubectl": 404})
arm("image: org/name@sha256 with no registry host is docker.io", code == 1 and asked == ["docker.io/bitnami/kubectl:" + D1], out + str(asked))
code, out, asked = run({**CH, "chart/templates/a.yaml": DEPLOY % ("nginx@" + D1)}, {"nginx": 404})
arm("image: name@sha256 is the Docker Hub official image", code == 1 and asked == ["docker.io/nginx:" + D1], out + str(asked))
code, out, asked = run({**CH, "chart/templates/a.yaml": "x: see ghcr.io/acme/x@" + D1 + " for details\n"})
arm("a digest reference in prose is read like a tag reference in prose (any host/path@sha256)", asked == ["ghcr.io/acme/x:" + D1], str(asked))
code, out, asked = run({**CH, "chart/templates/a.yaml": "x: see acme/x@" + D1 + " for details\n"}, {"": 404})
arm("control: the same digest with no registry host, in prose, is ignored", asked == [], str(asked))

# not checked
NC = """\
    a:
      repository: reg.acme.io/a/none
    b:
      repository: reg.acme.io/a/tpl
      tag: {{ .Chart.AppVersion }}
    c:
      repository: reg.acme.io/a/tpl2
      digest: "{{ .Values.d }}"
    d:
      repository: reg.acme.io/a/empty
      tag: ""
    e:
      repository: {{ .Values.repo }}
      tag: "1"
    f:
      repository: reg.acme.io/a/ok
      tag: "1"
    """
code, out, asked = run(values(NC), {"": 404})
nc = out.split("image mappings not checked")[1].split("image references")[0] if "image mappings not checked" in out else ""
arm("a mapping with no tag, a templated tag or digest, an empty tag, or a templated repository is listed as not checked, "
    "with file:line and the reason, and the run does not fail on it",
    code == 1 and "(5)" in nc and all(("chart/values.yaml:%d" % n) in nc for n in (2, 4, 7, 10, 13)) and "templated" in nc and "no literal" in nc, out)
arm("control: the same file's literal mapping is looked up, and is not in the list",
    asked == ["reg.acme.io/a/ok:1"] and "a/ok" not in nc, out + str(asked))
code, out, asked = run(values(NC.split("    f:")[0]), {"": 404})
arm("control: with only unresolvable mappings the run exits 0, warns that it proves nothing, and still lists them",
    code == 0 and asked == [] and "proves nothing" in out and "(5)" in out, out)

# chart references are not images
code, out, asked = run({"chart/Chart.yaml": CHART + "dependencies:\n  - name: dep\n    version: 1.2.3\n    repository: oci://ghcr.io/acme\n",
                        "chart2/Chart.yaml": CHART + "dependencies:\n  - name: old\n    version: 1.0.0\n    repository: https://charts.acme.io\n",
                        "chart/values.yaml": "chart:\n  repository: oci://ghcr.io/acme/charts\n  version: 1.2.3\n  name: dep\n"
                        "other:\n  repository: https://charts.acme.io\n  version: 4.5.6\n"})
arm("repository: oci:// and https:// (in values or Chart.yaml) are chart references: not an image, not listed, not warned about",
    "not checked (0)" in out and "third-party" not in out and "docker.io" not in " ".join(asked), out + str(asked))
arm("control: the dependency is still resolved as a chart", "ghcr.io/acme/dep:1.2.3" in asked and "ghcr.io/acme/charts/dep:1.2.3" in asked, str(asked))

# Helm template actions between the keys
code, out, asked = run(values("image:\n  repository: reg.acme.io/a/x\n  {{- if .Values.pin }}\n  tag: \"1\"\n  {{- end }}\n"))
arm("{{ }} lines on their own between the keys do not end the mapping", asked == ["reg.acme.io/a/x:1"], str(asked))

# the real registry_get, quay.io by digest -----------------------------------------------------------------------------
def quay(status_after_token, digest=True):
    ns = {"__name__": "preflight_under_test"}
    exec(compile(SRC, WF, "exec"), ns)
    seen = []

    class Resp(_io.BytesIO):
        status = 200

    def fake(req, timeout=None):
        url = req if isinstance(req, str) else req.full_url
        seen.append(url)
        if "/api/v1/" in url:
            return Resp(_json.dumps({"tags": [{"name": "1"}]}).encode())
        if "/manifests/" not in url:
            return Resp(_json.dumps({"token": "anon"}).encode())
        if req.get_header("Authorization") == "Bearer anon":
            if status_after_token == 200:
                return Resp(b"{}")
            raise urllib.error.HTTPError(url, status_after_token, "no", {}, None)
        raise urllib.error.HTTPError(url, 401, "no", {"WWW-Authenticate": BEARER}, None)

    real, urllib.request.urlopen = urllib.request.urlopen, fake
    try:
        return ns["registry_get"]("quay.io", "acme/x", D1 if digest else "1.0"), seen
    finally:
        urllib.request.urlopen = real


code, seen = quay(200)
arm("quay.io by digest: the /v2 manifest path and the anonymous token handshake, not the tag API",
    code == 200 and len(seen) == 3 and "/v2/acme/x/manifests/" + D1 in seen[0] and not any("/api/v1/" in u for u in seen), "%s %s" % (code, seen))
code, seen = quay(404)
arm("quay.io by digest: a digest the registry does not have is a 404, so it fails", code == 404, "%s %s" % (code, seen))
code, seen = quay(401)
arm("quay.io by digest: still 401 after the token (private) is a failure too", code == 401, "%s %s" % (code, seen))
code, seen = quay(200, digest=False)
arm("control: quay.io by tag still goes to the tag API, which does not need a token", code == 200 and len(seen) == 1 and "/api/v1/repository/acme/x/tag/" in seen[0], "%s %s" % (code, seen))

code, out, asked = run({"chart/Chart.yaml": CHART, "chart/values.yaml": "source:\n  repository: acme/catalogue\n  version: 1.2.3\n"}, {"": 404})
arm("repository + version with no registry may be a chart or a git source: listed, never looked up", code == 0 and asked == [] and "may not be an image" in out, out + str(asked))
code, out, asked = run({"chart/Chart.yaml": CHART, "chart/values.yaml": "image:\n  registry: docker.io\n  repository: acme/catalogue\n  version: 1.2.3\n"}, {"": 404})
arm("control: the same pair with its registry named is an image, and a missing one fails", code == 1 and "docker.io/acme/catalogue:1.2.3" in asked, out + str(asked))

# a registry that does not answer: the real registry_get, with urlopen AND time.sleep replaced ------------------------
import socket


def live(behave, refs=(("reg.acme.io", "a/b", "1.0"),)):
    """registry_get for each of `refs`; behave(url, n) answers the n-th request or raises. Returns (codes, urls, slept).
    time.sleep is replaced too: nothing here waits."""
    ns = {"__name__": "preflight_under_test"}
    exec(compile(SRC, WF, "exec"), ns)
    urls, slept = [], []

    def fake(req, timeout=None):
        url = req if isinstance(req, str) else req.full_url
        urls.append(url)
        return behave(url, len(urls))

    real_open, real_sleep = urllib.request.urlopen, time.sleep
    urllib.request.urlopen, time.sleep = fake, slept.append
    try:
        return [ns["registry_get"](*r) for r in refs], urls, slept
    finally:
        urllib.request.urlopen, time.sleep = real_open, real_sleep


class OK(_io.BytesIO):
    status = 200


def http(url, code, **hdrs):
    raise urllib.error.HTTPError(url, code, "x", {k.replace("_", "-"): v for k, v in hdrs.items()}, None)


def manifests(urls):
    return [u for u in urls if "/manifests/" in u]


def ok_json(url, doc):
    return OK(_json.dumps(doc).encode())


# 429 then 200, waiting what Retry-After said
codes, urls, slept = live(lambda u, n: http(u, 429, Retry_After="7") if n == 1 else OK(b"{}"))
arm("429 then 200 is OK, and slept exactly what Retry-After said", codes == [200] and slept == [7] and len(urls) == 2, "%s %s %s" % (codes, slept, urls))
codes, urls, slept = live(lambda u, n: http(u, 429, Retry_After="99999") if n == 1 else OK(b"{}"))
arm("a huge Retry-After is capped at 60 seconds", codes == [200] and slept == [60], "%s %s" % (codes, slept))
when = email.utils.formatdate(time.time() + 30, usegmt=True)
codes, urls, slept = live(lambda u, n: http(u, 429, Retry_After=when) if n == 1 else OK(b"{}"))
arm("an HTTP-date Retry-After is waited as the seconds until then", codes == [200] and len(slept) == 1 and 25 <= slept[0] <= 30, "%s %s" % (codes, slept))
codes, urls, slept = live(lambda u, n: http(u, 429, Retry_After="Wed, 21 Oct 2015 07:28:00 GMT") if n == 1 else OK(b"{}"))
arm("an HTTP-date in the past is not a negative wait", codes == [200] and slept == [0], "%s %s" % (codes, slept))
codes, urls, slept = live(lambda u, n: http(u, 429))
arm("a persistent 429 is asked 4 times in all, with a growing backoff between, and returns 429",
    codes == [429] and len(urls) == 4 and slept == [3, 8, 15], "%s %s %s" % (codes, len(urls), slept))
codes, urls, slept = live(lambda u, n: http(u, 503))
arm("a persistent 503 is retried the same way and returns 503", codes == [503] and len(urls) == 4 and len(slept) == 3, "%s %s %s" % (codes, len(urls), slept))
codes, urls, slept = live(lambda u, n: http(u, 502) if n < 3 else OK(b"{}"))
arm("502, 502, then 200 is OK on the third attempt", codes == [200] and len(urls) == 3, "%s %s" % (codes, len(urls)))
codes, urls, slept = live(lambda u, n: (_ for _ in ()).throw(urllib.error.URLError("reset")))
arm("no HTTP response at all (URLError) is retried 4 times and returns 0", codes == [0] and len(urls) == 4 and len(slept) == 3, "%s %s" % (codes, len(urls)))
codes, urls, slept = live(lambda u, n: (_ for _ in ()).throw(socket.timeout("timed out")) if n == 1 else OK(b"{}"))
arm("a timeout then 200 is OK", codes == [200] and len(urls) == 2, "%s %s" % (codes, len(urls)))
codes, urls, slept = live(lambda u, n: http(u, 404))
arm("a 404 is an answer: asked once, never slept", codes == [404] and len(urls) == 1 and slept == [], "%s %s %s" % (codes, len(urls), slept))
codes, urls, slept = live(lambda u, n: http(u, 401))
arm("a 401 with no challenge is an answer: asked once, never slept", codes == [401] and len(urls) == 1 and slept == [], "%s %s %s" % (codes, len(urls), slept))
codes, urls, slept = live(lambda u, n: http(u, 403))
arm("a 403 is an answer: asked once, never slept", codes == [403] and len(urls) == 1 and slept == [], "%s %s %s" % (codes, len(urls), slept))

# every token service
ghcr_ref = (("ghcr.io", "acme/x", "1.0"),)
codes, urls, slept = live(lambda u, n: http(u, 429, Retry_After="2") if n == 1 else ok_json(u, {"token": "t"}) if "/token" in u else OK(b"{}"), ghcr_ref)
arm("GHCR token: 429 then a token, then the manifest answers 200", codes == [200] and slept == [2], "%s %s" % (codes, urls))
codes, urls, slept = live(lambda u, n: http(u, 429) if "/token" in u else http(u, 401), ghcr_ref)
arm("GHCR token: a persistent 429 gives 429, not a later 401 and not 404, and no manifest is asked",
    codes == [429] and manifests(urls) == [] and len(urls) == 4, "%s %s" % (codes, urls))
codes, urls, slept = live(lambda u, n: http(u, 503) if "/token" in u else http(u, 401), ghcr_ref)
arm("GHCR token: a persistent 503 gives 503", codes == [503], str(codes))
docker_ref = (("docker.io", "acme/x", "1.0"),)
codes, urls, slept = live(lambda u, n: http(u, 429) if "auth.docker.io" in u else http(u, 401), docker_ref)
arm("Docker Hub token: a persistent 429 gives 429, not a later 401, and no manifest is asked",
    codes == [429] and manifests(urls) == [] and len(urls) == 4, "%s %s" % (codes, urls))
codes, urls, slept = live(lambda u, n: http(u, 429) if n == 1 else ok_json(u, {"token": "t"}) if "auth.docker.io" in u else OK(b"{}"), docker_ref)
arm("Docker Hub token: 429 then a token, then 200", codes == [200] and len(slept) == 1, "%s %s" % (codes, urls))
codes, urls, slept = live(lambda u, n: http(u, 429) if "auth.acme.io" in u else http(u, 401, WWW_Authenticate=BEARER))
arm("WWW-Authenticate token: a persistent 429 from the realm gives 429, not the 401 that led there",
    codes == [429] and len(manifests(urls)) == 4 and len(urls) == 8, "%s %s" % (codes, urls))
codes, urls, slept = live(lambda u, n: http(u, 429) if n == 2 else ok_json(u, {"token": "anon"}) if n == 4 else OK(b"{}") if n == 5
                          else http(u, 401, WWW_Authenticate=BEARER))
arm("WWW-Authenticate token: 429 from the realm once, then the handshake completes with 200", codes == [200], "%s %s" % (codes, urls))
quay_ref = (("quay.io", "acme/x", "1.0"),)
codes, urls, slept = live(lambda u, n: http(u, 429) if n == 1 else ok_json(u, {"tags": [{"name": "1.0"}]}), quay_ref)
arm("quay tag API: 429 then the tag list is OK", codes == [200] and len(urls) == 2, "%s %s" % (codes, urls))
codes, urls, slept = live(lambda u, n: http(u, 429), quay_ref)
arm("quay tag API: a persistent 429 gives 429, not 404", codes == [429] and len(urls) == 4, "%s %s" % (codes, urls))
codes, urls, slept = live(lambda u, n: ok_json(u, {"tags": []}), quay_ref)
arm("control: quay tag API answering an empty list is still 404, asked once", codes == [404] and len(urls) == 1, "%s %s" % (codes, urls))

# the per-host waiting budget: 60 s waits, 600 s in all
state = {}


def budget(u, n):
    if "other.acme.io" in u:
        state["b"] = state.get("b", 0) + 1
        return http(u, 429, Retry_After="60") if state["b"] == 1 else OK(b"{}")
    return http(u, 429, Retry_After="60")


refs = tuple(("slow.acme.io", "a/r%d" % i, "1.0") for i in range(6)) + (("other.acme.io", "a/b", "1.0"),)
codes, urls, slept = live(budget, refs)
per = [sum(1 for u in urls if "/a/r%d/" % i in u) for i in range(6)]
arm("the waiting budget of one host runs out at 600 s: the waits add up to 600 and no more", sum(slept[:-1]) == 600 and slept[-1] == 60, str(slept))
arm("once spent, each later reference on that host gets one attempt and no wait", per == [4, 4, 4, 2, 1, 1] and codes[:6] == [429] * 6, "%s %s" % (per, codes))
arm("control: another host still waits and retries, and answers 200", codes[6] == 200, "%s %s" % (codes, slept))

# a body that breaks off after the HTTP answer is "no answer" too, never an empty token or a crash
class Broken(_io.BytesIO):
    status = 200

    def read(self, *a):
        raise socket.timeout("read timed out")


class Garbled(_io.BytesIO):
    status = 200


def body_breaks(on, times, doc):
    """Requests whose url holds `on` get a Broken body the first `times` times, then `doc` as JSON; the rest answer 200/401."""
    seen = {"n": 0}

    def behave(u, n):
        if on in u:
            seen["n"] += 1
            return Broken(b"{") if seen["n"] <= times else ok_json(u, doc)
        return OK(b"{}") if "/manifests/" in u else ok_json(u, doc)
    return behave


codes, urls, slept = live(body_breaks("quay.io/api", 1, {"tags": [{"name": "1.0"}]}), quay_ref)
arm("quay tag API: a body that breaks off once, then succeeds, is OK", codes == [200] and len(urls) == 2, "%s %s" % (codes, urls))
codes, urls, slept = live(body_breaks("quay.io/api", 99, {}), quay_ref)
arm("quay tag API: a body that always breaks off is 0 (no response), asked 4 times, no crash", codes == [0] and len(urls) == 4, "%s %s" % (codes, urls))
codes, urls, slept = live(lambda u, n: Garbled(b"<html>busy</html>"), quay_ref)
arm("quay tag API: a body that is not JSON is 0 too", codes == [0] and len(urls) == 4, "%s %s" % (codes, urls))
codes, urls, slept = live(lambda u, n: ok_json(u, ["1.0"]), quay_ref)
arm("quay tag API: JSON that is not an object is 0 too, not 404", codes == [0] and len(urls) == 4, "%s %s" % (codes, urls))
codes, urls, slept = live(body_breaks("ghcr.io/token", 1, {"token": "t"}), ghcr_ref)
arm("GHCR token: a body that breaks off once, then succeeds, is OK", codes == [200] and len(manifests(urls)) == 1, "%s %s" % (codes, urls))
codes, urls, slept = live(body_breaks("ghcr.io/token", 99, {}), ghcr_ref)
arm("GHCR token: a body that always breaks off is 0, not an empty token and a false 401, and no manifest is asked",
    codes == [0] and manifests(urls) == [], "%s %s" % (codes, urls))
codes, urls, slept = live(body_breaks("auth.docker.io", 1, {"token": "t"}), docker_ref)
arm("Docker Hub token: a body that breaks off once, then succeeds, is OK", codes == [200], "%s %s" % (codes, urls))
codes, urls, slept = live(body_breaks("auth.docker.io", 99, {}), docker_ref)
arm("Docker Hub token: a body that always breaks off is 0, not a false 401", codes == [0] and manifests(urls) == [], "%s %s" % (codes, urls))
hs = {"n": 0}


def handshake_breaks(u, n):
    if "auth.acme.io" in u:
        hs["n"] += 1
        return Broken(b"{") if hs["n"] == 1 else ok_json(u, {"token": "anon"})
    return OK(b"{}") if n > 2 else http(u, 401, WWW_Authenticate=BEARER)


codes, urls, slept = live(handshake_breaks)
arm("WWW-Authenticate token: a body that breaks off once, then succeeds, completes the handshake", codes == [200], "%s %s" % (codes, urls))
codes, urls, slept = live(lambda u, n: ok_json(u, {}) if "/token" in u else http(u, 401), ghcr_ref)
arm("control: a valid JSON body with no token is an empty token as before: the manifest is asked and its 401 stands",
    codes == [401] and len(manifests(urls)) == 1 and slept == [], "%s %s" % (codes, urls))

# the budget also counts the time the unanswered attempts took (a hanging registry costs TIMEOUT each)
tick = {"t": -25}


def clock():
    tick["t"] += 25
    return tick["t"]


real_mono, time.monotonic = time.monotonic, clock
try:
    refs5 = tuple(("slow.acme.io", "a/r%d" % i, "1.0") for i in range(5))
    codes, urls, slept = live(lambda u, n: http(u, 429, Retry_After="60"), refs5)
finally:
    time.monotonic = real_mono
per = [sum(1 for u in urls if "/a/r%d/" % i in u) for i in range(5)]
arm("attempts that each take 25 s use the host's budget up sooner: 375 s of waiting, not 600, and fewer attempts",
    sum(slept) == 375 and per == [4, 4, 2, 1, 1], "%s %s" % (slept, per))

# main(): classify by the status it is given -------------------------------------------------------------------------
SKIPPED = "REGISTRY DID NOT ANSWER, REFERENCE NOT CHECKED"
two = {"chart/Chart.yaml": CHART, "chart/templates/a.yaml": DEPLOY % "ghcr.io/acme/slow:1.0.0",
       "chart/templates/b.yaml": DEPLOY % "ghcr.io/acme/gone:1.0.0"}
code, out, asked = run({"chart/Chart.yaml": CHART, "chart/templates/a.yaml": DEPLOY % "ghcr.io/acme/slow:1.0.0"}, {"acme/slow": 429})
arm("a registry that never answers: SKIP, its own section with the status, exit 2",
    code == 2 and "SKIP" in out and SKIPPED + ": 1" in out and "HTTP 429" in out, out)
arm("that is not a finding: no UNRESOLVABLE, no FAIL, no 'all references resolve', and it says to run again later",
    "UNRESOLVABLE" not in out and "FAIL" not in out and "all references resolve" not in out and "not a finding" in out and "again later" in out, out)
code, out, asked = run(two, {"acme/slow": 429, "acme/gone": 404})
arm("one 404 and one persistent 429: exit 1, both sections printed, each reference in its own",
    code == 1 and "UNRESOLVABLE REFERENCES: 1" in out and SKIPPED + ": 1" in out
    and out.index("acme/gone:1.0.0  ->") < out.index(SKIPPED) < out.index("acme/slow:1.0.0  ->"), out)
code, out, asked = run(two, {"acme/slow": 503})
arm("a 503 is not checked, and a 404-free run exits 2", code == 2 and "HTTP 503" in out, out)
code, out, asked = run({"chart/Chart.yaml": CHART, "chart/templates/a.yaml": DEPLOY % "ghcr.io/acme/slow:1.0.0"}, {"acme/slow": 0})
arm("no HTTP response at all is listed as such", code == 2 and "no HTTP response" in out and "UNRESOLVABLE" not in out, out)
code, out, asked = run({"chart/Chart.yaml": CHART, "chart/templates/a.yaml": DEPLOY % "ghcr.io/acme/slow:1.0.0"}, {"acme/slow": 404})
arm("control: the same image answering 404 is unresolvable, exit 1, no not-checked section", code == 1 and SKIPPED not in out, out)
code, out, asked = run(two)
arm("control: everything answering 200 is unchanged: exit 0, 'all references resolve', no not-checked section",
    code == 0 and "all references resolve" in out and SKIPPED not in out and "SKIP" not in out, out)

# the minimum number of distinct references -----------------------------------------------------------------------------
MINS = {"chart/Chart.yaml": CHART + "dependencies:\n  - name: d1\n    version: 1.0.0\n    repository: oci://ghcr.io/acme\n"
                            "  - name: d2\n    version: 2.0.0\n    repository: oci://ghcr.io/acme\n",
        "chart/templates/a.yaml": DEPLOY % "ghcr.io/acme/i1:1.0.0", "chart/templates/b.yaml": DEPLOY % "ghcr.io/acme/i1:1.0.0"}
code, out, asked = run(MINS, env={"PREFLIGHT_MIN_CHARTS": "3"})
arm("min-charts above what is found: exit 1, says found 2 and expected 3, and no registry is asked",
    code == 1 and asked == [] and "at least 3" in out and "found 2" in out and "ghcr.io/acme/d1:" in out, out + str(asked))
code, out, asked = run(MINS, env={"PREFLIGHT_MIN_CHARTS": "2"})
arm("min-charts at what is found: passes and the registry is asked", code == 0 and len(asked) == 3, out + str(asked))
code, out, asked = run(MINS, env={"PREFLIGHT_MIN_CHARTS": "1"})
arm("min-charts below what is found: passes", code == 0, out)
code, out, asked = run(MINS, env={"PREFLIGHT_MIN_IMAGES": "2"})
arm("min-images above (the same image in two files counts once): exit 1, found 1, no registry call",
    code == 1 and asked == [] and "at least 2" in out and "found 1" in out, out + str(asked))
code, out, asked = run(MINS, env={"PREFLIGHT_MIN_IMAGES": "1"})
arm("min-images at what is found: passes", code == 0 and len(asked) == 3, out + str(asked))
code, out, asked = run(MINS, env={"PREFLIGHT_MIN_IMAGES": "0", "PREFLIGHT_MIN_CHARTS": "2.0"})
arm("control: 0 asks for no minimum, and a number input written 2.0 reads as 2", code == 0, out)
code, out, asked = run(MINS, env={"PREFLIGHT_MIN_IMAGES": "", "PREFLIGHT_MIN_CHARTS": ""})
arm("control: empty minimums behave as today", code == 0 and len(asked) == 3, out + str(asked))

print("arms: %d of %d" % (ran, EXPECTED_ARMS))
if ran != EXPECTED_ARMS:
    print("UNREADABLE SUITE: it ran %d arms but declares %d; change EXPECTED_ARMS only on purpose." % (ran, EXPECTED_ARMS))
    sys.exit(2)
if bad:
    print("FAILED: %d arm(s)" % len(bad))
    sys.exit(1)
print("all arms pass")
