#!/usr/bin/env python3
"""chart-images.yaml: the cannot-render notice and the zero-document warning, run as written.

    python3 -I .github/scripts/chart_images_test.py [repo-root]     (needs helm, yq and bash on PATH)

ONE arm is not hermetic and not local: "two worlds each render against their OWN cluster" downloads kind and
creates two throwaway clusters, so it needs the network and a Linux container runtime, and it FAILS anywhere
else (a stock macOS cannot execute kind-linux-amd64). It is not skipped there, deliberately: a skipped arm
makes the suite unreadable, which is what arms_guard exists to prevent. The other three world arms -- the
negative control, the untouched-offline-path control and the setup-fails-differently arm -- need neither.
A stock macOS also has BSD sed, which the lifted step dies on early; `PATH=<dir with sed -> gsed>` runs the
suite properly there, and without it roughly twenty arms fail for that one reason and nothing else.

The step "Verify chart-referenced images exist" is lifted out of the workflow and executed, unmodified, once per
fixture chart in .github/scripts/testdata/chart-images/ (chart_root = that one directory's parent copy, no
registry or network: the fixtures reference no image, so the image loop never runs). Nothing is re-implemented
here, so the test cannot drift from the workflow.

  required-refuses   ::error:: did not render, then the remedy ::notice:: (names ci/*-values.yaml and .helmignore);
                     the gate fails
  required-with-ci   the same chart with ci/render-values.yaml: renders, no error/notice/warning, and at least one
                     object (counted here with helm + yq, independently of the workflow); the gate passes
  zero-documents     renders nothing by default: the ::warning:: carries the ci/*-values.yaml advice AND the
                     .helmignore sentence; the gate still passes (advisory)
  one-object         renders exactly one object: no warning (the boundary is zero, not one); the gate passes
  library-skipped    required-refuses plus one line, `type: library`: skipped with the reason in the output and
                     counted apart from verified charts; the gate passes. Beside required-refuses the gate still fails.
  lookup-required    reads a cluster-scoped object with `lookup` and calls `fail` without it, so NO values file can
                     make it render: it ships ci/crds/*.yaml plus TWO ci/<world>-objects.yaml. Stripped of those it
                     must fail and be offered the objects remedy; with them, both worlds render on their own
                     clusters and the UNION of their images is probed, with a planted per-world isolation control.

These fixtures are the only coverage the notice and the warning have: a healthy repository never reaches the
first. Each fixture directory says so.
"""
import glob, json, os, re, shutil, subprocess, sys, tarfile, tempfile
import yaml

ROOT = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else ".")
WF = os.path.join(ROOT, ".github", "workflows", "chart-images.yaml")
FIX = os.path.join(ROOT, ".github", "scripts", "testdata", "chart-images")
STEP = "Verify chart-referenced images exist"
HELMIGNORE = "A .helmignore listing ci/ and .helmignore keeps those files out of the published package"
bad = []
ARMS_RUN = 0

# The number of arms this suite runs. A suite that silently stops running an arm looks exactly like a suite that
# passed, so the count is declared here and compared with the number actually executed (arms_guard, at the end).
# Adding or removing an arm means changing this number in the same commit, on purpose. Idea: oasgen-provider.
EXPECTED_ARMS = 71


def arms_guard(ran):
    """Print the count on every outcome; a mismatch is a broken instrument (exit 2, like VOID), never a finding."""
    print("arms: %d of %d" % (ran, EXPECTED_ARMS))
    if ran != EXPECTED_ARMS:
        print("UNREADABLE SUITE: it ran %d arms but declares %d. An arm was skipped or added, so a pass or a failure "
              "here says nothing about the arms that did not run. This is a broken instrument, not a failed check: "
              "do not edit the subject code to clear it; restore the arm, or change EXPECTED_ARMS if the arm list "
              "was changed on purpose." % (ran, EXPECTED_ARMS))
        sys.exit(2)


steps = yaml.safe_load(open(WF))["jobs"]["chart-images"]["steps"]
run = [s["run"] for s in steps if s.get("name") == STEP]
if len(run) != 1:
    print(f"VOID: expected one step named {STEP!r} in chart-images.yaml, found {len(run)}")
    sys.exit(2)
# `ref`: an optional string input, empty by default (the caller's own commit), and the one checkout reads it.
_wf = yaml.safe_load(open(WF))
_ref = _wf[True]["workflow_call"]["inputs"].get("ref", {})
_co = [s for s in steps if str(s.get("uses", "")).startswith("actions/checkout@")]
if _ref.get("type") != "string" or _ref.get("default") != "" or len(_co) != 1 \
        or _co[0].get("with", {}).get("ref") != "${{ inputs.ref }}":
    print("FAIL ref input: want a string input defaulting to empty, read by the one checkout")
    sys.exit(1)
print("ok   ref input: string, default empty, read by the one checkout")
ARMS_RUN += 1
tmp = tempfile.mkdtemp()
script = os.path.join(tmp, "step.sh")
open(script, "w").write(run[0])


def gate(name, slot="", **extra):
    """Run the workflow's step over one fixture; return (exit code, output). `extra` overrides step env.

    `slot` suffixes the throwaway chart_root, so the same fixture can be run twice in one suite (a
    control/subject pair over one chart) without copytree colliding on a directory that already exists.
    """
    root = os.path.join(tmp, "root-" + name + slot)
    shutil.copytree(os.path.join(FIX, name), os.path.join(root, name))
    env = dict(os.environ, CHART_VERSION_IN="1.2.3", APP_VERSION_IN="4.5.6", VENDORED_DEPENDENCIES="false", CHART_ROOT=root,
               GH_TOKEN="unused", GITHUB_REPOSITORY="example/example", GITHUB_REF="refs/heads/test", **extra)
    p = subprocess.run(["bash", script], env=env, capture_output=True, text=True)
    return p.returncode, p.stdout + p.stderr


def objects(name):
    """Independent count: helm template of a stamped copy (the fixtures carry the real placeholders), then yq."""
    d = os.path.join(tmp, "count-" + name)
    shutil.copytree(os.path.join(FIX, name), d)
    cy = os.path.join(d, "Chart.yaml")
    t = open(cy).read().replace("CHART_VERSION", "1.2.3").replace("APP_VERSION", "4.5.6")
    open(cy, "w").write(t)
    vals = [a for f in sorted(os.listdir(os.path.join(d, "ci"))) if f.endswith("-values.yaml")
            for a in ("-f", os.path.join(d, "ci", f))] if os.path.isdir(os.path.join(d, "ci")) else []
    r = subprocess.run(["helm", "template", "x", d, *vals], capture_output=True, text=True)
    if r.returncode != 0:
        return None
    y = subprocess.run(["yq", "eval-all", '[select(tag == "!!map" and has("kind"))] | length'],
                       input=r.stdout, capture_output=True, text=True)
    return int(y.stdout.strip().splitlines()[-1])


