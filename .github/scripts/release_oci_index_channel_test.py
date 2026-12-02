#!/usr/bin/env python3
"""release-oci.yaml: `index_channel: auto` and `index_charts`.

Runs the marked blocks of the workflow as written (never a copy):
  1. index preflight: auto is accepted (with the blueprints registry and a token), a typo is refused, auto without
     a token or with another registry is refused, index_charts with none or with a malformed name is refused,
     and the token is never printed;
  2. index selection + index gate call + index charts output, over a real directory of charts and a gate stub that
     records what it was asked to check: the derived channel of each chart, the per-channel gate, the selection,
     a misspelt selection, a selection of nothing, and the single-channel / no-selection path (one gate call over
     `dist`, as before);
  3. structure: every `index_channel` test in the file lands `auto` on the indexed side.
Each refusal arm has a control that is accepted by the same harness, so a harness that refuses everything cannot pass.
"""
import json, os, re, subprocess, sys, tempfile, textwrap
import yaml

ROOT = sys.argv[1] if len(sys.argv) > 1 else "."
TEXT = open(os.path.join(ROOT, ".github", "workflows", "release-oci.yaml")).read()
bad = []
ARMS = 0
EXPECTED_ARMS = 50


def blk(begin, end):
    m = re.search(r"\n[ \t]*# BEGIN " + begin + r".*?\n(.*?)\n[ \t]*# END " + end, TEXT, re.S)
    if not m:
        sys.exit("VOID: block '%s' is not marked" % begin)
    return textwrap.dedent(m.group(1))


def check(label, ok, detail=""):
    global ARMS
    ARMS += 1
    print(("ok   " if ok else "FAIL ") + label)
    if not ok:
        bad.append(label)
        if detail:
            print(textwrap.indent(detail, "      "))


# 1. preflight ---------------------------------------------------------------------------------------------
TOKEN = "ghp_" + "A1b2C3d4" * 4
BP = "oci://ghcr.io/krateo-blueprints/charts"
PO = "oci://ghcr.io/krateo-platformops/charts"
pre = blk("index preflight", "index preflight")


def preflight(channel, token=TOKEN, oci=BP, caller="krateo-blueprints/x", charts=None):
    env = {"PATH": os.environ["PATH"], "INDEX_CHANNEL": channel, "CHARTS_PUBLISH_TOKEN": token, "OCI_REPO": oci,
           "CALLER_REPO": caller}
    if charts is not None:
        env["INDEX_CHARTS"] = charts
    p = subprocess.run(["bash", "-c", pre], env=env, capture_output=True, text=True)
    return p.returncode, p.stdout + p.stderr


for label, kw, refused in (
    ("auto with a token and the blueprints registry", dict(channel="auto"), False),
    ("auto from outside krateo-blueprints with the blueprints registry", dict(channel="auto", caller="krateo-agentiko/y"), False),
    ("a typo (blueprint) is still refused", dict(channel="blueprint"), True),
    ("an uppercase channel (Auto) is refused", dict(channel="Auto"), True),
    ("auto without a token", dict(channel="auto", token=""), True),
    ("auto with a trailing-newline token", dict(channel="auto", token=TOKEN + "\n"), True),
    ("auto with krateo-platformops' registry", dict(channel="auto", oci=PO), True),
    ("blueprints with index_charts", dict(channel="blueprints", charts="a b"), False),
    ("auto with index_charts", dict(channel="auto", charts="a  b"), False),
    ("index_charts empty on none", dict(channel="none", token="", oci=PO, caller="krateo-platformops/z", charts=""), False),
    ("index_charts blank on none", dict(channel="none", token="", oci=PO, caller="krateo-platformops/z", charts="  "), False),
    ("index_charts with none", dict(channel="none", token="", oci=PO, caller="krateo-platformops/z", charts="a"), True),
    ("index_charts with a comma", dict(channel="auto", charts="a,b"), True),
    ("index_charts with a quote", dict(channel="auto", charts="a 'b"), True),
):
    rc, out = preflight(**kw)
    leaked = kw.get("token", TOKEN).strip() and kw.get("token", TOKEN).strip() in out
    check(("refuses: " if refused else "accepts: ") + label, ((rc != 0) if refused else (rc == 0)) and not leaked, out)

