#!/usr/bin/env python3
"""chart-images.yaml: the `vendored_dependencies` input. The check is the same statement as release-oci.yaml's, and
.github/scripts/release_oci_vendored_test.py asserts the same messages (this file differs only where the step does).

The dependency statement of the image gate's render loop (`if [ "${VENDORED_DEPENDENCIES}" = true ] ... fi`) is run as
written, in a throwaway chart directory, with a stand-in `helm` that records every call and answers from the
test. Arms:

  a. true, every Chart.lock archive present      -> exit 0, and helm is never called (no build, no update)
  b. true, one archive missing                   -> exit 1 with the named error, helm never called, and the
                                                    error names the chart directory and the missing archive
     true, Chart.yaml declares dependencies, no Chart.lock -> exit 1, named
     true, Chart.lock unreadable by yq           -> exit 1, named (it must not read as "no dependencies")
  d. true, Chart.lock does not match Chart.yaml  -> exit 1 with a named error per shape: no `dependencies` key or
                                                    an empty list while Chart.yaml declares some; an entry
                                                    without name or version; a declared dependency with no
                                                    lock entry; a lock entry that is not declared; a stale lock
                                                    (version mismatch); a version range; Chart.yaml unparsable.
                                                    CONTROL: the previous detection statement, pasted below,
                                                    PASSES on each well-formed-but-wrong lock.
     true, a chart without dependencies          -> exit 0, nothing required
  c. false (the default), declares dependencies  -> `helm dependency build` runs; if it fails `update` runs; if
                                                    both fail the warning "helm dependency build/update failed" is
                                                    printed and the step goes on; archives are not checked. A chart
                                                    without dependencies runs no helm at all. With a registry that
                                                    answers (exit 0, or an ordinary failure) the exit, output and
                                                    helm calls are exactly those of the statement before the time
                                                    limit existed (pasted below). With one that does not answer
                                                    (the last call ends 124 or 137) the warning is the new "got no
                                                    answer within <limit>s" one, and the step still goes on.
  Structure: the input is a boolean defaulting to false, the step reads it from the input into
  VENDORED_DEPENDENCIES, and the false branch is the text asserted below (NEW_BRANCH), character for character.
  The limit itself (`timeout`) is not exercised here: the step's `bound_s` is replaced by a stand-in that runs the
  command unbounded, and a stand-in helm that ends 124 plays the registry that did not answer. The real limit is
  run by chart_images_test.py (arm "dep-hang").

Run from the repository root: python3 -I .github/scripts/chart_images_vendored_test.py .
"""
import os, re, subprocess, sys, tempfile, textwrap

ROOT = sys.argv[1] if len(sys.argv) > 1 else "."
TEXT = open(os.path.join(ROOT, ".github", "workflows", "chart-images.yaml")).read()
bad = []
ARMS_RUN = 0

# The number of arms this suite runs. A suite that silently stops running an arm looks exactly like a suite that
# passed, so the count is declared here and compared with the number actually executed (arms_guard, at the end).
# Adding or removing an arm means changing this number in the same commit, on purpose. Idea: oasgen-provider.
EXPECTED_ARMS = 68


def arms_guard(ran):
    """Print the count on every outcome; a mismatch is a broken instrument (exit 2, like VOID), never a finding."""
    print("arms: %d of %d" % (ran, EXPECTED_ARMS))
    if ran != EXPECTED_ARMS:
        print("UNREADABLE SUITE: it ran %d arms but declares %d. An arm was skipped or added, so a pass or a failure "
              "here says nothing about the arms that did not run. This is a broken instrument, not a failed check: "
              "do not edit the subject code to clear it; restore the arm, or change EXPECTED_ARMS if the arm list "
              "was changed on purpose." % (ran, EXPECTED_ARMS))
        sys.exit(2)



def check(label, ok):
    global ARMS_RUN
    ARMS_RUN += 1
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

