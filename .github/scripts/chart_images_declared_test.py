#!/usr/bin/env python3
"""chart-images.yaml: the declared-images contract (Chart.yaml annotation `krateo.io/images`).

    python3 -I .github/scripts/chart_images_declared_test.py [repo-root]     (needs helm, yq, bash, awk and GNU sed on PATH;
    like chart_images_test.py it FAILS on macOS, whose BSD sed lacks the GNU in-place flag form the step uses: run it on Linux or with GNU sed first on PATH)

The step "Verify chart-referenced images exist" is lifted out of the workflow and run as written over charts BUILT
HERE (nothing is picked from the estate and assumed clean), with `docker`, `sleep` and `gh` shims on PATH: `docker
manifest inspect` answers from a list of refs the test says exist and records every ref it was asked about, so what
the gate PROBED is observable with no registry and no 60-minute wait.

  no-op        a chart with NO annotation: the output is byte-identical to the committed golden, which was captured
               from the gate as it was BEFORE this contract existed (testdata/chart-images-declared/golden-*.txt),
               and the registry is probed for exactly what it was probed for before.
  positive     the same environment, a chart that DOES declare: the new path fires (the declared ref is probed, the
               summary line is printed), so the no-op arms are not "code that never ran".
  step 1       parse: one fixture per way to be wrong, each rejected by NAME and never probed; absent, empty and
               malformed are three different outcomes; a clean (whitespace, blank lines, CRLF) one is accepted.
  step 2       registry: the declared ref is rendered but not published -> MISSING, by name (step 3 satisfied).
  step 3       render: the declared ref is published but the chart no longer renders it -> fails by name (step 2
               satisfied), including the 1.2.3-in-1.2.30 and 1.2.3-in-1.2.3-rc1 prefix traps.
  stamping     `...:CHART_VERSION` in the annotation is read from the STAMPED copy; unresolved APP_VERSION is an error.
  classify     (probe budget and verdicts) after `docker manifest inspect` fails the gate asks the registry ONCE, with a
               `curl` shim standing in for it, and sorts the answer: THROTTLED (429), UNAUTHORIZED (401/403) and UNKNOWN
               (anything else, a failed request) are "not verified" and never counted as missing;
               only a 404/MANIFEST_UNKNOWN is MISSING. A HEAD 200 is a presence proof: OK, logged with the inspect reason
               (inspect is a GET and fails under throttling; the HEAD is neither counted nor throttled). When inspect's
               stderr names a rate limit every later attempt probes with the HEAD instead (inspect is the throttled GET and
               cannot see the image appear), stopping only on a verdict waiting cannot change (OK, THROTTLED); MISSING,
               UNAUTHORIZED and UNKNOWN keep the full budget. No manifest GET is ever made on that path. Any non-zero of either fails the job; there is no soft mode. The
               long wait is paid by the first reference that exhausts it, later ones get a short budget.
  mutation     each of the above is repeated against the step with ONE mechanism removed, and must then behave
               differently: a fixture that cannot express the defect would pass both ways and license nothing.

Regenerate the goldens (only against the pre-contract gate, passed as WF_OVERRIDE):
    WF_OVERRIDE=<old chart-images.yaml> WRITE_GOLDEN=1 python3 -I .github/scripts/chart_images_declared_test.py .
"""
import copy, os, re, shutil, subprocess, sys, tempfile
import yaml

ROOT = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else ".")
WF = os.environ.get("WF_OVERRIDE") or os.path.join(ROOT, ".github", "workflows", "chart-images.yaml")
GOLD = os.path.join(ROOT, ".github", "scripts", "testdata", "chart-images-declared")
WRITE_GOLDEN = os.environ.get("WRITE_GOLDEN") == "1"
STEP = "Verify chart-referenced images exist"
bad = []
ARMS_RUN = 0

# Declared count; a skipped arm looks exactly like a passed one (see chart_images_vendored_test.py).
EXPECTED_ARMS = 193


def arms_guard(ran):
    print("arms: %d of %d" % (ran, EXPECTED_ARMS))
    if ran != EXPECTED_ARMS:
        print("UNREADABLE SUITE: it ran %d arms but declares %d. An arm was skipped or added, so a pass or a failure "
              "here says nothing about the arms that did not run. This is a broken instrument, not a failed check: "
              "restore the arm, or change EXPECTED_ARMS if the arm list was changed on purpose." % (ran, EXPECTED_ARMS))
        sys.exit(2)


steps = yaml.safe_load(open(WF))["jobs"]["chart-images"]["steps"]
run = [s["run"] for s in steps if s.get("name") == STEP]
if len(run) != 1:
    print(f"VOID: expected one step named {STEP!r}, found {len(run)}")
    sys.exit(2)
STEP_TEXT = run[0]

tmp = tempfile.mkdtemp()
shim = os.path.join(tmp, "shim")
os.makedirs(shim)


def write_exe(name, text):
    p = os.path.join(shim, name)
    open(p, "w").write(text)
    os.chmod(p, 0o755)


# `docker manifest inspect REF`: record REF, succeed only if it is listed in $EXISTS_FILE. sleep returns at once, so
# a ref that never appears costs 120 instant retries (the real budget, minus the waiting). gh fails: APP_VERSION is
# then resolved only from the input, never from the network.
write_exe("docker", '#!/bin/bash\n[ "$1 $2" = "manifest inspect" ] || exit 1\n'
                    'echo "$3" >> "$PROBE_LOG"\n'
                    '[ -n "$OK_AFTER" ] && [ "$(grep -Fxc -- "$3" "$PROBE_LOG")" -ge "$OK_AFTER" ] && exit 0\n'
                    'grep -Fxq -- "$3" "$EXISTS_FILE" && exit 0\n'
                    '[ -n "$INSPECT_ERR" ] && echo "$INSPECT_ERR" >&2\nexit 1\n')
write_exe("sleep", "#!/bin/bash\nexit 0\n")
write_exe("gh", "#!/bin/bash\nexit 1\n")
# `curl` stands in for the registry API. It records `<url> k=<1 if a credential/header config was passed on stdin> m=<HEAD|GET>` and
# answers by rule: CURL_RULES is a space-separated list of `<url substring>=<mode>` (the last matching rule wins),
# CURL_DEFAULT the mode otherwise. Manifest modes: 404 (MANIFEST_UNKNOWN body), 429, 401, 401wa, 403, 500, 200, bodyrl (a 400
# 401wa is a 401 carrying WWW-Authenticate, as a token-gated PUBLIC registry answers; plain `401`
# deliberately carries NO such header, which is the negative control for discovery.
# whose body names the rate limit), fail (curl itself fails). Token modes: tok429, tok401, tok403, tokfail; any
# other mode gets a token.
write_exe("curl", r'''#!/bin/bash
out=""; url=""; k=0; m=GET; hdrout=""
while [ $# -gt 0 ]; do
  case "$1" in -o) out="$2"; shift ;; -D) hdrout="$2"; shift ;; -K) k=1; shift ;; -I) m=HEAD ;; -w|--max-time) shift ;; -*) ;; *) url="$1" ;; esac
  shift
done
if [ "$k" = 1 ]; then cat > /dev/null; fi
echo "$url k=$k m=$m" >> "$CURL_LOG"
mode="$CURL_DEFAULT"
for r in $CURL_RULES; do case "$url" in *"${r%%=*}"*) mode="${r#*=}" ;; esac; done
# CURL_HEAD, when set, is the mode for a manifest HEAD only: the registry then answers HEAD and GET differently.
# CURL_HEAD_OK_AFTER=N: from the Nth manifest HEAD on, the image has been pushed and the HEAD says 200.
if [ "$m" = HEAD ] && [ -n "$CURL_HEAD" ]; then case "$url" in */manifests/*) mode="$CURL_HEAD" ;; esac; fi
if [ "$m" = HEAD ] && [ -n "$CURL_HEAD_OK_AFTER" ]; then case "$url" in */manifests/*)
  [ "$(grep -c '/manifests/.* m=HEAD$' "$CURL_LOG")" -ge "$CURL_HEAD_OK_AFTER" ] && mode=200 ;; esac; fi
body=""
case "$url" in
  */token*)
    case "$mode" in
      tok429) code=429; body='{"errors":[{"code":"TOOMANYREQUESTS"}]}' ;;
      tok401) code=401 ;;
      tok403) code=403 ;;
      tokfail) exit 6 ;;
      *) code=200; body='{"token":"t","access_token":"t"}' ;;
    esac ;;
  *)
    case "$mode" in
      404) code=404; body='{"errors":[{"code":"MANIFEST_UNKNOWN"}]}' ;;
      429) code=429; body='{"errors":[{"code":"TOOMANYREQUESTS"}]}' ;;
      bodyrl) code=400; body='{"message":"You have reached your pull rate limit"}' ;;
      401|403|500|200) code="$mode" ;;
      401wa) code=401; wa=1 ;;
      401wahttp) code=401; wa=1; waplain=1 ;;
      fail) exit 6 ;;
      *) code=404; body='{"errors":[{"code":"MANIFEST_UNKNOWN"}]}' ;;
    esac ;;
esac
# The discovery header goes to -D, which is where real curl writes response headers. Only 401wa
# emits it: a plain 401 answers with no WWW-Authenticate at all, so an arm using `401` proves the
# probe still falls back to the anonymous request instead of inventing a realm.
if [ -n "$hdrout" ] && [ -n "${wa:-}" ]; then
  reg="${url#https://}"; reg="${reg%%/*}"; rp="${url#*/v2/}"; rp="${rp%%/manifests/*}"
  sch=https; [ -n "${waplain:-}" ] && sch=http
  printf 'HTTP/1.1 401 Unauthorized\r\nWww-Authenticate: Bearer realm="%s://%s/token",service="%s",scope="repository:%s:pull"\r\n\r\n' "$sch" "$reg" "$reg" "$rp" > "$hdrout"
fi
if [ "$m" = HEAD ]; then body=""; fi
printf '%s' "$body" > "$out"
printf '%s' "$code"
''')

COUNTER = [0]


def make_root(charts):
    """charts: {dirname: (chart_yaml_text, {template filename: text})} -> a chart_root."""
    COUNTER[0] += 1
    root = os.path.join(tmp, "root%d" % COUNTER[0])
    for name, (cy, tpls) in charts.items():
        d = os.path.join(root, name)
        os.makedirs(os.path.join(d, "templates"))
        open(os.path.join(d, "Chart.yaml"), "w", newline="").write(cy)
        for f, t in tpls.items():
            open(os.path.join(d, "templates", f), "w").write(t)
    return root


LAST = {}  # the side files of the most recent gate() run: curl log, GITHUB_OUTPUT, GITHUB_STEP_SUMMARY


def gate(charts, exists=(), step=None, app_version="4.5.6", curl_rules="", curl_default="404", ok_after="", inspect_err="", curl_head="", head_ok_after=""):
    """Run the step. Returns (rc, output, refs the registry was asked about). The output is normalised only by
    replacing the temp root, so a golden compares byte for byte otherwise."""
    root = make_root(charts)
    script = os.path.join(tmp, "step%d.sh" % COUNTER[0])
    open(script, "w").write(step or STEP_TEXT)
    ex = os.path.join(tmp, "exists%d" % COUNTER[0])
    open(ex, "w").write("".join(r + "\n" for r in exists))
    log = os.path.join(tmp, "probes%d" % COUNTER[0])
    open(log, "w").close()
    clog, gout, gsum = (os.path.join(tmp, "%s%d" % (n, COUNTER[0])) for n in ("curl", "ghout", "ghsum"))
    for f in (clog, gout, gsum):
        open(f, "w").close()
    env = dict(os.environ, PATH=shim + os.pathsep + os.environ["PATH"], CHART_VERSION_IN="1.2.3",
               APP_VERSION_IN=app_version, VENDORED_DEPENDENCIES="false", CHART_ROOT=root, GH_TOKEN="unused",
               GITHUB_REPOSITORY="example/example", GITHUB_REF="refs/heads/test", EXISTS_FILE=ex, PROBE_LOG=log,
               OK_AFTER=str(ok_after), INSPECT_ERR=inspect_err, CURL_HEAD=curl_head, CURL_HEAD_OK_AFTER=str(head_ok_after), CURL_LOG=clog, CURL_RULES=curl_rules, CURL_DEFAULT=curl_default, GITHUB_OUTPUT=gout, GITHUB_STEP_SUMMARY=gsum)
    p = subprocess.run(["bash", script], env=env, capture_output=True, text=True)
    out = (p.stdout + p.stderr).replace(root, "<root>")
    # GITHUB_OUTPUT is parsed by LINE, not by whitespace. `key=value` permits spaces in the value --
    # `creates` carries `1 apps/Deployment` and the like -- and a whitespace split tears one output
    # into several tokens, most of them without an `=`, so dict() raised "dictionary update sequence
    # element #6 has length 1". That surfaced as the SUBJECT failing when it was this harness that
    # broke, which is the failure mode worth avoiding here: the step under test had written a
    # perfectly valid file.
    LAST.update(curl=open(clog).read().splitlines(),
                outputs=dict(l.split("=", 1) for l in open(gout).read().splitlines() if "=" in l),
                summary=open(gsum).read())
    return p.returncode, out, open(log).read().split()


