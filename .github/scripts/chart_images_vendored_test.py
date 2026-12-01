#!/usr/bin/env python3
"""chart-images.yaml: the `vendored_dependencies` input.

The dependency statement of the image gate's render loop (`if [ "${VENDORED_DEPENDENCIES}" = true ] ... fi`) is run as
written, in a throwaway chart directory, with a stand-in `helm` that records every call and answers from the
test. Arms:

  a. true, every Chart.lock archive present      -> exit 0, and helm is never called (no build, no update)
  b. true, one archive missing                   -> exit 1 with the named error, helm never called, and the
                                                    error names the chart directory and the missing archive
     true, Chart.yaml declares dependencies, no Chart.lock -> exit 1, named
     true, Chart.lock unreadable by yq           -> exit 1 (it must not read as "no dependencies")
     true, a chart without dependencies          -> exit 0, nothing required
  c. false (the default), declares dependencies  -> `helm dependency build` runs; if it fails `update` runs; if
                                                    both fail the old warning is printed and the step goes on;
                                                    archives are not checked. A chart without dependencies runs
                                                    no helm at all.
  Structure: the input is a boolean defaulting to false, the step reads it from the input into
  VENDORED_DEPENDENCIES, and the false branch is the pre-existing text, unchanged.

Run from the repository root: python3 -I .github/scripts/chart_images_vendored_test.py .
"""
import os, re, subprocess, sys, tempfile, textwrap

ROOT = sys.argv[1] if len(sys.argv) > 1 else "."
TEXT = open(os.path.join(ROOT, ".github", "workflows", "chart-images.yaml")).read()
bad = []


def check(label, ok):
    print(f"{'ok  ' if ok else 'FAIL'} {label}")
    if not ok:
        bad.append(label)


# The whole if/elif/fi statement, found by its first line and the `fi` at the same indent.
lines = TEXT.splitlines()
start = next((i for i, l in enumerate(lines) if l.strip() == 'if [ "${VENDORED_DEPENDENCIES}" = true ]; then'), None)
if start is None:
    sys.exit("vendored statement not found")
indent = len(lines[start]) - len(lines[start].lstrip())
end = next(i for i in range(start + 1, len(lines)) if lines[i] == " " * indent + "fi")
STATEMENT = textwrap.dedent("\n".join(lines[start:end + 1]))
check("the statement carries BEGIN/END markers for the vendored check",
      "# BEGIN vendored check" in STATEMENT and "# END vendored check" in STATEMENT)

FAKE_HELM = """#!/bin/bash
echo "$*" >> "$HELM_LOG"
case "$*" in
  "dependency build "*) exit "${HELM_BUILD_RC:-0}" ;;
  "dependency update "*) exit "${HELM_UPDATE_RC:-0}" ;;
esac
exit 0
"""