def expect(case, cond, out):
    global ARMS_RUN
    ARMS_RUN += 1
    if not cond:
        bad.append(case)
        print(f"FAIL {case}\n" + re.sub(r"(?m)^", "    ", out))
    else:
        print(f"ok   {case}")


def has(out, *needles):
    return all(n in out for n in needles)


def chart_msgs(out):
    """The annotations that are ABOUT A CHART: drop the one job-level line about the runner's tooling.

    `::warning::timeout is not on PATH` is emitted once per run, before any chart is looked at, and says only
    that the render bound is not in force on this machine. It is not a statement about any chart, so an arm
    asserting that a healthy chart produced no annotation must be neither satisfied nor broken by it. Without
    this the two "no error, notice or warning" arms below pass or fail according to whether coreutils is
    complete on the machine, which is not what they are measuring.
    """
    return "\n".join(l for l in out.splitlines() if not l.startswith("::warning::timeout is not on PATH"))


rc, out = gate("required-refuses")
rc_app, out_app = rc, out  # kept: the library arms below compare against this very run
expect("required-refuses: gate fails", rc != 0, out)
expect("required-refuses: ::error:: names the chart and the required message",
       has(out, "::error::required-refuses did not render", "x is required"), out)
# BOTH remedies, not one. A chart that reads cluster objects with `lookup` cannot be fixed by any values
# file, and until this arm required the second sentence the gate answered exactly that failure with
# exactly the wrong advice (measured on krateo-selfservice-blueprint run 49257231617).
expect("required-refuses: remedy ::notice:: names ci/*-values.yaml, ci/<world>-objects.yaml and .helmignore",
       has(out, "::notice::required-refuses: a chart that needs values to render can ship",
           "ci/*-values.yaml",
           "reads CLUSTER OBJECTS with lookup", "ci/crds/*.yaml", "ci/<world>-objects.yaml",
           "A .helmignore listing ci/ and .helmignore keeps those files out of the published package."), out)
expect("required-refuses: no zero-document warning on a chart that did not render", "was not inspected" not in out, out)

rc, out = gate("required-with-ci")
n = objects("required-with-ci")
expect("required-with-ci: gate passes", rc == 0, out)
expect("required-with-ci: used the ci values file", "rendering with 1 ci values file(s)" in out, out)
expect("required-with-ci: no error, notice or warning",
       not any(m in chart_msgs(out) for m in ("::error::", "::notice::", "::warning::")), out)
expect("required-with-ci: renders at least one object (helm + yq)", n is not None and n >= 1, f"objects={n}\n{out}")

rc, out = gate("zero-documents")
n = objects("zero-documents")
expect("zero-documents: gate passes (advisory)", rc == 0, out)
expect("zero-documents: control, helm renders it with zero objects", n == 0, f"objects={n}")
expect("zero-documents: ::warning:: carries the ci values advice and the .helmignore sentence",
       has(out, "::warning::zero-documents was not inspected", "A ci/*-values.yaml in",
           HELMIGNORE + ", so adding them costs no chart version bump."), out)
expect("zero-documents: no ::error::", "::error::" not in out, out)

rc, out = gate("one-object")
rc_one, out_one = rc, out
n = objects("one-object")
expect("one-object: gate passes", rc == 0, out)
expect("one-object: control, helm renders exactly one object", n == 1, f"objects={n}")
expect("one-object: no warning, error or notice (boundary is zero, not one)",
       not any(m in chart_msgs(out) for m in ("::error::", "::notice::", "::warning::")), out)

# Library charts: the mutation pair. required-refuses (application, cannot render) is refused above; the same
# chart plus `type: library` is skipped, visibly. A suite with only the second arm would pass a gate that skips
# everything, so the first is asserted again here against the run above.
rc, out = gate("library-skipped")
lib = os.path.join(tmp, "count-lib")
shutil.copytree(os.path.join(FIX, "library-skipped"), lib)
cy = os.path.join(lib, "Chart.yaml")
stamped = open(cy).read().replace("CHART_VERSION", "1.2.3").replace("APP_VERSION", "4.5.6")
open(cy, "w").write(stamped)
r = subprocess.run(["helm", "template", "x", lib], capture_output=True, text=True)
expect("library: control, helm itself refuses the library fixture (type: library is the cause)",
       r.returncode != 0 and "library charts are not installable" in r.stderr, r.stdout + r.stderr)
expect("library: mutation, the same chart without the type line is refused by the gate",
       rc_app != 0 and "::error::required-refuses did not render" in out_app, out_app)
expect("library: gate passes (a library chart is skipped, not refused)", rc == 0, out)
expect("library: the skip names the chart and the reason",
       "::notice::library-skipped: skipped: library chart (not installable by design), ships no images" in out, out)
expect("library: no cannot-render error and no ci-values remedy for it",
       "did not render" not in out and "::error::" not in out and "ci/*-values.yaml" not in out, out)
expect("library: counted apart from verified charts, never reported as a clean pass",
       has(out, "not inspected: 1 library chart(s), skipped", "library-skipped",
           "OK: every chart-referenced image exists (1 library chart(s) skipped, not verified: library-skipped)"), out)

# A library chart beside an application chart that cannot render: the application chart still fails the gate.
mixed = os.path.join(tmp, "root-mixed")
for n in ("library-skipped", "required-refuses"):
    shutil.copytree(os.path.join(FIX, n), os.path.join(mixed, n))
env = dict(os.environ, CHART_VERSION_IN="1.2.3", APP_VERSION_IN="4.5.6", VENDORED_DEPENDENCIES="false", CHART_ROOT=mixed,
           GH_TOKEN="unused", GITHUB_REPOSITORY="example/example", GITHUB_REF="refs/heads/test")
p = subprocess.run(["bash", script], env=env, capture_output=True, text=True)
expect("library: beside a non-rendering application chart the gate still fails, naming only that chart",
       p.returncode != 0 and "1 chart(s) did not render, so their images were NOT checked: required-refuses" in p.stdout + p.stderr,
       p.stdout + p.stderr)

# The application chart that renders normally is verified exactly as before (one-object, above): no skip line.
rc, out = rc_one, out_one
expect("one-object: a rendering application chart is verified, never skipped or marked not inspected",
       rc == 0 and "skipped" not in out and "not inspected" not in out and "OK: every chart-referenced image exists" in out
       and "library" not in out, out)


