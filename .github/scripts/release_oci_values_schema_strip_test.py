#!/usr/bin/env python3
"""release-oci.yaml: the `values_schema_strip` input.

Both statements of the packaging step (the refusal that runs before any chart is touched, and the strip inside the
per-chart loop) are cut out of the workflow between their BEGIN/END markers and run as written, in a throwaway
directory, followed by a real `helm package`. Arms:

  A. input `description`      -> the values.schema.json member INSIDE THE .tgz carries no schema `description`, still
                                 parses, keeps a property that is NAMED description (and `required` still resolves),
                                 keeps instance data under `default`, and the log line names the key and both sizes.
  B. input unset (control)    -> the member is byte-identical to the source and carries every description.
                                 A and B must differ, or the arm proves nothing.
  C. input unset, or only blanks/commas -> the package CONTENTS equal the package built without the statement.
                                 Compared with chart-version-guard's guard.sh (the same exclusion set, and its refusal
                                 of a comparison the exclusion would leave empty), against a local registry: never by
                                 .tgz bytes. Control: the SAME chart with the strip applied is reported DIFFERENT (11),
                                 so a guard that answered "identical" to everything would fail here.
  D. input set, a chart ships compositiondefinition*.yaml (own directory, parent directory, the -<chart> glob form)
                              -> exit 1, the error names the chart AND the file. Control: the same fixture with the
                                 input UNSET passes and packages. A clean chart beside a blueprint is left untouched.

Needs: bash, python3, helm, yq, curl, and TEST_REGISTRY (a registry:2 on localhost, as guard_test.sh).
Run from the repository root: TEST_REGISTRY=localhost:5000 python3 -I .github/scripts/release_oci_values_schema_strip_test.py .
"""
import json, os, re, shutil, subprocess, sys, tarfile, tempfile

ROOT = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else ".")
TEXT = open(os.path.join(ROOT, ".github", "workflows", "release-oci.yaml")).read()
FIX = os.path.join(ROOT, ".github", "scripts", "testdata", "release-oci-values-schema-strip")
STRIP_PY = os.path.join(ROOT, ".github", "actions", "values-schema-strip", "values_schema_strip.py")
GUARD = os.path.join(ROOT, ".github", "actions", "chart-version-guard", "guard.sh")
REG = os.environ.get("TEST_REGISTRY", "")
bad = []
ARMS_RUN = 0
EXPECTED_ARMS = 41


def arms_guard(ran):
    """Print the count on every outcome; a mismatch is a broken instrument (exit 2), never a finding."""
    print("arms: %d of %d" % (ran, EXPECTED_ARMS))
    if ran != EXPECTED_ARMS:
        print("UNREADABLE SUITE: it ran %d arms but declares %d. An arm was skipped or added: a pass or a failure "
              "says nothing about the arms that did not run. Restore the arm, or change EXPECTED_ARMS on purpose."
              % (ran, EXPECTED_ARMS))
        sys.exit(2)


def check(label, ok):
    global ARMS_RUN
    ARMS_RUN += 1
    print(f"{'ok  ' if ok else 'FAIL'} {label}")
    if not ok:
        bad.append(label)


def block(name):
    """The lines between `# BEGIN <name>` and `# END <name>`, with the step's own 10-space indent removed, which is
    exactly what bash is handed."""
    lines = TEXT.split("\n")
    b = next((i for i, l in enumerate(lines) if l.strip().startswith("# BEGIN " + name + " (")), None)
    e = next((i for i, l in enumerate(lines) if l.strip() == "# END " + name), None)
    if b is None or e is None or e < b:
        sys.exit("block not found: " + name)
    return "\n".join(l[10:] if l.startswith(" " * 10) else l for l in lines[b:e + 1])


STRIP, REFUSAL = block("values_schema_strip"), block("values_schema_strip refusal")


def sh(script, env=None, cwd=None):
    e = {"PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", "/"), "LC_ALL": "C"}
    e.update(env or {})
    p = subprocess.run(["bash", "-c", script], env=e, cwd=cwd, capture_output=True, text=True)
    return p.returncode, p.stdout + p.stderr


