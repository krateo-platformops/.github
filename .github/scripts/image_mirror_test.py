#!/usr/bin/env python3
"""image-mirror: the list rules, the plan, the copy refusals and the workflow's permissions, offline.

    python3 -I .github/scripts/image_mirror_test.py [repo-root]      (needs PyYAML)

Nothing here touches the network. image_mirror.py is loaded as written and only its `run_cmd` (the one place it
starts crane) is replaced by a fake registry that records every command. Every "must fail" arm has a control
that must pass over the same layout, so a checker that reads nothing cannot pass.

  validate   schema and unknown fields; digest and tag format; source form; exception without reason; exception
             with a target; duplicate target; same image twice; approved without licence, without reviewed
             contents, without digest; target that is not the one the source and tag give; copy_from rules;
             unknown stays null for an entry that is not approved
  the list   the committed list is valid, has exceptions with reasons, and approves nothing: today nothing is copyable
  plan       an entry that is not `approved` is never planned (waiting-licence and exception), every skipped
             entry says why, an approved one is planned, an invalid list is refused, `count` goes to GITHUB_OUTPUT
  copy       a changed source digest is refused and nothing is written; one changed digest among several refuses
             the run before the first write; an unapproved entry is refused even when handed to the copy step
             directly; a dry run copies nothing; the copy is by digest, from copy_from when set; the target is read
             back (digest, index, every child) and a missing child or another digest is refused
  workflow   packages: write only on the copy job; the copy job needs a real run, main and a non-empty plan; the
             dry-run job needs dry_run; no schedule; dry_run defaults to true; actions pinned to commits; crane
             pinned by version and checksum
  mutation   each rule above is switched off in a copy of the source (or the workflow) and the arm that guards it
             must then fail; the unmutated source passes the same arm
"""
import contextlib
import copy
import importlib.util
import io
import os
import re
import sys
import tempfile
import types

import yaml

ROOT = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else ".")
SCRIPT = os.path.join(ROOT, ".github", "scripts", "image_mirror.py")
WF = os.path.join(ROOT, ".github", "workflows", "image-mirror.yaml")
LIST = os.path.join(ROOT, "image-mirror", "images.yaml")
EXPECTED_ARMS = 77

SRC_TEXT = open(SCRIPT, encoding="utf-8").read()
WF_TEXT = open(WF, encoding="utf-8").read()


def load_module(text, name="image_mirror_under_test"):
    mod = types.ModuleType(name)
    mod.__file__ = SCRIPT
    exec(compile(text, SCRIPT, "exec"), mod.__dict__)
    return mod


def D(c):
    return "sha256:" + c * 64


def entry(n=1, **kw):
    e = {"source": "docker.io/acme/tool%d" % n, "tag": "1.0", "digest": D("a" if n == 1 else "b" if n == 2 else "c"),
         "digest_from": "registry", "digest_read": "2026-12-23", "target": "ghcr.io/krateo-platformops/mirror/acme/tool%d:1.0" % n,
         "licence": None, "contents": None, "used_by": ["chart-a"], "scope": ["host"], "runs": "default", "status": "waiting-licence"}
    e.update(kw)
    return e


def approved(n=1, **kw):
    e = entry(n, licence="MIT", contents={"base": "Alpine", "gpl": "yes", "summary": "x", "reviewed": True}, status="approved")
    e.update(kw)
    return e


def exception(n=1, **kw):
    e = entry(n, status="exception", target=None, reason="Needs a subscription.")
    e.update(kw)
    return e


def doc(*entries, **kw):
    d = {"schema": 1, "target_prefix": "ghcr.io/krateo-platformops/mirror/", "images": list(entries)}
    d.update(kw)
    return d