# 2. selection, gate and output, over real charts -----------------------------------------------------------
sel = blk("index selection", "index selection")
gate = blk("index gate call", "index gate call")
outb = blk("index charts output", "index charts output")
work = tempfile.mkdtemp()
# <name> -> (has a CompositionDefinition, krateo.io/kind annotation)
CHARTS = {"app": (True, ""), "pageset": (True, "page-set"), "operator": (False, ""), "operator-crds": (False, ""), "other": (True, "something-else")}
for name, (hascd, kind) in CHARTS.items():
    os.makedirs(os.path.join(work, name))
    ann = f"annotations:\n  krateo.io/kind: {kind}\n" if kind else ""
    open(os.path.join(work, name, "Chart.yaml"), "w").write(f"apiVersion: v2\nname: {name}\nversion: 1.0.0\n{ann}")
    os.makedirs(os.path.join(work, "dist"), exist_ok=True)
    open(os.path.join(work, "dist", f"{name}-1.0.0.tgz"), "w").write("x")
GATE_STUB = os.path.join(work, "gate-stub.sh")
open(GATE_STUB, "w").write('#!/usr/bin/env bash\necho "GATE channel=${CHANNEL} dir=$(basename "$1") files=$(ls "$1" | tr "\\n" " ")"\n'
                           '[ "${GATE_FAIL:-}" = "${CHANNEL}" ] && exit 1\nexit 0\n')


def harness(channel, charts_sel="", gate_fail="", skip_blocks=(), pushed=None):
    names = list(CHARTS)
    cd = "\n".join(f'cd_of["{n}"]="{"x/compositiondefinition.yaml" if CHARTS[n][0] else ""}"' for n in names)
    tg = " ".join(f'[{n}]="{work}/dist/{n}-1.0.0.tgz"' for n in names)
    ok_names = names if pushed is None else pushed
    okd = " ".join(f"[{n}]=1" for n in ok_names)
    parts = {"sel": sel, "gate": gate, "out": outb}
    body = "\n".join("" if k in skip_blocks else v for k, v in parts.items())
    prog = (f'set -euo pipefail\ncd "{work}"\ncharts=({" ".join(names)})\ndeclare -A cd_of=()\n{cd}\n'
            f'declare -A tgz_of=({tg})\ndeclare -A ok_of=({okd})\nGITHUB_REPOSITORY=o/r\nGITHUB_OUTPUT="{work}/out"; : > "$GITHUB_OUTPUT"\n{body}\n')
    # tar -xzOf of a real archive is needed by the output block; build real ones for the pushed charts
    for n in names:
        subprocess.run(["tar", "czf", f"dist/{n}-1.0.0.tgz", f"{n}/Chart.yaml"], cwd=work, check=True)
    env = {"PATH": os.environ["PATH"], "INDEX_CHANNEL": channel, "INDEX_CHARTS": charts_sel, "INDEX_GATE": GATE_STUB,
           "GATE_FAIL": gate_fail}
    p = subprocess.run(["bash", "-c", prog], env=env, capture_output=True, text=True)
    o = open(f"{work}/out").read()
    m = re.search(r"^index_charts=(.*)$", o, re.M)
    return p.returncode, p.stdout + p.stderr, (json.loads(m.group(1)) if m else None)


def chmap(res):
    return {e["name"]: e["channel"] for e in (res or [])}


rc, out, res = harness("auto")
want = {"app": "blueprints", "pageset": "pages", "operator": "operators", "operator-crds": "operators", "other": "blueprints"}
check("auto derives blueprints / pages / operators per chart", rc == 0 and chmap(res) == want, out + str(res))
gl = [l for l in out.splitlines() if l.startswith("GATE")]
check("auto gates each channel's charts, in its own directory, for that channel",
      len(gl) == 3 and "GATE channel=blueprints dir=blueprints files=app-1.0.0.tgz other-1.0.0.tgz" in gl[0]
      and "GATE channel=pages dir=pages files=pageset-1.0.0.tgz" in gl[1]
      and "GATE channel=operators dir=operators files=operator-1.0.0.tgz operator-crds-1.0.0.tgz" in gl[2], out)
rc, out, _ = harness("auto", gate_fail="pages")
check("auto: a channel the gate refuses stops the release before the push", rc != 0 and "refuse these charts in pages" in out, out)
rc, out, _ = harness("auto", gate_fail="pages", skip_blocks=("gate",))
check("control: without the gate call the same refusal is not seen", rc == 0, out)

rc, out, res = harness("blueprints")
gl = [l for l in out.splitlines() if l.startswith("GATE")]
check("a fixed channel with no selection: ONE gate call over dist, every chart indexed in that channel",
      rc == 0 and gl == ["GATE channel=blueprints dir=dist files=app-1.0.0.tgz operator-1.0.0.tgz operator-crds-1.0.0.tgz other-1.0.0.tgz pageset-1.0.0.tgz "]
      and set(chmap(res).values()) == {"blueprints"} and len(res) == 5, out + str(res))
for ch in ("pages", "operators"):
    rc, out, res = harness(ch)
    check(f"a fixed channel ({ch}) is applied to every chart, never derived", rc == 0 and set(chmap(res).values()) == {ch} and len(res) == 5, out)