def run_strip(chart_dir, keys):
    env = {"VALUES_SCHEMA_STRIP": keys} if keys is not None else {}
    # `${VALUES_SCHEMA_STRIP}` is referenced under set -u exactly as the step references it: the workflow always
    # exports the variable (empty when the input is unset), so the harness does too.
    env.setdefault("VALUES_SCHEMA_STRIP", "")
    # The workflow takes this from the pinned values-schema-strip action's `path` output; the harness points it at the
    # script in this checkout, which is the file that commit holds.
    env["VALUES_SCHEMA_STRIP_PY"] = STRIP_PY
    return sh('set -euo pipefail\nd=%s\n%s' % (shq(chart_dir), STRIP), env)


def run_refusal(chart_dirs, keys):
    arr = " ".join(shq(c) for c in chart_dirs)
    return sh('set -euo pipefail\ncharts=(%s)\n%s' % (arr, REFUSAL), {"VALUES_SCHEMA_STRIP": keys})


def shq(s):
    return "'" + s.replace("'", "'\\''") + "'"


def copy_chart(src, dst):
    shutil.copytree(src, dst)
    p = os.path.join(dst, "Chart.yaml")
    t = open(p).read().replace("CHART_VERSION", "0.0.0-stripfixture")
    open(p, "w").write(t)
    return dst


def package(chart_dir, out):
    rc, o = sh("helm package %s -d %s" % (shq(chart_dir), shq(out)))
    return rc, o.strip().split(": ")[-1] if rc == 0 else o


def member(tgz, name):
    with tarfile.open(tgz) as t:
        return t.extractfile(name).read()


def schema_keywords(node, key, is_names=False, found=None):
    """Occurrences of `key` as a SCHEMA KEYWORD (not a property name, not instance data)."""
    found = [] if found is None else found
    if isinstance(node, list):
        for x in node:
            schema_keywords(x, key, False, found)
    elif isinstance(node, dict):
        for k, v in node.items():
            if not is_names and k == key:
                found.append(v)
            if not is_names and k in ("default", "const", "enum", "examples"):
                continue
            schema_keywords(v, key, (not is_names) and k in ("properties", "patternProperties", "$defs", "definitions", "dependentSchemas"), found)
    return found


work = tempfile.mkdtemp(prefix="vss-")
SRC = os.path.join(FIX, "chart", "values.schema.json")
SRC_BYTES = open(SRC, "rb").read()
SRC_JSON = json.loads(SRC_BYTES)
N_DESC = len(schema_keywords(SRC_JSON, "description"))
check("fixture: the source schema carries description at several depths (control: the counter finds %d)" % N_DESC,
      N_DESC >= 8)
check("the workflow declares the input, default empty, not required",
      re.search(r"values_schema_strip:\n(?:\s+.*\n)*?\s+required: false\n\s+type: string\n\s+default: ''", TEXT) is not None)
check("the step reads the input into VALUES_SCHEMA_STRIP",
      "VALUES_SCHEMA_STRIP: ${{ inputs.values_schema_strip }}" in TEXT)
check("the workflow pins the values-schema-strip action by 40-hex commit, with a `# main <date>` comment, as its sibling actions are",
      re.search(r"^\s+id: strip\n\s+uses: krateo-platformops/\.github/\.github/actions/values-schema-strip@[0-9a-f]{40} # main 20\d\d-\d\d-\d\d$", TEXT, re.M) is not None)
check("the step receives the action's path output, and the strip statement runs that file and carries no inline python",
      "VALUES_SCHEMA_STRIP_PY: ${{ steps.strip.outputs.path }}" in TEXT
      and 'python3 -I "${VALUES_SCHEMA_STRIP_PY}" "${d}/values.schema.json" "${VALUES_SCHEMA_STRIP}"' in STRIP
      and "python3 -I -c" not in STRIP and "json.dumps" not in STRIP)
check("both statements carry BEGIN/END markers",
      "# END values_schema_strip" in TEXT and "# END values_schema_strip refusal" in TEXT)

# ---- Arm A: the strip works ----------------------------------------------------------------------------------------
a = copy_chart(os.path.join(FIX, "chart"), os.path.join(work, "a"))
rc, log_a = run_strip(a, "description")
check("A: the strip statement exits 0", rc == 0)
rc, tgz_a = package(a, os.path.join(work, "a-dist"))
check("A: helm package succeeds on the stripped chart", rc == 0)
mem_a = member(tgz_a, "values-schema-strip-fixture/values.schema.json") if rc == 0 else b"{}"
try:
    parsed_a = json.loads(mem_a)
    parses = True
except ValueError:
    parsed_a, parses = {}, False