# --- API versions the chart asks about (--api-versions) ---------------------------------------------------
# helm template advertises only its built-in API list, so an image behind `.Capabilities.APIVersions.Has "..."`
# renders as absent and the gate never sees it. The gate reads the names from the chart and declares them. A
# `docker` shim on PATH answers "present" and records the reference, so what the gate SAW is observable with no
# registry and no 60-minute wait for a missing one.
shim = os.path.join(tmp, "shim")
os.makedirs(shim)
open(os.path.join(shim, "docker"), "w").write('#!/bin/bash\n[ "$1 $2" = "manifest inspect" ] && exit 0\nexit 1\n')
os.chmod(os.path.join(shim, "docker"), 0o755)


def gate_in(root, shims=None, outputs=None):
    env = dict(os.environ, CHART_VERSION_IN="1.2.3", APP_VERSION_IN="4.5.6", VENDORED_DEPENDENCIES="false", CHART_ROOT=root,
               GH_TOKEN="unused", GITHUB_REPOSITORY="example/example", GITHUB_REF="refs/heads/test",
               PATH=(shims or shim) + os.pathsep + os.environ["PATH"])
    # The step only writes its outputs when GITHUB_OUTPUT is set, so an arm that needs the real
    # emitted value -- not just the log line -- passes a file for it.
    if outputs:
        env["GITHUB_OUTPUT"] = outputs
    p = subprocess.run(["bash", script], env=env, capture_output=True, text=True)
    return p.returncode, p.stdout + p.stderr


def helm_images(chart, *extra):
    """Independent control: the image references helm itself renders, with and without the declared names."""
    d = os.path.join(tmp, "ctl-" + os.path.basename(chart) + str(len(extra)))
    shutil.copytree(chart, d)
    cy = os.path.join(d, "Chart.yaml")
    stamped = open(cy).read().replace("CHART_VERSION", "1.2.3").replace("APP_VERSION", "4.5.6")
    open(cy, "w").write(stamped)
    r = subprocess.run(["helm", "template", "x", d, *extra], capture_output=True, text=True)
    return sorted(set(re.findall(r"registry\.invalid/[a-z-]+:[0-9.]+", r.stdout))), r.stderr, r.returncode


def one(name):
    root = tempfile.mkdtemp(dir=tmp, prefix="caproot-")
    shutil.copytree(os.path.join(FIX, name), os.path.join(root, name))
    return root


GUARDED = ["registry.invalid/guarded-dq:1.0.0", "registry.invalid/guarded-dup:1.0.0",
           "registry.invalid/guarded-nl:1.0.0", "registry.invalid/guarded-raw:1.0.0"]
CAPS = ["example.invalid/v1", "example.invalid/v2", "example.invalid/v3"]
without, _, _wr = helm_images(os.path.join(FIX, "caps-guarded"))
with_, err, _ = helm_images(os.path.join(FIX, "caps-guarded"), *[a for c in CAPS for a in ("--api-versions", c)])
expect("api-versions: control, helm renders NONE of the guarded images without the names declared (and did render)",
       without == [] and _wr == 0, f"{without} rc={_wr}")
expect("api-versions: control, helm renders all four with them declared (the fixture can express the defect)",
       with_ == GUARDED, f"{with_}\n{err}")

rc, out = gate_in(one("caps-guarded"))
expect("api-versions: the gate sees every image behind a guard, in all four spellings",
       rc == 0 and all(f"  OK      {i}" in out for i in GUARDED) and "checked 4 image reference(s)" in out, out)
decl = [l for l in out.splitlines() if "declaring" in l]
expect("api-versions: each name declared once (repeats collapsed), single-quoted text read too",
       len(decl) == 1 and "declaring 4 API version(s)" in decl[0]
       and all(decl[0].count(c) == 1 for c in CAPS + ["example.invalid/v4"]), out)

rc, out = gate_in(one("caps-subchart"))
expect("api-versions: a guard inside a subchart directory under charts/ is read",
       rc == 0 and "  OK      registry.invalid/guarded-sub:1.0.0" in out and "example.invalid/sub" in out, out)

# The same subchart as an ARCHIVE in charts/, built here so no binary is committed.
root = one("caps-subchart")
sub = os.path.join(root, "caps-subchart", "charts", "sub")
# tarfile, not the tar binary: macOS tar adds ._ AppleDouble entries that helm rejects as content outside the chart.
with tarfile.open(os.path.join(root, "caps-subchart", "charts", "sub-0.1.0.tgz"), "w:gz") as tf:
    tf.add(sub, arcname="sub")
shutil.rmtree(sub)
rc, out = gate_in(root)
expect("api-versions: a guard inside a subchart ARCHIVE under charts/ is read",
       rc == 0 and "  OK      registry.invalid/guarded-sub:1.0.0" in out and "example.invalid/sub" in out, out)

rc, out = gate_in(one("caps-none"))
expect("api-versions: no guard, no flag and no output about API versions; the chart is checked as before",
       rc == 0 and "API version" not in out and "Capabilities" not in out and "  OK      registry.invalid/plain:1.0.0" in out
       and "checked 1 image reference(s)" in out, out)

rc, out = gate_in(one("caps-dynamic"))
expect("api-versions: a computed argument is reported, not passed off as covered",
       rc == 0 and "::warning::caps-dynamic: 1 use(s) of .Capabilities.APIVersions.Has have no literal argument after them" in out
       and "never-seen" not in out, out)

# The piped spelling renders and gates like the ordinary one (helm itself, below), so the name must be DECLARED.
# The assertion on silence matters: against the code before this change the fixture produced no warning at all,
# which is what made it dangerous; a loud miss would be a different, lesser bug.
pw, _, _pr = helm_images(os.path.join(FIX, "caps-piped"))
pd, _, _ = helm_images(os.path.join(FIX, "caps-piped"), "--api-versions", "example.invalid/piped")
expect("api-versions: control, the piped guard hides its image until the name is declared (fixture can express it)",
       pw == [] and pd == ["registry.invalid/piped-seen:1.0.0"], f"{pw} {pd}")
rc, out = gate_in(one("caps-piped"))
expect("api-versions: a name PIPED into the call is declared and its image checked",
       rc == 0 and "declaring 1 API version(s)" in out and "example.invalid/piped" in out
       and "  OK      registry.invalid/piped-seen:1.0.0" in out and "::warning::" not in out, out)