rc, out, res = harness("none")
check("none: no gate call and nothing indexed", rc == 0 and "GATE" not in out and res == [], out + str(res))

rc, out, res = harness("blueprints", charts_sel="app other")
gl = [l for l in out.splitlines() if l.startswith("GATE")]
check("index_charts: only the named charts are gated and indexed; the rest are not",
      rc == 0 and sorted(chmap(res)) == ["app", "other"] and gl == ["GATE channel=blueprints dir=blueprints files=app-1.0.0.tgz other-1.0.0.tgz "], out + str(res))
rc, out, res = harness("auto", charts_sel="operator pageset")
check("auto with index_charts: derived channel, restricted to the named charts",
      rc == 0 and chmap(res) == {"operator": "operators", "pageset": "pages"}, out + str(res))
rc, out, res = harness("auto", charts_sel="pageset")
gl = [l for l in out.splitlines() if l.startswith("GATE")]
check("an unindexed chart is not put through the gate", rc == 0 and len(gl) == 1 and "operator" not in gl[0], out)
rc, out, _ = harness("auto", charts_sel="app apps")
check("index_charts naming a chart that was not discovered is refused", rc != 0 and "'apps'" in out and "Nothing is pushed" in out, out)
rc, out, _ = harness("auto", charts_sel="app", skip_blocks=())
check("control: the same call with every name real is accepted", rc == 0, out)
rc, out, res = harness("auto", pushed=["app", "operator"])
check("the output lists only charts that were pushed (a failed push is never indexed)", rc == 0 and sorted(chmap(res)) == ["app", "operator"], out)
rc, out, res = harness("auto", charts_sel="app", pushed=["operator"])
check("a selected chart that was not pushed yields nothing to index", rc == 0 and res == [], out + str(res))
rc, out, res = harness("blueprints", charts_sel="   ")
check("blank index_charts is unset: everything indexed", rc == 0 and len(res) == 5, out)

# 2a. the per-chart derivation is printed WITH its evidence, for every chart, and only for auto -----------------
def derive(out):
    return {m.group(1): (m.group(2), m.group(3)) for m in re.finditer(r"^derive: chart=(\S+) channel=(\w+) evidence=(\S+)$", out, re.M)}


rc, out, _ = harness("auto")
want = {"app": ("blueprints", "cd"), "pageset": ("pages", "page-set"), "operator": ("operators", "no-cd"),
        "operator-crds": ("operators", "no-cd"), "other": ("blueprints", "cd")}
check("auto prints one line per chart: channel and the evidence it came from", rc == 0 and derive(out) == want, out)
rc, out, _ = harness("auto", charts_sel="app")
d = derive(out)
check("a chart index_charts excludes gets its own line, not an absence", rc == 0 and len(d) == 5 and d["app"] == ("blueprints", "cd")
      and all(v == ("none", "not-in-index_charts") for k, v in d.items() if k != "app"), out)
rc, out, _ = harness("blueprints")
check("a fixed channel prints no derivation (control)", rc == 0 and "derive:" not in out, out)
for ch in ("blueprints", "none"):
    rc, out, _ = harness(ch)
    o = open(f"{work}/out").read()
    m = re.findall(r"^derivation=(.*)$", o, re.M)
    check(f"{ch}: the derivation OUTPUT is exactly {{}} and parses (a caller's fromJSON must not fail)", rc == 0 and m == ["{}"] and json.loads(m[0]) == {}, o)

# 2b. the per-channel report, and the re-run property -------------------------------------------------------
rep_block = blk("index report", "index report")


def report(channels, rb, rp, ro):
    env = {"PATH": os.environ["PATH"], "CHANNELS": json.dumps(channels), "R_BLUEPRINTS": rb, "R_PAGES": rp, "R_OPERATORS": ro,
           "GITHUB_STEP_SUMMARY": os.path.join(work, "summary")}
    open(env["GITHUB_STEP_SUMMARY"], "w").close()
    p = subprocess.run(["bash", "-c", rep_block], env=env, capture_output=True, text=True)
    return p.returncode, p.stdout + p.stderr, open(env["GITHUB_STEP_SUMMARY"]).read()


ALL = ["blueprints", "operators", "pages"]
rc, out, summ = report(ALL, "success", "success", "success")
check("report: all three published", rc == 0 and out.count("published") == 3 and "FAILED" not in out and "::error" not in out, out)
rc, out, summ = report(ALL, "success", "failure", "skipped")
check("report: pages failed, operators named as not attempted, blueprints published",
      rc == 0 and "blueprints: published" in out and "pages: FAILED" in out and "operators: not attempted" in out and out.count("::error") == 2, out)