check("A: the member inside the .tgz still parses as JSON", parses)
check("A: the member inside the .tgz has NO schema description (was %d)" % N_DESC,
      parses and schema_keywords(parsed_a, "description") == [])
check("A: a property NAMED description survives, and `required` still resolves",
      parsed_a.get("properties", {}).get("description") == {"type": "string"}
      and "description" in parsed_a.get("required", []))
check("A: instance data under `default` survives",
      parsed_a.get("properties", {}).get("nested", {}).get("properties", {}).get("choice", {}).get("default")
      == {"description": "instance data, not a schema keyword"})
check("A: everything else is unchanged (the stripped source equals the member, key order included)",
      parses and list(parsed_a.keys()) == [k for k in SRC_JSON.keys() if k != "description"])
check("A: the log names the key, the chart file and the before/after sizes",
      re.search(r"values_schema_strip: .*values\.schema\.json removed %d occurrence\(s\) of \[description\]: %d -> \d+ bytes"
                % (N_DESC, len(SRC_BYTES)), log_a) is not None)
check("A: two keys, with blanks, are both removed (title and description)",
      (lambda r: r[0] == 0 and schema_keywords(json.load(open(os.path.join(work, "a2", "values.schema.json"))), "title") == []
       and schema_keywords(json.load(open(os.path.join(work, "a2", "values.schema.json"))), "description") == [])(
          (copy_chart(os.path.join(FIX, "chart"), os.path.join(work, "a2")), run_strip(os.path.join(work, "a2"), " title , description "))[1]))
bad_json = copy_chart(os.path.join(FIX, "chart"), os.path.join(work, "a3"))
open(os.path.join(bad_json, "values.schema.json"), "w").write('{"description": ')
before_bad = open(os.path.join(bad_json, "values.schema.json")).read()
rc, o = run_strip(bad_json, "description")
check("A: an unreadable schema fails the run, naming the file, and is left as it was",
      rc != 0 and "values.schema.json as JSON" in o and open(os.path.join(bad_json, "values.schema.json")).read() == before_bad)
nosch = copy_chart(os.path.join(FIX, "chart"), os.path.join(work, "a4"))
os.remove(os.path.join(nosch, "values.schema.json"))
rc, o = run_strip(nosch, "description")
check("A: a chart without values.schema.json is skipped silently (exit 0, no output, no file created)",
      rc == 0 and o == "" and not os.path.exists(os.path.join(nosch, "values.schema.json")))

# ---- Arm B: the control, input unset -------------------------------------------------------------------------------
b = copy_chart(os.path.join(FIX, "chart"), os.path.join(work, "b"))
rc, log_b = run_strip(b, None)
check("B: the unset statement exits 0 and prints nothing", rc == 0 and log_b == "")
rc, tgz_b = package(b, os.path.join(work, "b-dist"))
mem_b = member(tgz_b, "values-schema-strip-fixture/values.schema.json") if rc == 0 else b""
check("B: the member inside the .tgz is byte-identical to the source", mem_b == SRC_BYTES)
check("B: the member still carries every description (%d)" % N_DESC,
      len(schema_keywords(json.loads(mem_b or b"{}"), "description")) == N_DESC)
check("A and B differ (otherwise neither proves anything)", mem_a != mem_b)

# ---- Arm C: unset changes no package contents (guard.sh, registry) -------------------------------------------------
def void(why):
    """Arm C could not be asked. That is a missing instrument, never a failing subject: exit 2, distinct from FAIL (1)."""
    print("VOID: registry unavailable, arm C did not run (%s). This is a broken instrument, not a pass and not a finding. "
          "Arms before C: %d ran, %d failed." % (why, ARMS_RUN, len(bad)))
    sys.exit(2)


if not REG:
    void("TEST_REGISTRY is not set")
_probe = subprocess.run(["curl", "-sS", "-o", "/dev/null", "-w", "%{http_code}", "--max-time", "10", "http://%s/v2/" % REG],
                        capture_output=True, text=True)
if _probe.stdout != "200":
    void("GET http://%s/v2/ answered '%s' %s" % (REG, _probe.stdout, _probe.stderr.strip()))


def guard(tgz, repo):
    p = subprocess.run(["bash", GUARD, tgz, "oci://%s/%s" % (REG, repo)], capture_output=True, text=True,
                       env={"PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", "/")})
    return p.returncode, p.stdout + p.stderr