def check(label, cond, detail=""):
    global ARMS_RUN
    ARMS_RUN += 1
    if cond:
        print("ok   " + label)
    else:
        bad.append(label)
        print("FAIL " + label + "\n" + re.sub(r"(?m)^", "    ", detail))


def chart(name, annotation=None, annotations_raw=None, version="CHART_VERSION", app="", tpl=None):
    """A Chart.yaml (as the repo carries it: placeholders unstamped) and one template holding `tpl`."""
    cy = "apiVersion: v2\nname: %s\nversion: %s\n" % (name, version)
    if app:
        cy += "appVersion: %s\n" % app
    if annotations_raw is not None:
        cy += annotations_raw
    elif annotation is not None:
        cy += "annotations:\n  krateo.io/images: |\n" + "".join("    " + l + "\n" for l in annotation.split("\n"))
    return {name: (cy, {"cm.yaml": tpl if tpl is not None else CEL % "ghcr.io/example/runner:1.2.3"})}


# The shape the real chart ships its runner in: only inside a JSON document in a ConfigMap, where the gate's grep
# (`image:` followed by a ref) cannot see it, because the character after `image` is a quote.
CEL = 'apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: policy\ndata:\n  expr: \'{"image": "%s", "x": 1}\'\n'
PLAIN = ('apiVersion: apps/v1\nkind: Deployment\nmetadata:\n  name: app\nspec:\n  selector:\n    matchLabels: {a: b}\n'
         '  template:\n    metadata:\n      labels: {a: b}\n    spec:\n      containers:\n'
         '      - name: app\n        image: ghcr.io/example/app:1.0.0\n')
NOIMG = 'apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: plain\ndata:\n  a: b\n'
RUNNER = "ghcr.io/example/runner:1.2.3"

# ---- NO-OP: no annotation, output identical to the pre-contract gate ----------------------------------------------
noop = {
    "plain": (chart("plain", tpl=PLAIN), ["ghcr.io/example/app:1.0.0"], ["ghcr.io/example/app:1.0.0"]),
    "json-only-undeclared": (chart("jsononly", tpl=CEL % RUNNER), [RUNNER], []),
    "no-image": (chart("noimg", tpl=NOIMG), [], []),
    # the grep matches something and there is a SECOND chart: counts and per-chart lines are unchanged
    "two-charts": ({**chart("a", tpl=PLAIN), **chart("b", tpl=NOIMG)}, ["ghcr.io/example/app:1.0.0"], ["ghcr.io/example/app:1.0.0"]),
}
GREEN_BL = "0 image(s) not verified: 0 throttled, 0 unauthorized, 0 unknown; 0 missing"
# the pre-change gate, restored: breakdown and step-summary write only when failed + unverified > 0
OLD_GATE_STEP = STEP_TEXT.replace('summary="${unverified} image(s) not verified', 'if [ $((failed+unverified)) -gt 0 ]; then summary="${unverified} image(s) not verified', 1)
OLD_GATE_STEP = OLD_GATE_STEP.replace('echo "$summary" >> "$GITHUB_STEP_SUMMARY"; fi', 'echo "$summary" >> "$GITHUB_STEP_SUMMARY"; fi; fi', 1)
assert OLD_GATE_STEP != STEP_TEXT and OLD_GATE_STEP.count("failed+unverified") == 1, "VOID: old-gate mutation did not apply"
rc_noop = {}
for label, (charts, exists, want_probes) in noop.items():
    rc, out, probes = gate(charts, exists)
    rc_noop[label] = (rc, out, probes)
    gf = os.path.join(GOLD, "golden-%s.txt" % label)
    if WRITE_GOLDEN:
        os.makedirs(GOLD, exist_ok=True)
        open(gf, "w").write("rc=%d\nprobes=%s\n%s" % (rc, " ".join(probes), out))
        print("wrote " + gf)
    gold = open(gf).read() if os.path.exists(gf) else "<missing golden>"
    now = "rc=%d\nprobes=%s\n%s" % (rc, " ".join(probes), out)
    # "the recorded golden", NOT "the pre-contract gate". These files began as a snapshot of the gate
    # BEFORE the declared-images contract (that is what the WF_OVERRIDE recipe at the top produces),
    # but they stopped being that at ca8a1d6, which added the all-zero breakdown line and regenerated
    # them -- the line is in the goldens now. So this arm compares against a snapshot of THIS gate's
    # own output, and a change that legitimately adds output regenerates it, in the same commit, the
    # way ca8a1d6 did.
    #
    # The old wording cost real time: it reads as "a baseline that must never move", which makes a
    # legitimate new line look like a regression and invites weakening the arm instead of refreshing
    # the file. What stops a regeneration from hiding a real change is the SEMANTIC arm below plus a
    # diff of the regenerated files, not the wording here.
    check("no-op %s: passes, probes exactly %r, and rc, probes and output are byte-identical to the recorded golden" % (label, want_probes),
          rc == 0 and probes == want_probes and now == gold,
          "want:\n%s\ngot:\n%s\n(if this difference is an intended output change, regenerate with WRITE_GOLDEN=1 and diff the result)" % (gold, now))
    # What must NOT move for a chart that passed before is checked directly here, independently of the
    # golden: this arm survives any added log line, so it is the one that makes a golden regeneration
    # safe rather than merely quiet.
    ok_lines = [l for l in out.splitlines() if l.startswith("  OK      ")]
    check("no-op %s: exit status 0 and per-image verdicts unchanged (one OK line per probed ref, no MISSING/THROTTLED/UNAUTHORIZED/UNKNOWN)" % label,
          rc == 0 and sorted(l.split()[1] for l in ok_lines) == sorted(want_probes)
          and not re.search(r"(?m)^  (MISSING|THROTTLED|UNAUTHORIZED|UNKNOWN) ", out), out)
    check("no-op %s: no line of the output mentions the contract" % label,
          "krateo.io/images" not in out and "declared" not in out, out)

# ---- POSITIVE CONTROL: same environment, a chart that declares -----------------------------------------------------
rc, out, probes = gate(chart("jsononly", annotation=RUNNER), [RUNNER])
check("positive: JSON-only image, declared, published: passes", rc == 0, out)
check("positive: the declared ref was PROBED (the new path ran; the undeclared twin probed nothing)",
      probes == [RUNNER] and rc_noop["json-only-undeclared"][2] == [], "%r vs %r" % (probes, rc_noop["json-only-undeclared"][2]))
check("positive: the summary line is printed, which the no-annotation run never prints",
      "jsononly: krateo.io/images: 1 declared image(s) found in the render" in out
      and "verified 1 image(s) declared in krateo.io/images" in out
      and "declared" not in rc_noop["json-only-undeclared"][1], out)
check("positive: the gate's own grep found nothing here (checked 1 comes only from the declaration)",
      "checked 1 image reference(s)" in out and "checked 0 image reference(s)" in rc_noop["json-only-undeclared"][1], out)

# the same image found by BOTH the grep and the declaration is probed once (deduplicated), counted once
rc, out, probes = gate(chart("plain", annotation="ghcr.io/example/app:1.0.0", tpl=PLAIN), ["ghcr.io/example/app:1.0.0"])
check("positive: an image both grepped and declared is probed once", rc == 0 and probes == ["ghcr.io/example/app:1.0.0"]
      and "checked 1 image reference(s)" in out, out)

# a digest ref
DIG = "ghcr.io/example/runner@sha256:" + "a" * 64
rc, out, probes = gate(chart("dig", annotation=DIG, tpl=CEL % DIG), [DIG])
check("positive: a digest ref is accepted, rendered, probed", rc == 0 and probes == [DIG], out)

# a registry with a port, and several refs, blank lines, indentation, a CRLF line
R2, R3 = "localhost:5000/team/tool:v2", "ghcr.io/example/other:2.0.0-rc1"
many = "%s  \n\n  \t%s\n\n%s\n" % (RUNNER, R2, R3)
tpl = 'apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: m\ndata:\n  e: \'{"a": "%s", "b": "%s", "c": "%s"}\'\n' % (RUNNER, R2, R3)
rc, out, probes = gate(chart("many", annotation=many, tpl=tpl), [RUNNER, R2, R3])
check("clean: trailing and leading whitespace, blank lines, a tab and a registry port are accepted; all three probed",
      rc == 0 and sorted(probes) == sorted([RUNNER, R2, R3]) and "3 declared image(s)" in out, out)

# ---- STEP 1: parse -------------------------------------------------------------------------------------------------
malformed = {
    "free text": "not a ref",
    "no registry/repo": "nginx:1.2.3",
    "no tag": "ghcr.io/example/runner",
    "interior space": "ghcr.io/example/runner:1.2.3 extra",
    "uppercase repo": "ghcr.io/Example/Runner:1.2.3",
    "URL scheme": "https://ghcr.io/example/runner:1.2.3",
    "tag and digest": "ghcr.io/example/runner:1.2.3@sha256:" + "a" * 64,
    "short digest": "ghcr.io/example/runner@sha256:abc",
    "empty tag": "ghcr.io/example/runner:",
    "bullet": "- ghcr.io/example/runner:1.2.3",
}
for why, entry in malformed.items():
    # The ENTRY is also rendered and published, so neither step 2 nor 3 could be what rejects it.
    rc, out, probes = gate(chart("bad", annotation=entry, tpl=CEL % entry.lstrip("- ")), [entry, entry.lstrip("- ")])
    check("step 1 (%s): rejected, naming the entry as not well-formed, and never probed" % why,
          rc != 0 and ("::error::bad: krateo.io/images entry '%s' is not a well-formed image ref" % entry) in out and probes == [], out)
# one bad line among good ones: the bad one is named, the good ones are not blamed
rc, out, probes = gate(chart("mix", annotation=RUNNER + "\nnot a ref", tpl=CEL % RUNNER), [RUNNER])
check("step 1: a malformed line beside a good one fails, names only the bad one", rc != 0
      and "entry 'not a ref'" in out and ("entry '%s'" % RUNNER) not in out, out)
# absent / empty / whitespace-only / malformed are four different outcomes
rc_abs, out_abs, _ = gate(chart("c", tpl=CEL % RUNNER), [RUNNER])
rc_emp, out_emp, p_emp = gate(chart("c", annotations_raw='annotations:\n  krateo.io/images: ""\n', tpl=CEL % RUNNER), [RUNNER])
rc_ws, out_ws, p_ws = gate(chart("c", annotation="  \n\n   ", tpl=CEL % RUNNER), [RUNNER])
rc_nul, out_nul, p_nul = gate(chart("c", annotations_raw='annotations:\n  krateo.io/images:\n', tpl=CEL % RUNNER), [RUNNER])
check("step 1: absent declares nothing (passes)", rc_abs == 0, out_abs)
check("step 1: an empty string, a whitespace-only value and a bare key declare nothing (pass, nothing probed)",
      rc_emp == rc_ws == rc_nul == 0 and p_emp == p_ws == p_nul == [], out_emp + out_ws + out_nul)
rc_m, out_m, _ = gate(chart("c", annotation="not a ref", tpl=CEL % RUNNER), [RUNNER])
check("step 1: malformed is NOT the same outcome as absent or empty (exit status and output both differ)",
      rc_m != rc_abs and out_m != out_abs and out_m != out_emp, out_m)
rc, out, probes = gate(chart("c", annotations_raw='annotations:\n  krateo.io/images:\n    - ghcr.io/example/runner:1.2.3\n', tpl=CEL % RUNNER), [RUNNER])
check("step 1: a YAML list instead of a string never gets past helm itself (the gate fails as 'did not render', nothing probed)",
      rc != 0 and "did not render" in out and probes == [], out)
rc, out, probes = gate(chart("c", annotations_raw='annotations:\n  krateo.io/images: 12\n', tpl=CEL % RUNNER), [RUNNER])
check("step 1: a number is rejected as not a string", rc != 0 and "is not a string" in out, out)
rc, out, probes = gate(chart("c", annotations_raw='annotations:\n  other: "krateo.io/images mentioned in a value"\n', tpl=CEL % RUNNER), [RUNNER])
check("step 1: the key's name appearing elsewhere (another value) is not a declaration", rc == 0 and probes == [], out)