# PROSE must not reach helm as an API version. `.Capabilities.APIVersions.Has` written inside markdown
# backticks -- the way a comment explaining a guard naturally writes it -- ends with the CLOSING backtick,
# which lit_re's backtick alternative reads as the OPENING delimiter of a Go raw string. The capture then runs
# to the next backtick, swallowing whatever lies between. `--api-versions` is a pflag CSV list, so a comma in
# that span is silently split and ACCEPTED while a double quote is a parse error: helm refuses the flag, the
# chart "did not render", and the gate goes red having checked nothing. That is how frontend's builder-gate was
# blocked at 1.8.203 (release-oci 3.10.2). The fix is a shape test on the capture, not a narrower scan: the
# backtick alternative is legal Go and caps-guarded covers it, one of frontend's two spans was in templates/
# so restricting the scan there fixes nothing, and a near-miss comment stripper fails toward UNDER-declaring,
# which is the silent bug this block exists to prevent.
prw, _, _prr = helm_images(os.path.join(FIX, "caps-prose"))
prd, _, _ = helm_images(os.path.join(FIX, "caps-prose"), "--api-versions", "example.invalid/prose")
expect("api-versions: control, the prose fixture hides its guarded image until the name is declared",
       prw == [] and prd == ["registry.invalid/prose-seen:1.0.0"] and _prr == 0, f"{prw} {prd} rc={_prr}")
# The old capture was not merely wrong, it was FATAL. Asserting that keeps the fixture honest: if helm ever
# started accepting such a value, this fixture would no longer be testing what it says it tests.
_, bad_err, bad_rc = helm_images(os.path.join(FIX, "caps-prose"),
                                 "--api-versions", "example.invalid/prose",
                                 "--api-versions", ' a "quoted" span, as the old scan captured it')
expect("api-versions: control, helm REFUSES a captured span holding a double quote",
       bad_rc != 0 and "invalid argument" in bad_err, f"rc={bad_rc} {bad_err[:160]}")
rc, out = gate_in(one("caps-prose"))
expect("api-versions: a prose mention is rejected by shape and the real guard is still declared and checked",
       rc == 0 and "declaring 1 API version(s)" in out and "example.invalid/prose" in out
       and "  OK      registry.invalid/prose-seen:1.0.0" in out, out)
# The reject is REPORTED, and it is not miscounted as a non-literal use: the fixture has no non-literal use at
# all, so the warning must be silent while the notice carries the count.
expect("api-versions: the reject is a notice, and the non-literal warning does not absorb it",
       "::notice::caps-prose: 1 match(es) of .Capabilities.APIVersions.Has were followed by text that is not"
       in out and "have no literal argument after them" not in out, out)

# --- the render is BOUNDED -------------------------------------------------------------------------------
# An unbounded `helm template` consumed the job's whole timeout-minutes and the probe budget ahead of it, then
# died with a generic job timeout and no diagnostic (measured 2026-12-13 on krateo-platformops/frontend: one
# head sha, 4s in one run and a 40-minute stall in the next). These two arms are the control/subject pair for
# the bound: the SAME healthy fixture must pass with the real budget and be killed with a tiny one, so a pass
# here cannot come from the fixture being broken.
rc_ok, out_ok = gate("one-object", slot="-bound-control")
expect("render bound: control, a healthy chart passes with the real budget and reports no stall",
       rc_ok == 0 and "rendering did not finish within" not in out_ok, f"rc={rc_ok}\n{out_ok}")
# `timeout` is coreutils: present on ubuntu-latest, absent on a stock macOS. Rather than skip an arm there --
# a skipped arm makes the suite unreadable, which is what arms_guard exists to prevent -- assert the branch
# this machine actually takes. Both branches are real promises of the workflow, so either way something is
# proved: on CI the kill, locally the documented degrade-and-say-so.
rc_to, out_to = gate("one-object", slot="-bound-subject", CHART_IMAGES_RENDER_TIMEOUT_S="0.001")
if shutil.which("timeout"):
    # The stall message must NOT reuse the "did not render" wording, and must NOT offer the ci/*-values.yaml
    # remedy: a stall is not a chart that needs values, and that advice would send the reader to fix a chart
    # that is fine. Setup and subject have to fail differently or the rarer outcome becomes invisible.
    expect("render bound: a render over budget is killed, named as a stall, and not confused with a bad chart",
           rc_to != 0 and "rendering did not finish within 0.001s and was killed" in out_to
           and "one-object did not render" not in out_to and "ci/*-values.yaml" not in out_to,
           f"rc={rc_to}\n{out_to}")
else:
    expect("render bound: without `timeout` the run degrades to UNBOUNDED and says so (not a red chart)",
           "::warning::timeout is not on PATH" in out_to and "UNBOUNDED" in out_to
           and "one-object did not render" not in out_to, f"rc={rc_to}\n{out_to}")


# --- charts that render against CLUSTER OBJECTS (ci/crds/*.yaml + ci/<world>-objects.yaml) ----------
# A chart may read platform-wide settings from a cluster object with `lookup` and refuse to render when
# it is absent. Offline that is indistinguishable from a broken chart, and no values file can fix it,
# because the settings are deliberately not values. These arms plant the control the convention needs:
# the SAME chart fails without its objects and passes with them.

# NEGATIVE CONTROL FIRST, and it needs no container runtime at all. Strip the worlds and the chart must
# fail, be named, carry its own refusal, be offered the OBJECTS remedy -- and claim no world.
lr_bare = one("lookup-required")
for _f in glob.glob(os.path.join(lr_bare, "lookup-required", "ci", "*-objects.yaml")):
    os.remove(_f)
rc_bare, out_bare = gate_in(lr_bare)
expect("worlds, negative control: stripped of its objects files the chart does not render, is named, and is pointed at ci/<world>-objects.yaml",
       rc_bare != 0
       and "lookup-required did not render" in out_bare
       and "ci/<world>-objects.yaml" in out_bare
       and "ImageProfile" in out_bare
       and "world(s) from ci/*-objects.yaml" not in out_bare,
       f"rc={rc_bare}\n{out_bare}")

# Every EXISTING caller must be untouched: a chart with no objects file may not create a cluster, may not
# download kind, and may not even mention a world. An absence-only assertion is satisfied by a run that
# died before printing anything, so this one also pins a positive marker of a completed probe.
rc_off, out_off = gate_in(one("caps-none"))
expect("worlds: a chart with no ci/*-objects.yaml takes none of the cluster path, and still reaches its verdict",
       rc_off == 0
       and "checked 1 image reference(s)" in out_off
       and "OK: every chart-referenced image exists" in out_off
       and "world(s) from ci/*-objects.yaml" not in out_off
       and "throwaway" not in out_off
       and "provisioned (sha256 verified)" not in out_off,
       f"rc={rc_off}\n{out_off}")