# What the step defines before this statement: the limit (DEP_TIMEOUT_S) and bound_s, which wraps `timeout` where
# the runner has it. Here bound_s is a stand-in that only drops the limit argument and runs the command.
PRELUDE = 'DEP_TIMEOUT_S=120\nbound_s() { shift; "$@"; }\n'

FAKE_HELM = """#!/bin/bash
echo "$*" >> "$HELM_LOG"
case "$*" in
  "dependency build "*) exit "${HELM_BUILD_RC:-0}" ;;
  "dependency update "*) exit "${HELM_UPDATE_RC:-0}" ;;
esac
exit 0
"""


def run(vendored, files, build_rc=0, update_rc=0, stmt=None):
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
    script = f'set -euo pipefail\nwork="$PWD"; name=mychart; d=mychart\n{PRELUDE}{stmt or STATEMENT}\necho STEP-CONTINUED\n'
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

rc, out, calls = run("true", {"Chart.yaml": NODEPS})
check("true, a chart with no dependencies: nothing required, nothing run", rc == 0 and calls == [])


# d. Chart.lock must match Chart.yaml. One arm per shape: exit 1 and its named message, helm never called.
def lock_of(*entries):
    return "dependencies:\n" + "".join(f"- name: {n}\n  repository: https://x.invalid\n  version: {v}\n" for n, v in entries) \
        + "digest: sha256:0\ngenerated: \"2026-12-01T00:00:00Z\"\n"


def yaml_of(*entries, extra=""):
    return "apiVersion: v2\nname: mychart\nversion: 1.0.0\ndependencies:\n" \
        + "".join(f"  - name: {n}\n    version: {v}\n    repository: https://x.invalid\n{extra}" for n, v in entries)