# ---- STEP 2: registry ----------------------------------------------------------------------------------------------
rc, out, probes = gate(chart("c", annotation=RUNNER), [])  # rendered (CEL default) but not published
check("step 2: declared and rendered but NOT published: fails MISSING, by name", rc != 0
      and "MISSING %s   <- referenced by c" % RUNNER in out
      and "::error::chart c references an image that does not exist: %s" % RUNNER in out, out)
check("step 2: the same chart, published: passes (the fixture differs from the failing one only in the registry)",
      gate(chart("c", annotation=RUNNER), [RUNNER])[0] == 0)
check("step 2: it was retried with the loop's budget (120 attempts), not probed once",
      len(probes) == 120 and set(probes) == {RUNNER}, str(len(probes)))

# ---- STEP 3: the render --------------------------------------------------------------------------------------------
rc, out, probes = gate(chart("c", annotation=RUNNER, tpl=CEL % "ghcr.io/example/runner:1.2.4"), [RUNNER, "ghcr.io/example/runner:1.2.4"])
check("step 3: published but no longer rendered (bumped in the template, not in the annotation): fails by name",
      rc != 0 and ("::error::c: krateo.io/images declares %s, but the rendered chart does not contain it" % RUNNER) in out, out)
check("step 3: the stale ref is not sent to the registry (and the registry has it, so step 2 cannot be what failed)",
      RUNNER not in probes, str(probes))
for why, rendered in {"1.2.3 inside 1.2.30": "ghcr.io/example/runner:1.2.30", "1.2.3 inside 1.2.3-rc1": "ghcr.io/example/runner:1.2.3-rc1",
                      "preceded by a ref character": "evilghcr.io/example/runner:1.2.3",
                      "path-extended repo": "xghcr.io/example/runner:1.2.3"}.items():
    rc, out, probes = gate(chart("c", annotation=RUNNER, tpl=CEL % rendered), [RUNNER, rendered])
    check("step 3 (%s): a substring of a DIFFERENT ref is not the declared one" % why, rc != 0 and "does not contain it" in out, out)
# the boundary accepts what a real render has around a ref
for why, ctx in {"end of line": "image: %s\n", "quoted": 'image: "%s"\n', "in a sentence": "see %s here\n",
                 "end of file, no newline": "%s"}.items():
    t = 'apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: m\ndata:\n  note: |\n    ' + (ctx % RUNNER).rstrip("\n") + "\n"
    rc, out, probes = gate(chart("c", annotation=RUNNER, tpl=t), [RUNNER])
    check("step 3 (%s): found, so it passes" % why, rc == 0 and probes == [RUNNER], out)
# the declaration holds a ref the chart renders under a value switch: not rendered with the given values -> named
rc, out, _ = gate(chart("c", annotation=RUNNER, tpl="{{- if .Values.on }}\n" + CEL % RUNNER + "{{- end }}\n" + NOIMG), [RUNNER])
check("step 3: an image behind a value that is off is not 'found' (named; ci/*-values.yaml is the remedy)", rc != 0 and "does not contain it" in out, out)

# ---- STAMPING ------------------------------------------------------------------------------------------------------
# Chart.yaml is stamped, templates are not: the chart's real runner tag follows .Chart.Version.
ST = CEL % "ghcr.io/example/runner:{{ .Chart.Version }}"
RS = "ghcr.io/example/runner:1.2.3"
rc, out, probes = gate(chart("c", annotation="ghcr.io/example/runner:CHART_VERSION", tpl=ST), [RS])
check("stamping: `...:CHART_VERSION` in the annotation passes after stamping, and the registry sees the stamped ref",
      rc == 0 and probes == [RS], out)
check("stamping: the literal placeholder never reaches the registry",
      not any("CHART_VERSION" in p for p in probes), str(probes))
rc, out, probes = gate(chart("c", annotation="ghcr.io/example/runner:SOURCE_REF", tpl=ST), [RS])
check("stamping: SOURCE_REF is stamped the same way", rc == 0 and probes == [RS], out)
APPT = CEL % "ghcr.io/example/runner:{{ .Chart.AppVersion }}"
rc, out, probes = gate(chart("c", annotation="ghcr.io/example/runner:APP_VERSION", app="APP_VERSION", tpl=APPT), ["ghcr.io/example/runner:4.5.6"])
check("stamping: `...:APP_VERSION` passes when APP_VERSION resolved", rc == 0 and probes == ["ghcr.io/example/runner:4.5.6"], out)
rc, out, probes = gate(chart("c", annotation="ghcr.io/example/runner:APP_VERSION", app="APP_VERSION", tpl=APPT), ["ghcr.io/example/runner:APP_VERSION"], app_version="")
check("unresolved APP_VERSION: an ERROR naming the ref and the input to pass, and the literal is never probed",
      rc != 0 and "::error::c: krateo.io/images entry 'ghcr.io/example/runner:APP_VERSION' still contains APP_VERSION" in out
      and "Pass the app_version input" in out and probes == [], out)
check("unresolved APP_VERSION: the existing warning is still printed (unchanged)",
      "could not resolve APP_VERSION" in out, out)
rc, out, probes = gate(chart("c", annotation=RUNNER), [RUNNER], app_version="")
check("unresolved APP_VERSION: a declaration that does not use the placeholder is unaffected", rc == 0 and probes == [RUNNER], out)

# ---- #182: the same image written another way --------------------------------------------------------------------
BB = "sha256:" + "b" * 64
HUB_Q = "docker.io/library/busybox@" + BB          # the qualified form, which parses
HUB_BARE = "busybox@" + BB                          # what a vendored subchart renders
INIT = ('apiVersion: v1\nkind: Pod\nmetadata:\n  name: p\nspec:\n  initContainers:\n  - name: i\n    image: %s\n'
        '  containers:\n  - name: c\n    image: ghcr.io/example/app:1.0.0\n')


def pair(repo, tag, registry=None, kind="ClickHouseCluster"):
    reg = "      registry: %s\n" % registry if registry else ""
    return ("apiVersion: example.io/v1\nkind: %s\nmetadata:\n  name: x\nspec:\n  containerTemplate:\n    image:\n%s"
            "      repository: %s\n      tag: %s\n" % (kind, reg, repo, tag))


APP = "ghcr.io/example/app:1.0.0"
rc, out, probes = gate(chart("hub", annotation=HUB_Q, tpl=INIT % HUB_BARE), [HUB_Q, APP])
check("#182 hub: docker.io/library/busybox@<digest> is found where the render writes busybox@<digest>, and is probed as declared",
      rc == 0 and "is in the render written as %s" % HUB_BARE in out and HUB_Q in probes, out)
rc, out, probes = gate(chart("hub", annotation="clickhouse/clickhouse-keeper:26.10.3.7",
                             tpl=CEL % "docker.io/clickhouse/clickhouse-keeper:26.10.3.7"), ["clickhouse/clickhouse-keeper:26.10.3.7"])
check("#182 hub: a two-part Docker Hub name declared without docker.io/ is found where the render writes it with it",
      rc == 0 and "written as docker.io/clickhouse/clickhouse-keeper:26.10.3.7" in out, out)
rc, out, probes = gate(chart("hub", annotation=HUB_Q, tpl=INIT % ("evil/busybox@" + BB)), [HUB_Q, "evil/busybox@" + BB, APP])
check("#182 hub, MUST FAIL: busybox@<digest> inside another namespace's evil/busybox@<digest> is not the declared image",
      rc != 0 and "does not contain it" in out and HUB_Q not in probes, out)
rc, out, _ = gate(chart("hub", annotation="ghcr.io/example/busybox@" + BB, tpl=INIT % HUB_BARE), ["ghcr.io/example/busybox@" + BB, APP])
check("#182 hub, MUST FAIL: another registry's name gets no Docker Hub spelling (ghcr.io/example/busybox is not busybox)",
      rc != 0 and "does not contain it" in out, out)

CH = "clickhouse/clickhouse-server:26.10.3.7"
for why, tpl in {"plain repository": pair("clickhouse/clickhouse-server", '"26.10.3.7"'),
                 "repository with docker.io/": pair("docker.io/clickhouse/clickhouse-server", "26.10.3.7"),
                 "separate registry key": pair("clickhouse/clickhouse-server", "26.10.3.7", registry="docker.io")}.items():
    rc, out, probes = gate(chart("pair", annotation=CH, tpl=tpl), [CH])
    check("#182 pair (%s): a {repository, tag} mapping that joins to the declared ref is found, and the declared ref is probed" % why,
          rc == 0 and "is in the render as a repository/tag pair" in out and probes == [CH], out)
rc, out, probes = gate(chart("pair", annotation="docker.io/clickhouse/clickhouse-keeper:26.10.3.7",
                             tpl=pair("clickhouse/clickhouse-keeper", "26.10.3.7", kind="KeeperCluster")), ["docker.io/clickhouse/clickhouse-keeper:26.10.3.7"])
check("#182 pair: the declared side is normalised too (docker.io/ declared, bare repository rendered)", rc == 0 and "repository/tag pair" in out, out)
for why, tpl in {"another tag": pair("clickhouse/clickhouse-server", "26.10.3.8"),
                 "a tag that only starts the same": pair("clickhouse/clickhouse-server", "26.10.3.70"),
                 "another repository": pair("clickhouse/clickhouse-keeper", "26.10.3.7"),
                 "repository and tag in two mappings": ("apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: m\ndata:\n"
                                                        "  a: x\nspec:\n  one:\n    repository: clickhouse/clickhouse-server\n"
                                                        "  two:\n    tag: 26.10.3.7\n"),
                 "another registry in the registry key": pair("clickhouse/clickhouse-server", "26.10.3.7", registry="quay.io")}.items():
    rc, out, probes = gate(chart("pair", annotation=CH, tpl=tpl), [CH])
    check("#182 pair, MUST FAIL (%s): stale, by name, and never probed" % why,
          rc != 0 and "declares %s, but the rendered chart does not contain it" % CH in out and CH not in probes, out)
DGP = "docker.io/clickhouse/clickhouse-server@" + BB
rc, out, _ = gate(chart("pair", annotation=DGP, tpl=pair("clickhouse/clickhouse-server", BB)), [DGP])
check("#182 pair, MUST FAIL: a digest declaration is never matched by a {repository, tag} pair", rc != 0 and "does not contain it" in out, out)
# the two fallbacks are load-bearing: remove each and its fixture fails
def _mut(old, new):
    assert STEP_TEXT.count(old) == 1, "VOID: mutation anchor not found once: " + old
    return STEP_TEXT.replace(old, new)


mut = _mut('done < <(decl_spellings "$decl_ref")', 'done < /dev/null')
rc1, out1, _ = gate(chart("hub", annotation=HUB_Q, tpl=INIT % HUB_BARE), [HUB_Q, APP], step=mut)
check("#182 mutation, spellings removed: the bare-busybox fixture is then stale", rc1 != 0 and "does not contain it" in out1, out1)
mut = _mut('decl_how="as a repository/tag pair"', ":")
rc1, out1, _ = gate(chart("pair", annotation=CH, tpl=pair("clickhouse/clickhouse-server", "26.10.3.7")), [CH], step=mut)
check("#182 mutation, pair match removed: the ClickHouse fixture is then stale", rc1 != 0 and "does not contain it" in out1, out1)
# a literal hit never takes the new path (so nothing that passed before is reported differently)
rc, out, _ = gate(chart("jsononly", annotation=RUNNER), [RUNNER])
check("#182: a declaration found literally prints no 'is in the render' line", rc == 0 and "is in the render" not in out, out)

# ---- MUTATIONS: remove ONE mechanism, the paired fixture must now behave differently --------------------------------
m = re.search(r"# BEGIN declared images.*?# END declared images", STEP_TEXT, re.S)
if not m:
    print("VOID: the `# BEGIN declared images` block is not in the step")
    sys.exit(2)
BLOCK = m.group(0)


def mutate(old, new, scope=None):
    """STEP_TEXT with `old` replaced by `new` exactly once (or in the BLOCK when scope is BLOCK, all occurrences);
    the replacement count is asserted, so a mutation that matched nothing cannot pass for a result."""
    text = scope or STEP_TEXT
    n = text.count(old)
    if n < 1:
        print("VOID: mutation anchor not found: " + old)
        sys.exit(2)
    out = text.replace(old, new)
    return STEP_TEXT.replace(scope, out) if scope else out