class Fake:
    """A registry that answers the few crane commands the script uses and records every command."""

    def __init__(self, serve=None, children=None, target_digest=None, missing_child=None):
        self.serve = dict(serve or {})          # ref -> digest answered by `crane digest`
        self.children = children or {}          # index digest -> [child digests]
        self.target_digest = target_digest      # when set, `crane digest <target>` answers this instead
        self.missing_child = missing_child
        self.cmds = []
        self.copied = {}                        # target ref -> digest

    def __call__(self, cmd):
        self.cmds.append(cmd[1:])
        verb, args = cmd[1], cmd[2:]
        if verb == "digest":
            ref = args[0]
            if ref in self.copied:
                return 0, self.target_digest or self.copied[ref]
            return (0, self.serve[ref]) if ref in self.serve else (1, "not found")
        if verb == "copy":
            src, dst = args
            dg = src.split("@")[1]
            self.copied[dst] = dg
            return 0, ""
        if verb == "manifest":
            repo, dg = args[0].split("@")
            if dg == self.missing_child:
                return 1, "MANIFEST_UNKNOWN"
            kids = self.children.get(dg, [])
            import json
            return 0, json.dumps({"manifests": [{"digest": k} for k in kids]})
        return 1, "unknown verb"

    def verbs(self):
        return [c[0] for c in self.cmds]


def served(*entries, **kw):
    """A Fake that serves exactly what the list says for each entry (at the ref the script will read)."""
    serve = {}
    for e in entries:
        ref = (e["copy_from"] + "@" + e["digest"]) if e.get("copy_from") else (e["source"] + "@" + e["digest"]) if e.get("digest_from") == "chart-pin" else (e["source"] + ":" + e["tag"]) if e["tag"] else e["source"] + "@" + e["digest"]
        serve[ref] = e["digest"]
    return Fake(serve=serve, **kw)


def silent(fn, *a, **k):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        try:
            return fn(*a, **k), buf.getvalue(), None
        except BaseException as ex:  # noqa: BLE001
            return None, buf.getvalue(), ex


def refused(mod, fn, *a, **k):
    _, out, ex = silent(fn, *a, **k)
    return isinstance(ex, mod.Refused), out + (str(ex) if ex else "")


def cli(mod, args, env=None):
    old = dict(os.environ)
    os.environ.update(env or {})
    try:
        rc, out, ex = silent(mod.main, args)
    finally:
        os.environ.clear()
        os.environ.update(old)
    return (rc if ex is None else 99), out + (repr(ex) if ex else "")


def bad_of(mod, d):
    return "\n".join(mod.validate(d))


