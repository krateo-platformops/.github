#!/usr/bin/env python3
"""third-party-images: the list rules and this workflow's permissions, offline.

    python3 -I .github/scripts/third_party_images_test.py [repo-root]      (needs PyYAML)

Nothing here touches the network. third_party_images.py is loaded as written. Every "must fail" arm has a control
that must pass over the same layout, so a checker that reads nothing cannot pass. Then each rule is switched off
in a copy of the source (or of the workflow) and the arm that guards it must fail (the mutation lines).

  validate   schema and unknown fields (the removed copy fields are unknown now); digest and tag format; source
             form; an entry with neither tag nor digest needs a note; the same image twice; same_digest_at rules;
             contents shape (no `reviewed`); licence, scope, runs and note rules
  the list   the committed list is valid, has 100+ entries, and carries none of the removed fields
  CLI        validate exits 0 on the committed list and 1 on a broken one
  workflow   read-only permissions, no write permission anywhere, no dispatch, no schedule, no registry client;
             actions pinned to commits; PyYAML installed with hashes
"""
import contextlib
import io
import os
import re
import sys
import tempfile
import types

import yaml

ROOT = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else ".")
SCRIPT = os.path.join(ROOT, ".github", "scripts", "third_party_images.py")
WF = os.path.join(ROOT, ".github", "workflows", "third-party-images.yaml")
LIST = os.path.join(ROOT, "third-party-images", "images.yaml")
EXPECTED_ARMS = 43

SRC_TEXT = open(SCRIPT, encoding="utf-8").read()
WF_TEXT = open(WF, encoding="utf-8").read()


def load_module(text, name="third_party_images_under_test"):
    mod = types.ModuleType(name)
    mod.__file__ = SCRIPT
    exec(compile(text, SCRIPT, "exec"), mod.__dict__)
    return mod


def D(c):
    return "sha256:" + c * 64


def entry(n=1, **kw):
    e = {"source": "docker.io/acme/tool%d" % n, "tag": "1.0", "digest": D("a" if n == 1 else "b" if n == 2 else "c"),
         "digest_from": "registry", "digest_read": "2026-12-23", "licence": None, "contents": None,
         "used_by": ["chart-a"], "scope": ["host"], "runs": "default"}
    e.update(kw)
    return e


def doc(*entries, **kw):
    d = {"schema": 1, "images": list(entries)}
    d.update(kw)
    return d


def silent(fn, *a, **k):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        try:
            return fn(*a, **k), buf.getvalue(), None
        except BaseException as ex:  # noqa: BLE001
            return None, buf.getvalue(), ex


def cli(mod, args):
    rc, out, ex = silent(mod.main, args)
    return (rc if ex is None else 99), out + (repr(ex) if ex else "")


def bad_of(mod, d):
    return "\n".join(mod.validate(d))