# step 3 removed
mut = mutate("if ! awk -v", "if false && ! awk -v")
stale = chart("c", annotation=RUNNER, tpl=CEL % "ghcr.io/example/runner:1.2.4")
rc0, _, _ = gate(stale, [RUNNER, "ghcr.io/example/runner:1.2.4"])
rc1, out1, _ = gate(stale, [RUNNER, "ghcr.io/example/runner:1.2.4"], step=mut)
check("mutation, step 3 removed: the stale-declaration fixture is then ACCEPTED (it can express the defect); unmutated it is rejected",
      rc0 != 0 and rc1 == 0, out1)
# step 3 weakened to a plain substring (no boundary): the prefix fixture is then accepted
mut = mutate('if (b=="" || (index(t,b)==0 && b!="/"))', "if (1)")
pre = chart("c", annotation=RUNNER, tpl=CEL % "evilghcr.io/example/runner:1.2.3")
rc0, _, _ = gate(pre, [RUNNER, "evilghcr.io/example/runner:1.2.3"])
rc1, out1, _ = gate(pre, [RUNNER, "evilghcr.io/example/runner:1.2.3"], step=mut)
check("mutation, boundary-before removed: 'preceded by a ref character' is then ACCEPTED; unmutated rejected", rc0 != 0 and rc1 == 0, out1)
mut = mutate('if (index(t,a)==0 || a=="")', "if (1)")
suf = chart("c", annotation=RUNNER, tpl=CEL % "ghcr.io/example/runner:1.2.30")
rc0, _, _ = gate(suf, [RUNNER, "ghcr.io/example/runner:1.2.30"])
rc1, out1, _ = gate(suf, [RUNNER, "ghcr.io/example/runner:1.2.30"], step=mut)
check("mutation, boundary-after removed: 1.2.3 inside 1.2.30 is then ACCEPTED; unmutated rejected", rc0 != 0 and rc1 == 0, out1)
# step 1 removed
mut = mutate('if ! [[ "$decl_ref" =~ $decl_ref_re ]]; then', "if false; then")
rc0, _, _ = gate(chart("c", annotation="not a ref", tpl=CEL % RUNNER), [RUNNER])
rc1, out1, _ = gate(chart("c", annotation="not a ref", tpl=CEL % "not a ref"), ["not a ref"], step=mut)
check("mutation, step 1 removed: a malformed entry is then not named as malformed (and, rendered, is accepted)",
      rc0 != 0 and "is not a well-formed image ref" not in out1 and rc1 == 0, out1)
# step 2 removed: declared refs are not given to the loop
mut = mutate('if [ -f "$decl_file" ]; then cat "$decl_file"; fi', ":")
unpub = chart("c", annotation=RUNNER)
rc0, _, _ = gate(unpub, [])
rc1, out1, p1 = gate(unpub, [], step=mut)
check("mutation, step 2 removed: declared-but-unpublished is then ACCEPTED and never probed; unmutated rejected",
      rc0 != 0 and rc1 == 0 and p1 == [], out1)
# stamping: read the ORIGINAL Chart.yaml instead of the stamped copy
mut = mutate('"$work/$name/Chart.yaml"', '"$d/Chart.yaml"', scope=BLOCK)
rc0, _, _ = gate(chart("c", annotation="ghcr.io/example/runner:CHART_VERSION", tpl=ST), [RS])
rc1, out1, p1 = gate(chart("c", annotation="ghcr.io/example/runner:CHART_VERSION", tpl=ST), [RS], step=mut)
check("mutation, annotation read from the unstamped original: the CHART_VERSION fixture then FAILS on every release; stamped passes",
      rc0 == 0 and rc1 != 0 and "does not contain it" in out1, out1)
# APP_VERSION guard removed: the literal would reach the registry probe
mut = mutate("*APP_VERSION*)", "*NOT_THE_PLACEHOLDER*)")
rc1, out1, p1 = gate(chart("c", annotation="ghcr.io/example/runner:APP_VERSION", app="APP_VERSION", tpl=APPT), ["ghcr.io/example/runner:APP_VERSION"], app_version="", step=mut)
check("mutation, APP_VERSION guard removed: the literal placeholder is then sent to the registry", "ghcr.io/example/runner:APP_VERSION" in p1, out1)
# the `|| true` in the loop's feed: without it a chart whose ONLY image is declared loses the declaration
mut = mutate("| sed -E 's/^image: *\"?//; s/\"?$//' || true", "| sed -E 's/^image: *\"?//; s/\"?$//'")
rc1, out1, p1 = gate(chart("jsononly", annotation=RUNNER), [], step=mut)
check("mutation, `|| true` on the grep feed removed: a chart whose only image is declared is then never probed (silent pass)",
      rc1 == 0 and p1 == [] and "verified 1 image(s)" in out1, out1)

# no-op guard removed (the grep that keeps non-declaring charts out of the block): the golden must then DIFFER
mut = mutate("if grep -Fq 'krateo.io/images'", "if true")
rc1, out1, p1 = gate(noop["plain"][0], noop["plain"][1], step=mut)
check("mutation, no-op guard removed: a chart with no annotation then prints a contract line, so the golden arm WOULD catch it",
      "krateo.io/images: 0 declared image(s)" in out1 and ("rc=%d\nprobes=%s\n%s" % (rc1, " ".join(p1), out1)) != open(os.path.join(GOLD, "golden-plain.txt")).read(), out1)


# ---- CLASSIFY: probe budget, and "cannot tell" is not "absent" ---------------------------------------------------
from collections import Counter

A1, A2, A3 = "ghcr.io/example/aa:1.0.0", "ghcr.io/example/bb:1.0.0", "ghcr.io/example/cc:1.0.0"


# The census value `multi()` produces, measured against the real yq/jq pipeline: whatever refs it
# carries, it renders exactly ONE apps/v1 Deployment, so chart `m` gets one key either way. Named here
# so the two arms below keep asserting the COMPLETE output set -- a seventh output must break them,
# which is exactly how this one was caught.
MULTI_CREATES = '{"m":"1 apps/Deployment"}'


def multi(*refs):
    """One chart whose Deployment references every ref in `refs` (the gate's own grep finds them)."""
    t = ('apiVersion: apps/v1\nkind: Deployment\nmetadata:\n  name: app\nspec:\n  selector:\n    matchLabels: {a: b}\n'
         '  template:\n    metadata:\n      labels: {a: b}\n    spec:\n      containers:\n')
    for i, r in enumerate(refs):
        t += '      - name: c%d\n        image: %s\n' % (i, r)
    return chart("m", tpl=t)


def verdict_arm(label, mode, word, rules=""):
    """A single unpublished ref answered `mode`: the verdict word appears, and the missing/unverified split is right."""
    rc, out, probes = gate(multi(A1), [], curl_rules=rules, curl_default=mode)
    return rc, out, LAST["outputs"], LAST["summary"]


# THROTTLED: not a finding, not a pass
rc, out, o, sm = verdict_arm("429", "429", "THROTTLED")
check("classify THROTTLED (HTTP 429): reported as THROTTLED, never MISSING, and does NOT increment `failed`",
      rc != 0 and ("THROTTLED    %s" % A1) in out and "MISSING" not in out and "do not exist" not in out
      and o.get("missing_count") == "0" and o.get("throttled_count") == "1" and o.get("unverified_count") == "1", out)
rc_c, out_c, o_c, _ = verdict_arm("404", "404", "MISSING")
check("classify THROTTLED, negative control: the same chart answered 404 IS a MISSING finding and DOES increment `failed`",
      rc_c != 0 and "  MISSING %s" % A1 in out_c and "THROTTLED" not in out_c and "do not exist" in out_c
      and o_c.get("missing_count") == "1" and o_c.get("unverified_count") == "0", out_c)
mut = mutate('if [ "$verdict" = THROTTLED ]; then throttled=$((throttled+1));', 'if [ "$verdict" = THROTTLED ]; then failed=$((failed+1));')
rc_m, out_m, probes_m = gate(multi(A1), [], curl_default="429", step=mut)
check("classify THROTTLED, mutation (a throttled image counted into `failed`): the gate then says the image does not exist, "
      "which the arm above rejects", "do not exist" in out_m and LAST["outputs"].get("missing_count") == "1", out_m)

rc, out, o, sm = verdict_arm("bodyrl", "bodyrl", "THROTTLED")
check("classify THROTTLED (a 400 whose BODY names the rate limit): THROTTLED, not UNKNOWN and not MISSING",
      rc != 0 and ("THROTTLED    %s" % A1) in out and "MISSING" not in out and o.get("throttled_count") == "1", out)
rc, out, o, sm = verdict_arm("tok429", "tok429", "THROTTLED", rules="ghcr.io/token=tok429")
check("classify THROTTLED (the TOKEN endpoint is what refused): THROTTLED, not MISSING",
      rc != 0 and ("THROTTLED    %s" % A1) in out and "token endpoint" in out and "MISSING" not in out, out)

# UNAUTHORIZED
for code in ("401", "403"):
    rc, out, o, sm = verdict_arm(code, code, "UNAUTHORIZED")
    check("classify UNAUTHORIZED (HTTP %s): reported as UNAUTHORIZED, never MISSING, not counted in `failed`" % code,
          rc != 0 and ("UNAUTHORIZED %s" % A1) in out and "MISSING" not in out and "do not exist" not in out
          and o.get("missing_count") == "0" and o.get("unauthorized_count") == "1", out)
mut = mutate('echo "UNAUTHORIZED HTTP ${code}"', 'echo "MISSING HTTP ${code}"')
rc_m, out_m, _ = gate(multi(A1), [], curl_default="401", step=mut)
check("classify UNAUTHORIZED, mutation (401 read as absent): the gate then reports MISSING, which the arms above reject",
      "  MISSING %s" % A1 in out_m and LAST["outputs"].get("missing_count") == "1", out_m)

# UNKNOWN: anything else, and a failed classification request
for label, mode in (("HTTP 500", "500"), ("the classification request itself failing", "fail")):
    rc, out, o, sm = verdict_arm(label, mode, "UNKNOWN")
    check("classify UNKNOWN (%s): reported as UNKNOWN, NOT as MISSING, and not counted in `failed`" % label,
          rc != 0 and ("UNKNOWN      %s" % A1) in out and "MISSING" not in out and "do not exist" not in out
          and o.get("missing_count") == "0" and o.get("unknown_count") == "1", out)
mut = mutate('echo "UNKNOWN HTTP ${code}"', 'echo "MISSING HTTP ${code}"')
rc_m, out_m, _ = gate(multi(A1), [], curl_default="500", step=mut)
check("classify UNKNOWN, mutation (an unclassifiable answer read as absent): the gate then reports MISSING, which the arm above rejects",
      "  MISSING %s" % A1 in out_m and LAST["outputs"].get("missing_count") == "1", out_m)

# the verdicts keep their own columns of the breakdown
rc, out, probes = gate(multi(A1, A2, A3), [], curl_rules="aa=429 bb=401 cc=500", curl_default="404")
check("classify: the summary line names every class, zeros included (one throttled, one unauthorized, one unknown; 0 missing)",
      rc != 0 and "3 image(s) not verified: 1 throttled, 1 unauthorized, 1 unknown; 0 missing" in out
      and "3 image(s) not verified: 1 throttled, 1 unauthorized, 1 unknown; 0 missing" in LAST["summary"], out)
rc, out, probes = gate(multi(A1, A2), [], curl_rules="aa=429", curl_default="404")
check("classify: a missing image beside a throttled one fails and counts each apart (1 throttled, 1 missing)",
      rc != 0 and "2 image(s) not verified" not in out and "1 image(s) not verified: 1 throttled, 0 unauthorized, 0 unknown; 1 missing" in out
      and LAST["outputs"] == {"missing_count": "1", "unverified_count": "1", "throttled_count": "1",
                              "unauthorized_count": "0", "unknown_count": "0", "not_checked_count": "0",
                              "creates": MULTI_CREATES}, out)

# all-unverified, none missing: the job is RED
rc, out, probes = gate(multi(A1, A2), [], curl_default="429")
UNV = 'if [ "$unverified" -gt 0 ]; then\n  echo "::error::${unverified} chart-referenced image(s) could NOT be verified'
check("classify: every image unverified and NONE missing FAILS the job, naming that nothing was reported absent",
      rc != 0 and "could NOT be verified" in out and "MISSING" not in out
      and "2 image(s) not verified: 2 throttled, 0 unauthorized, 0 unknown; 0 missing" in out, out)
