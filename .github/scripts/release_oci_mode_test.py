#!/usr/bin/env python3
"""release-oci.yaml: the mode (dry run or publish) is resolved once, default-safe, and every reader uses it.

1. The resolve block (`# BEGIN resolve mode` ... `# END resolve mode`) is run as written, over input x event:
     auto  + workflow_dispatch / pull_request / schedule / branch push -> dry-run
     auto  + tag push                                                   -> publish
     true  on any event (including a tag push)                          -> dry-run
     false on any event (including workflow_dispatch)                   -> publish
     anything else                                                      -> refused, no outputs
   and the job summary line is exactly `mode: <mode> (reason: input=<value>, event=<event>)`.
2. Every call shape in use across the three orgs (the inventory in the PR that introduced this) resolves
   as it did when `dry_run` was a boolean. GitHub passes a boolean literal or expression to a string
   input as "true"/"false" (observed on a real run: see the PR), so the string is what the block gets.
3. Structure: nothing reads `inputs.dry_run` but the resolve step; the push step's DRY_RUN and `collect`'s
   guard come from the mode job; package-and-push `needs:` the mode job; the workflow returns `mode`.
"""
import os, re, subprocess, sys, tempfile, textwrap

ROOT = sys.argv[1] if len(sys.argv) > 1 else "."
TEXT = open(os.path.join(ROOT, ".github", "workflows", "release-oci.yaml")).read()
bad = []

m = re.search(r"\n[ \t]*# BEGIN resolve mode[^\n]*\n(.*?)\n[ \t]*# END resolve mode", TEXT, re.S)
if not m:
    sys.exit("resolve block not found")
BLOCK = textwrap.dedent(m.group(1))


def resolve(inp, event, ref_type):
    d = tempfile.mkdtemp()
    out, summ = os.path.join(d, "out"), os.path.join(d, "summary")
    open(out, "w").close(); open(summ, "w").close()
    env = {"PATH": os.environ["PATH"], "DRY_RUN_INPUT": inp, "EVENT_NAME": event, "REF_TYPE": ref_type,
           "GITHUB_OUTPUT": out, "GITHUB_STEP_SUMMARY": summ}
    r = subprocess.run(["bash", "--noprofile", "--norc", "-c", BLOCK], env=env, capture_output=True, text=True)
    return r.returncode, open(out).read().split(), open(summ).read().strip()


def check(label, ok):
    print(f"{'ok  ' if ok else 'FAIL'} {label}")
    if not ok:
        bad.append(label)


def expect(inp, event, ref_type, mode):
    rc, out, summ = resolve(inp, event, ref_type)
    dry = "true" if mode == "dry-run" else "false"
    shown = inp if inp else "<empty, read as false>"
    want = f"mode: {mode} (reason: input={shown}, event={event})"
    check(f"input={inp!r:8} event={event:18} ref={ref_type:7} -> {mode}",
          rc == 0 and out == [f"mode={mode}", f"dry_run={dry}"] and summ == want)


# 1. The matrix.
for ev, rt in [("workflow_dispatch", "branch"), ("workflow_dispatch", "tag"), ("pull_request", "branch"),
               ("schedule", "branch"), ("push", "branch"), ("release", "tag")]:
    expect("auto", ev, rt, "dry-run")
expect("auto", "push", "tag", "publish")
for ev, rt in [("workflow_dispatch", "branch"), ("push", "tag"), ("push", "branch"), ("pull_request", "branch")]:
    expect("true", ev, rt, "dry-run")
    expect("false", ev, rt, "publish")
for bogus in ["True", "yes", "1", " true", "auto "]:
    rc, out, _ = resolve(bogus, "push", "tag")
    check(f"input={bogus!r} is refused and sets no output", rc != 0 and out == [])