# SETUP MUST FAIL DIFFERENTLY FROM THE SUBJECT. With `curl` refusing, kind cannot be provisioned, so the
# cluster path fails before the chart is ever rendered. The chart must be skipped with a message that
# says it is not about the chart, and must NOT borrow the chart-facing wording or the values remedy --
# share a message between setup and subject and the rarer outcome disappears behind advice that cannot
# fix it. (This arm needs no container runtime either: the download is refused before any cluster.)
nocurl = os.path.join(tmp, "shim-nocurl")
os.makedirs(nocurl)
shutil.copy(os.path.join(shim, "docker"), os.path.join(nocurl, "docker"))
open(os.path.join(nocurl, "curl"), "w").write("#!/bin/bash\nexit 1\n")
os.chmod(os.path.join(nocurl, "curl"), 0o755)
rc_setup, out_setup = gate_in(one("lookup-required"), shims=nocurl)
expect("worlds: a cluster that cannot be prepared is reported as SETUP failing, never as the chart not rendering",
       rc_setup != 0
       and ("could not download kind" in out_setup or "could not be prepared" in out_setup)
       and "not a finding about" in out_setup.lower()
       and "lookup-required did not render" not in out_setup
       and "a chart that needs values to render" not in out_setup,
       f"rc={rc_setup}\n{out_setup}")

# THE WHOLE POINT, and the only arm that proves it: two worlds, each on its own cluster, and the union of
# their images probed. Needs a container runtime, so it passes where one is present (CI) and fails on a
# machine without one -- the same shape as the `timeout` arm above, which is deliberate: a SKIPPED arm
# makes the suite unreadable, which is what arms_guard exists to prevent.
rc_w, out_w = gate_in(one("lookup-required"))
expect("worlds: two worlds each render against their OWN cluster, their images union, and the isolation control holds",
       rc_w == 0
       and "2 world(s) from ci/*-objects.yaml" in out_w
       and "world 'world-a' rendered" in out_w and "world 'world-b' rendered" in out_w
       # the tags prove each world's object CONTENT reached its own render, not merely that lookup returned
       and "registry.invalid/looked-up:1.0.0" in out_w
       and "registry.invalid/looked-up:2.0.0" in out_w
       # PLANTED: world-b renders this only while world-a's `extra` object does not exist, and world-a
       # renders first. Two worlds sharing a cluster lose this reference from the union.
       and "registry.invalid/no-extra:1.0.0" in out_w
       and "checked 3 image reference(s)" in out_w,
       f"rc={rc_w}\n{out_w}")

# THE HELM TRIPWIRE, and note the polarity: unlike the floor arm below, this one does NOT assert a
# promise the gate makes. It asserts a helm BEHAVIOUR the convention silently depends on.
#
# helm v3.19.0, which this gate pins, does not map rendered kinds against the API server under
# --dry-run=server, so the fixture's cert-manager Certificate renders although no cert-manager CRD
# exists on the throwaway cluster. Measured here on a live cluster with the CRDs asserted absent and a
# `lookup` reachability control in place. A NEWER helm DOES map them: measured by a peer on
# krateo-selfservice-blueprint job 151562765922, where the runner's unpinned helm failed the identical
# `helm template ... --dry-run=server` with `no matches for kind "Certificate" in version
# "cert-manager.io/v1"`. Same command, different version.
#
# So a routine helm bump would make every world-bearing chart fail on its CRD-backed kinds unless it
# shipped their CRDs too. WHEN THIS ARM GOES RED THE REMEDY IS A DECISION, NOT A FIX TO THE ARM:
# either hold the pin, or extend the convention to require CRDs for rendered kinds AND say so in the
# gate's remedy notice, which today deliberately does not. Reading the object counts is how the arm
# sees the Certificate at all, since the gate prints no rendered object.
expect("tripwire: a CRD-backed kind renders with NO CRD on the cluster, so a helm bump goes red HERE and not in 123 callers",
       "world 'world-a' rendered 2 object(s)" in out_w
       and "world 'world-b' rendered 3 object(s)" in out_w
       and "resource mapping not found" not in out_w
       and "no matches for kind" not in out_w,
       f"rc={rc_w}\n{out_w}")

# DOES THE DECLARED FLOOR STILL GOVERN ONCE A WORLD GIVES THE RENDER A REAL CLUSTER?
# This gate promises every chart is rendered at its OWN declared kubeVersion floor, not at whatever the
# runner's helm was compiled for. Under --dry-run=server a reachable cluster advertises its own version,
# and if that takes precedence over --kube-version the promise lapses SILENTLY for any chart that ships a
# world -- nothing fails, the chart simply stops being tested at the version it claims to support.
#
# The arm is deliberately decisive rather than observational: the fixture declares a floor ABOVE both
# helm's built-in default and the pinned node image (>=1.40.0-0 against v1.34.0), so the two answers
# cannot be confused. --kube-version winning renders the chart; the cluster winning makes helm refuse it
# as incompatible, and the chart "did not render".
#
# It asserts the PROMISE, not the current behaviour. If this goes red the gate is wrong, not the arm, and
# the remedy is to make the node image follow each chart's floor rather than to relax what is checked
# here. No chart in the estate declares both a floor and a world today (checked), so until one does this
# arm is the only thing standing between that promise and a quiet lapse.
floor_root = one("lookup-required")
open(os.path.join(floor_root, "lookup-required", "Chart.yaml"), "a").write('kubeVersion: ">=1.40.0-0"\n')
# One world is enough here and costs one cluster instead of two; world-a is the one that renders.
os.remove(os.path.join(floor_root, "lookup-required", "ci", "world-b-objects.yaml"))
rc_fl, out_fl = gate_in(floor_root)
expect("worlds: a chart's declared kubeVersion floor still governs the render when a world gives it a real cluster",
       rc_fl == 0
       and "rendering at its declared floor 1.40.0" in out_fl
       and "1 world(s) from ci/*-objects.yaml" in out_fl
       and "checked 1 image reference(s)" in out_fl
       and "did not render" not in out_fl
       and "incompatible with Kubernetes" not in out_fl,
       f"rc={rc_fl}\n{out_fl}")
# --- the WAIT ANNOUNCES ITSELF -----------------------------------------------------------------------
# The probe prints nothing until it reaches a verdict, so a legitimate wait for an image a sibling build
# has not pushed yet was indistinguishable in the log from a hung step: three runs were reported as
# 40-minute `helm template` stalls and were really this wait (builder-gate:1.8.206 and 1.8.207 were both
# built hours after the runs that waited for them). The pair below is a control and a subject over the
# SAME fixture, differing only in whether the image is present, so a pass cannot come from the fixture.
shim_absent = os.path.join(tmp, "shim-absent")
os.makedirs(shim_absent)
# The mirror image of `shim`: `manifest inspect` FAILS, which is what a not-yet-pushed image looks like.
open(os.path.join(shim_absent, "docker"), "w").write('#!/bin/bash\nexit 1\n')
os.chmod(os.path.join(shim_absent, "docker"), 0o755)