def build_arms(mod, wf_text, src_text):
    """Every arm as (name, ok, detail). Run against the real source, and against each mutated copy."""
    arms = []

    def arm(name, ok, detail=""):
        arms.append((name, bool(ok), detail))

    V = lambda d: mod.validate(d)  # noqa: E731

    # ---- validate ------------------------------------------------------------------------------------------------
    arm("control: a list with a waiting entry, an approved entry and an exception is valid", V(doc(entry(1), approved(2), exception(3))) == [], bad_of(mod, doc(entry(1), approved(2), exception(3))))
    e = entry(1); del e["status"]
    arm("a missing field is named", "missing field status" in bad_of(mod, doc(e)))
    arm("an unknown field (a typo) is refused", "unknown field licence_" in bad_of(mod, doc(entry(1, licence_="MIT"))))
    arm("a digest that is not sha256:<64 hex> is refused", "digest must be" in bad_of(mod, doc(entry(1, digest="sha256:abc"))))
    arm("a tag with a slash is refused", "tag is not a valid tag" in bad_of(mod, doc(entry(1, tag="a/b"))))
    arm("a source with a tag, a digest or a scheme is refused",
        all("source must be" in bad_of(mod, doc(entry(1, source=s, target=None, status="exception", reason="x"))) for s in ("docker.io/acme/t:1", "https://docker.io/acme/t", "docker.io/acme/t@" + D("a"))))
    arm("a source without a registry host is refused", "needs a registry host" in bad_of(mod, doc(entry(1, source="acme/tool1"))))
    arm("an entry with neither tag nor digest is refused", "needs a tag or a digest" in bad_of(mod, doc(entry(1, tag=None, digest=None, target=None))))
    arm("control: a tagless entry with a digest is valid and its target carries sha256-<hex>",
        V(doc(entry(1, tag=None, target="ghcr.io/krateo-platformops/mirror/acme/tool1:sha256-" + "a" * 64))) == [])
    arm("a target that is not prefix + path + tag is refused", "target must be" in bad_of(mod, doc(entry(1, target="ghcr.io/krateo-platformops/mirror/other:1.0"))))
    arm("an exception without a reason is refused", "an exception needs a reason" in bad_of(mod, doc(exception(1, reason=None))))
    arm("an exception with an empty or blank reason is refused", all("an exception needs a reason" in bad_of(mod, doc(exception(1, reason=r))) for r in ("", "   ")))
    arm("control: an exception with a reason is valid", V(doc(exception(1))) == [])
    arm("an exception that has a target is refused", "an exception has no target" in bad_of(mod, doc(exception(1, target="ghcr.io/krateo-platformops/mirror/acme/tool1:1.0"))))
    arm("two entries with the same target are refused", "is also the target of" in bad_of(mod, doc(entry(1), entry(2, target=entry(1)["target"]))), bad_of(mod, doc(entry(1), entry(2, target=entry(1)["target"]))))
    arm("control: two entries with different targets are valid", V(doc(entry(1), entry(2))) == [])
    arm("the same image listed twice is refused", "listed twice" in bad_of(mod, doc(entry(1), entry(1))))
    arm("approved without a licence is refused", "approved needs a licence" in bad_of(mod, doc(approved(1, licence=None))))
    arm("control: approved with a licence, reviewed contents, digest and target is valid", V(doc(approved(1))) == [])
    arm("approved with contents not reviewed is refused", "contents that are reviewed" in bad_of(mod, doc(approved(1, contents={"base": "a", "gpl": "no", "summary": "s", "reviewed": False}))))
    arm("approved with no contents is refused", "contents that are reviewed" in bad_of(mod, doc(approved(1, contents=None))))
    arm("approved without a digest is refused", "approved needs a digest" in bad_of(mod, doc(approved(1, digest=None, digest_from=None, digest_read=None))))
    arm("control: an entry that is not approved may leave the digest null", V(doc(entry(1, digest=None))) == [])
    arm("a status outside the three is refused", "status must be one of" in bad_of(mod, doc(entry(1, status="ok"))))
    arm("copy_from equal to source, or with a tag, is refused",
        "copy_from must be another repository" in bad_of(mod, doc(entry(1, copy_from="docker.io/acme/tool1"))) and "copy_from must be another repository" in bad_of(mod, doc(entry(1, copy_from="quay.io/acme/t:1"))))
    arm("control: copy_from as another repository is valid", V(doc(entry(1, copy_from="quay.io/acme/tool1"))) == [])
    arm("the wrong schema or target_prefix is refused", "schema must be 1" in bad_of(mod, doc(entry(1), schema=2)) and "target_prefix must be" in bad_of(mod, doc(entry(1), target_prefix="ghcr.io/x/")))
    arm("an empty image list is refused", "non-empty list" in bad_of(mod, doc()))
    arm("licence must be an SPDX-like id", "licence must be an SPDX id" in bad_of(mod, doc(entry(1, licence="the MIT licence"))))

    # ---- the committed list ---------------------------------------------------------------------------------------
    real = yaml.safe_load(open(LIST, encoding="utf-8"))
    arm("the committed list is valid", V(real) == [], bad_of(mod, real))
    arm("the committed list approves nothing", [x["source"] for x in real["images"] if x["status"] == "approved"] == [])
    exc = [x for x in real["images"] if x["status"] == "exception"]
    arm("the committed list has exceptions and each has a reason", len(exc) >= 3 and all(x.get("reason") for x in exc))
    arm("the committed list has entries and its targets are unique", len(real["images"]) >= 50 and len({x["target"] for x in real["images"] if x["target"]}) == len([x for x in real["images"] if x["target"]]))
    to_copy, skipped = mod.plan(real)
    arm("the plan of the committed list is empty and every entry is skipped", to_copy == [] and len(skipped) == len(real["images"]))

    # ---- plan ------------------------------------------------------------------------------------------------------
    mixed = doc(entry(1), exception(2), approved(3))
    to_copy, skipped = mod.plan(mixed)
    arm("an entry that is not approved is never planned; the approved one is", [x["source"] for x in to_copy] == ["docker.io/acme/tool3"], str(to_copy))
    arm("control: flipping the waiting entry to approved plans it too",
        len(mod.plan(doc(approved(1), exception(2), approved(3)))[0]) == 2)
    arm("every skipped entry says why", len(skipped) == 2 and all(why for _, why in skipped) and "Needs a subscription" in skipped[1][1] and "waiting for a licence" in skipped[0][1], str(skipped))
    only_waiting, _ = mod.plan(doc(entry(1), entry(2)))
    arm("a list with nothing approved plans nothing", only_waiting == [])
    with tempfile.TemporaryDirectory() as t:
        p = os.path.join(t, "l.yaml")
        out_f = os.path.join(t, "out")
        yaml.safe_dump(mixed, open(p, "w"))
        rc, out = cli(mod, ["plan", "--list", p], {"GITHUB_OUTPUT": out_f})
        arm("plan on the CLI prints the copy and the skips, exits 0 and writes count=1", rc == 0 and "WOULD COPY: 1" in out and "SKIPPED: 2" in out and open(out_f).read() == "count=1\n", out)
        yaml.safe_dump(doc(entry(1)), open(p, "w"))
        out_f2 = os.path.join(t, "out2")
        rc, out = cli(mod, ["plan", "--list", p], {"GITHUB_OUTPUT": out_f2})
        arm("control: a list with nothing approved writes count=0", rc == 0 and "WOULD COPY: 0" in out and open(out_f2).read() == "count=0\n", out)
        yaml.safe_dump(doc(entry(1, digest="x")), open(p, "w"))
        rc, out = cli(mod, ["plan", "--list", p])
        arm("an invalid list is refused by plan (exit 1) and by validate", rc == 1 and "INVALID" in out and cli(mod, ["validate", "--list", p])[0] == 1, out)
        rc, out = cli(mod, ["copy", "--list", p, "--crane", "/nonexistent"])
        arm("an invalid list is refused by copy before anything runs", rc == 1 and "INVALID" in out, out)

    # ---- copy ------------------------------------------------------------------------------------------------------
    a1 = approved(1)
    f = served(a1, children={a1["digest"]: [D("1"), D("2")]})
    mod.run_cmd = f
    n, out, ex = silent(mod.copy_all, doc(a1), "crane", False)
    arm("control: an approved entry whose source serves the listed digest is copied and read back",
        ex is None and n == 1 and f.copied == {a1["target"]: a1["digest"]} and "copied and verified" in out, out + str(ex))
    arm("the copy is by digest to the target tag, and a tag source is read by tag",
        ["copy", a1["source"] + "@" + a1["digest"], a1["target"]] in f.cmds and ["digest", a1["source"] + ":1.0"] in f.cmds, str(f.cmds))
    arm("the target is read back: its digest, the index, and every child manifest", ["manifest", a1["target"].rsplit(":", 1)[0] + "@" + D("1")] in f.cmds and ["manifest", a1["target"].rsplit(":", 1)[0] + "@" + D("2")] in f.cmds and ["digest", a1["target"]] in f.cmds, str(f.cmds))

    f = Fake(serve={a1["source"] + ":1.0": D("f")})
    mod.run_cmd = f
    ok, msg = refused(mod, mod.copy_all, doc(a1), "crane", False)
    arm("a source that serves another digest than the list is refused, and nothing is written", ok and "list says" in msg and "copy" not in f.verbs(), msg + str(f.cmds))
    a2 = approved(2)
    f = Fake(serve={a1["source"] + ":1.0": a1["digest"], a2["source"] + ":1.0": D("f")})
    mod.run_cmd = f
    ok, msg = refused(mod, mod.copy_all, doc(a1, a2), "crane", False)
    arm("one source differing among two refuses the run before the first write", ok and "copy" not in f.verbs(), msg + str(f.cmds))
    f = Fake()
    mod.run_cmd = f
    ok, msg = refused(mod, mod.copy_all, doc(a1), "crane", False)
    arm("a source that does not answer is refused, nothing is written", ok and "did not answer" in msg and "copy" not in f.verbs(), msg)
    w = entry(1)
    f = Fake(serve={w["source"] + ":1.0": w["digest"]})
    mod.run_cmd = f
    ok, msg = refused(mod, mod.copy_one, w, "crane")
    arm("an entry that is not approved is refused when handed to the copy step directly", ok and f.cmds == [], msg + str(f.cmds))
    ok, msg = refused(mod, mod.check_source, exception(1), "crane")
    arm("an exception is refused by the source check, too", ok and f.cmds == [], msg)
    f = Fake()
    mod.run_cmd = f
    n, out, ex = silent(mod.copy_all, doc(entry(1), exception(2)), "crane", False)
    arm("copy over a list with nothing approved runs no command at all", ex is None and n == 0 and f.cmds == [] and "nothing to copy" in out, out)

    f = served(a1)
    mod.run_cmd = f
    n, out, ex = silent(mod.copy_all, doc(a1), "crane", True)
    arm("a dry run reads the source and copies nothing", ex is None and f.verbs() == ["digest"] and "dry run: would copy" in out and f.copied == {}, out + str(f.cmds))
    f = served(a1)
    mod.run_cmd = f
    silent(mod.copy_all, doc(a1), "crane", False)
    arm("control: without dry run the same fake registry receives the copy", "copy" in f.verbs(), str(f.cmds))
    f = Fake(serve={a1["source"] + ":1.0": D("f")})
    mod.run_cmd = f
    ok, _ = refused(mod, mod.copy_all, doc(a1), "crane", True)
    arm("a dry run still refuses a source that differs", ok)

    b = approved(1, copy_from="quay.io/acme/tool1")
    f = served(b)
    mod.run_cmd = f
    silent(mod.copy_all, doc(b), "crane", False)
    arm("copy_from is read and copied by digest instead of the source", ["digest", "quay.io/acme/tool1@" + b["digest"]] in f.cmds and ["copy", "quay.io/acme/tool1@" + b["digest"], b["target"]] in f.cmds and not any(c[1:2] == [b["source"] + ":1.0"] for c in f.cmds), str(f.cmds))
    t = approved(1, tag=None, target="ghcr.io/krateo-platformops/mirror/acme/tool1:sha256-" + "a" * 64)
    f = served(t)
    mod.run_cmd = f
    n, out, ex = silent(mod.copy_all, doc(t), "crane", False)
    arm("an entry with no tag is read by digest", ex is None and ["digest", t["source"] + "@" + t["digest"]] in f.cmds, out + str(f.cmds))

    f = served(a1, children={a1["digest"]: [D("1")]}, target_digest=D("9"))
    mod.run_cmd = f
    ok, msg = refused(mod, mod.copy_all, doc(a1), "crane", False)
    arm("a target that serves another digest than the list is refused", ok and "the target serves" in msg, msg)
    f = served(a1, children={a1["digest"]: [D("1"), D("2")]}, missing_child=D("2"))
    mod.run_cmd = f
    ok, msg = refused(mod, mod.copy_all, doc(a1), "crane", False)
    arm("a child manifest that does not resolve is refused", ok and "does not resolve" in msg, msg)
    f = served(a1, children={a1["digest"]: [D("1"), D("2")]})
    mod.run_cmd = f
    n, out, ex = silent(mod.copy_all, doc(a1), "crane", False)
    arm("control: the same index with both children present passes and says how many", ex is None and "2 child manifests" in out, out)

    # ---- chart-pin reads the digest, registry reads the tag ----------------------------------------------------------
    cp = approved(1, digest_from="chart-pin")
    f = Fake(serve={cp["source"] + "@" + cp["digest"]: cp["digest"], cp["source"] + ":1.0": D("f")})
    mod.run_cmd = f
    n, out, ex = silent(mod.copy_all, doc(cp), "crane", False)
    arm("a chart-pinned entry is read by digest: a tag that moved upstream does not refuse the run",
        ex is None and n == 1 and ["digest", cp["source"] + "@" + cp["digest"]] in f.cmds and not any(c[1:2] == [cp["source"] + ":1.0"] for c in f.cmds), out + str(ex) + str(f.cmds))
    rg = approved(1, digest_from="registry")
    f = Fake(serve={rg["source"] + "@" + rg["digest"]: rg["digest"], rg["source"] + ":1.0": D("f")})
    mod.run_cmd = f
    ok, msg = refused(mod, mod.copy_all, doc(rg), "crane", False)
    arm("control: the same moved tag on a registry-read entry is refused and nothing is written", ok and "copy" not in f.verbs(), msg)

    # ---- the CLI on the committed list ----------------------------------------------------------------------------
    with tempfile.TemporaryDirectory() as t:
        marker = os.path.join(t, "called")
        fake = os.path.join(t, "crane")
        open(fake, "w").write("#!/bin/sh\necho called > %s\nexit 99\n" % marker)
        os.chmod(fake, 0o755)
        mod2 = load_module(src_text, "image_mirror_cli")
        rc, out = cli(mod2, ["copy", "--list", LIST, "--crane", fake])
        arm("copy on the committed list exits 0, says nothing to copy, and never starts crane", rc == 0 and "nothing to copy" in out and not os.path.exists(marker), out)
        rc, out = cli(mod2, ["validate", "--list", LIST])
        arm("validate on the committed list exits 0", rc == 0 and out.startswith("valid:"), out)

    # ---- the workflow -------------------------------------------------------------------------------------------
    w = yaml.safe_load(wf_text)
    trig = w.get(True) or w.get("on")
    jobs = w["jobs"]
    arm("the workflow runs on pull_request and workflow_dispatch only: no schedule, no push", set(trig) == {"pull_request", "workflow_dispatch"}, str(set(trig)))
    arm("dry_run is a boolean input that defaults to true", trig["workflow_dispatch"]["inputs"]["dry_run"]["default"] is True and trig["workflow_dispatch"]["inputs"]["dry_run"]["type"] == "boolean")
    arm("the workflow's own permissions are read-only", w["permissions"] == {"contents": "read"})
    writers = [n for n, j in jobs.items() if "write" in str(j.get("permissions", {})).replace("contents", "")]
    arm("packages: write is held by the copy job alone", writers == ["copy"] and jobs["copy"]["permissions"].get("packages") == "write", str(writers))
    cond = " ".join(str(jobs["copy"]["if"]).split())
    arm("the copy job needs a dispatch, a real run, main and a plan that is not empty",
        "github.event_name == 'workflow_dispatch'" in cond and "!inputs.dry_run" in cond and "github.ref == 'refs/heads/main'" in cond and "needs.plan.outputs.count != '0'" in cond, cond)
    dcond = " ".join(str(jobs["dry-run"]["if"]).split())
    arm("the dry-run job needs a dispatch with dry_run true and a plan that is not empty", "workflow_dispatch" in dcond and "&& inputs.dry_run" in dcond and "count != '0'" in dcond, dcond)
    steps = lambda n: "\n".join(str(s.get("run", "")) for s in jobs[n]["steps"])  # noqa: E731
    arm("the dry-run job copies with --dry-run and the copy job without", "copy --dry-run" in steps("dry-run") and "copy --crane" in steps("copy") and "--dry-run" not in steps("copy"))
    arm("the plan job is read-only and holds the count the others read", jobs["plan"]["permissions"] == {"contents": "read"} and "count" in jobs["plan"]["outputs"])
    uses = re.findall(r"uses:\s*(\S+)", wf_text)
    arm("every action is pinned to a 40-hex commit", uses and all(re.search(r"@[0-9a-f]{40}$", u) for u in uses), str(uses))
    arm("crane is pinned by version and by a 64-hex checksum that both jobs that install it check", re.search(r"CRANE_VERSION: v\d+\.\d+\.\d+", wf_text) and re.search(r"CRANE_SHA256: [0-9a-f]{64}", wf_text) and "sha256sum -c" in steps("dry-run") and "sha256sum -c" in steps("copy"))
    allsteps = {n: steps(n) for n in ("plan", "dry-run", "copy")}
    reqs = open(os.path.join(ROOT, "image-mirror", "requirements.txt"), encoding="utf-8").read()
    arm("every job that installs PyYAML does so with --require-hashes, wheels only, from the one requirements file",
        all(re.search(r"pip install[^\n]*--require-hashes[^\n]*--only-binary :all:[^\n]*-r image-mirror/requirements\.txt", allsteps[n]) for n in allsteps), str(allsteps))
    arm("no job installs anything with pip without hashes", all(all("--require-hashes" in l for l in allsteps[n].splitlines() if "pip install" in l) for n in allsteps))
    arm("the requirements file pins one version with a sha256 hash for each of three wheels and nothing unhashed",
        len(re.findall(r"--hash=sha256:[0-9a-f]{64}", reqs)) == 3 and re.findall(r"^[A-Za-z]\S*==\S+", reqs, re.M) == ["pyyaml==" + re.search(r"pyyaml==(\S+)", reqs).group(1)])
    arm("the first-copy note about making the package public is in the workflow", "make each new package public" in " ".join(wf_text.replace("# ", "").split()))
    return arms