mut = mutate(UNV, UNV.replace('if [ "$unverified" -gt 0 ]; then', 'if false; then', 1))
rc_m, out_m, _ = gate(multi(A1, A2), [], curl_default="429", step=mut)
check("classify, negative control: with the unverified exit removed the same run is GREEN (rc 0), so the arm above would catch a green result",
      rc_m == 0 and "OK: every chart-referenced image exists" in out_m, out_m)
# `rehearsal` is the one input that excuses anything (an absent image of the version being rehearsed), so it is off by default,
# and release-oci, the workflow that publishes, may tie it only to its own dry run. Then no published chart was ever excused.
_in = yaml.safe_load(open(WF))[True]["workflow_call"]["inputs"]
_ro = yaml.safe_load(open(os.path.join(ROOT, ".github", "workflows", "release-oci.yaml")))


def rehearsal_only_in_a_dry_run(doc):
    calls = [j for j in doc["jobs"].values() if "/chart-images.yaml@" in str(j.get("uses"))]
    return bool(calls) and all(j.get("with", {}).get("rehearsal") == "${{ needs.mode.outputs.dry_run == 'true' }}" for j in calls)


_ro_bad = copy.deepcopy(_ro)
_ro_bad["jobs"]["verify-images"]["with"]["rehearsal"] = True
check("classify: no input lets a caller publish past it (exactly the seven inputs; rehearsal is off by default, and release-oci sets it "
      "only in its own dry run)",
      set(_in) == {"chart_version", "app_version", "chart_root", "ref", "vendored_dependencies", "runner", "rehearsal"}
      and _in["rehearsal"]["default"] is False and rehearsal_only_in_a_dry_run(_ro)
      and not rehearsal_only_in_a_dry_run(_ro_bad), "")

# a clean run is still silent about all of this
rc, out, probes = gate(multi(A1, A2), [A1, A2])
check("classify: a passing run makes NO registry API request (the fast path is the only path) and states its all-zero breakdown",
      rc == 0 and GREEN_BL in out and LAST["curl"] == [] and LAST["summary"] == GREEN_BL + "\n"
      and LAST["outputs"] == {"missing_count": "0", "unverified_count": "0", "throttled_count": "0",
                              "unauthorized_count": "0", "unknown_count": "0", "not_checked_count": "0",
                              "creates": MULTI_CREATES}, out)

def attempts(ps):
    c = Counter(ps)
    return [c[r] for r in (A1, A2, A3)]


# one classification request per classification: the manifest HEAD, preceded by the token request the registry needs.
# (429 answers stop the wait at the early classification, so exactly one happens; a 404 is classified early AND at the end.)
rc, out, probes = gate(multi(A1), [], curl_default="429")
check("classify: ghcr.io costs one token request and one manifest HEAD, the token request carrying the job's token config",
      LAST["curl"] == ["https://ghcr.io/token?service=ghcr.io&scope=repository:example/aa:pull k=1 m=GET",
                       "https://ghcr.io/v2/example/aa/manifests/1.0.0 k=1 m=HEAD"], str(LAST["curl"]))
HUB = "nginx:1.25.0"
rc, out, probes = gate(multi(HUB), [], curl_default="429")
check("classify: Docker Hub gets its anonymous token (no credential config at all), the library/ path, and a manifest HEAD",
      LAST["curl"] == ["https://auth.docker.io/token?service=registry.docker.io&scope=repository:library/nginx:pull k=0 m=GET",
                       "https://registry-1.docker.io/v2/library/nginx/manifests/1.25.0 k=1 m=HEAD"]
      and "THROTTLED    %s" % HUB in out, str(LAST["curl"]))
rc, out, probes = gate(multi("quay.io/org/tool:2.0"), [], curl_default="404")
check("classify: another registry is asked anonymously with no token step, by HEAD; a 404 there is MISSING (classified early and at the end)",
      LAST["curl"] == ["https://quay.io/v2/org/tool/manifests/2.0 k=1 m=HEAD"] * 2 and "  MISSING quay.io/org/tool:2.0" in out, str(LAST["curl"]))
rc, out, probes = gate(multi(HUB), [], curl_rules="auth.docker.io=tok429")
check("classify: Docker Hub throttling its own token endpoint is THROTTLED (the case this change exists for), not MISSING",
      rc != 0 and "THROTTLED" in out and "MISSING" not in out and LAST["outputs"]["missing_count"] == "0", out)

# A HUB TOKEN REFUSAL KEEPS WAITING, BUT STOPS CLAIMING ABSENCE (.github#223, replacing #219).
#
# #219 classified a Docker Hub token-endpoint 401/403 as THROTTLED so the wait STOPPED after 3 attempts.
# The premise was sound -- auth.docker.io issues a usable anonymous token for a repository that does not
# exist, so absence cannot live at the token request -- but the remedy was the wrong half. TWO defects sat
# on top of each other: the interim WAITING line claiming absence (a REPORTING bug) and the wait itself
# (LOAD-BEARING, because a rate limit clears with TIME even though it does not clear "because an image
# build finished", which is all stop_waiting's comment ever justified). Measured 2026-12-16: an installer
# publish sat on a Hub block for 54 MINUTES and then verified, inside the ~60-minute per-reference budget;
# under #219 it would have been reported unverified at ~70s and the release would have FAILED. A skipped
# release version is permanent -- showback's 0.12.4 is the worked example. So the wait is restored and only
# the reporting is fixed.
for tokmode, hcode in (("tok401", "401"), ("tok403", "403")):
    rc, out, probes = gate(multi(HUB), [], curl_rules="auth.docker.io=%s" % tokmode)
    check("classify: Docker Hub refusing the anonymous token with HTTP %s stays UNAUTHORIZED and keeps the FULL "
          "budget -- stopping early turns a transient block into a failed release (#219, reverted)" % hcode,
          rc != 0 and ("UNAUTHORIZED %s" % HUB) in out and "THROTTLED" not in out
          and len(probes) == 120, "%s probes=%d" % (out, len(probes)))

# --- WWW-Authenticate discovery (.github#208) ------------------------------------------------------
# Before this, the token step was a hardcoded case on docker.io and ghcr.io and every other registry was
# probed with NO token, so a PUBLIC image on a token-gated registry answered 401 and was reported
# unverified -- correct but useless. Measured on public.ecr.aws/nginx/nginx-unprivileged.
ECR = "public.ecr.aws/nginx/nginx-unprivileged:1.25"
MAN = "https://public.ecr.aws/v2/nginx/nginx-unprivileged/manifests/1.25 k=1 m=HEAD"
TOK = ("https://public.ecr.aws/token?service=public.ecr.aws&scope=repository:nginx/nginx-unprivileged:pull"
       " k=0 m=GET")
rc, out, probes = gate(multi(ECR), [], curl_default="404", curl_head="401wa", head_ok_after=2)
check("discovery: a token-gated public registry's 401 is retried against the realm it ADVERTISES, and the image then verifies",
      rc == 0 and "  OK      %s" % ECR in out and LAST["curl"] == [MAN, TOK, MAN], str(LAST["curl"]))
# The security property, asserted on its own because it is the one that must never regress: `realm` is a
# URL chosen by the host being probed, so the token request must carry NO credential config (k=0). The
# ghcr.io branch is the only place a credential goes, and its URL is a literal in the workflow.
check("discovery: the realm request carries NO credential config, so a registry cannot name a host and be handed the job's token",
      [c for c in LAST["curl"] if "/token" in c] == [TOK], str(LAST["curl"]))
rc, out, probes = gate(multi(ECR), [], curl_default="404", curl_head="401wa")
# [MAN, TOK, MAN] * 2 is ONE retry per classification, not a loop: the gate classifies a reference early
# and again at the end, which the quay.io arm above records as its own `* 2`. Asserting the exact repeated
# shape is what distinguishes "retried once, twice" from "retried twice in one pass".
check("discovery: a 401 that persists WITH a token is a real refusal -- UNAUTHORIZED, one retry per classification, no loop",
      rc != 0 and "UNAUTHORIZED" in out and "MISSING" not in out
      and LAST["outputs"]["missing_count"] == "0"
      and LAST["curl"] == [MAN, TOK, MAN] * 2, str(LAST["curl"]))
# NEGATIVE CONTROL: plain `401` emits no WWW-Authenticate at all. The probe must fall back to the
# anonymous answer, NOT invent a realm -- without this arm, a discovery that fired on every 401 would
# look identical to one that fires only when a realm was advertised.
rc, out, probes = gate(multi(ECR), [], curl_default="404", curl_head="401")
check("discovery, negative control: a 401 with NO WWW-Authenticate makes no token request at all and stays UNAUTHORIZED",
      rc != 0 and "UNAUTHORIZED" in out and not [c for c in LAST["curl"] if "/token" in c], str(LAST["curl"]))
# The realm is attacker-controlled input, so the scheme guard is exercised rather than merely present.
rc, out, probes = gate(multi(ECR), [], curl_default="404", curl_head="401wahttp")
check("discovery: a realm that is not https is NOT followed, so a 401 cannot redirect the probe to a plaintext endpoint",
      rc != 0 and not [c for c in LAST["curl"] if "/token" in c], str(LAST["curl"]))


# HEAD, with a GET only for a status HEAD cannot classify
rc, out, probes = gate(multi("quay.io/org/tool:2.0"), [], curl_default="500")
check("HEAD: a 500 is a status HEAD cannot classify, so ONE GET follows it (per classification); the answer is UNKNOWN, not MISSING",
      LAST["curl"][:2] == ["https://quay.io/v2/org/tool/manifests/2.0 k=1 m=HEAD", "https://quay.io/v2/org/tool/manifests/2.0 k=1 m=GET"]
      and "UNKNOWN      quay.io/org/tool:2.0" in out and "MISSING" not in out, str(LAST["curl"]))
rc, out, probes = gate(multi("quay.io/org/tool:2.0"), [], curl_default="bodyrl")
check("HEAD: a status HEAD cannot classify, whose GET body names the rate limit, is THROTTLED (the body is what said so)",
      "THROTTLED    quay.io/org/tool:2.0" in out and [l.split()[-1] for l in LAST["curl"]][:2] == ["m=HEAD", "m=GET"], str(LAST["curl"]))
rc, out, probes = gate(multi(A1, HUB), [], curl_default="404")
check("HEAD: no manifest GET is made when HEAD can answer by status (404 here), so none counts against a pull limit",
      LAST["curl"] and all(l.endswith("m=HEAD") for l in LAST["curl"] if "/manifests/" in l), str(LAST["curl"]))

# digest, port and bare refs are parsed into the path the registry actually has
DG = "sha256:" + "a" * 64
cases = {
    "repo@sha256 on ghcr": ("ghcr.io/example/aa@" + DG, ["https://ghcr.io/token?service=ghcr.io&scope=repository:example/aa:pull k=1 m=GET",
                                                          "https://ghcr.io/v2/example/aa/manifests/%s k=1 m=HEAD" % DG]),
    "docker.io/library/busybox@sha256 (Docker Hub)": ("docker.io/library/busybox@" + DG, ["https://auth.docker.io/token?service=registry.docker.io&scope=repository:library/busybox:pull k=0 m=GET",
                                                                   "https://registry-1.docker.io/v2/library/busybox/manifests/%s k=1 m=HEAD" % DG]),
    "host:5000/repo:tag": ("localhost:5000/team/tool:v2", ["https://localhost:5000/v2/team/tool/manifests/v2 k=1 m=HEAD"]),
    "bare repo:tag": ("busybox:1.36", ["https://auth.docker.io/token?service=registry.docker.io&scope=repository:library/busybox:pull k=0 m=GET",
                                       "https://registry-1.docker.io/v2/library/busybox/manifests/1.36 k=1 m=HEAD"]),
}
# a declared ref is the only way a digest reaches the loop (the gate's grep takes `image: repo:tag` only)
mut_parse = mutate('if [[ "$ref" == *@* ]]; then', "if false; then")
for label, (ref, want) in cases.items():
    ch = multi(ref) if "/" not in ref else chart("d", annotation=ref, tpl=CEL % ref)  # a bare repo:tag reaches the loop by the grep
    rc, out, probes = gate(ch, [], curl_default="429")
    got = list(LAST["curl"])
    check("parse (%s): the request goes to the path the registry has, and a failed inspect is classified by its real answer" % label,
          got == want and probes[0] == ref and "THROTTLED" in out and "MISSING" not in out, str(got))
    rc_m, out_m, _ = gate(ch, [], curl_default="429", step=mut_parse)
    if "@" in ref:
        check("parse (%s), negative control: the pre-fix parse builds /v2/<repo>@sha256/manifests/<hex>, which the arm above rejects" % label,
              any("@sha256/manifests/" in l or "%40sha256" in l for l in LAST["curl"]) and list(LAST["curl"]) != want, str(LAST["curl"]))
    else:
        check("parse (%s), control: the digest branch removed changes nothing for a ref without a digest" % label,
              list(LAST["curl"]) == want, str(LAST["curl"]))