ARCH = {"charts/a-1.2.3.tgz": "x", "charts/b-0.4.0.tgz": "x", "charts/a-2.0.0.tgz": "x", "charts/c-9.9.9.tgz": "x"}
AB = (("a", "1.2.3"), ("b", "0.4.0"))
P = "::error::mychart: vendored_dependencies is true"
WRONG = {
    "lock without a dependencies key": (
        {"Chart.yaml": YAML_DEPS, "Chart.lock": "digest: sha256:0\n"},
        f"{P} and Chart.yaml declares dependencies, but mychart/Chart.lock has no dependencies (missing or empty)"),
    "lock with an empty dependencies list": (
        {"Chart.yaml": YAML_DEPS, "Chart.lock": "dependencies: []\ndigest: sha256:0\n"},
        f"{P} and Chart.yaml declares dependencies, but mychart/Chart.lock has no dependencies (missing or empty)"),
    "lock entry without a version": (
        {"Chart.yaml": YAML_DEPS, "Chart.lock": "dependencies:\n- name: a\n  version: 1.2.3\n- name: b\n"},
        f"{P} but a mychart/Chart.lock entry is missing its name or version (name 'b', version '')"),
    "lock entry without a name": (
        {"Chart.yaml": YAML_DEPS, "Chart.lock": "dependencies:\n- name: a\n  version: 1.2.3\n- version: 0.4.0\n"},
        f"{P} but a mychart/Chart.lock entry is missing its name or version (name '', version '0.4.0')"),
    "lock entry with neither name nor version": (
        {"Chart.yaml": YAML_DEPS, "Chart.lock": "dependencies:\n- repository: https://x.invalid\n"},
        f"{P} but a mychart/Chart.lock entry is missing its name or version (name '', version '')"),
    "Chart.yaml dependency without a lock entry": (
        {"Chart.yaml": YAML_DEPS, "Chart.lock": lock_of(("a", "1.2.3"))},
        f"{P} but Chart.yaml declares b 0.4.0 and mychart/Chart.lock has no entry for it"),
    "lock entry Chart.yaml does not declare": (
        {"Chart.yaml": yaml_of(("a", "1.2.3")), "Chart.lock": lock_of(("a", "1.2.3"), ("c", "9.9.9"))},
        f"{P} but mychart/Chart.lock lists c 9.9.9, which mychart/Chart.yaml does not declare"),
    "stale lock (Chart.yaml 2.0.0, lock and archive 1.2.3)": (
        {"Chart.yaml": yaml_of(("a", "2.0.0")), "Chart.lock": lock_of(("a", "1.2.3"))},
        f"{P} but Chart.yaml declares a 2.0.0 while mychart/Chart.lock has a 1.2.3: the lock is stale"),
    "stale lock on an aliased dependency": (
        {"Chart.yaml": yaml_of(("a", "2.0.0"), extra="    alias: z\n"), "Chart.lock": lock_of(("a", "1.2.3"))},
        f"{P} but Chart.yaml declares a 2.0.0 (alias z) while mychart/Chart.lock has a 1.2.3: the lock is stale"),
    "Chart.yaml declares a version range": (
        {"Chart.yaml": yaml_of(("a", "^1.2.0")), "Chart.lock": lock_of(("a", "1.2.3"))},
        f"{P} but mychart/Chart.yaml dependency a uses the version range '^1.2.0'. Version ranges are not supported in vendored mode"),
    "Chart.yaml dependency without a version": (
        {"Chart.yaml": "apiVersion: v2\nname: mychart\nversion: 1.0.0\ndependencies:\n  - name: a\n", "Chart.lock": lock_of(("a", "1.2.3"))},
        f"{P} but a mychart/Chart.yaml dependency is missing its name or version (name 'a', version '')"),
    "unparsable Chart.lock": (
        {"Chart.yaml": YAML_DEPS, "Chart.lock": "dependencies: [\n"},
        f"{P} but mychart/Chart.lock cannot be parsed by yq"),
    "unparsable Chart.yaml dependencies": (
        {"Chart.yaml": "apiVersion: v2\nname: mychart\nversion: 1.0.0\ndependencies:\n  - [1]\n", "Chart.lock": LOCK},
        f"{P} but the dependencies of mychart/Chart.yaml cannot be parsed by yq"),
    "Chart.yaml dependencies not a list": (
        {"Chart.yaml": "apiVersion: v2\nname: mychart\nversion: 1.0.0\ndependencies: nope\n", "Chart.lock": LOCK},
        f"{P} but the dependencies of mychart/Chart.yaml cannot be parsed: it is not a list"),
    "lock dependencies not a list": (
        {"Chart.yaml": YAML_DEPS, "Chart.lock": "dependencies: nope\n"},
        f"{P} but mychart/Chart.lock cannot be parsed: its dependencies are not a list"),
}
for label, (files, msg) in WRONG.items():
    rc, out, calls = run("true", files | ARCH)
    check(f"d. {label}: fails, named", rc == 1 and msg in out and "STEP-CONTINUED" not in out and calls == [])
    if rc == 1:
        print("      message:", next((l for l in out.splitlines() if l.startswith("::error::")), out))

# Declared dependencies with a lock that matches exactly still pass, with and without an alias.
rc, out, calls = run("true", {"Chart.yaml": yaml_of(*AB, extra="    alias: z\n"), "Chart.lock": lock_of(*AB)} | ARCH)
check("d. matching lock, aliased dependencies: passes", rc == 0 and calls == [])
rc, out, calls = run("true", {"Chart.yaml": NODEPS, "Chart.lock": "dependencies: []\ndigest: sha256:0\n"})
check("d. no dependencies declared, empty lock: passes (nothing to verify)", rc == 0 and calls == [])
rc, out, calls = run("true", {"Chart.yaml": NODEPS, "Chart.lock": lock_of(("a", "1.2.3"))} | ARCH)
check("d. no dependencies declared, lock lists one: fails, not declared",
      rc == 1 and "Chart.lock lists a 1.2.3, which mychart/Chart.yaml does not declare" in out)