check("report: the same lines reach the job summary", "pages: FAILED" in summ and "blueprints: published" in summ, summ)
rc, out, _ = report(["operators"], "skipped", "skipped", "success")
check("report: a channel with no charts is 'no charts', not 'not attempted'",
      "blueprints: no charts" in out and "pages: no charts" in out and "operators: published" in out and "::error" not in out, out)
rc, out, _ = report(ALL, "failure", "skipped", "skipped")
check("report: blueprints failed, both later channels not attempted", "blueprints: FAILED" in out and out.count("(an earlier channel failed)") == 2, out)
rc, out, _ = report(ALL, "success", "cancelled", "skipped")
check("report: an unknown result is named, never read as published", "pages: cancelled" in out and "pages: published" not in out, out)

# Re-run: the same release again (everything already pushed, so the push step skips it and still lists it) must
# present the same charts and channels to the publisher, so the channels the failed run never reached are completed.
rc1, out1, r1 = harness("auto")
rc2, out2, r2 = harness("auto")
check("re-run: the same release yields the same index_charts, so the unreached channels are published", rc1 == 0 and rc2 == 0 and r1 == r2 and len(r1) == 5, out2)
# What that depends on lives in ANOTHER repository, behind the pin: publish-chart must treat an already-indexed
# chart as a no-op and say a re-run is safe. Read at the pinned commit; if the pin moves to a publisher that
# stops saying so, this is the arm that notices. VOID (exit 2) when the file cannot be read: a fetch failure
# is not a finding.
import urllib.request
pin = re.search(r"uses:\s*krateo-blueprints/charts/\.github/workflows/publish-chart\.yaml@([0-9a-f]{40})", TEXT).group(1)
try:
    pub = urllib.request.urlopen("https://raw.githubusercontent.com/krateo-blueprints/charts/%s/.github/workflows/publish-chart.yaml" % pin, timeout=30).read().decode()
except Exception as e:
    print("VOID: cannot read publish-chart.yaml at %s: %s" % (pin, e)); sys.exit(2)
check("re-run: the pinned publish-chart is idempotent (says an already-indexed chart changes nothing, and a re-run is safe)",
      "no index changes: every chart was already indexed" in pub and "idempotent" in pub, "publish-chart@%s" % pin[:12])

# 3. structure ---------------------------------------------------------------------------------------------
wf = yaml.safe_load(TEXT)
jobs = wf["jobs"]
on = wf.get(True) or wf.get("on")
inputs = on["workflow_call"]["inputs"]
check("index_charts is an optional string input defaulting to empty", inputs.get("index_charts", {}).get("default") == "" and inputs["index_charts"]["type"] == "string" and not inputs["index_charts"].get("required"))
check("index_channel is still required", inputs["index_channel"].get("required") is True)
lines = [l for l in TEXT.splitlines() if re.search(r"INDEX_CHANNEL|index_channel", l) and not l.lstrip().startswith("#")]
# every test against none is "is not none" (indexed side, auto included) or "is none"; none of them lists channels by name
named = [l for l in lines if re.search(r"blueprints\|pages\|operators", l) and "auto" not in l]
check("every channel list in executable code names auto (the only lists are the validation and the registry rule)", named == [], "\n".join(named))
pa = jobs["publish-index-pages"]["needs"]; po = jobs["publish-index-operators"]["needs"]
check("the auto publishes are chained, never concurrent", "publish-index-blueprints" in pa and {"publish-index-blueprints", "publish-index-pages"} <= set(po))
check("publish-index (fixed channel) is skipped for auto and the auto jobs for a fixed channel",
      "!= 'auto'" in jobs["publish-index"]["if"] and all("== 'auto'" in jobs[j]["if"] for j in ("publish-index-blueprints", "publish-index-pages", "publish-index-operators")))
pins = re.findall(r"uses:\s*krateo-blueprints/charts/\.github/(?:workflows/release-preflight\.yaml|workflows/publish-chart\.yaml|actions/index-gate)@([0-9a-f]{40})", TEXT)
check("index-report runs after every publish, always, for auto only",
      {"publish-index-blueprints", "publish-index-pages", "publish-index-operators"} <= set(jobs["index-report"]["needs"])
      and "always()" in jobs["index-report"]["if"] and "== 'auto'" in jobs["index-report"]["if"])
check("every charts-repo use (including the three added) is one 40-hex pin", len(pins) == 6 and len(set(pins)) == 1)
print("arms: %d of %d" % (ARMS, EXPECTED_ARMS))
if ARMS != EXPECTED_ARMS:
    print("UNREADABLE SUITE: arm count differs"); sys.exit(2)
if bad:
    print("%d failed" % len(bad)); sys.exit(1)
print("all hold")