run = "vss-%d" % os.getpid()
base = copy_chart(os.path.join(FIX, "chart"), os.path.join(work, "c-base"))     # the statement never runs: "before"
rc, tgz_base = package(base, os.path.join(work, "c-base-dist"))
push = subprocess.run(["helm", "push", tgz_base, "oci://%s/%s" % (REG, run)], capture_output=True, text=True)
if push.returncode != 0:
    # The registry answered the probe, so a refused push is the SETUP failing, not the subject: say so and stop.
    void("helm push of the baseline refused: %s" % (push.stdout + push.stderr).strip()[:400])
check("C: the baseline package (no statement at all) is pushed to the registry", push.returncode == 0)
rc0, o0 = guard(tgz_base, run)
check("C: control, the guard on the very package that was pushed says identical (10)", rc0 == 10)
for label, keys in (("unset", None), ("empty string", ""), ("blanks and commas", " , ,")):
    c = copy_chart(os.path.join(FIX, "chart"), os.path.join(work, "c-" + label.split()[0]))
    rc_s, o_s = run_strip(c, keys)
    rc_p, tgz_c = package(c, os.path.join(work, "c-%s-dist" % label.split()[0]))
    rc_g, o_g = guard(tgz_c, run)
    check("C: %s -> the statement is silent and the package CONTENTS equal the baseline's (guard.sh exit 10)" % label,
          rc_s == 0 and o_s == "" and rc_g == 10)
cs = copy_chart(os.path.join(FIX, "chart"), os.path.join(work, "c-strip"))
run_strip(cs, "description")
rc_p, tgz_cs = package(cs, os.path.join(work, "c-strip-dist"))
rc_g, o_g = guard(tgz_cs, run)
check("C: control, the SAME chart with the strip applied is DIFFERENT (guard.sh exit 11)", rc_g == 11)

# ---- Arm D: the refusal ----------------------------------------------------------------------------------------------
def blueprint(name, cd_place, cd_name):
    root = os.path.join(work, name)
    chart = copy_chart(os.path.join(FIX, "blueprint", "chart"), os.path.join(root, "chart"))
    cd_src = os.path.join(FIX, "blueprint", "compositiondefinition.yaml")
    shutil.copy(cd_src, os.path.join(chart if cd_place == "own" else root, cd_name))
    return root, chart


for place, fname in (("own", "compositiondefinition.yaml"), ("parent", "compositiondefinition.yaml"),
                     ("own", "compositiondefinition-strip-blueprint-fixture.yaml")):
    root, chart = blueprint("d-%s-%s" % (place, fname[:30]), place, fname)
    where = os.path.join(chart if place == "own" else root, fname)
    before = open(os.path.join(chart, "values.schema.json"), "rb").read()
    rc, o = run_refusal([chart], "description")
    check("D: %s dir, %s -> exit 1" % (place, fname), rc == 1)
    check("D: ... the error names the chart (strip-blueprint-fixture) and the file (%s)" % where.replace(work, "<work>"),
          "strip-blueprint-fixture" in o and where in o and "::error::values_schema_strip is set" in o)
    check("D: ... and nothing was touched (the refusal runs before any strip)",
          open(os.path.join(chart, "values.schema.json"), "rb").read() == before)
    rc2, o2 = run_refusal([chart], "")
    rc3, _ = package(chart, os.path.join(work, "d-ok-%s-%s" % (place, fname[:20])))
    check("D control: %s dir, %s, input UNSET -> the refusal is silent (0) and the chart packages" % (place, fname),
          rc2 == 0 and o2 == "" and rc3 == 0)

root, chart = blueprint("d-mixed", "own", "compositiondefinition.yaml")
clean = copy_chart(os.path.join(FIX, "chart"), os.path.join(root, "clean"))
rc, o = run_refusal([clean, chart], "description")
check("D: a clean chart beside a blueprint -> still refused, naming only the blueprint",
      rc == 1 and "strip-blueprint-fixture" in o and "values-schema-strip-fixture" not in o)
rc, o = run_refusal([clean], "description")
check("D control: the clean chart alone passes the refusal", rc == 0 and o == "")

shutil.rmtree(work, ignore_errors=True)
arms_guard(ARMS_RUN)
if bad:
    print("\nFAILED:\n  " + "\n  ".join(bad))
    sys.exit(1)
print("all arms passed")