def build_arms(mod, wf_text, src_text):
    """Every arm as (name, ok, detail). Run against the real source, and against each mutated copy."""
    arms = []

    def arm(name, ok, detail=""):
        arms.append((name, bool(ok), detail))

    V = lambda d: mod.validate(d)  # noqa: E731
    contents = {"base": "Alpine", "gpl": "yes", "summary": "x"}

    # ---- validate ------------------------------------------------------------------------------------------------
    arm("control: a list with plain entries and one with a note is valid", V(doc(entry(1), entry(2, note="Paid image."), entry(3, contents=contents, licence="MIT"))) == [], bad_of(mod, doc(entry(1), entry(2, note="Paid image."))))
    e = entry(1); del e["runs"]
    arm("a missing field is named", "missing field runs" in bad_of(mod, doc(e)))
    arm("an unknown field (a typo) is refused", "unknown field licence_" in bad_of(mod, doc(entry(1, licence_="MIT"))))
    arm("the removed fields target, status, reason and copy_from are unknown", all(("unknown field %s" % k) in bad_of(mod, doc(entry(1, **{k: "x"}))) for k in ("target", "status", "reason", "copy_from")))
    arm("a digest that is not sha256:<64 hex> is refused", "digest must be" in bad_of(mod, doc(entry(1, digest="sha256:abc"))))
    arm("a tag with a slash is refused", "tag is not a valid tag" in bad_of(mod, doc(entry(1, tag="a/b"))))
    arm("a source with a tag, a digest or a scheme is refused",
        all("source must be" in bad_of(mod, doc(entry(1, source=s))) for s in ("docker.io/acme/t:1", "https://docker.io/acme/t", "docker.io/acme/t@" + D("a"))))
    arm("a source without a registry host is refused", "needs a registry host" in bad_of(mod, doc(entry(1, source="acme/tool1"))))
    arm("an entry with neither tag nor digest and no note is refused", "needs a tag or a digest" in bad_of(mod, doc(entry(1, tag=None, digest=None))))
    arm("control: the same entry with a note is valid", V(doc(entry(1, tag=None, digest=None, note="Needs a subscription."))) == [])
    arm("a blank note does not excuse a missing tag and digest", "needs a tag or a digest" in bad_of(mod, doc(entry(1, tag=None, digest=None, note="  "))))
    arm("a note that is not text, or blank, is refused", all("note, when present" in bad_of(mod, doc(entry(1, note=n))) for n in ("", "   ", 5)))
    arm("a digest without digest_from is refused", "digest_from must be" in bad_of(mod, doc(entry(1, digest_from=None))))
    arm("a digest without a valid digest_read date is refused", "digest_read must be a date" in bad_of(mod, doc(entry(1, digest_read="yesterday"))))
    arm("control: a digest_read written as a YAML date is valid", V(yaml.safe_load("schema: 1\nimages:\n- {source: docker.io/a/b, tag: '1', digest: '%s', digest_from: registry, digest_read: 2026-12-23, licence: null, contents: null, used_by: [x], scope: [host], runs: default}\n" % D("a"))) == [])
    arm("the same image listed twice is refused", "listed twice" in bad_of(mod, doc(entry(1), entry(1))))
    arm("control: the same source at another tag is valid", V(doc(entry(1), entry(1, tag="2.0"))) == [])
    arm("same_digest_at equal to source, or with a tag, is refused",
        "same_digest_at must be another repository" in bad_of(mod, doc(entry(1, same_digest_at="docker.io/acme/tool1"))) and "same_digest_at must be another repository" in bad_of(mod, doc(entry(1, same_digest_at="quay.io/acme/t:1"))))
    arm("same_digest_at on an entry without a digest is refused", "needs a digest to check against" in bad_of(mod, doc(entry(1, digest=None, digest_from=None, digest_read=None, same_digest_at="quay.io/acme/tool1"))))
    arm("control: same_digest_at as another repository is valid", V(doc(entry(1, same_digest_at="quay.io/acme/tool1"))) == [])
    arm("the wrong schema is refused", "schema must be 1" in bad_of(mod, doc(entry(1), schema=2)))
    arm("an empty image list is refused", "non-empty list" in bad_of(mod, doc()))
    arm("licence must be an SPDX-like id", "licence must be an SPDX id" in bad_of(mod, doc(entry(1, licence="the MIT licence"))))
    arm("contents with the removed reviewed field is refused", "exactly base, gpl, summary" in bad_of(mod, doc(entry(1, contents=dict(contents, reviewed=False)))))
    arm("contents with gpl outside yes/no/unknown is refused", "contents.gpl must be" in bad_of(mod, doc(entry(1, contents=dict(contents, gpl="maybe")))))
    arm("used_by must be a non-empty list", "used_by must be" in bad_of(mod, doc(entry(1, used_by=[]))))
    arm("scope outside host/tenant is refused", "scope must be" in bad_of(mod, doc(entry(1, scope=["cloud"]))))
    arm("runs outside default/feature/named-only is refused", "runs must be one of" in bad_of(mod, doc(entry(1, runs="always"))))
    arm("also_named_as must be a list of names", "also_named_as must be" in bad_of(mod, doc(entry(1, also_named_as="x"))))

    # ---- the committed list ---------------------------------------------------------------------------------------
    real = yaml.safe_load(open(LIST, encoding="utf-8"))
    arm("the committed list is valid", V(real) == [], bad_of(mod, real))
    arm("the committed list has 100+ entries", len(real["images"]) >= 100, str(len(real["images"])))
    removed = {"target", "target_prefix", "status", "reason", "copy_from"}
    arm("the committed list carries none of the removed fields", not (removed & set(real)) and not any(removed & set(x) for x in real["images"]) and not any("reviewed" in (x["contents"] or {}) for x in real["images"]))
    arm("the committed list has entries with a note and entries with same_digest_at", any(x.get("note") for x in real["images"]) and any(x.get("same_digest_at") for x in real["images"]))

    # ---- the CLI --------------------------------------------------------------------------------------------------
    mod2 = load_module(src_text, "third_party_images_cli")
    rc, out = cli(mod2, ["validate", "--list", LIST])
    arm("validate on the committed list exits 0 and says how many entries", rc == 0 and out.startswith("valid:"), out)
    with tempfile.TemporaryDirectory() as t:
        broken = os.path.join(t, "images.yaml")
        yaml.safe_dump(doc(entry(1, digest="sha256:abc")), open(broken, "w"))
        rc, out = cli(mod2, ["validate", "--list", broken])
        arm("validate on a broken list exits 1 and names the problem", rc == 1 and "INVALID" in out and "digest must be" in out, out)

    # ---- the workflow ---------------------------------------------------------------------------------------------
    w = yaml.safe_load(wf_text)
    trig = w.get(True) or w.get("on")
    jobs = w["jobs"]
    arm("the workflow runs on pull_request and push only: no dispatch, no schedule", set(trig) == {"pull_request", "push"}, str(set(trig)))
    code = "\n".join(l for l in wf_text.splitlines() if not l.lstrip().startswith("#"))
    arm("the workflow's permissions are read-only and no job asks for more", w["permissions"] == {"contents": "read"} and not any("permissions" in j for j in jobs.values()) and "write" not in code, code)
    arm("no registry client and no login: no crane, no docker, no ghcr.io", not re.search(r"crane|docker |ghcr\.io|packages", code), code)
    steps = "\n".join(str(s.get("run", "")) for j in jobs.values() for s in j["steps"])
    arm("the job validates the list and runs this test", "third_party_images.py validate" in steps and "third_party_images_test.py" in steps)
    uses = re.findall(r"uses:\s*(\S+)", wf_text)
    arm("every action is pinned to a 40-hex commit", uses and all(re.search(r"@[0-9a-f]{40}$", u) for u in uses), str(uses))
    reqs = open(os.path.join(ROOT, "third-party-images", "requirements.txt"), encoding="utf-8").read()
    arm("PyYAML is installed with --require-hashes, wheels only, from the requirements file, and nothing else with pip",
        re.search(r"pip install[^\n]*--require-hashes[^\n]*--only-binary :all:[^\n]*-r third-party-images/requirements\.txt", steps) and all("--require-hashes" in l for l in steps.splitlines() if "pip install" in l))
    arm("the requirements file pins one version with a sha256 hash for each of three wheels and nothing unhashed",
        len(re.findall(r"--hash=sha256:[0-9a-f]{64}", reqs)) == 3 and re.findall(r"^[A-Za-z]\S*==\S+", reqs, re.M) == ["pyyaml==" + re.search(r"pyyaml==(\S+)", reqs).group(1)])
    arm("the old names are gone: no image-mirror or image_mirror in the workflow, the script or the requirements", not re.search(r"image[-_]mirror", wf_text + src_text + reqs))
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
        ("M1 unknown fields accepted", [("if k not in REQUIRED and k not in OPTIONAL:", "if False:")], "an unknown field (a typo) is refused"),
        ("M2 the removed fields still allowed", [('OPTIONAL = ("digest_from", "digest_read", "same_digest_at", "also_named_as", "note")', 'OPTIONAL = ("digest_from", "digest_read", "same_digest_at", "also_named_as", "note", "target", "status", "reason", "copy_from")')], "the removed fields target, status, reason and copy_from are unknown"),
        ("M3 digest format not checked", [("if dg is not None and (not isinstance(dg, str) or not DIGEST_RE.match(dg)):", "if False:")], "a digest that is not sha256:<64 hex> is refused"),
        ("M4 a note excuses nothing: neither tag nor digest passes", [('if e["tag"] is None and dg is None and not (isinstance(e.get("note"), str) and e["note"].strip()):', "if False:")], "an entry with neither tag nor digest and no note is refused"),
        ("M5 any note, even blank, excuses a missing tag", [('not (isinstance(e.get("note"), str) and e["note"].strip())', 'e.get("note") is None')], "a blank note does not excuse a missing tag and digest"),
        ("M6 same image twice accepted", [("if ident in seen_id:", "if False:")], "the same image listed twice is refused"),
        ("M7 same_digest_at may equal the source", [(' or sd == src:', ":")], "same_digest_at equal to source, or with a tag, is refused"),
        ("M8 same_digest_at needs no digest", [("elif dg is None:\n                bad(\"same_digest_at", "elif False:\n                bad(\"same_digest_at")], "same_digest_at on an entry without a digest is refused"),
        ("M9 digest_from not required", [('if e.get("digest_from") not in ("chart-pin", "registry"):', "if False:")], "a digest without digest_from is refused"),
        ("M10 contents may carry reviewed", [('set(c) != {"base", "gpl", "summary"}', 'not {"base", "gpl", "summary"} <= set(c)')], "contents with the removed reviewed field is refused"),
        ("M11 note not checked", [("if note is not None and (not isinstance(note, str) or not note.strip()):", "if False:")], "a note that is not text, or blank, is refused"),
        ("M12 scope not checked", [('if not isinstance(sc, list) or not sc or any(x not in SCOPES for x in sc):', "if False:")], "scope outside host/tenant is refused"),
        ("M13 an invalid list exits 0", [("    if errs:\n        print(\"INVALID", "    if False:\n        print(\"INVALID")], "validate on a broken list exits 1 and names the problem"),
        ("M14 schema not checked", [('if doc.get("schema") != 1:', "if False:")], "the wrong schema is refused"),
    ]
    MUT_WF = [
        ("W1 a write permission is added", [("permissions:\n  contents: read\n", "permissions:\n  contents: read\n  packages: write\n")], "the workflow's permissions are read-only and no job asks for more"),
        ("W2 a manual dispatch is added", [("on:\n  pull_request:", "on:\n  workflow_dispatch:\n  pull_request:")], "the workflow runs on pull_request and push only: no dispatch, no schedule"),
        ("W3 a schedule is added", [("on:\n  pull_request:", 'on:\n  schedule:\n    - cron: "0 3 * * *"\n  pull_request:')], "the workflow runs on pull_request and push only: no dispatch, no schedule"),
        ("W4 a registry client comes back", [("      - name: Validate the list", "      - name: Copy\n        run: crane copy a b\n      - name: Validate the list")], "no registry client and no login: no crane, no docker, no ghcr.io"),
        ("W5 an action floats", [("actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1", "actions/checkout@v7")], "every action is pinned to a 40-hex commit"),
        ("W6 PyYAML installed without hashes", [("pip install --quiet --require-hashes --only-binary :all: -r third-party-images/requirements.txt", "pip install --quiet pyyaml")], "PyYAML is installed with --require-hashes, wheels only, from the requirements file, and nothing else with pip"),
        ("W7 the validate step is dropped", [("/tmp/venv/bin/python -I .github/scripts/third_party_images.py validate", "true")], "the job validates the list and runs this test"),
        ("W8 an old name comes back", [("# NOT reusable: validates", "# image-mirror NOT reusable: validates")], "the old names are gone: no image-mirror or image_mirror in the workflow, the script or the requirements"),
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
        caught = guard in failed
        print("  %s %s -> %s" % ("caught" if caught else "NOT CAUGHT", name, "failed arm: " + guard if caught else "failed: %s" % failed))
        if not caught:
            mut_bad.append(name)
    if bad or mut_bad:
        print("FAILED: %d arm(s), %d mutation(s) not caught" % (len(bad), len(mut_bad)))
        return 1
    print("all arms pass; all %d mutations caught" % (len(MUT_SRC) + len(MUT_WF)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