rc, out, probes = gate(chart("d", annotation="ghcr.io/example/aa@" + DG, tpl=CEL % ("ghcr.io/example/aa@" + DG)), [], curl_default="404")
check("parse: a digest ref the registry really does not have (404 at the RIGHT path) is MISSING",
      "  MISSING ghcr.io/example/aa@" in out and rc != 0 and LAST["outputs"]["missing_count"] == "1", out)


# ---- HEAD 200 is a presence proof; a rate-limited inspect decides only the WAIT --------------------------------
# `docker manifest inspect` is a GET (counted by Docker Hub, fails when throttled); the classification HEAD is not
# counted and is not throttled. The likeliest throttle shape is therefore: inspect fails, HEAD says 200.
THR = ("toomanyrequests: You have reached your pull rate limit. You may increase the limit by authenticating "
       "and upgrading: https://www.docker.com/increase-rate-limit and then some padding words to pass 100 characters")


def mgets(curl_lines):
    return [l for l in curl_lines if "/manifests/" in l and l.endswith("m=GET")]


def nmanifest(curl_lines):
    return [l for l in curl_lines if "/manifests/" in l]




def heads(curl_lines):
    return [l for l in curl_lines if "/manifests/" in l and l.endswith("m=HEAD")]


def att(probes_, curl_lines):
    """The attempt a loop ended on, when each attempt is ONE probe: an inspect call, or (once a throttle was seen) a manifest HEAD."""
    return len(probes_) + len(heads(curl_lines))


# Once stderr has shown a throttle, every later attempt probes with the HEAD: inspect is the throttled GET and cannot see the
# image appear. Attempt 1 is the inspect that fails; attempts 2.. are HEADs.
rc, out, probes = gate(multi(A1), [], inspect_err=THR, curl_head="200")
check("throttle+HEAD200 (attempt count): inspect once, then the HEAD says 200 -> OK on attempt 2, with ONE inspect call (not 120)",
      rc == 0 and len(probes) == 1 and att(probes, LAST["curl"]) == 2, str(LAST["curl"]))
rc, out, probes = gate(multi(A1), [], inspect_err=THR, curl_head="429")
check("throttle+HEAD429: the HEAD is throttled too, so we genuinely cannot tell -> THROTTLED on attempt 2",
      rc != 0 and att(probes, LAST["curl"]) == 2 and "THROTTLED    %s" % A1 in out and "stopped waiting after 2 attempts" in out
      and LAST["outputs"].get("throttled_count") == "1", "%d\n%s" % (len(probes), out))
rc, out, probes = gate(multi(A1), [], inspect_err=THR, curl_head="404")
check("throttle+HEAD404, never published: MISSING only after the FULL 120 attempts (1 inspect + 119 HEADs), none of them a manifest GET",
      rc != 0 and len(probes) == 1 and att(probes, LAST["curl"]) == 120 and not mgets(LAST["curl"])
      and "  MISSING %s" % A1 in out and LAST["outputs"].get("missing_count") == "1"
      and "THROTTLED" not in out and "stopped waiting" not in out, "%d %d\n%s" % (len(probes), len(heads(LAST["curl"])), out))
# THE regression this rule pins, the counterpart of the 401 arm: throttled AND build in flight. The image appears at attempt 10.
rc, out, probes = gate(multi(A1), [], inspect_err=THR, curl_head="404", head_ok_after=9)
check("throttle (attempt 1), image published at attempt 10: OK AT attempt 10 (1 inspect + 9 HEADs), not at 120 and not red",
      rc == 0 and len(probes) == 1 and len(heads(LAST["curl"])) == 9 and "  OK      %s" % A1 in out and "MISSING" not in out
      and not mgets(LAST["curl"]), "%d %d\n%s" % (len(probes), len(heads(LAST["curl"])), out))
mut = mutate("OK|THROTTLED) return 0 ;;", "OK|THROTTLED|MISSING) return 0 ;;")
rc_m, out_m, probes_m = gate(multi(A1), [], inspect_err=THR, curl_head="404", head_ok_after=9, step=mut)
check("throttle+HEAD404, negative control (MISSING stops the wait, the previous commit's behaviour): RED on attempt 2, which the arm above rejects",
      rc_m != 0 and att(probes_m, LAST["curl"]) == 2 and "  MISSING %s" % A1 in out_m, "%d\n%s" % (len(probes_m), out_m))
# the inspect-only loop cannot see the image appear
# Anchor updated with the line itself, twice now: the probe's sleeps went through wait_tick, which says what
# the wait IS, and then wait_tick gained the cause argument (.github#211). The mutation is unchanged in
# meaning both times -- neutralise the throttle-continue path -- and the arm below still asserts the same
# property. The anchor is NOT loosened to a substring: a VOID that names a
# missing anchor is how this suite refuses to report on code it could not set up, and that is worth more
# than an anchor that keeps matching after the line it describes has moved.
mut = mutate('if inspect_throttled "$ierr"; then thr=1; res=""; wait_tick "$img" "$probe_n" "$attempts" "$nap" throttled; continue; fi', ":")
rc, out, probes = gate(multi(A1), [], inspect_err=THR, curl_head="404", head_ok_after=2)
rc_m, out_m, probes_m = gate(multi(A1), [], inspect_err=THR, curl_head="404", head_ok_after=2, step=mut)
check("throttle, control (the loop keeps `docker manifest inspect` as its probe): the same image published early is reached only at attempt 120, "
      "with 120 throttled GETs; the real loop is OK on attempt 3 with 1",
      len(probes_m) == 120 and "  OK      %s" % A1 in out_m and rc == 0 and len(probes) == 1 and att(probes, LAST["curl"]) == 3,
      "%d %d" % (len(probes_m), len(probes)))
# the switch is conditional on a throttle having been seen
rc, out, probes = gate(multi(A1), [], inspect_err="Error: unauthorized: authentication required", curl_head="404")
check("non-throttle failure keeps `docker manifest inspect` as the probe for every attempt: 120 inspect calls, MISSING at the end",
      rc != 0 and len(probes) == 120 and len(heads(LAST["curl"])) == 2 and "  MISSING %s" % A1 in out, "%d %d" % (len(probes), len(heads(LAST["curl"]))))
mut = mutate('ireason=""; thr=0', 'ireason=""; thr=1')
rc_m, out_m, probes_m = gate(multi(A1), [], inspect_err="Error: unauthorized: authentication required", curl_head="404", step=mut)
check("non-throttle, mutation (the HEAD probe made unconditional): inspect is no longer called for the loop (0 calls), which the arm above rejects",
      len(probes_m) != 120 and len(heads(LAST["curl"])) > 2, "%d %d" % (len(probes_m), len(heads(LAST["curl"]))))
# ---- the census key is the chart's `name:`, not the directory it sits in --------------------------------
# All 13 fixtures of both suites name their directory after their chart, so neither suite could tell the two
# apart and the census shipped keyed by basename. The estate does not look like the fixtures: every
# single-chart krateo-blueprints repo keeps its chart in `chart/`, so app-with-repo (name app-with-repo) and
# krateo-selfservice-blueprint (name selfservice-krateo) BOTH censused as `{"chart": ...}`. Rule 20 stamping
# looks the chart up by name, as this output's own description promises, so it would have found nothing and
# stamped nothing for either, with no error and no log line -- the page reads "unknown" forever.


def dir_not_name(dirname, chartname, *refs):
    """multi()'s chart, moved into `dirname` while Chart.yaml keeps declaring `chartname`."""
    cy, tpls = multi(*refs)["m"]
    assert cy.count("name: m\n") == 1, "VOID: multi()'s Chart.yaml no longer declares `name: m`"
    return {dirname: (cy.replace("name: m\n", "name: %s\n" % chartname, 1), tpls)}


rc, out, probes = gate(dir_not_name("chart", "selfservice-krateo", A1), [A1])
check("census: the key is the chart's `name:`, not the directory basename -- `chart/` is the layout every "
      "single-chart krateo-blueprints repo uses, so a basename key stamps nothing for any of them",
      rc == 0 and LAST["outputs"].get("creates") == '{"selfservice-krateo":"1 apps/Deployment"}',
      LAST["outputs"].get("creates"))
# The fix is the `.name` read, so the control removes exactly that and nothing else: the fallback then
# returns the basename, which IS the behaviour this arm rejects.
CNAME_READ = "cname=\"$(yq -r '.name // \"\"' \"$work/$name/Chart.yaml\" 2>/dev/null || true)\""
assert STEP_TEXT.count(CNAME_READ) == 1, "VOID: the chart-name read is not a unique anchor"
mut = mutate(CNAME_READ, 'cname=""')
rc_m, out_m, probes_m = gate(dir_not_name("chart", "selfservice-krateo", A1), [A1], step=mut)
check("census, negative control (the chart name not read, as the merged commit had it): the key is the "
      "DIRECTORY basename `chart`, which the arm above rejects",
      rc_m == 0 and LAST["outputs"].get("creates") == '{"chart":"1 apps/Deployment"}',
      LAST["outputs"].get("creates"))
# dir == name is the fixtures' own shape and must keep working: the read is not a rename.
rc, out, probes = gate(multi(A1), [A1])
check("census: a chart whose directory already matches its name is unchanged by the read",
      rc == 0 and LAST["outputs"].get("creates") == MULTI_CREATES, LAST["outputs"].get("creates"))


# ---- the first WAITING line names the wait it IS ANNOUNCING, never a guess at the cause ------------------
# .github#211. The throttle branch reaches wait_tick on attempt 1, so the first-attempt line used to say
# "not in the registry yet" on the very line where `inspect_throttled` had just returned true: an absence it
# had not measured and already held evidence against. On a release that PASSED it read as a 429 being
# classified as missing. These arms pin BOTH first-attempt causes, each as the other's control, and pin the
# verdict beside the wording so that a message change can never quietly move a classification.
THROTTLE_SAYS = "the registry RATE-LIMITED the manifest request"
ABSENT_SAYS = "not in the registry yet"
rc, out, probes = gate(multi(A1), [], inspect_err=THR, curl_head="200")
check("WAITING (throttled on attempt 1): the line names the RATE LIMIT, does NOT claim the image is absent, and the "
      "verdict beside it is still OK with every count zero",
      rc == 0 and THROTTLE_SAYS in out and ABSENT_SAYS not in out and "  OK      %s" % A1 in out
      and LAST["outputs"].get("missing_count") == "0" and LAST["outputs"].get("unverified_count") == "0", out)
rc, out, probes = gate(multi(A1), [], inspect_err="Error response from daemon: manifest unknown", curl_head="404")
check("WAITING (non-throttle failure on attempt 1): the absence wording is UNCHANGED -- the control that keeps the "
      "fix from flattening both causes into one message -- and the verdict is still MISSING",
      rc != 0 and ABSENT_SAYS in out and THROTTLE_SAYS not in out and "  MISSING %s" % A1 in out
      and LAST["outputs"].get("missing_count") == "1", out)
# The fix is IN THE ARGUMENT, so the argument is what has to be observable. Dropping it sends the throttle
# caller back to the default wording, which is the defect verbatim: if the arm above passed without reading
# the argument, it would pass here too.
mut = mutate('wait_tick "$img" "$probe_n" "$attempts" "$nap" throttled; continue; fi',
             'wait_tick "$img" "$probe_n" "$attempts" "$nap"; continue; fi')
rc_m, out_m, probes_m = gate(multi(A1), [], inspect_err=THR, curl_head="200", step=mut)
check("WAITING, negative control (the throttle caller passes no cause, as before this change): the line claims the "
      "image is absent again, which the arm above rejects",
      rc_m == 0 and ABSENT_SAYS in out_m and THROTTLE_SAYS not in out_m, out_m)

# The reporting half: an auth-shaped Hub refusal must produce the RATE-LIMITED wording, not the absence
# wording, while still waiting out the full budget.
AUTH_BLOCK = "Error response from daemon: authentication required - incorrect username or password"
rc, out, probes = gate(multi(A1), [], inspect_err=AUTH_BLOCK, curl_head="404")
check("wording: an auth-shaped Hub refusal says the registry RATE-LIMITED the request, never 'not in the "
      "registry yet', and STILL waits the full budget",
      THROTTLE_SAYS in out and ABSENT_SAYS not in out and att(probes, LAST["curl"]) == 120,
      "%s probes=%d" % (out, len(probes)))