def gate_absent(name, slot, **extra):
    """Run the step over a fixture with the image ABSENT and a budget small enough to finish in ms."""
    root = os.path.join(tmp, "root-" + name + slot)
    shutil.copytree(os.path.join(FIX, name), os.path.join(root, name))
    env = dict(os.environ, CHART_VERSION_IN="1.2.3", APP_VERSION_IN="4.5.6", VENDORED_DEPENDENCIES="false",
               CHART_ROOT=root, GH_TOKEN="unused", GITHUB_REPOSITORY="example/example",
               GITHUB_REF="refs/heads/test", PATH=shim_absent + os.pathsep + os.environ["PATH"],
               CHART_IMAGES_FULL_ATTEMPTS="4", CHART_IMAGES_FULL_NAP_S="0",
               CHART_IMAGES_HEARTBEAT_EVERY="2", **extra)
    p = subprocess.run(["bash", script], env=env, capture_output=True, text=True)
    return p.returncode, p.stdout + p.stderr


# `caps-none`, NOT `one-object`: one-object renders no image at all, so the gate printed
# "checked 0 image reference(s)", never reached the probe, and both arms below passed over a run that
# could not have produced a waiting line either way. CI caught that; the missing assertion was the
# precondition, so each arm now pins "checked 1" -- the probe must have HAPPENED before its output
# means anything.
rc_present, out_present = gate_in(one("caps-none"))
expect("wait output: control, a present image is probed, reaches the end, and prints NO waiting line",
       "WAITING" not in out_present and "checked 1 image reference(s)" in out_present
       and "OK: every chart-referenced image exists" in out_present and rc_present == 0,
       f"rc={rc_present}\n{out_present}")
rc_wait, out_wait = gate_absent("caps-none", "-waiting")
expect("wait output: an absent image announces the wait, names the ref, and says it is not hung",
       "checked 1 image reference(s)" in out_wait and "WAITING" in out_wait
       and "registry.invalid/plain:1.0.0" in out_wait and "NOT hung" in out_wait
       and "Waiting up to 4 attempt(s)" in out_wait, f"rc={rc_wait}\n{out_wait}")
expect("wait output: the wait heartbeats while it waits, and still reaches a verdict (never silence)",
       out_wait.count("WAITING") >= 2 and "attempt 2 of 4" in out_wait and rc_wait != 0,
       f"rc={rc_wait}\n{out_wait}")


# --- A REGISTRY THAT DOES NOT ANSWER IS NOT AN ABSENT IMAGE ----------------------------------------
# `docker manifest inspect` had no time limit, so a registry that accepted the connection and said nothing held the step
# until a person cancelled the run (3.1.196 and 3.1.198: twelve minutes with no line). Each question is now bounded
# (CHART_IMAGES_REGISTRY_TIMEOUT_S, 30 s in the workflow; 1 s here) and a reference that gets no answer three times in a row
# is reported, by name, as "no answer from the registry" -- never as missing. The shims below are the registry:
#   hang       never answers (`exec sleep`, so the timeout's TERM reaches the process that holds the pipe)
#   late       does not answer the first time and answers "present" the second time
#   notfound   answers at once that the manifest is unknown, and the registry's HEAD says 404 (a real absence)
# Needs coreutils `timeout` on PATH (ubuntu-latest has it; a stock macOS does not: `PATH=<dir with timeout -> gtimeout>`).
import time


def shim_dir(name, docker, curl=None):
    d = os.path.join(tmp, "shim-" + name)
    os.makedirs(d)
    open(os.path.join(d, "docker"), "w").write(docker)
    os.chmod(os.path.join(d, "docker"), 0o755)
    if curl is not None:
        open(os.path.join(d, "curl"), "w").write(curl)
        os.chmod(os.path.join(d, "curl"), 0o755)
    return d


def gate_shim(name, slot, shimdir, **extra):
    root = os.path.join(tmp, "root-" + name + slot)
    shutil.copytree(os.path.join(FIX, name), os.path.join(root, name))
    env = dict(os.environ, CHART_VERSION_IN="1.2.3", APP_VERSION_IN="4.5.6", VENDORED_DEPENDENCIES="false",
               CHART_ROOT=root, GH_TOKEN="unused", GITHUB_REPOSITORY="example/example", GITHUB_REF="refs/heads/test",
               PATH=shimdir + os.pathsep + os.environ["PATH"],
               CHART_IMAGES_FULL_ATTEMPTS="4", CHART_IMAGES_FULL_NAP_S="0", CHART_IMAGES_SHORT_NAP_S="0",
               CHART_IMAGES_REGISTRY_TIMEOUT_S="1", CHART_IMAGES_NOANSWER_PAUSE_S="0")
    env.update(extra)  # after the defaults, so an arm can also change one of them (the rehearsed version)
    t0 = time.time()
    p = subprocess.run(["bash", script], env=env, capture_output=True, text=True)
    return p.returncode, p.stdout + p.stderr, time.time() - t0


rc_h, out_h, t_h = gate_shim("caps-none", "-noanswer", shim_dir("hang", "#!/bin/bash\nexec sleep 30\n"))
expect("no answer: a registry that never answers is bounded, tried 3 times, and reported by name as no answer (not missing)",
       rc_h != 0 and "checked 1 image reference(s)" in out_h and "registry.invalid/plain:1.0.0" in out_h
       and "try 1 of 3" in out_h and "try 3 of 3" in out_h and "no answer from the registry" in out_h
       and "NOT a finding that the image is missing" in out_h and t_h < 25,
       f"rc={rc_h} after {t_h:.1f}s\n{out_h}")
expect("no answer: ... and it never says the image is missing, and it is counted with the unverified, not with the missing",
       "MISSING" not in out_h and "does not exist" not in out_h and "0 missing" in out_h and "1 unknown" in out_h,
       f"rc={rc_h}\n{out_h}")

late_state = os.path.join(tmp, "late-state")
late = shim_dir("late", '#!/bin/bash\nif [ ! -e "%s" ]; then : > "%s"; exec sleep 30; fi\nexit 0\n' % (late_state, late_state))
rc_l, out_l, t_l = gate_shim("caps-none", "-late", late)
expect("no answer: a registry that answers on the second try passes, and the first silence was announced",
       rc_l == 0 and "try 1 of 3" in out_l and "try 2 of 3" not in out_l and "OK: every chart-referenced image exists" in out_l
       and "NO ANSWER    registry.invalid" not in out_l, f"rc={rc_l} after {t_l:.1f}s\n{out_l}")

