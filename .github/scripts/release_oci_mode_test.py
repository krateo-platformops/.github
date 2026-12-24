#!/usr/bin/env python3
"""release-oci.yaml: the mode (dry run or publish) is resolved once, default-safe, and every reader uses it.

1. The resolve block (`# BEGIN resolve mode` ... `# END resolve mode`) is run as written, over input x event:
     auto  + workflow_dispatch / pull_request / schedule / branch push -> dry-run
     auto  + tag push                                                   -> publish
     true  on any event (including a tag push)                          -> dry-run
     false on any event (including workflow_dispatch)                   -> publish
     anything else                                                      -> refused, no outputs
   and the job summary line is exactly `mode: <mode> (reason: input=<value>, event=<event>) commit: <sha> oci_repo: <registry> index_channel: <channel>`.
2. Every call shape in use across the three orgs (the inventory in the PR that introduced this) resolves
   as it did when `dry_run` was a boolean. GitHub passes a boolean literal or expression to a string
   input as "true"/"false" (observed on a real run: see the PR), so the string is what the block gets.
3. Structure: nothing reads `inputs.dry_run` but the resolve step; the push step's DRY_RUN and `collect`'s
   guard come from the mode job; package-and-push `needs:` the mode job; the workflow returns `mode`.
"""
import os, re, subprocess, sys, tempfile, textwrap, copy

ROOT = sys.argv[1] if len(sys.argv) > 1 else "."
TEXT = open(os.path.join(ROOT, ".github", "workflows", "release-oci.yaml")).read()
bad = []
ARMS_RUN = 0
WHERE = " oci_repo: oci://r.example/charts index_channel: none"  # the end of every summary line (#94)

# The number of arms this suite runs. A suite that silently stops running an arm looks exactly like a suite that
# passed, so the count is declared here and compared with the number actually executed (arms_guard, at the end).
# Adding or removing an arm means changing this number in the same commit, on purpose. Idea: oasgen-provider.
EXPECTED_ARMS = 64


def arms_guard(ran):
    """Print the count on every outcome; a mismatch is a broken instrument (exit 2, like VOID), never a finding."""
    print("arms: %d of %d" % (ran, EXPECTED_ARMS))
    if ran != EXPECTED_ARMS:
        print("UNREADABLE SUITE: it ran %d arms but declares %d. An arm was skipped or added, so a pass or a failure "
              "here says nothing about the arms that did not run. This is a broken instrument, not a failed check: "
              "do not edit the subject code to clear it; restore the arm, or change EXPECTED_ARMS if the arm list "
              "was changed on purpose." % (ran, EXPECTED_ARMS))
        sys.exit(2)


m = re.search(r"\n[ \t]*# BEGIN resolve mode[^\n]*\n(.*?)\n[ \t]*# END resolve mode", TEXT, re.S)
if not m:
    sys.exit("resolve block not found")
BLOCK = textwrap.dedent(m.group(1))


def git(*a, cwd):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], cwd=cwd, check=True,
                          capture_output=True, text=True).stdout.strip()


# A throwaway repository standing in for the caller's checkout: an older commit and the one the run is on.
REPO = tempfile.mkdtemp()
git("init", "-q", "-b", "main", cwd=REPO)
open(os.path.join(REPO, "f"), "w").write("old")
git("add", "f", cwd=REPO); git("commit", "-q", "-m", "older", cwd=REPO)
OLD = git("rev-parse", "HEAD", cwd=REPO)
open(os.path.join(REPO, "f"), "w").write("new")
git("commit", "-q", "-am", "newer", cwd=REPO)
HEAD = git("rev-parse", "HEAD", cwd=REPO)
git("tag", "v1.2.3", OLD, cwd=REPO)
TREE = git("rev-parse", "HEAD^{tree}", cwd=REPO)  # a real object that is not a commit


def resolve(inp, event, ref_type, ref="", channel="none"):
    d = tempfile.mkdtemp()
    out, summ = os.path.join(d, "out"), os.path.join(d, "summary")
    open(out, "w").close(); open(summ, "w").close()
    env = {"PATH": os.environ["PATH"], "DRY_RUN_INPUT": inp, "EVENT_NAME": event, "REF_TYPE": ref_type,
           "REF_INPUT": ref, "INDEX_CHANNEL": channel, "OCI_REPO": "oci://r.example/charts", "RUN_SHA": HEAD, "RUN_REF_NAME": "dispatch-branch",
           "GITHUB_OUTPUT": out, "GITHUB_STEP_SUMMARY": summ}
    r = subprocess.run(["bash", "--noprofile", "--norc", "-c", BLOCK], env=env, capture_output=True, text=True, cwd=REPO)
    resolve.stdout = r.stdout
    return r.returncode, open(out).read().split(), open(summ).read().strip()