MSG = "dry_run received an empty value: usually a caller passes the documented expression without declaring its own dry_run input (with a default). Pass auto, true or false."
for ev, rt in [("workflow_dispatch", "branch"), ("push", "tag"), ("pull_request", "branch")]:
    d = tempfile.mkdtemp()
    out = os.path.join(d, "o"); open(out, "w").close()
    r = subprocess.run(["bash", "--noprofile", "--norc", "-c", BLOCK], capture_output=True, text=True,
                       env={"PATH": os.environ["PATH"], "DRY_RUN_INPUT": "", "EVENT_NAME": ev, "REF_TYPE": rt,
                            "GITHUB_OUTPUT": out, "GITHUB_STEP_SUMMARY": out})
    check(f"empty input on {ev} is refused with the message and sets no output",
          r.returncode != 0 and f"::error::{MSG}" in r.stdout and open(out).read() == "")

# 2. The legacy call shapes. `old` is what the boolean input did: dry run iff true, on every event.
# Each shape, with the string GitHub hands over for it on each event (observed: booleans arrive as
# "true"/"false"). The first column is how callers wrote it.
LEGACY = [
    # shape, [(event, ref_type, the value the callee receives, the old boolean)]
    ("`dry_run: ${{ github.event_name == 'workflow_dispatch' && inputs.dry_run }}` (the documented recipe)", [
        ("workflow_dispatch", "branch", "true", True),   # dispatch, the caller's input left at its default
        ("workflow_dispatch", "branch", "false", False), # dispatch, the caller unticked it: publish
        ("push", "tag", "false", False),                 # tag push: the expression is false
    ]),
    ("`dry_run: true`", [(e, r, "true", True) for e, r in [("workflow_dispatch", "branch"), ("push", "tag")]]),
    ("`dry_run: false`", [(e, r, "false", False) for e, r in [("workflow_dispatch", "branch"), ("push", "tag")]]),
    ("`dry_run: ${{ false }}` / `${{ true }}`", [("push", "tag", "false", False), ("push", "tag", "true", True)]),
]
for shape, cases in LEGACY:
    for ev, rt, val, old_dry in cases:
        rc, out, _ = resolve(val, ev, rt)
        check(f"legacy {shape}: event={ev} value={val!r} keeps old mode ({'dry-run' if old_dry else 'publish'})",
              rc == 0 and out[1] == f"dry_run={'true' if old_dry else 'false'}")
# Omitted: the old default was false (publish on every event); the new one is `auto`, which still publishes
# on a tag push and rehearses elsewhere. That is the one intended change.
rc, out, _ = resolve("auto", "push", "tag")
check("omitted on a tag push publishes, as before", out[1] == "dry_run=false")

# 3. Structure.
import yaml
wf = yaml.safe_load(TEXT)
jobs = wf["jobs"]
inp = wf[True]["workflow_call"]["inputs"]["dry_run"]
check("dry_run is a string input defaulting to auto", inp.get("type") == "string" and inp.get("default") == "auto")
reads = [ln for ln in TEXT.splitlines() if "inputs.dry_run" in ln and not ln.lstrip().startswith("#")]
check("only the resolve step reads inputs.dry_run", len(reads) == 1 and reads[0].strip().startswith("DRY_RUN_INPUT:"))
needs = jobs["package-and-push"]["needs"]
check("package-and-push needs the mode job", "mode" in needs)
check("the push step takes DRY_RUN from the mode job",
      "needs.mode.outputs.dry_run" in str(next(st for st in jobs["package-and-push"]["steps"]
                                               if st.get("name", "").startswith("Discover, version, package"))["env"]["DRY_RUN"]))
check("collect needs the mode job and is skipped in a dry run",
      "mode" in jobs["collect"]["needs"] and "needs.mode.outputs.dry_run != 'true'" in jobs["collect"]["if"])
check("the workflow returns the mode", "jobs.mode.outputs.mode" in str(wf[True]["workflow_call"]["outputs"]["mode"]["value"]))

if bad:
    print(f"\n{len(bad)} expectation(s) failed"); sys.exit(1)
print("\nall mode expectations hold")