def run(vendored, files, build_rc=0, update_rc=0, statement=None):
    """files: {relative path: content}. Returns (rc, stdout, helm calls)."""
    w = tempfile.mkdtemp()
    chart = os.path.join(w, "mychart")
    for rel, content in files.items():
        p = os.path.join(chart, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        open(p, "w").write(content)
    bin_ = os.path.join(w, "bin"); os.mkdir(bin_)
    open(os.path.join(bin_, "helm"), "w").write(FAKE_HELM)
    os.chmod(os.path.join(bin_, "helm"), 0o755)
    log = os.path.join(w, "helm.log"); open(log, "w").close()
    script = f'set -euo pipefail\nwork="$PWD"; name=mychart\n{statement or STATEMENT}\necho STEP-CONTINUED\n'
    r = subprocess.run(["bash", "--noprofile", "--norc", "-c", script], cwd=w, capture_output=True, text=True,
                       env={"PATH": bin_ + ":" + os.environ["PATH"], "VENDORED_DEPENDENCIES": vendored,
                            "HELM_LOG": log, "HELM_BUILD_RC": str(build_rc), "HELM_UPDATE_RC": str(update_rc)})
    return r.returncode, r.stdout + r.stderr, open(log).read().splitlines()


YAML_DEPS = "apiVersion: v2\nname: mychart\nversion: 1.0.0\ndependencies:\n  - name: a\n    version: 1.2.3\n    repository: https://x.invalid\n  - name: b\n    version: 0.4.0\n    repository: https://x.invalid\n"
LOCK = "dependencies:\n- name: a\n  repository: https://x.invalid\n  version: 1.2.3\n- name: b\n  repository: https://x.invalid\n  version: 0.4.0\ndigest: sha256:0\ngenerated: \"2026-12-01T00:00:00Z\"\n"
NODEPS = "apiVersion: v2\nname: mychart\nversion: 1.0.0\n"
FULL = {"Chart.yaml": YAML_DEPS, "Chart.lock": LOCK, "charts/a-1.2.3.tgz": "x", "charts/b-0.4.0.tgz": "x"}

# a. all archives present
rc, out, calls = run("true", FULL)
check("a. true, all archives present: passes", rc == 0 and "STEP-CONTINUED" in out)
check("a. true, all archives present: helm is never called (no dependency build or update)", calls == [])

# b. one archive missing
for gone in ["charts/a-1.2.3.tgz", "charts/b-0.4.0.tgz"]:
    files = {k: v for k, v in FULL.items() if k != gone}
    rc, out, calls = run("true", files)
    name = os.path.basename(gone)
    want = (f"::error::mychart: vendored_dependencies is true but mychart/charts/{name} is missing "
            f"(Chart.lock lists {name[:-4]}).")
    check(f"b. true, {name} missing: the step fails", rc == 1 and "STEP-CONTINUED" not in out)
    check(f"b. true, {name} missing: the error names the chart and the archive", want in out)
    check(f"b. true, {name} missing: nothing is downloaded", calls == [])
    if name == "b-0.4.0.tgz":
        print("      message:", next(l for l in out.splitlines() if l.startswith("::error::")))

rc, out, calls = run("true", {"Chart.yaml": YAML_DEPS})
check("b. true, dependencies declared but no Chart.lock: fails, named",
      rc == 1 and "::error::mychart: vendored_dependencies is true and Chart.yaml declares dependencies, but "
      "mychart/Chart.lock is missing" in out and calls == [])

# Malformed lock (a syntax error) and well-formed-but-wrong locks, one per shape. Each must fail with a named
# error that names the shape, and helm is never called.
ARCH = {"charts/a-1.2.3.tgz": "x", "charts/b-0.4.0.tgz": "x", "charts/c-9.9.9.tgz": "x"}
WRONG = {
    "not valid YAML (syntax error)": ("dependencies: [\n", "mychart/Chart.lock is not valid YAML"),
    "valid YAML, not a mapping (a scalar)": ("just a string\n", "mychart/Chart.lock is valid YAML but not a mapping"),
    "valid YAML, empty document": ("", "mychart/Chart.lock is valid YAML but not a mapping"),
    "no dependencies key": ("digest: sha256:0\ngenerated: \"2026-12-01T00:00:00Z\"\n", "mychart/Chart.lock has no dependencies list"),
    "dependencies is not a list": ("dependencies: none\n", "mychart/Chart.lock has no dependencies list"),
    "empty dependencies list": ("dependencies: []\n", "mychart/Chart.lock does not match mychart/Chart.yaml (a stale lock?): Chart.yaml declares [a@1.2.3,b@0.4.0] but Chart.lock locks []"),
    "an entry without version": ("dependencies:\n- name: a\n  version: 1.2.3\n- name: b\n", "mychart/Chart.lock has 1 dependency entries without both name and version"),
    "an entry without name": ("dependencies:\n- name: a\n  version: 1.2.3\n- version: 0.4.0\n", "mychart/Chart.lock has 1 dependency entries without both name and version"),
    "an entry that is not a mapping": ("dependencies:\n- a\n- b\n", "mychart/Chart.lock has 2 dependency entries without both name and version"),
    "dependency set differs from Chart.yaml": ("dependencies:\n- name: a\n  version: 1.2.3\n", "Chart.yaml declares [a@1.2.3,b@0.4.0] but Chart.lock locks [a@1.2.3]"),
    "STALE: Chart.yaml moved to a 2.0.0, lock and archive still 1.2.3": ("dependencies:\n- name: a\n  version: 1.2.3\n- name: b\n  version: 0.4.0\n", "Chart.yaml declares [a@2.0.0,b@0.4.0] but Chart.lock locks [a@1.2.3,b@0.4.0]"),
    "a different dependency than Chart.yaml's": ("dependencies:\n- name: a\n  version: 1.2.3\n- name: c\n  version: 9.9.9\n", "Chart.yaml declares [a@1.2.3,b@0.4.0] but Chart.lock locks [a@1.2.3,c@9.9.9]"),
}
# The pre-hardening statement (the one this PR first shipped), pasted: it read yq's status only to fail on a lock
# yq could not parse, and treated an empty read as "no dependencies".
OLD_TRUE = r'''if [ "${VENDORED_DEPENDENCIES}" = true ]; then
  # BEGIN vendored check (.github/scripts/chart_images_vendored_test.py runs it as written)
  # vendored_dependencies: no build, no update, no download. The archives the lock names must
  # already be in the chart, or this is an error: never a warning, never an unchecked chart.
  if [ -f "$work/$name/Chart.lock" ]; then
    # Read first, so a lock yq cannot parse fails the step (set -e) instead of reading as "no
    # dependencies": a process substitution would hide that exit status.
    deps="$(yq -r '.dependencies[]? | .name + "-" + .version' "$work/$name/Chart.lock")"
    while IFS= read -r dep; do
      [ -n "${dep}" ] || continue
      if [ ! -f "$work/$name/charts/${dep}.tgz" ]; then
        echo "::error::${name}: vendored_dependencies is true but ${name}/charts/${dep}.tgz is missing (Chart.lock lists ${dep}). Vendor the archive; nothing is downloaded and an incomplete chart is not checked."
        exit 1
      fi
    done <<< "${deps}"
  elif grep -q '^dependencies:' "$work/$name/Chart.yaml"; then
    echo "::error::${name}: vendored_dependencies is true and Chart.yaml declares dependencies, but ${name}/Chart.lock is missing, so the archives it needs cannot be named. Commit Chart.lock with the vendored archives."
    exit 1
  fi
  # END vendored check
elif grep -q '^dependencies:' "$work/$name/Chart.yaml"; then
  helm dependency build "$work/$name" >/dev/null 2>&1 || helm dependency update "$work/$name" >/dev/null 2>&1 \
    || echo "::warning::${name}: helm dependency build/update failed"
fi'''
OLD_PASSES = {"STALE: Chart.yaml moved to a 2.0.0, lock and archive still 1.2.3", "valid YAML, not a mapping (a scalar)", "valid YAML, empty document", "no dependencies key",
              "dependencies is not a list", "empty dependencies list", "dependency set differs from Chart.yaml",
              "a different dependency than Chart.yaml's"}
for shape, (lock, want) in WRONG.items():
    ydeps = YAML_DEPS.replace("version: 1.2.3", "version: 2.0.0") if shape.startswith("STALE") else YAML_DEPS
    rc, out, calls = run("true", {"Chart.yaml": ydeps, "Chart.lock": lock, **ARCH})
    errs = [l for l in out.splitlines() if l.startswith("::error::")]
    check(f"b. true, Chart.lock {shape}: fails with a named error", rc == 1 and "STEP-CONTINUED" not in out
          and len(errs) == 1 and errs[0].startswith("::error::mychart: ") and want in errs[0] and calls == [])
    # The shapes whose old outcome is "exit 0": an empty or absent read. The entry shapes made the old statement
    # fail anyway, by accident (an archive named `b-.tgz`), so no control claim is made for them.
    if shape in OLD_PASSES:
        orc, oout, _ = run("true", {"Chart.yaml": ydeps, "Chart.lock": lock, **ARCH}, statement=OLD_TRUE)
        check(f"b. control, Chart.lock {shape}: the old yq-failed detection let it through" , orc == 0 and "STEP-CONTINUED" in oout)
for rng in ["^1.2.0", "~1.2", ">=1.0.0", "1.x", "*"]:
    rc, out, calls = run("true", {"Chart.yaml": YAML_DEPS.replace("version: 1.2.3", f'version: "{rng}"'), "Chart.lock": LOCK, **ARCH})
    errs = [l for l in out.splitlines() if l.startswith("::error::")]
    check(f"b. true, Chart.yaml declares the range {rng}: fails by name, ranges unsupported",
          rc == 1 and len(errs) == 1 and "which is not an exact version. vendored_dependencies does not support ranges" in errs[0] and calls == [])
rc, out, calls = run("true", {"Chart.yaml": YAML_DEPS.replace("version: 1.2.3", "version: 1.2.3-rc.1"), "Chart.lock": LOCK.replace("version: 1.2.3", "version: 1.2.3-rc.1"), "charts/a-1.2.3-rc.1.tgz": "x", "charts/b-0.4.0.tgz": "x"})
check("true, an exact pre-release pin in both Chart.yaml and the lock passes", rc == 0 and calls == [])
orc, oout, _ = run("true", {"Chart.yaml": YAML_DEPS, "Chart.lock": "dependencies: [\n", **ARCH}, statement=OLD_TRUE)
check("b. control: the old detection did catch a syntax error (so the other controls differ for the shape, not the harness)", orc != 0)

rc, out, calls = run("true", {"Chart.yaml": NODEPS})
check("true, a chart with no dependencies: nothing required, nothing run", rc == 0 and calls == [])

# c. false: the old behaviour, archives not checked
rc, out, calls = run("false", {"Chart.yaml": YAML_DEPS})
check("c. false, dependencies declared: `helm dependency build` runs, nothing else needed",
      rc == 0 and len(calls) == 1 and calls[0].startswith("dependency build ") and "warning" not in out)
rc, out, calls = run("false", {"Chart.yaml": YAML_DEPS}, build_rc=1)
check("c. false, build fails: `helm dependency update` runs next",
      rc == 0 and [c.split()[1] for c in calls] == ["build", "update"] and "warning" not in out)
rc, out, calls = run("false", {"Chart.yaml": YAML_DEPS}, build_rc=1, update_rc=1)
check("c. false, both fail: the old warning and the step goes on (unchanged)",
      rc == 0 and "STEP-CONTINUED" in out
      and "::warning::mychart: helm dependency build/update failed" in out)
rc, out, calls = run("false", FULL | {"Chart.lock": LOCK}, build_rc=1, update_rc=1)
check("c. false: archives are not checked and nothing fails", rc == 0)
rc, out, calls = run("false", {"Chart.yaml": NODEPS})
check("c. false, a chart without dependencies runs no helm", rc == 0 and calls == [])

# The committed fixture the CI rehearsal-free arm uses: complete passes, and without its archive fails by name.
FIX = os.path.join(ROOT, ".github", "scripts", "testdata", "release-oci-vendored", "chart")
fixture = {}
for dp, _, fs in os.walk(FIX):
    for f in fs:
        fixture[os.path.relpath(os.path.join(dp, f), FIX)] = None
check("the fixture has Chart.yaml, Chart.lock and its archive",
      {"Chart.yaml", "Chart.lock", "charts/vendored-dep-1.0.0.tgz"} <= set(fixture))


def run_fixture(drop=None):
    w = tempfile.mkdtemp()
    chart = os.path.join(w, "mychart")
    import shutil
    shutil.copytree(FIX, chart)
    if drop:
        os.remove(os.path.join(chart, drop))
    log = os.path.join(w, "helm.log"); open(log, "w").close()
    bin_ = os.path.join(w, "bin"); os.mkdir(bin_)
    open(os.path.join(bin_, "helm"), "w").write(FAKE_HELM)
    os.chmod(os.path.join(bin_, "helm"), 0o755)
    r = subprocess.run(["bash", "--noprofile", "--norc", "-c", f"set -euo pipefail\nwork=\"$PWD\"; name=mychart\n{STATEMENT}"], cwd=w,
                       capture_output=True, text=True, env={"PATH": bin_ + ":" + os.environ["PATH"],
                       "VENDORED_DEPENDENCIES": "true", "HELM_LOG": log})
    return r.returncode, r.stdout + r.stderr, open(log).read().splitlines()


rc, out, calls = run_fixture()
check("a. the committed fixture, vendored: passes, helm never called", rc == 0 and calls == [])
rc, out, calls = run_fixture("charts/vendored-dep-1.0.0.tgz")
check("b. the committed fixture without its archive: fails naming it",
      rc == 1 and "mychart/charts/vendored-dep-1.0.0.tgz is missing" in out and calls == [])

# Byte-identical when false, compared against the statement as it was BEFORE this input existed (pasted here, not
# read from the checkout), over the committed fixture: it HAS a vendored dependency (Chart.yaml declares it, the
# archive is in charts/), so the old statement does run helm on it. A fixture without dependencies would make old
# and new agree because neither runs anything, which says nothing about the flag.
PRE_CHANGE = """if grep -q '^dependencies:' "$work/$name/Chart.yaml"; then
  helm dependency build "$work/$name" >/dev/null 2>&1 || helm dependency update "$work/$name" >/dev/null 2>&1 \\
    || echo "::warning::${name}: helm dependency build/update failed"
fi"""


def run_with(statement, vendored, build_rc=0, update_rc=0):
    w = tempfile.mkdtemp()
    import shutil
    shutil.copytree(FIX, os.path.join(w, "mychart"))
    log = os.path.join(w, "helm.log"); open(log, "w").close()
    bin_ = os.path.join(w, "bin"); os.mkdir(bin_)
    open(os.path.join(bin_, "helm"), "w").write(FAKE_HELM)
    os.chmod(os.path.join(bin_, "helm"), 0o755)
    r = subprocess.run(["bash", "--noprofile", "--norc", "-c",
                        f"set -euo pipefail\nwork=\"$PWD\"; name=mychart\n{statement}\necho STEP-CONTINUED"], cwd=w,
                       capture_output=True, text=True, env={"PATH": bin_ + ":" + os.environ["PATH"],
                       "VENDORED_DEPENDENCIES": vendored, "HELM_LOG": log,
                       "HELM_BUILD_RC": str(build_rc), "HELM_UPDATE_RC": str(update_rc)})
    calls = [c.replace(w, "<w>") for c in open(log).read().splitlines()]
    return r.returncode, (r.stdout + r.stderr).replace(w, "<w>"), calls


# Mutant: the false path with its dependency build removed. If the comparison could not tell this from the old
# statement, the identity arms below would prove nothing.
MUTANT = STATEMENT.replace('helm dependency build "$work/$name" >/dev/null 2>&1 || ', "")
for label, brc, urc in [("build succeeds", 0, 0), ("build fails, update succeeds", 1, 0), ("both fail", 1, 1)]:
    old = run_with(PRE_CHANGE, "false", brc, urc)
    new = run_with(STATEMENT, "false", brc, urc)
    check(f"c. false over a fixture WITH a vendored dependency, {label}: same exit, output and helm calls as before",
          old == new and len(old[2]) >= 1)
    check(f"c. control, {label}: a false path without the dependency build differs from the old behaviour",
          run_with(MUTANT, "false", brc, urc) != old)
check("c. control: true differs from the old behaviour on the same fixture (helm never called)",
      run_with(STATEMENT, "true")[2] == [] and run_with(PRE_CHANGE, "false")[2] != [])

# Structure
import yaml
wf = yaml.safe_load(TEXT)
inp = wf[True]["workflow_call"]["inputs"]["vendored_dependencies"]
check("vendored_dependencies is a boolean input defaulting to false", inp.get("type") == "boolean" and inp.get("default") is False)
step = next(st for j in wf["jobs"].values() for st in j.get("steps", []) if st.get("name", "").startswith("Verify chart-referenced images exist"))
check("the verify step reads the input, and only there",
      step["env"].get("VENDORED_DEPENDENCIES") == "${{ inputs.vendored_dependencies }}"
      and len([l for l in lines if "inputs.vendored_dependencies" in l and not l.lstrip().startswith("#")
               and "description" not in l]) == 1)
OLD_BRANCH = """elif grep -q '^dependencies:' "$work/$name/Chart.yaml"; then
  helm dependency build "$work/$name" >/dev/null 2>&1 || helm dependency update "$work/$name" >/dev/null 2>&1 \\
    || echo "::warning::${name}: helm dependency build/update failed"
fi"""
check("the false branch is the pre-existing text, unchanged", OLD_BRANCH in STATEMENT)
check("helm dependency is run nowhere else in the true branch",
      "helm" not in "\n".join(l for l in STATEMENT.split("elif grep", 1)[0].splitlines() if not l.lstrip().startswith(("echo", "#"))))

if bad:
    sys.exit(f"{len(bad)} failed: {bad}")
print("all passed")