def main():
    mod = load_module(SRC_TEXT)
    arms = build_arms(mod, WF_TEXT, SRC_TEXT)
    for name, ok, detail in arms:
        print("%s %s" % ("ok  " if ok else "FAIL", name))
        if not ok and detail:
            print("      " + detail.replace("\n", "\n      "))
    bad = [n for n, ok, _ in arms if not ok]
    print("arms: %d of %d" % (len(arms), EXPECTED_ARMS))
    if len(arms) != EXPECTED_ARMS:
        print("UNREADABLE SUITE: it ran %d arms but declares %d; change EXPECTED_ARMS only on purpose." % (len(arms), EXPECTED_ARMS))
        return 2

    # ---- mutations: switch ONE rule off and the arm that guards it must fail --------------------------------------
    def mutate(text, pairs):
        for old, new in pairs:
            if text.count(old) != 1:
                print("VOID: mutation anchor found %d times: %r" % (text.count(old), old))
                sys.exit(2)
            text = text.replace(old, new)
        return text

    MUT_SRC = [
        ("M1 plan also plans waiting-licence entries", [('if s == "approved":', 'if s in ("approved", "waiting-licence"):')], "an entry that is not approved is never planned; the approved one is"),
        ("M2 source digest no longer compared", [('if out != e["digest"]:', "if False:")], "a source that serves another digest than the list is refused, and nothing is written"),
        ("M3 copy step does not check the status", [('def copy_one(e, crane):\n    if e["status"] != "approved":', 'def copy_one(e, crane):\n    if False:')], "an entry that is not approved is refused when handed to the copy step directly"),
        ("M4 dry run copies", [("        if dry_run:\n", "        if False:\n")], "a dry run reads the source and copies nothing"),
        ("M5 exception needs no reason", [("if not (isinstance(reason, str) and reason.strip()):", "if False:")], "an exception without a reason is refused"),
        ("M6 duplicate targets accepted", [("if t in seen_target:", "if False:")], "two entries with the same target are refused"),
        ("M7 approved needs no licence", [("if not lic:", "if False:")], "approved without a licence is refused"),
        ("M8 children not read back", [("for ch in children:", "for ch in []:")], "a child manifest that does not resolve is refused"),
        ("M9 sources checked one by one while copying",
         [("check_source(e, crane)  # all sources first: one difference refuses the run before any write", "pass"),
          ("        copy_one(e, crane)\n        n = verify_target", "        check_source(e, crane)\n        copy_one(e, crane)\n        n = verify_target")],
         "one source differing among two refuses the run before the first write"),
        ("M10 target digest not compared", [('if rc != 0 or out != e["digest"]:', "if rc != 0:")], "a target that serves another digest than the list is refused"),
        ("M11 approved needs no reviewed contents", [('if not (isinstance(c, dict) and c.get("reviewed") is True):', "if False:")], "approved with contents not reviewed is refused"),
        ("M12 copy_from ignored", [('    if e.get("copy_from"):\n        return e["copy_from"] + "@" + e["digest"]\n', "")], "copy_from is read and copied by digest instead of the source"),
        ("M13 a chart-pinned entry is read by tag", [('    if e.get("digest_from") == "chart-pin":\n        return e["source"] + "@" + e["digest"]  # the chart pulls the digest, so a tag that moved is not our concern\n', "")], "a chart-pinned entry is read by digest: a tag that moved upstream does not refuse the run"),
    ]
    MUT_WF = [
        ("W1 copy job no longer needs main", [("&& github.ref == 'refs/heads/main'", "")], "the copy job needs a dispatch, a real run, main and a plan that is not empty"),
        ("W2 copy job runs on an empty plan", [("&& needs.plan.outputs.count != '0'\n    runs-on: ubuntu-latest\n    permissions:\n      contents: read\n      packages: write", "\n    runs-on: ubuntu-latest\n    permissions:\n      contents: read\n      packages: write")], "the copy job needs a dispatch, a real run, main and a plan that is not empty"),
        ("W3 the plan job can write packages", [("  plan:\n    runs-on: ubuntu-latest\n    permissions:\n      contents: read\n", "  plan:\n    runs-on: ubuntu-latest\n    permissions:\n      contents: read\n      packages: write\n")], "packages: write is held by the copy job alone"),
        ("W4 a schedule is added", [("  workflow_dispatch:\n    inputs:", '  schedule:\n    - cron: "0 3 * * *"\n  workflow_dispatch:\n    inputs:')], "the workflow runs on pull_request and workflow_dispatch only: no schedule, no push"),
        ("W5 dry_run defaults to false", [("        default: true", "        default: false")], "dry_run is a boolean input that defaults to true"),
        ("W6 an action floats", [("actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1\n        with:\n          persist-credentials: false\n      - name: Install PyYAML", "actions/checkout@v7\n        with:\n          persist-credentials: false\n      - name: Install PyYAML")], "every action is pinned to a 40-hex commit"),
        ("W8 the copy job installs without hashes", [("          /tmp/venv/bin/pip install --quiet --require-hashes --only-binary :all: -r image-mirror/requirements.txt\n      - name: Log in", "          /tmp/venv/bin/pip install --quiet pyyaml\n      - name: Log in")], "no job installs anything with pip without hashes"),
        ("W7 the crane checksum is not checked", [('echo "${CRANE_SHA256}  /tmp/crane.tgz" | sha256sum -c -\n          mkdir /tmp/crane-bin && tar -xzf /tmp/crane.tgz -C /tmp/crane-bin crane\n          python3 -m venv /tmp/venv\n          /tmp/venv/bin/pip install --quiet --require-hashes --only-binary :all: -r image-mirror/requirements.txt\n      - name: Read every', 'mkdir /tmp/crane-bin && tar -xzf /tmp/crane.tgz -C /tmp/crane-bin crane\n          python3 -m venv /tmp/venv\n          /tmp/venv/bin/pip install --quiet --require-hashes --only-binary :all: -r image-mirror/requirements.txt\n      - name: Read every')], None),
    ]
    mut_bad = []
    print("mutations:")
    for name, pairs, guard in MUT_SRC:
        text = mutate(SRC_TEXT, pairs)
        res = build_arms(load_module(text, "mutant"), WF_TEXT, text)
        failed = [n for n, ok, _ in res if not ok]
        caught = guard in failed
        print("  %s %s -> %s" % ("caught" if caught else "NOT CAUGHT", name, "failed arm: " + guard if caught else "failed: %s" % failed))
        if not caught:
            mut_bad.append(name)
    for name, pairs, guard in MUT_WF:
        res = build_arms(load_module(SRC_TEXT, "unmutated"), mutate(WF_TEXT, pairs), SRC_TEXT)
        failed = [n for n, ok, _ in res if not ok]
        caught = (guard in failed) if guard else bool(failed)
        print("  %s %s -> %s" % ("caught" if caught else "NOT CAUGHT", name, "failed arm: " + (guard or failed[0]) if caught else "failed: %s" % failed))
        if not caught:
            mut_bad.append(name)
    if bad or mut_bad:
        print("FAILED: %d arm(s), %d mutation(s) not caught" % (len(bad), len(mut_bad)))
        return 1
    print("all arms pass; all %d mutations caught" % (len(MUT_SRC) + len(MUT_WF)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
