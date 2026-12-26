#!/usr/bin/env python3
"""chart-lint.yaml (#23): the `# BEGIN chart lint` block, run as written with the real helm over charts built here.

    python3 -I .github/scripts/chart_lint_test.py [repo-root]     (needs helm v3, jq and yq on PATH)

  floor       a chart declaring kubeVersion ">=1.36.0-0" passes, rendered at 1.36.0; the same chart under a bare
              `helm template` FAILS (so the fixture expresses the defect), and so does the block with the floor removed;
  must fail   a chart with no templates, one whose templates are all behind a value that defaults to off, a broken
              template, an invalid values.schema.json, and a root with no chart at all each fail, by name;
  rescue      the disabled chart passes once it ships ci/*-values.yaml that switch it on;
  shape       placeholders are stamped, a library chart is linted and not rendered, a dependency chart vendored
              below max_depth is not linted on its own, and `kind:` inside a ConfigMap's data is not an object;
  mutation    with the zero-object check removed, the empty chart passes (so the check is load-bearing).
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile

import yaml

ROOT = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else ".")
WF = os.path.join(ROOT, ".github", "workflows", "chart-lint.yaml")
STEP = "Lint every chart and render it at its declared floor"
EXPECTED_ARMS = 18
ran, bad = 0, []


def check(label, cond, detail=""):
    global ran
    ran += 1
    print(("ok   " if cond else "FAIL ") + label + ("" if cond else "\n    " + str(detail).replace("\n", "\n    ")))
    if not cond:
        bad.append(label)


for tool in ("helm", "jq", "yq"):
    if not shutil.which(tool):
        print("VOID: %s is not on PATH; this suite runs the real tools" % tool)
        sys.exit(2)
steps = yaml.safe_load(open(WF))["jobs"]["chart-lint"]["steps"]
runs = [s["run"] for s in steps if s.get("name") == STEP]
m = re.search(r"# BEGIN chart lint.*?# END chart lint", runs[0] if len(runs) == 1 else "", re.S)
if not m:
    print("VOID: no `# BEGIN chart lint` block in the step %r" % STEP)
    sys.exit(2)
BLOCK = m.group(0)
tmp = tempfile.mkdtemp()
N = [0]
CM = "apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: {{ .Release.Name }}-cm\ndata:\n  a: b\n"


def chart(name, kube=None, version="1.0.0", templates=None, values="", extra=None, ctype=None):
    cy = "apiVersion: v2\nname: %s\nversion: %s\n" % (name, version)
    if kube:
        cy += 'kubeVersion: "%s"\n' % kube
    if ctype:
        cy += "type: %s\n" % ctype
    files = {"Chart.yaml": cy, "values.yaml": values}
    for k, v in (templates if templates is not None else {"cm.yaml": CM}).items():
        files["templates/" + k] = v
    files.update(extra or {})
    return files


def tree(charts):
    N[0] += 1
    d = os.path.join(tmp, "r%d" % N[0])
    for cdir, files in charts.items():
        for rel, text in files.items():
            p = os.path.join(d, cdir, rel)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            open(p, "w").write(text)
    os.makedirs(d, exist_ok=True)
    return d


def lint(charts, block=None, root="."):
    d = tree(charts)
    script = os.path.join(tmp, "run%d.sh" % N[0])
    open(script, "w").write(block or BLOCK)
    env = dict(os.environ, CHART_ROOT=root, MAX_DEPTH="3")
    p = subprocess.run(["bash", script], cwd=d, env=env, capture_output=True, text=True)
    return p.returncode, p.stdout + p.stderr, d


FLOOR = {"chart": chart("floored", kube=">=1.36.0-0")}
rc, out, d = lint(FLOOR)
check("floor: a chart declaring >=1.36.0-0 passes, rendered at its floor",
      rc == 0 and "rendering at its declared floor 1.36.0" in out and "template: 1 object(s)" in out, out)
p = subprocess.run(["helm", "template", "smoke", os.path.join(d, "chart")], capture_output=True, text=True)
check("floor CONTROL: the same chart under a bare `helm template` fails on its kubeVersion (the copied lint.yaml's defect)",
      p.returncode != 0 and "kubeVersion" in p.stderr, p.stderr)
rc, out, _ = lint(FLOOR, block=BLOCK.replace('"${kvargs[@]}" ', "", 1))
check("floor MUTATION: with the floor not passed, the block fails the same chart", rc != 0 and "helm template failed" in out, out)

rc, out, _ = lint({"chart": chart("empty", kube=">=1.30.0-0", templates={})})
check("MUST FAIL: a chart with no templates renders no objects and fails by name",
      rc == 1 and "::error::chart: helm template rendered NO objects" in out, out)
OFF = chart("off", values="enabled: false\n", templates={"cm.yaml": "{{- if .Values.enabled }}\n" + CM + "{{- end }}\n"})
rc, out, _ = lint({"chart": OFF})
check("MUST FAIL: a chart whose every template is behind a value that defaults to off fails", rc == 1 and "rendered NO objects" in out, out)
on = dict(OFF)
on["ci/on-values.yaml"] = "enabled: true\n"
rc, out, _ = lint({"chart": on})
check("rescue: the same chart with ci/on-values.yaml switching it on passes, rendered with that file",
      rc == 0 and "template with ci/on-values.yaml: 1 object(s)" in out, out)
rc, out, _ = lint({"chart": chart("broken", templates={"cm.yaml": "{{ .Values.x.y.z }}\n" + CM})})
check("MUST FAIL: a template that cannot render fails, naming the chart", rc == 1 and "::error::chart: helm template failed" in out, out)
rc, out, _ = lint({"chart": chart("schema", extra={"values.schema.json": "{not json"})})
check("MUST FAIL: an invalid values.schema.json fails", rc == 1 and "values.schema.json is not valid JSON" in out, out)
rc, out, _ = lint({}, root=".")
check("MUST FAIL: a root with no chart at all fails, saying nothing was linted", rc == 1 and "nothing was linted" in out, out)
rc, out, _ = lint({"chart": chart("missing")}, root="nope")
check("MUST FAIL: a chart_root that is not a directory fails", rc == 1 and "is not a directory" in out, out)

rc, out, d = lint({"chart": chart("placeholder", version="CHART_VERSION")})
check("shape: a CHART_VERSION placeholder is stamped, so the chart lints and renders",
      rc == 0 and "version: 0.0.0" in open(os.path.join(d, "chart", "Chart.yaml")).read(), out)
rc, out, _ = lint({"chart": chart("app"), "lib": chart("lib", ctype="library", templates={"_h.tpl": '{{- define "x" }}y{{- end }}\n'})})
check("shape: a library chart is linted and not rendered, by name, and does not fail the run",
      rc == 0 and "::notice::lib: a library chart" in out and "2 chart(s) linted, 1 render(s) checked, 1 library" in out, out)
PARENT = chart("parent")
PARENT["Chart.yaml"] += "dependencies:\n- name: dep\n  version: 1.0.0\n"
rc, out, _ = lint({"charts/parent": PARENT, "charts/parent/charts/dep": chart("dep")})
check("shape: a dependency chart vendored below max_depth is not linted on its own", rc == 0 and "1 chart(s) linted" in out, out)
KINDTEXT = "apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: x\ndata:\n  doc: |\n    kind: Deployment\n"
rc, out, _ = lint({"chart": chart("text", templates={"cm.yaml": KINDTEXT})})
check("shape: `kind:` inside a ConfigMap's data is not counted as an object", rc == 0 and "template: 1 object(s)" in out, out)
rc, out, _ = lint({"chart": chart("onlycomment", templates={"cm.yaml": "# nothing but a comment\n"})})
check("MUST FAIL: a render holding only a comment has no objects", rc == 1 and "rendered NO objects" in out, out)
mut = BLOCK.replace('elif [ "$n" -eq 0 ]; then', "elif false; then", 1)
check("VOID guard: the zero-object mutation applied", mut != BLOCK, "")
rc, out, _ = lint({"chart": chart("empty", templates={})}, block=mut)
check("MUTATION: with the zero-object check removed the empty chart passes (so the check is load-bearing)", rc == 0, out)
rc, out, _ = lint({"chart": chart("two"), "other": chart("other", kube=">=1.33.0-0")})
check("two charts, one with a floor: both pass and only the floored one names its floor",
      rc == 0 and out.count("rendering at its declared floor") == 1 and "2 chart(s) linted, 2 render(s)" in out, out)

print("arms: %d of %d" % (ran, EXPECTED_ARMS))
if ran != EXPECTED_ARMS:
    print("UNREADABLE SUITE: it ran %d arms but declares %d." % (ran, EXPECTED_ARMS))
    sys.exit(2)
sys.exit(1 if bad else 0)