def check(label, ok):
    global ARMS_RUN
    ARMS_RUN += 1
    print(f"{'ok  ' if ok else 'FAIL'} {label}")
    if not ok:
        bad.append(label)


def expect(inp, event, ref_type, mode):
    rc, out, summ = resolve(inp, event, ref_type)
    dry = "true" if mode == "dry-run" else "false"
    shown = inp if inp else "<empty, read as false>"
    want = f"mode: {mode} (reason: input={shown}, event={event}) commit: {HEAD}{WHERE}"
    check(f"input={inp!r:8} event={event:18} ref={ref_type:7} -> {mode}",
          rc == 0 and out == [f"mode={mode}", f"dry_run={dry}", f"sha={HEAD}", "src_ref=dispatch-branch"] and summ == want)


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
                       cwd=REPO,
                       env={"PATH": os.environ["PATH"], "DRY_RUN_INPUT": "", "EVENT_NAME": ev, "REF_TYPE": rt,
                            "REF_INPUT": "", "RUN_SHA": HEAD, "RUN_REF_NAME": "x",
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

# 4. ref: empty is the commit the run is on; otherwise only a full SHA of a commit of this repository.
rc, out, summ = resolve("auto", "workflow_dispatch", "branch", OLD)
check("a full SHA of an older commit resolves to itself (sha, src_ref, summary line)",
      rc == 0 and out == ["mode=dry-run", "dry_run=true", f"sha={OLD}", f"src_ref={OLD}"]
      and summ == f"mode: dry-run (reason: input=auto, event=workflow_dispatch) commit: {OLD}{WHERE}")
for label, ref, ev, rt, needle in [
        ("a branch name", "main", "workflow_dispatch", "branch", "not a full 40-hex"),
        ("a tag name", "v1.2.3", "workflow_dispatch", "branch", "not a full 40-hex"),
        ("a short SHA", OLD[:7], "workflow_dispatch", "branch", "not a full 40-hex"),
        ("an uppercase SHA", OLD.upper(), "workflow_dispatch", "branch", "not a full 40-hex"),
        ("a SHA with whitespace", OLD + " ", "workflow_dispatch", "branch", "not a full 40-hex"),
        ("a nonexistent full SHA", "0" * 40, "workflow_dispatch", "branch", "is not a commit of this repository"),
        ("a full SHA of a tree, not a commit", TREE, "workflow_dispatch", "branch", "is not a commit of this repository"),
        ("any ref on a tag push", OLD, "push", "tag", "ref is not allowed on a tag push: a tag release publishes the tag's own commit")]:
    rc, out, _ = resolve("auto", ev, rt, ref)
    check(f"ref = {label} is refused ({needle}) and sets no output",
          rc != 0 and out == [] and needle in resolve.stdout)
# Each refusal alone. The tag rule is the only one that fires for tag push + channel none; the index rule
# is the only one that fires for dispatch + an indexed channel. Each asserts its own message, not the other's.
TAGMSG = "ref is not allowed on a tag push: a tag release publishes the tag's own commit"
IDXMSG = "ref is allowed only with index_channel: none: an indexed release publishes a tagged commit"
rc, out, _ = resolve("auto", "push", "tag", OLD, "none")
check("tag push + ref + channel none: refused by the tag rule alone", rc != 0 and out == [] and TAGMSG in resolve.stdout and IDXMSG not in resolve.stdout)
for ch in ("blueprints", "pages", "operators"):
    rc, out, _ = resolve("auto", "workflow_dispatch", "branch", OLD, ch)
    check(f"dispatch + ref + channel {ch}: refused by the index rule alone", rc != 0 and out == [] and IDXMSG in resolve.stdout and TAGMSG not in resolve.stdout)
rc, out, _ = resolve("auto", "workflow_dispatch", "branch", OLD, "none")
check("dispatch + ref + channel none: accepted", rc == 0 and f"sha={OLD}" in out)
rc, out, _ = resolve("auto", "workflow_dispatch", "branch", "", "blueprints")
check("dispatch + empty ref + channel blueprints: unaffected", rc == 0 and f"sha={HEAD}" in out)
rc, out, _ = resolve("auto", "push", "tag", OLD, "blueprints")
check("tag push + ref + indexed channel: refused (tag rule first)", rc != 0 and TAGMSG in resolve.stdout)
rc, out, _ = resolve("auto", "push", "tag", "")
check("an empty ref on a tag push is as before (the tag's own commit)", rc == 0 and f"sha={HEAD}" in out)

# 5. Every job that reads the repository reads the commit `mode` resolved, and none reads `inputs.ref`.
def ref_structure(text):
    """Problems with how `ref` is threaded, for a workflow text. [] when the invariant holds."""
    w = yaml.safe_load(text)
    j = w["jobs"]
    probs = []
    reads = [ln.strip() for ln in text.splitlines() if "inputs.ref" in ln and not ln.lstrip().startswith("#")]
    if reads != ["REF_INPUT: ${{ inputs.ref }}"]:
        probs.append(f"inputs.ref is read outside mode's REF_INPUT: {reads}")
    sha = "${{ needs.mode.outputs.sha }}"
    for name in ("verify-images", "release-preflight"):
        if j[name].get("with", {}).get("ref") != sha or "mode" not in j[name]["needs"]:
            probs.append(f"{name} does not pass the resolved sha")
    pk = j["package-and-push"]
    co = [s for s in pk["steps"] if str(s.get("uses", "")).startswith("actions/checkout@")]
    if len(co) != 1 or co[0].get("with", {}).get("ref") != sha:
        probs.append("package-and-push checkout does not read the resolved sha")
    rel = next(s for s in pk["steps"] if s.get("name", "").startswith("Discover, version, package"))
    if rel["env"].get("GIT_SHA") != sha or rel["env"].get("SRC_REF") != "${{ needs.mode.outputs.src_ref }}":
        probs.append("GIT_SHA / SRC_REF do not come from mode")
    for name in ("index-preflight", "collect", "publish-index"):
        if any(str(s.get("uses", "")).startswith("actions/checkout@") for s in j[name].get("steps", [])):
            probs.append(f"{name} checks out the repository: it must read the resolved sha too")
    mode_co = [s for s in j["mode"]["steps"] if str(s.get("uses", "")).startswith("actions/checkout@")]
    if len(mode_co) != 1 or mode_co[0]["with"].get("fetch-depth") != 0:
        probs.append("mode must check out with full history to verify the ref")
    others = [n for n, jb in j.items() for s in jb.get("steps", []) if n != "mode" and "github.sha" in str(s.get("env", {}))
              and "needs.mode" not in str(s.get("env", {}))]
    if others:
        probs.append(f"github.sha read directly in {others}")
    return probs

p = ref_structure(TEXT)
check("every tree reader reads mode's sha and nothing reads inputs.ref directly" + (f" ({p})" if p else ""), not p)
check("the workflow returns resolved_sha from mode's sha",
      wf[True]["workflow_call"]["outputs"]["resolved_sha"]["value"] == "${{ jobs.mode.outputs.sha }}")
rinp = wf[True]["workflow_call"]["inputs"]["ref"]
check("ref is a string input defaulting to empty", rinp.get("type") == "string" and rinp.get("default") == "")
# Planted controls: the check above must SEE each way the invariant breaks (a check that cannot fail checks nothing).
for label, a, b in [
        ("package-and-push checkout reverted to inputs.ref", "ref: ${{ needs.mode.outputs.sha }} # the commit `mode`", "ref: ${{ inputs.ref }} # the commit `mode`"),
        ("verify-images reverted to inputs.ref", "      ref: ${{ needs.mode.outputs.sha }}\n\n  # The repository's own preflight", "      ref: ${{ inputs.ref }}\n\n  # The repository's own preflight"),
        ("release-preflight reverted to inputs.ref", "      ref: ${{ needs.mode.outputs.sha }}\n      # A pre-release only", "      ref: ${{ inputs.ref }}\n      # A pre-release only"),
        ("verify-images ref dropped", "      ref: ${{ needs.mode.outputs.sha }}\n\n  # The repository's own preflight", "\n  # The repository's own preflight"),
        ("GIT_SHA back to github.sha", "GIT_SHA: ${{ needs.mode.outputs.sha }}", "GIT_SHA: ${{ github.sha }}")]:
    mutated = TEXT.replace(a, b, 1)
    check(f"mutant caught: {label}", mutated != TEXT and bool(ref_structure(mutated)))

arms_guard(ARMS_RUN)
if bad:
    print(f"\n{len(bad)} expectation(s) failed"); sys.exit(1)
print("\nall mode expectations hold")