nf = shim_dir("notfound", '#!/bin/bash\necho "manifest unknown" >&2\nexit 1\n', '#!/bin/bash\nprintf 404\n')
rc_n, out_n, t_n = gate_shim("caps-none", "-notfound", nf)
expect("no answer: an image the registry says is absent is still red as MISSING, and is not called a silence",
       rc_n != 0 and "MISSING registry.invalid/plain:1.0.0" in out_n and "does not exist" in out_n
       and "NO ANSWER" not in out_n and "no answer from the registry" not in out_n and "1 missing" in out_n,
       f"rc={rc_n}\n{out_n}")


# --- a REHEARSAL (dry run) does not wait an hour for an image nobody is building -------------------------
# The fixture's image is tagged 1.0.0. Rehearsing 1.0.0, its absence is expected: named, counted apart, green, and never
# called verified. Rehearsing 1.2.3 the same absence is a wrong tag and fails at once. Without `rehearsal`, nothing changes.
rh = {"REHEARSAL": "true", "CHART_IMAGES_FULL_ATTEMPTS": "50"}
rc_r, out_r, _ = gate_shim("caps-none", "-rehearse", nf, CHART_VERSION_IN="1.0.0", **rh)
expect("rehearsal: an absent image of the rehearsed version is green, named NOT CHECKED, and never called verified",
       rc_r == 0 and "NOT CHECKED  registry.invalid/plain:1.0.0" in out_r and "1 image(s) NOT CHECKED" in out_r
       and "OK: every other chart-referenced image exists" in out_r and "OK: every chart-referenced" not in out_r
       and "0 missing" in out_r, f"rc={rc_r}\n{out_r}")
expect("rehearsal: ... after the short budget (3 looks), not the full one (50 here)",
       "Waiting up to 3 attempt(s)" in out_r and "of 50" not in out_r, f"rc={rc_r}\n{out_r}")
rc_o, out_o, _ = gate_shim("caps-none", "-rehearse-other", nf, **rh)
expect("rehearsal: an absent image with ANOTHER tag is still red as MISSING",
       rc_o != 0 and "MISSING registry.invalid/plain:1.0.0" in out_o and "not the rehearsed version 1.2.3" in out_o
       and "NOT CHECKED" not in out_o and "1 missing" in out_o, f"rc={rc_o}\n{out_o}")
rc_v, out_v, _ = gate_shim("caps-none", "-no-rehearsal", nf, CHART_VERSION_IN="1.0.0")
expect("rehearsal off: the same absent image of the released version is red as MISSING, after the full budget",
       rc_v != 0 and "MISSING registry.invalid/plain:1.0.0" in out_v and "Waiting up to 4 attempt(s)" in out_v
       and "NOT CHECKED" not in out_v, f"rc={rc_v}\n{out_v}")
rc_s, out_s, _ = gate_shim("caps-none", "-rehearse-silent", shim_dir("hang3", "#!/bin/bash\nexec sleep 30\n"), CHART_VERSION_IN="1.0.0", **rh)
expect("rehearsal: a registry that does not answer is still red; silence is not 'not there yet'",
       rc_s != 0 and "no answer from the registry" in out_s and "NOT CHECKED" not in out_s, f"rc={rc_s}\n{out_s}")


# --- one silent reference tells the next one on the same host --------------------------------------
# Without it a chart with 60 images on a registry that is down takes 60 x ~110 s. The first silent reference on a host spends
# its three tries; later references on that host are asked once, with no pause; a reference on ANOTHER host still gets three.
rc_t, out_t, t_t = gate_shim("two-hosts", "-hosts", shim_dir("hang2", "#!/bin/bash\nexec sleep 30\n"))
expect("no answer: on a silent host only the first reference spends three tries; the next on that host is asked once; another host still gets three",
       rc_t != 0 and "checked 3 image reference(s)" in out_t
       and out_t.count("try 3 of 3") == 2 and out_t.count("try 1 of 1") == 1
       and "other.invalid/c:1.0.0   the registry did not answer within 1s (try 3 of 3)" in out_t
       and "registry.invalid/b:1.0.0   the registry did not answer within 1s (try 1 of 1)" in out_t
       and "an earlier image on this host got no answer in 3 tries" in out_t
       and "3 unknown" in out_t and "MISSING" not in out_t and t_t < 40,
       f"rc={rc_t} after {t_t:.1f}s\n{out_t}")

real_helm = shutil.which("helm")
helm_shim = shim_dir("hanghelm", '#!/bin/bash\nexit 0\n')
open(os.path.join(helm_shim, "helm"), "w").write('#!/bin/bash\nif [ "$1" = dependency ]; then exec sleep 30; fi\nexec %s "$@"\n' % real_helm)
os.chmod(os.path.join(helm_shim, "helm"), 0o755)
rc_d, out_d, t_d = gate_shim("dep-hang", "-dep", helm_shim, CHART_IMAGES_DEPENDENCY_TIMEOUT_S="1")
expect("no answer: helm dependency build/update is bounded too, and the warning names the limit",
       "dep-hang: helm dependency build/update got no answer within 1s" in out_d and t_d < 60,
       f"rc={rc_d} after {t_d:.1f}s\n{out_d}")


# --- krateo.io/creates: the census this gate hands to release-oci (PUBLISHING.md rule 20) ----------
# Stamped by release-oci, but COMPUTED here, because the union rule 20 asks for is the render this
# gate already performs -- a caller recomputing it would have to duplicate the throwaway-cluster path
# to render a world-bearing chart at all.

def creates_of(fixture):
    """Run the gate and return the `creates` output it emitted, parsed."""
    outfile = os.path.join(tmp, "ghout-" + fixture + str(ARMS_RUN))
    open(outfile, "w").close()
    rc, out = gate_in(one(fixture), outputs=outfile)
    emitted = {}
    for line in open(outfile, encoding="utf-8"):
        if line.startswith("creates="):
            emitted = json.loads(line.split("=", 1)[1].strip())
    return rc, out, emitted

rc_ch, out_ch, cr_ch = creates_of("creates-hooks")
expect("creates: the grammar is `<count> <group>/<Kind>`, the core group is written core, and the sort is by key",
       cr_ch.get("creates-hooks") == "1 apps/Deployment\n1 core/ConfigMap",
       f"rc={rc_ch}\nemitted={cr_ch!r}\n{out_ch}")
expect("creates: a helm.sh/hook document is excluded -- a hook is not what an install leaves behind",
       "batch/Job" not in cr_ch.get("creates-hooks", "") and "Job" not in cr_ch.get("creates-hooks", ""),
       f"emitted={cr_ch!r}\n{out_ch}")