# CONTROL: the previous detection statement (the true branch of release-oci 3.2.0 to 3.4.0), pasted as it was.
OLD_TRUE = """if [ "${VENDORED_DEPENDENCIES}" = true ]; then
  if [ -f "${d}/Chart.lock" ]; then
    # Read first, so a lock yq cannot parse fails the step (set -e) instead of reading as "no
    # dependencies": a process substitution would hide that exit status.
    deps="$(yq -r '.dependencies[]? | .name + "-" + .version' "${d}/Chart.lock")"
    while IFS= read -r dep; do
      [ -n "${dep}" ] || continue
      if [ ! -f "${d}/charts/${dep}.tgz" ]; then
        echo "::error::${d}: vendored_dependencies is true but ${d}/charts/${dep}.tgz is missing (Chart.lock lists ${dep}). Vendor the archive; nothing is downloaded and an incomplete chart is not packaged."
        exit 1
      fi
    done <<< "${deps}"
  elif grep -q '^dependencies:' "${d}/Chart.yaml"; then
    echo "::error::${d}: vendored_dependencies is true and Chart.yaml declares dependencies, but ${d}/Chart.lock is missing, so the archives it needs cannot be named. Commit Chart.lock with the vendored archives."
    exit 1
  fi
fi"""
CONTROL = [
    "lock without a dependencies key", "lock with an empty dependencies list",
    "Chart.yaml dependency without a lock entry", "lock entry Chart.yaml does not declare",
    "stale lock (Chart.yaml 2.0.0, lock and archive 1.2.3)", "stale lock on an aliased dependency",
    "Chart.yaml declares a version range",
]
for label in CONTROL:
    files, _ = WRONG[label]
    rc, out, calls = run("true", files | ARCH, stmt=OLD_TRUE)
    check(f"control (old statement) on {label}: PASSES, the false pass the fix removes",
          rc == 0 and "STEP-CONTINUED" in out and "::error::" not in out)
for label in ["lock entry without a version", "lock entry without a name", "lock entry with neither name nor version",
              "Chart.yaml dependency without a version"]:
    files, _ = WRONG[label]
    rc, out, calls = run("true", files | ARCH, stmt=OLD_TRUE)
    print(f"      control (old statement) on {label}: rc={rc} passes={rc == 0}")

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
    r = subprocess.run(["bash", "--noprofile", "--norc", "-c", f"set -euo pipefail\nwork=\"$PWD\"; name=mychart; d=mychart\n{PRELUDE}{STATEMENT}"], cwd=w,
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
                        f"set -euo pipefail\nwork=\"$PWD\"; name=mychart\n{PRELUDE}{statement}\necho STEP-CONTINUED"], cwd=w,
                       capture_output=True, text=True, env={"PATH": bin_ + ":" + os.environ["PATH"],
                       "VENDORED_DEPENDENCIES": vendored, "HELM_LOG": log,
                       "HELM_BUILD_RC": str(build_rc), "HELM_UPDATE_RC": str(update_rc)})
    calls = [c.replace(w, "<w>") for c in open(log).read().splitlines()]
    return r.returncode, (r.stdout + r.stderr).replace(w, "<w>"), calls


