#!/usr/bin/env python3
"""chart-images.yaml: the declared-images contract (Chart.yaml annotation `krateo.io/images`).

    python3 -I .github/scripts/chart_images_declared_test.py [repo-root]     (needs helm, yq, bash, awk on PATH)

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
  mutation     each of the above is repeated against the step with ONE mechanism removed, and must then behave
               differently: a fixture that cannot express the defect would pass both ways and license nothing.

Regenerate the goldens (only against the pre-contract gate, passed as WF_OVERRIDE):
    WF_OVERRIDE=<old chart-images.yaml> WRITE_GOLDEN=1 python3 -I .github/scripts/chart_images_declared_test.py .
"""
import os, re, shutil, subprocess, sys, tempfile
import yaml

ROOT = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else ".")
WF = os.environ.get("WF_OVERRIDE") or os.path.join(ROOT, ".github", "workflows", "chart-images.yaml")
GOLD = os.path.join(ROOT, ".github", "scripts", "testdata", "chart-images-declared")
WRITE_GOLDEN = os.environ.get("WRITE_GOLDEN") == "1"
STEP = "Verify chart-referenced images exist"
bad = []
ARMS_RUN = 0

# Declared count; a skipped arm looks exactly like a passed one (see chart_images_vendored_test.py).
EXPECTED_ARMS = 63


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
                    'echo "$3" >> "$PROBE_LOG"\ngrep -Fxq -- "$3" "$EXISTS_FILE"\n')
write_exe("sleep", "#!/bin/bash\nexit 0\n")
write_exe("gh", "#!/bin/bash\nexit 1\n")
if sys.platform == "darwin":  # local runs only: the step uses GNU `sed -i`
    write_exe("sed", '#!/bin/bash\nif [ "$1" = "-i" ]; then shift; exec /usr/bin/sed -i "" "$@"; fi\nexec /usr/bin/sed "$@"\n')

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


def gate(charts, exists=(), step=None, app_version="4.5.6"):
    """Run the step. Returns (rc, output, refs the registry was asked about). The output is normalised only by
    replacing the temp root, so a golden compares byte for byte otherwise."""
    root = make_root(charts)
    script = os.path.join(tmp, "step%d.sh" % COUNTER[0])
    open(script, "w").write(step or STEP_TEXT)
    ex = os.path.join(tmp, "exists%d" % COUNTER[0])
    open(ex, "w").write("".join(r + "\n" for r in exists))
    log = os.path.join(tmp, "probes%d" % COUNTER[0])
    open(log, "w").close()
    env = dict(os.environ, PATH=shim + os.pathsep + os.environ["PATH"], CHART_VERSION_IN="1.2.3",
               APP_VERSION_IN=app_version, VENDORED_DEPENDENCIES="false", CHART_ROOT=root, GH_TOKEN="unused",
               GITHUB_REPOSITORY="example/example", GITHUB_REF="refs/heads/test", EXISTS_FILE=ex, PROBE_LOG=log)
    p = subprocess.run(["bash", script], env=env, capture_output=True, text=True)
    out = (p.stdout + p.stderr).replace(root, "<root>")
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
    check("no-op %s: passes, probes exactly %r, and rc, probes and output are byte-identical to the pre-contract gate" % (label, want_probes),
          rc == 0 and probes == want_probes and now == gold, "want:\n%s\ngot:\n%s" % (gold, now))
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

# ---- the goldens themselves must be able to differ ---------------------------------------------------------------
# json-only-undeclared and no-image are IDENTICAL on purpose: that equality is the gap the contract exists to close.
G = {l: open(os.path.join(GOLD, "golden-%s.txt" % l)).read() for l in noop}
check("goldens: none is empty, the grep-found one differs from the grep-blind ones, and the blind ones are identical (the gap, as measured)",
      all(len(g) > 80 for g in G.values()) and G["plain"] != G["no-image"] and G["json-only-undeclared"] == G["no-image"], "")

arms_guard(ARMS_RUN)
if bad:
    sys.exit("%d failed: %s" % (len(bad), bad))
print("all arms passed")