# THE NEGATIVE CONTROL THAT KEEPS THE MATCH HONEST. `docker manifest inspect` on a repository that genuinely
# does not exist prints "unauthorized: authentication required" too -- measured 3 of 3 runs -- so matching
# that generic phrase would make a not-yet-pushed image report a rate limit. Only `incorrect username or
# password` and `too many failed login` discriminate (0 of 3 runs on the same absent repository).
ABSENT_ERR = "errors: denied: requested access to the resource is denied unauthorized: authentication required"
rc_c, out_c, probes_c = gate(multi(A1), [], inspect_err=ABSENT_ERR, curl_head="404")
check("wording, negative control: the ABSENT-repository stderr (which also says 'authentication required') "
      "keeps the absence wording, so the throttle match does not swallow a genuinely missing image",
      ABSENT_SAYS in out_c and THROTTLE_SAYS not in out_c, out_c)

THR_FN = ("inspect_throttled() { grep -qiE 'toomanyrequests|rate limit|incorrect username or password|"
          "too many failed login|(^|[^0-9])429([^0-9]|$)' <<< \"$1\"; }")
assert STEP_TEXT.count(THR_FN) == 1, "VOID: inspect_throttled is not a unique anchor"
mut = mutate(THR_FN, "inspect_throttled() { grep -qiE 'toomanyrequests|rate limit|(^|[^0-9])429([^0-9]|$)' <<< \"$1\"; }")
rc_m, out_m, probes_m = gate(multi(A1), [], inspect_err=AUTH_BLOCK, curl_head="404", step=mut)
check("wording, mutation (the two auth-shaped phrases removed): the refusal reverts to announcing absence "
      "for the whole budget, which is the ~60 minutes of misleading log the arm above rejects",
      ABSENT_SAYS in out_m and THROTTLE_SAYS not in out_m, out_m)
rc, out, probes = gate(multi(A1), [], inspect_err=THR, curl_head="500")
check("throttle+HEAD500 (UNKNOWN): full budget (120 attempts, 1 inspect), classified at the end, UNKNOWN, no manifest GET",
      rc != 0 and att(probes, LAST["curl"]) == 120 and "UNKNOWN      %s" % A1 in out and not mgets(LAST["curl"]), "%d\n%s" % (len(probes), out))
rc, out, probes = gate(multi(A1), [], inspect_err=THR, curl_head="401")
check("throttle+HEAD401 (UNAUTHORIZED): full budget, then UNAUTHORIZED", rc != 0 and att(probes, LAST["curl"]) == 120 and "UNAUTHORIZED %s" % A1 in out, "%d" % len(probes))
for label, head in (("HEAD 200", "200"), ("HEAD 429", "429"), ("HEAD 404", "404"), ("HEAD 500, which HEAD cannot classify", "500")):
    rc, out, probes = gate(multi(A1, HUB), [], inspect_err=THR, curl_head=head, curl_default="200")
    check("throttle path (%s): ZERO manifest GET requests across the WHOLE loop and the end classification (a token request is a GET too "
          "and is expected: it is not a manifest pull, so the property is 'no manifest GET')" % label,
          len(heads(LAST["curl"])) >= 2 and not mgets(LAST["curl"]), str(LAST["curl"][:6]))
rc, out, probes = gate(multi(A1), [], inspect_err=THR, curl_head="500", curl_default="429")
check("throttle path: a status HEAD cannot classify is UNKNOWN there (no GET fallback), never a body-read GET",
      "UNKNOWN      %s" % A1 in out and not mgets(LAST["curl"]), str(LAST["curl"][:4]))
mut = mutate('classify_ref "$img" noget', 'classify_ref "$img"')
rc_m, out_m, _ = gate(multi(A1), [], inspect_err=THR, curl_head="500", curl_default="429", step=mut)
check("throttle path, negative control: with the no-GET argument dropped a manifest GET IS made, which the arms above reject",
      len(mgets(LAST["curl"])) >= 1, str(LAST["curl"][:4]))
rc, out, probes = gate(multi(A1), [], inspect_err=THR, curl_head="200")
_m = re.search(r"docker manifest inspect failed: (.*)\)\n", out)
check("throttle+HEAD200: OK is logged with the inspect reason, cut to at most 100 characters (not the whole stderr)",
      ("  OK      %s   (registry HEAD 200; docker manifest inspect failed: toomanyrequests" % A1) in out
      and _m is not None and 0 < len(_m.group(1)) <= 100 and "padding" not in out and "UNKNOWN" not in out
      and LAST["outputs"].get("unverified_count") == "0" and LAST["outputs"].get("missing_count") == "0", out)
mut = mutate('echo "OK registry HEAD 200"', 'echo "UNKNOWN registry lists the manifest although docker manifest inspect failed (HTTP 200)"')
rc_m, out_m, probes_m = gate(multi(A1), [], inspect_err=THR, curl_head="200", step=mut)
check("throttle+HEAD200, negative control (HEAD 200 mapped to UNKNOWN, as before this round): RED and UNKNOWN, which the arm above rejects",
      rc_m != 0 and "UNKNOWN" in out_m and "  OK      %s   (registry" % A1 not in out_m, out_m)
rc, out, probes = gate(multi(A1), [], inspect_err="toomanyrequests: see https://docker.example/limit?token=SECRET123 now", curl_head="200")
check("throttle+HEAD200: a URL in the stderr (which can carry a credential) is replaced, not echoed",
      "SECRET123" not in out and "<url>" in out and rc == 0, out)
rc, out, probes = gate(multi(A1), [], inspect_err="Error: unauthorized: authentication required", curl_head="200")
check("non-throttle failure + HEAD 200: OK on attempt 3 (the early classification), logged with the inspect reason",
      rc == 0 and ("  OK      %s   (registry HEAD 200; docker manifest inspect failed: Error: unauthorized: authentication required)" % A1) in out
      and len(probes) == 3 and "UNKNOWN" not in out, "%d\n%s" % (len(probes), out))
rc, out, probes = gate(multi(A1), [], inspect_err="Error: connection reset", curl_head="200", ok_after=2)
check("non-throttle failure: a reference published at attempt 2 is a plain OK on attempt 2 (no registry request at all)",
      rc == 0 and len(probes) == 2 and "  OK      %s\n" % A1 in out and LAST["curl"] == [], str(LAST["curl"]))
rc, out, probes = gate(multi(A1), [A1], inspect_err=THR, curl_head="200")
check("throttle stderr is only read on a FAILED inspect: a listed ref is plain OK with no registry request", LAST["curl"] == [] and "  OK      %s\n" % A1 in out, out)
for label, err in (("`rate limit` wording", "You have reached your rate limit"), ("HTTP 429", "received unexpected HTTP status: 429 Too Many Requests")):
    rc, out, probes = gate(multi(A1), [], inspect_err=err, curl_head="200")
    check("throttle stderr: %s switches the loop to HEAD (1 inspect call, OK on attempt 2)" % label, len(probes) == 1 and att(probes, LAST["curl"]) == 2 and rc == 0, str(len(probes)))
rc, out, probes = gate(multi(A1), [], inspect_err="dial tcp 10.0.4.29:4290: connection refused", curl_head="404")
check("throttle stderr: a port number containing 429 is NOT a rate limit (inspect stays the probe: 120 calls)", len(probes) == 120, str(len(probes)))
rc, out, probes = gate(multi(A1, A2), [], inspect_err=THR, curl_head="200")
check("throttle+HEAD200: every reference resolves OK on its second attempt, none consumes the long budget (1 inspect each)", rc == 0 and attempts(probes) == [1, 1, 0], str(attempts(probes)))
rc, out, probes = gate(multi(A1, A2), [], inspect_err=THR, curl_head="404")
check("throttle+HEAD404 on two refs: the first exhausts the full budget, the second gets the SHORT 3 (1 inspect + 2 HEADs), and no manifest GET anywhere",
      rc != 0 and not mgets(LAST["curl"]) and len(heads(LAST["curl"])) == 119 + 2 and out.count("  MISSING ") == 2, str(len(heads(LAST["curl"]))))

# `repo:tag@sha256:...`: the digest wins and the tag is dropped, with the /-aware rule. Neither the gate's grep nor the declared-ref
# regex admits such a ref, so it cannot reach the loop: classify_ref is extracted from the step and called directly.
CF = STEP_TEXT[STEP_TEXT.index("classify_ref() {"):STEP_TEXT.index("# inspect_throttled TEXT")]


def classify_direct(ref, fn=None):
    clog = os.path.join(tmp, "direct-curl")
    open(clog, "w").close()
    sc = os.path.join(tmp, "direct.sh")
    open(sc, "w").write("export LC_ALL=C\n" + (fn or CF) + '\nclassify_ref "$1"\n')
    env = dict(os.environ, PATH=shim + os.pathsep + os.environ["PATH"], CURL_LOG=clog, CURL_RULES="", CURL_DEFAULT="429",
               CURL_HEAD="", CURL_HEAD_OK_AFTER="", GH_TOKEN="unused")
    subprocess.run(["bash", sc, ref], env=env, capture_output=True, text=True)
    return open(clog).read().splitlines()


want = ["https://ghcr.io/token?service=ghcr.io&scope=repository:example/aa:pull k=1 m=GET",
        "https://ghcr.io/v2/example/aa/manifests/%s k=1 m=HEAD" % DG]
check("parse (repo:tag@sha256): the request goes to /manifests/<digest>, with the :tag NOT left in the repository path",
      classify_direct("ghcr.io/example/aa:1.0.0@" + DG) == want, str(classify_direct("ghcr.io/example/aa:1.0.0@" + DG)))
check("parse (repo:tag@sha256 on Docker Hub): the tag is dropped there too and library/ is added",
      classify_direct("busybox:1.36@" + DG)[-1] == "https://registry-1.docker.io/v2/library/busybox/manifests/%s k=1 m=HEAD" % DG, str(classify_direct("busybox:1.36@" + DG)))
_fn_m = CF.replace('if [[ "${nm##*/}" == *:* ]]; then nm="${nm%:*}"; fi', ":")
check("parse (repo:tag@sha256), negative control: without the strip the path is /v2/example/aa:1.0.0/manifests/..., which the arms above reject",
      any("/v2/example/aa:1.0.0/manifests/" in l for l in classify_direct("ghcr.io/example/aa:1.0.0@" + DG, _fn_m)) and _fn_m != CF,
      str(classify_direct("ghcr.io/example/aa:1.0.0@" + DG, _fn_m)))
rc, out, probes = gate(chart("d", annotation="localhost:5000/team/tool@" + DG, tpl=CEL % ("localhost:5000/team/tool@" + DG)), [], curl_default="429")
check("parse (host:5000/repo@sha256): the port colon is kept, the strip does not touch it",
      list(LAST["curl"]) == ["https://localhost:5000/v2/team/tool/manifests/%s k=1 m=HEAD" % DG], str(LAST["curl"]))

# early classification: wait only where waiting can help
rc, out, probes = gate(multi(A1), [], curl_default="429")
check("early: a THROTTLED reference stops after 3 attempts, not 120, and says why",
      len(probes) == 3 and "THROTTLED" in out and "stopped waiting after 3 attempts" in out and rc != 0, str(len(probes)))
rc, out, probes = gate(multi(A1), [], curl_default="401")
check("early: an UNAUTHORIZED reference does NOT stop (Docker Hub says 401 for a repository that does not exist yet): full 120 attempts",
      len(probes) == 120 and "UNAUTHORIZED %s" % A1 in out and "stopped waiting" not in out, str(len(probes)))
# THE regression this rule pins: a 401 at attempt 3 (repository not created yet), the push lands at attempt 10 -> OK
rc, out, probes = gate(multi(A1), [], curl_default="401", ok_after=10)
check("early: a reference that classifies 401 at attempt 3 and is published by attempt 10 ends OK, not red",
      rc == 0 and "  OK      %s" % A1 in out and len(probes) == 10 and "UNAUTHORIZED" not in out, "%d\n%s" % (len(probes), out))
mut = mutate("OK|THROTTLED) return 0 ;;", "OK|THROTTLED|UNAUTHORIZED) return 0 ;;")
rc_m, out_m, probes_m = gate(multi(A1), [], curl_default="401", ok_after=10, step=mut)
check("early, negative control: with UNAUTHORIZED wrongly short-circuiting, the same run goes RED after 3 attempts, which the arm above rejects",
      rc_m != 0 and len(probes_m) == 3 and "UNAUTHORIZED" in out_m, "%d\n%s" % (len(probes_m), out_m))