# Mutant: the false path with its dependency build removed. If the comparison could not tell this from the old
# statement, the identity arms below would prove nothing.
MUTANT = STATEMENT.replace('bound_s "$DEP_TIMEOUT_S" helm dependency build "$work/$name" >/dev/null 2>&1 \\\n    || ', "")
assert MUTANT != STATEMENT, "the mutant must differ from the statement"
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
NEW_BRANCH = """elif grep -q '^dependencies:' "$work/$name/Chart.yaml"; then
  drc=0
  bound_s "$DEP_TIMEOUT_S" helm dependency build "$work/$name" >/dev/null 2>&1 \\
    || bound_s "$DEP_TIMEOUT_S" helm dependency update "$work/$name" >/dev/null 2>&1 || drc=$?
  if [ "$drc" = 124 ] || [ "$drc" = 137 ]; then
    echo "::warning::${name}: helm dependency build/update got no answer within ${DEP_TIMEOUT_S}s (the limit of each of the two calls)"
  elif [ "$drc" != 0 ]; then
    echo "::warning::${name}: helm dependency build/update failed"
  fi
fi"""
check("the false branch is the text of NEW_BRANCH, character for character", STATEMENT.endswith(NEW_BRANCH))
check("the step defines the limit (default 120 s) and bound_s before this statement",
      'DEP_TIMEOUT_S="${CHART_IMAGES_DEPENDENCY_TIMEOUT_S:-120}"' in TEXT
      and re.search(r"^\s+bound_s\(\) \{ local secs", TEXT, re.M) is not None)
# c. false, a registry that does not answer: the last call ends 124 (timeout's TERM) or 137 (its KILL).
NOANS = "::warning::mychart: helm dependency build/update got no answer within 120s (the limit of each of the two calls)"
FAILED = "::warning::mychart: helm dependency build/update failed"
for rc_no in (124, 137):
    rc, out, calls = run("false", {"Chart.yaml": YAML_DEPS}, build_rc=rc_no, update_rc=rc_no)
    check(f"c. false, no answer (both calls end {rc_no}): the new warning, not the old one, and the step goes on",
          rc == 0 and "STEP-CONTINUED" in out and NOANS in out and FAILED not in out
          and [c.split()[1] for c in calls] == ["build", "update"])
rc, out, calls = run("false", {"Chart.yaml": YAML_DEPS}, build_rc=124, update_rc=0)
check("c. false, build gets no answer, update answers: no warning at all",
      rc == 0 and "::warning::" not in out and [c.split()[1] for c in calls] == ["build", "update"])
rc, out, calls = run("false", {"Chart.yaml": YAML_DEPS}, build_rc=1, update_rc=124)
check("c. false, build fails, update gets no answer: the new warning (the last call decides)",
      rc == 0 and NOANS in out and FAILED not in out)
rc, out, calls = run("false", {"Chart.yaml": YAML_DEPS}, build_rc=124, update_rc=1)
check("c. false, build gets no answer, update fails: the old warning (the last call decides)",
      rc == 0 and FAILED in out and NOANS not in out)
# CONTROL: the statement from before the time limit, pasted above, reads a 124 as an ordinary failure.
rc, out, calls = run_with(PRE_CHANGE, "false", 124, 124)[0:3]
check("c. control: the statement before the time limit prints the old warning for a call that got no answer",
      rc == 0 and FAILED in out and NOANS not in out)

# CONTROLS on the comparison itself: a wrong text, or one more helm call, must turn the identity arm red.
WRONG_TEXT = STATEMENT.replace("helm dependency build/update failed", "helm dependency build/update FAILED")
EXTRA_CALL = STATEMENT.replace('|| drc=$?\n', '|| drc=$?\n  helm dependency list "$work/$name" >/dev/null 2>&1\n')
for label, mut in [("a changed warning text", WRONG_TEXT), ("one extra helm call", EXTRA_CALL)]:
    check(f"control: {label} is not the statement (mutant differs)", mut != STATEMENT)
    old = run_with(PRE_CHANGE, "false", 1, 1)
    check(f"control: {label} no longer matches the old behaviour with an answering registry",
          run_with(mut, "false", 1, 1) != old)
    check(f"control: {label} no longer matches NEW_BRANCH", not mut.endswith(NEW_BRANCH))

check("helm dependency is run nowhere else in the true branch",
      "helm" not in "\n".join(l for l in STATEMENT.split("elif grep", 1)[0].splitlines()
                              if "echo " not in l and not l.lstrip().startswith("#")).replace("helm package", ""))

arms_guard(ARMS_RUN)
if bad:
    sys.exit(f"{len(bad)} failed: {bad}")
print("all passed")