# ABSENT, NEVER ZERO. zero-documents renders nothing on its defaults, so rule 20 says write no key at
# all. The control that makes this meaningful is the arm above: the same mechanism DOES emit for a
# chart that renders, so an empty map here is a measured absence rather than a census that never ran.
rc_zd, out_zd, cr_zd = creates_of("zero-documents")
expect("creates: a chart that renders nothing contributes NO entry (absent, never zero)",
       "zero-documents" not in cr_zd and isinstance(cr_zd, dict),
       f"rc={rc_zd}\nemitted={cr_zd!r}\n{out_zd}")

# --- A chart at the chart root ----------------------------------------------------------------------------
# chart_root "." finds "./Chart.yaml", whose directory has no name of its own. Only the RELATIVE root shows it, so
# these arms run the step from inside the repository copy, as the workflow does.
def gate_at_root(step_script, rename=None):
    root = tempfile.mkdtemp(dir=tmp, prefix="atroot-")
    shutil.copytree(os.path.join(FIX, "root-and-sub"), root, dirs_exist_ok=True)
    if rename:
        cy = os.path.join(root, "Chart.yaml")
        t = open(cy).read().replace("name: root-app", "name: " + rename)
        open(cy, "w").write(t)
    env = dict(os.environ, CHART_VERSION_IN="1.2.3", APP_VERSION_IN="4.5.6", VENDORED_DEPENDENCIES="false",
               CHART_ROOT=".", GH_TOKEN="unused", GITHUB_REPOSITORY="example/example", GITHUB_REF="refs/heads/test",
               PATH=shim + os.pathsep + os.environ["PATH"])
    p = subprocess.run(["bash", step_script], cwd=root, env=env, capture_output=True, text=True)
    return p.returncode, p.stdout + p.stderr


BOTH = ("  OK      registry.invalid/root-seen:1.0.0", "  OK      registry.invalid/sub-seen:1.0.0",
        "checked 2 image reference(s) across 2 chart(s)")

rc, out = gate_at_root(script)
expect("root chart: gate passes and finds the image of the root chart and of the subfolder chart",
       rc == 0 and has(out, *BOTH) and "::error::" not in out, out)

# The mutation: the same step without the naming block (and without the safety net, which would stop it first) is
# the code that failed.
def without(*blocks):
    """The step with the named `# BEGIN x` ... `# END x` blocks removed, as a file. Returns (path, blocks removed)."""
    text, cut = run[0], 0
    for block in blocks:
        text, n = re.subn(r"(?ms)^[ \t]*# BEGIN %s\b.*?# END %s\n" % (block, block), "", text)
        cut += n
    path = os.path.join(tmp, "step-without-%d-%s.sh" % (len(blocks), blocks[0].replace(" ", "-")))
    open(path, "w").write(text)
    return path, cut


old_script, cut = without("root chart name", "scratch safety net")
expect("root chart: control, exactly the two blocks removed", cut == 2, f"removed {cut}")
rc, out = gate_at_root(old_script)
expect("root chart: mutation, without the block the step copies the scratch folder into itself and fails",
       rc != 0 and has(out, "cannot copy a directory", "into itself", "..capsrc"), out)

rc, out = gate_at_root(script, rename="addon")
expect("root chart: named like a subfolder chart's directory, the two copies stay apart and both are checked",
       rc == 0 and has(out, *BOTH) and "::error::" not in out, out)

# --- Two charts in folders of the same name ------------------------------------------------------------------
# a/chart and b/chart. The second one's image is made absent: a `docker` that cannot find a ref naming `missing`,
# and a `curl` standing in for the registry that answers MANIFEST_UNKNOWN for it.
absent = os.path.join(tmp, "shim-one-missing")
os.makedirs(absent)
open(os.path.join(absent, "docker"), "w").write(
    '#!/bin/bash\n[ "$1 $2" = "manifest inspect" ] || exit 1\ncase "$3" in *missing*) exit 1 ;; esac\nexit 0\n')
open(os.path.join(absent, "curl"), "w").write(
    '#!/bin/bash\nout=/dev/null\nwhile [ $# -gt 0 ]; do case "$1" in -o) out="$2"; shift ;; -K) cat >/dev/null; shift ;; esac; shift; done\n'
    'printf \'{"errors":[{"code":"MANIFEST_UNKNOWN"}]}\' > "$out"\nprintf 404\n')
for f in ("docker", "curl"):
    os.chmod(os.path.join(absent, f), 0o755)


def gate_same(step_script, plant_missing):
    root = tempfile.mkdtemp(dir=tmp, prefix="samename-")
    shutil.copytree(os.path.join(FIX, "same-name"), root, dirs_exist_ok=True)
    if plant_missing:
        pod = os.path.join(root, "b", "chart", "templates", "pod.yaml")
        t = open(pod).read().replace("same-b:1.0.0", "same-b-missing:1.0.0")
        open(pod, "w").write(t)
    env = dict(os.environ, CHART_VERSION_IN="1.2.3", APP_VERSION_IN="4.5.6", VENDORED_DEPENDENCIES="false",
               CHART_ROOT=".", GH_TOKEN="unused", GITHUB_REPOSITORY="example/example", GITHUB_REF="refs/heads/test",
               CHART_IMAGES_FULL_ATTEMPTS="1", CHART_IMAGES_FULL_NAP_S="0",
               PATH=absent + os.pathsep + os.environ["PATH"])
    p = subprocess.run(["bash", step_script], cwd=root, env=env, capture_output=True, text=True)
    return p.returncode, p.stdout + p.stderr


rc, out = gate_same(script, False)
expect("same name: both charts' images are found and checked",
       rc == 0 and has(out, "  OK      registry.invalid/same-a:1.0.0", "  OK      registry.invalid/same-b:1.0.0",
                       "checked 2 image reference(s) across 2 chart(s)") and "::error::" not in out, out)
rc, out = gate_same(script, True)
expect("same name: a missing image in the second chart fails the gate, and the message names it by its path",
       rc != 0 and "MISSING registry.invalid/same-b-missing:1.0.0   <- referenced by b/chart" in out, out)
old_script, cut = without("same-named charts", "scratch safety net")
rc, out = gate_same(old_script, True)
expect("same name: mutation, without the blocks the second chart is never looked at and the gate passes",
       cut == 2 and rc == 0 and "registry.invalid/same-a:1.0.0" in out and "same-b" not in out, f"removed {cut}\n{out}")
no_names, cut = without("same-named charts")
rc, out = gate_same(no_names, True)
expect("same name: mutation, with the safety net alone the step stops instead of copying into the first chart",
       cut == 1 and rc != 0 and "::error::chart: its scratch folder already exists" in out, f"removed {cut}\n{out}")

shutil.rmtree(tmp)
arms_guard(ARMS_RUN)
if bad:
    print(f"\n{len(bad)} check(s) failed")
    sys.exit(1)
print("\nok  chart-images: cannot-render notice and zero-document warning fire as designed, and only there")
