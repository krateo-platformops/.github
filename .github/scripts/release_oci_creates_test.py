#!/usr/bin/env python3
"""release-oci.yaml: the `krateo.io/creates` stamp (krateo-blueprints/charts PUBLISHING.md rule 20).

The statement between `# BEGIN creates stamp` and `# END creates stamp` is run as written, with the real yq and jq, in a
throwaway chart directory. Arms:

  a. the census has an entry          -> Chart.yaml gains the multi-line annotation, byte for byte the census value
  b. the census has no entry          -> no key (absent, never zero); an unreadable or non-object CREATES_JSON, and an
                                         empty one, are the same
  c. authored, equal                  -> exit 0, the value stays once (idempotent); trailing whitespace is ignored
  d. authored, different              -> exit 1, `::error::` naming the chart directory, the authored value and the computed one
  e. authored, nothing computed       -> exit 1 (there is nothing to equal)
  f. the chart's own annotations survive a stamp (merged with yq, not replaced)
  g. the stamped Chart.yaml packages (`helm package` succeeds) and the annotation is in the package
  Structure: release-oci hands the statement the verify-images `creates` output as CREATES_JSON, the statement comes before
  the first `helm package`, and chart-version-guard strips the key (guard_test.sh holds the behaviour).

Run from the repository root: python3 -I .github/scripts/release_oci_creates_test.py .
"""
import os, re, subprocess, sys, tarfile, tempfile, textwrap

ROOT = sys.argv[1] if len(sys.argv) > 1 else "."
TEXT = open(os.path.join(ROOT, ".github", "workflows", "release-oci.yaml")).read()
bad, ran = [], 0
EXPECTED_ARMS = 19


def check(label, ok):
    global ran
    ran += 1
    print(f"{'ok  ' if ok else 'FAIL'} {label}")
    if not ok:
        bad.append(label)


m = re.search(r"^ *# BEGIN creates stamp[^\n]*\n(.*?)^ *# END creates stamp\n", TEXT, re.M | re.S)
if not m:
    sys.exit("creates stamp statement not found")
STATEMENT = textwrap.dedent(m.group(0))
CENSUS = "1 apps/Deployment\n1 core/ConfigMap"


def run(chart_yaml, creates_json, name="demo", statement=None):
    """Runs the statement over a chart dir holding chart_yaml; returns (rc, output, resulting Chart.yaml, dir)."""
    with tempfile.TemporaryDirectory() as t:
        d = os.path.join(t, name)
        os.makedirs(os.path.join(d, "templates"))
        open(os.path.join(d, "Chart.yaml"), "w").write(chart_yaml)
        open(os.path.join(d, "templates", "cm.yaml"), "w").write("apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: x\n")
        script = f'set -euo pipefail\nd="{d}"\n{statement or STATEMENT}'
        env = dict(os.environ, CREATES_JSON=creates_json)
        p = subprocess.run(["bash", "-c", script], capture_output=True, text=True, env=env)
        out = open(os.path.join(d, "Chart.yaml")).read()
        pkg = None
        if p.returncode == 0:
            q = subprocess.run(["helm", "package", d, "-d", t], capture_output=True, text=True)
            if q.returncode == 0:
                tgz = q.stdout.strip().split(": ")[-1]
                with tarfile.open(tgz) as tf:
                    pkg = tf.extractfile(f"{name}/Chart.yaml").read().decode()
        return p.returncode, p.stdout + p.stderr, out, pkg


def value_of(chart_yaml):
    p = subprocess.run(["yq", "-r", '.annotations."krateo.io/creates" // "-"', "-"], input=chart_yaml, capture_output=True, text=True)
    return p.stdout.rstrip("\n")


BASE = "apiVersion: v2\nname: demo\nversion: 0.1.0\n"
CJ = '{"demo": ' + __import__("json").dumps(CENSUS) + ', "other": "1 core/Service"}'

rc, out, cy, pkg = run(BASE, CJ)
check("a: the census value is written, multi-line, exactly", rc == 0 and value_of(cy) == CENSUS)
check("a: the other charts' entries are not read into this one", "core/Service" not in cy)
check("g: the stamped chart packages and carries the annotation", pkg is not None and value_of(pkg) == CENSUS)
for label, cj in (("no entry for this chart", '{"other": "1 core/Service"}'), ("an empty object", "{}"), ("empty", ""), ("not JSON", "not json{"), ("a JSON array", "[1]"), ("an entry that is null", '{"demo": null}')):
    rc, out, cy, pkg = run(BASE, cj)
    check(f"b: {label} -> no key, the publish goes on", rc == 0 and value_of(cy) == "-")
auth = BASE + "annotations:\n  krateo.io/creates: |\n    1 apps/Deployment\n    1 core/ConfigMap\n"
rc, out, cy, _ = run(auth, CJ)
check("c: an authored value equal to the computed one passes, once", rc == 0 and value_of(cy) == CENSUS and cy.count("krateo.io/creates") == 1)
rc, out, cy, _ = run(BASE + 'annotations:\n  krateo.io/creates: "1 apps/Deployment   \\n1 core/ConfigMap  "\n', CJ)
check("c: trailing whitespace is ignored", rc == 0)
rc, out, cy, _ = run(BASE + "annotations:\n  krateo.io/creates: |\n    9 apps/Deployment\n", CJ)
check("d: a different authored value fails", rc == 1)
check("d: the error names the chart directory, the authored value and the computed one", "demo" in out and "9 apps/Deployment" in out and "1 core/ConfigMap" in out and "::error::" in out)
rc, out, cy, _ = run(auth, '{"other": "1 core/Service"}')
check("e: authored and nothing computed fails", rc == 1 and "render produced no documents" in out)
rc, out, cy, _ = run(BASE + "annotations:\n  example.org/keep: yes\n", CJ)
check("f: another annotation survives the stamp", rc == 0 and value_of(cy) == CENSUS and "example.org/keep" in cy)
# Structure.
check("structure: the step hands the statement the verify-images output", "CREATES_JSON: ${{ needs.verify-images.outputs.creates }}" in TEXT)
check("structure: the statement comes before the first helm package of the loop", TEXT.index("# BEGIN creates stamp") < TEXT.index('without="$(helm package'))
check("structure: the statement comes after the provenance stamp (one annotations map)", TEXT.index('.annotations."org.opencontainers.image.revision"') < TEXT.index("# BEGIN creates stamp"))
check("control: with the comparison removed, the different authored value passes, so arm d does measure it",
      run(BASE + "annotations:\n  krateo.io/creates: |\n    9 apps/Deployment\n", CJ, statement=STATEMENT.replace('[ "${creates_a}" != "${creates_c}" ]', "false"))[0] == 0)

print(f"arms: {ran} of {EXPECTED_ARMS}")
if ran != EXPECTED_ARMS:
    print("UNREADABLE SUITE: an arm was skipped or added"); sys.exit(2)
print(f"release-oci creates stamp: {len(bad)} failure(s)")
sys.exit(1 if bad else 0)