rc, out, probes = gate(multi(A1), [], curl_default="404")
check("early: a 404 at attempt 3 is the build-still-in-flight case and runs the FULL 120-attempt budget (classified early and again at the end)",
      len(probes) == 120 and "  MISSING %s" % A1 in out and "stopped waiting" not in out
      and sum(1 for l in LAST["curl"] if "/manifests/" in l) == 2, "%d %s" % (len(probes), LAST["curl"]))
rc, out, probes = gate(multi(A1), [], curl_default="500")
check("early: an UNKNOWN at attempt 3 also runs the full budget", len(probes) == 120 and "UNKNOWN      %s" % A1 in out, str(len(probes)))
mut = mutate("OK|THROTTLED) return 0 ;;", "OK|THROTTLED|MISSING) return 0 ;;")
rc_m, out_m, probes_m = gate(multi(A1), [], curl_default="404", step=mut)
check("early, negative control: short-circuiting on a 404 stops after 3 attempts and loses the in-flight wait, which the 404 arm above rejects",
      len(probes_m) == 3, str(len(probes_m)))
mut = mutate("OK|THROTTLED) return 0 ;;", "OK) return 0 ;;")
rc_m, out_m, probes_m = gate(multi(A1), [], curl_default="429", step=mut)
check("early, negative control: with the early stop removed a throttled reference waits all 120 again, which the arms above reject",
      len(probes_m) == 120, str(len(probes_m)))
rc, out, probes = gate(multi(A1, A2, A3), [], curl_rules="aa=429", curl_default="404")
check("early: a throttled first reference does NOT use up the long budget, so the next absent one still gets the full 120",
      attempts(probes) == [3, 120, 3], str(attempts(probes)))

# The shim answers the same whatever flag the real curl is given, so no behavioural arm can see the real invocation.
# `-X HEAD` sends a HEAD but still waits for a body that never comes: every call would hang to --max-time and read as
# HTTP 000, i.e. every unresolved image would classify UNKNOWN. This static arm reads the workflow text itself.
def head_invocation_ok(text):
    flat = text.replace("\\\n", " ")
    invs = re.findall(r"curl [^\n]*manifests/[^\n]*", flat)
    heads = [i for i in invs if re.search(r"curl (-\S+ )*-I ", i)]
    gets = [i for i in invs if "-I" not in i]
    # Stated as a PROPERTY of the set rather than by index, because the WWW-Authenticate retry
    # (.github#208) made this three requests rather than two and an index-keyed assertion silently
    # described the wrong one. The property is unchanged: every manifest request that is a HEAD says so
    # with `-I`, exactly one is the plain GET fallback, and `-X HEAD` appears nowhere -- it sends a HEAD
    # but still waits for a body that never comes, so every call would hang to --max-time and read as
    # HTTP 000, classifying every unresolved image UNKNOWN.
    return (len(invs) == 3            # the probe HEAD, its realm retry, and the one GET fallback
            and len(heads) == 2
            and len(gets) == 1
            and all("-X" not in i for i in heads)
            and not re.search(r"(-X|--request)\s*HEAD", flat))


check("HEAD (static, workflow text): the classification manifest request carries -I and no `-X HEAD`; the fallback is a plain GET",
      head_invocation_ok(STEP_TEXT), "")
check("HEAD (static), negative control: the same check on the step with `-I` changed to `-X HEAD` FAILS, so it can see the broken flag",
      not head_invocation_ok(STEP_TEXT.replace("curl -sS -I -K -", "curl -sS -X HEAD -K -")), "")
check("HEAD (static), negative control: and on the step with no HEAD flag at all",
      not head_invocation_ok(STEP_TEXT.replace("curl -sS -I -K -", "curl -sS -K -")), "")
rc, out, probes = gate(multi(A1), [], curl_default="404")
check("HEAD (behavioural): a 404 with NO body (a HEAD never has one) is MISSING, decided on the status alone, never UNKNOWN",
      "  MISSING %s" % A1 in out and "UNKNOWN" not in out and not any(l.endswith("m=GET") and "/manifests/" in l for l in LAST["curl"]), out)

# the breakdown prints whenever anything failed, zeros included
rc, out, probes = gate(multi(A1), [], curl_default="404")
BL = "0 image(s) not verified: 0 throttled, 0 unauthorized, 0 unknown; 1 missing"
check("summary: a MISSING-only run prints the full breakdown with its zeros (log and step summary)",
      rc != 0 and BL in out and BL in LAST["summary"], out)
mut = OLD_GATE_STEP.replace("if [ $((failed+unverified)) -gt 0 ]; then", 'if [ "$unverified" -gt 0 ]; then', 1)
assert mut != OLD_GATE_STEP, "VOID: unverified-only mutation did not apply"
rc_m, out_m, _ = gate(multi(A1), [], curl_default="404", step=mut)
check("summary, negative control: gated on unverified alone, a MISSING-only run prints no breakdown, which the arm above rejects",
      BL not in out_m, out_m)

# a GREEN run states its verdict counts too: the line is the only way a pass can be read back from its own log
rc, out, probes = gate(multi(A1, A2), [A1, A2])
check("green: a fully passing run prints the all-zero breakdown line in the log AND the step summary, and exits 0",
      rc == 0 and out.count(GREEN_BL) == 1 and LAST["summary"] == GREEN_BL + "\n", out)
mut = OLD_GATE_STEP
rc_m, out_m, _ = gate(multi(A1, A2), [A1, A2], step=mut)
check("green, mutation control: with the old `failed + unverified > 0` gate restored the same green run prints no breakdown, "
      "which the arm above rejects (and the mutated step is still a valid, passing run)",
      rc_m == 0 and "not verified" not in out_m and LAST["summary"] == "" and mut != STEP_TEXT, out_m)
rc3, out3, _ = gate(multi(A1, A2, A3), [A1, A2, A3])
rc0, out0, _ = gate(chart("noimg", tpl=NOIMG), [])
check("green, non-vacuous: three verified references read 'checked 3' beside the breakdown, none found reads 'checked 0' beside it, "
      "so the two greens differ in their own log",
      rc3 == 0 and rc0 == 0 and "checked 3 image reference(s)" in out3 and "checked 0 image reference(s)" in out0
      and GREEN_BL in out3 and GREEN_BL in out0 and out3 != out0
      and out3.count("  OK      ") == 3 and out0.count("  OK      ") == 0, out3 + "\n---\n" + out0)
rc, out, probes = gate(multi(A1, A2), [A1])
check("green, failure wording unchanged: a run that fails still prints its breakdown with the counts (1 missing), never the all-zero line",
      rc != 0 and "0 image(s) not verified: 0 throttled, 0 unauthorized, 0 unknown; 1 missing" in out and GREEN_BL not in out, out)
rc, out, probes = gate(chart("p", annotation=A1, tpl=CEL % A1), [A1])
check("green, declared path: a passing run that verified a declared image states 'verified 1' and the all-zero breakdown",
      rc == 0 and GREEN_BL in out and "verified 1 image(s) declared in krateo.io/images" in out and LAST["summary"] == GREEN_BL + "\n", out)

# the budget
rc, out, probes = gate(multi(A1, A2, A3), [], curl_default="404")
check("budget: the first reference exhausts the full 120 attempts; every LATER one gets 3 (not 120 each)",
      attempts(probes) == [120, 3, 3] and rc != 0 and out.count("  MISSING ") == 3, str(attempts(probes)))
rc, out, probes = gate(multi(A1, A2, A3), [A1], curl_default="404")
check("budget, negative control: when the first reference RESOLVES nothing has exhausted, so the next missing one still gets the full 120 "
      "(the short budget applies only after a first full exhaustion), and only the one after it is shortened",
      attempts(probes) == [1, 120, 3], str(attempts(probes)))
rc, out, probes = gate(multi(A1, A2, A3), [], curl_default="429")
check("budget: a throttled first reference stops after 3 attempts (early classification); none of them uses the long budget",
      attempts(probes) == [3, 3, 3] and rc != 0, str(attempts(probes)))
mut = mutate('if [ "$early_stop" = 0 ] && [ "$attempts" = "$FULL_ATTEMPTS" ]; then exhausted=1; fi', ":")
rc_m, out_m, probes_m = gate(multi(A1, A2, A3), [], curl_default="404", step=mut)
check("budget, mutation (exhaustion never recorded): every reference pays the full 120 again (the pre-change behaviour), "
      "which the arms above reject", attempts(probes_m) == [120, 120, 120], str(attempts(probes_m)))
mut = mutate("DEADLINE_S=7200", "DEADLINE_S=0")
rc_m, out_m, probes_m = gate(multi(A1, A2, A3), [], curl_default="404", step=mut)
check("budget: past the deadline each reference gets ONE attempt (the first included); before it, 120 (the arm above)",
      attempts(probes_m) == [1, 1, 1] and out_m.count("  MISSING ") == 3, str(attempts(probes_m)))

# the job's ceiling
def ceiling(doc):
    t = doc["jobs"]["chart-images"].get("timeout-minutes")
    return isinstance(t, int) and 0 < t < 360


_wfdoc = yaml.safe_load(open(WF))
_nodoc = yaml.safe_load(open(WF))
del _nodoc["jobs"]["chart-images"]["timeout-minutes"]
# Counted on the PARSED document, never as text. The two string counts this replaces
# (`count("runs-on:") == 1`, `count("timeout-minutes: 150") == 1`) were satisfiable or breakable by
# PROSE: a comment that merely quotes `runs-on: ubuntu-latest` while explaining why the job needs no
# container runtime took this arm red, with a failure message that said nothing about comments.
# The parsed form asserts strictly more -- one job, that job declares a runner, the ceiling is the
# integer 150, and no step quietly sets its own -- and cannot be moved by anything written in a
# comment. See the house rule: count the thing, not the string.
# WHY NO STEP MAY SET ITS OWN: a step limit on the check would quietly cut the ~60-minute wait for an image build still in
# flight, and the job would end with a generic cancellation instead of a verdict. The ONE step that may carry a limit is
# the GHCR login, by name: it is a single network handshake that has nothing to wait for, and it must not hold the release
# when the registry says nothing. Any other step, the verify step above all, still may not.
LIMITED_STEPS = {"Log in to GHCR"}


def no_other_step_limited(doc):
    return not any("timeout-minutes" in s_ and s_.get("name") not in LIMITED_STEPS
                   for s_ in doc["jobs"]["chart-images"]["steps"])


_limited = copy.deepcopy(_wfdoc)
for _s in _limited["jobs"]["chart-images"]["steps"]:
    if _s.get("name") == STEP:
        _s["timeout-minutes"] = 20
check("timeout: one job, with a runner, an explicit finite timeout-minutes below GitHub's 360 default, 150 set on the job and on no step but the GHCR login",
      ceiling(_wfdoc)
      and len(_wfdoc["jobs"]) == 1
      and bool(_wfdoc["jobs"]["chart-images"].get("runs-on"))
      and _wfdoc["jobs"]["chart-images"]["timeout-minutes"] == 150
      and no_other_step_limited(_wfdoc)
      and [s_["timeout-minutes"] for s_ in _wfdoc["jobs"]["chart-images"]["steps"] if s_.get("name") == "Log in to GHCR"] == [3], "")
check("timeout, control: a limit on the verify step (the one that waits for a build) is refused", not no_other_step_limited(_limited), "")
check("timeout, negative control: the same check on the workflow with the key removed fails", not ceiling(_nodoc), "")
_o = _wfdoc[True]["workflow_call"]["outputs"]
check("outputs: missing_count and unverified_count (and the three classes) are declared and wired to the verify step",
      {"missing_count", "unverified_count", "throttled_count", "unauthorized_count", "unknown_count"} <= set(_o)
      and all(_wfdoc["jobs"]["chart-images"]["outputs"][k] == "${{ steps.verify.outputs.%s }}" % k for k in _o)
      and [s_.get("id") for s_ in _wfdoc["jobs"]["chart-images"]["steps"] if s_.get("name") == STEP] == ["verify"], "")

# ---- the goldens themselves must be able to differ ---------------------------------------------------------------
# json-only-undeclared and no-image are IDENTICAL on purpose: that equality is the gap the contract exists to close.
G = {l: open(os.path.join(GOLD, "golden-%s.txt" % l)).read() for l in noop}
check("goldens: none is empty, the grep-found one differs from the grep-blind ones, and the blind ones are identical (the gap, as measured)",
      all(len(g) > 80 for g in G.values()) and G["plain"] != G["no-image"] and G["json-only-undeclared"] == G["no-image"], "")

arms_guard(ARMS_RUN)
if bad:
    sys.exit("%d failed: %s" % (len(bad), bad))
print("all arms passed")
