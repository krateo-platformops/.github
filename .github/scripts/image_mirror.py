#!/usr/bin/env python3
"""Image mirror: validate the list of third-party images, plan a copy, and copy what is approved.

    python3 -I .github/scripts/image_mirror.py validate [--list image-mirror/images.yaml]
    python3 -I .github/scripts/image_mirror.py plan     [--list ...] [--json]
    python3 -I .github/scripts/image_mirror.py copy     [--list ...] [--dry-run] [--crane crane]

The list is image-mirror/images.yaml; image-mirror/README.md says what it means. Needs PyYAML.

validate  exit 0 when the list is well formed, 1 with every problem printed, 2 when it cannot be read.
plan      validates, then prints what a run would copy and why every other entry is skipped. Exit 0 or 1.
          With GITHUB_OUTPUT set it also writes `count=<number of entries to copy>`.
copy      validates, plans, and for each planned entry (status `approved`, nothing else):
            1. reads the digest at the source and refuses the whole run, before any write, if one differs
               from the list;
            2. copies the whole index by digest with crane (every platform and every attestation entry);
            3. reads the target back: its digest must equal the list and every child manifest must resolve.
          --dry-run does step 1 only and prints the copy it would make. Nothing is written without a plan
          entry, and the plan holds no entry that is not `approved`.

Why crane: one static binary that copies a manifest and its children byte for byte, so the digest does not
change, and that takes a digest as the source (the tag at the source may move, the digest may not).
"""
import argparse
import datetime
import json
import os
import re
import subprocess
import sys

try:
    import yaml
except ImportError:  # pragma: no cover
    print("PyYAML is required by image_mirror.py", file=sys.stderr)
    sys.exit(2)

PREFIX = "ghcr.io/krateo-platformops/mirror/"
STATUSES = ("waiting-licence", "approved", "exception")
RUNS = ("default", "feature", "named-only")
SCOPES = ("host", "tenant")
GPL = ("yes", "no", "unknown")
DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
TAG_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]{0,127}$")
REPO_RE = re.compile(r"^[a-z0-9]([a-z0-9.-]*[a-z0-9])?(:[0-9]+)?(/[a-z0-9]+([._-][a-z0-9]+)*)+$")
SPDX_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.+-]*$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
REQUIRED = ("source", "tag", "digest", "target", "licence", "contents", "used_by", "scope", "runs", "status")
OPTIONAL = ("digest_from", "digest_read", "copy_from", "also_named_as", "reason")


def load(path):
    try:
        with open(path, encoding="utf-8") as f:
            return yaml.safe_load(f)
    except (OSError, yaml.YAMLError) as e:
        print("cannot read %s: %s" % (path, e), file=sys.stderr)
        sys.exit(2)


def expected_target(e):
    """The one target an entry may have: prefix + path of the source + tag, or sha256-<hex> when it has no tag."""
    path = e["source"].split("/", 1)[1]
    tag = e["tag"] if e.get("tag") else "sha256-" + e["digest"].split(":", 1)[1]
    return PREFIX + path + ":" + tag


def validate(doc):
    """Every problem found, as a list of strings. An empty list means the list is well formed."""
    errs = []
    if not isinstance(doc, dict):
        return ["the file is not a mapping"]
    if doc.get("schema") != 1:
        errs.append("schema must be 1")
    if doc.get("target_prefix") != PREFIX:
        errs.append("target_prefix must be %s" % PREFIX)
    imgs = doc.get("images")
    if not isinstance(imgs, list) or not imgs:
        errs.append("images must be a non-empty list")
        return errs
    seen_target, seen_id = {}, {}
    for i, e in enumerate(imgs):
        name = "entry %d" % (i + 1)
        if not isinstance(e, dict):
            errs.append("%s: not a mapping" % name)
            continue
        name = "entry %d (%s:%s)" % (i + 1, e.get("source"), e.get("tag") or e.get("digest"))

        def bad(msg):
            errs.append("%s: %s" % (name, msg))

        for k in REQUIRED:
            if k not in e:
                bad("missing field %s" % k)
        for k in e:
            if k not in REQUIRED and k not in OPTIONAL:
                bad("unknown field %s" % k)
        if any(k not in e for k in REQUIRED):
            continue
        status = e["status"]
        if status not in STATUSES:
            bad("status must be one of %s, not %r" % ("/".join(STATUSES), status))
        src = e["source"]
        if not isinstance(src, str) or not REPO_RE.match(src) or "@" in src:
            bad("source must be host/path with no scheme, tag or digest: %r" % (src,))
            continue
        if "." not in src.split("/", 1)[0]:
            bad("source needs a registry host first: %r" % (src,))
        if e["tag"] is not None and (not isinstance(e["tag"], str) or not TAG_RE.match(e["tag"])):
            bad("tag is not a valid tag: %r" % (e["tag"],))
        dg = e["digest"]
        if dg is not None and (not isinstance(dg, str) or not DIGEST_RE.match(dg)):
            bad("digest must be sha256:<64 hex>: %r" % (dg,))
            dg = None
        if dg is None and status != "approved":
            pass  # unknown stays null; an approved entry cannot have it (below)
        if dg is not None:
            if e.get("digest_from") not in ("chart-pin", "registry"):
                bad("digest_from must be chart-pin or registry")
            d = e.get("digest_read")
            ds = d.isoformat() if isinstance(d, datetime.date) else d
            if not isinstance(ds, str) or not DATE_RE.match(ds):
                bad("digest_read must be a date YYYY-MM-DD")
        if e["tag"] is None and dg is None and status != "exception":
            bad("an entry needs a tag or a digest, or nothing identifies the image")
        cf = e.get("copy_from")
        if cf is not None:
            if not isinstance(cf, str) or not REPO_RE.match(cf) or "@" in cf or cf == src:
                bad("copy_from must be another repository, host/path, no tag or digest: %r" % (cf,))
            elif dg is None:
                bad("copy_from needs a digest to check against")
        an = e.get("also_named_as", [])
        if not isinstance(an, list) or not all(isinstance(x, str) and x for x in an):
            bad("also_named_as must be a list of names")
        lic = e["licence"]
        if lic is not None and (not isinstance(lic, str) or not SPDX_RE.match(lic)):
            bad("licence must be an SPDX id or null: %r" % (lic,))
        c = e["contents"]
        if c is not None:
            if not isinstance(c, dict) or set(c) != {"base", "gpl", "summary", "reviewed"}:
                bad("contents must be null or have exactly base, gpl, summary, reviewed")
            else:
                if c["gpl"] not in GPL:
                    bad("contents.gpl must be one of yes/no/unknown")
                if not isinstance(c["reviewed"], bool):
                    bad("contents.reviewed must be true or false")
                if not isinstance(c["base"], str) or not isinstance(c["summary"], str):
                    bad("contents.base and contents.summary must be text")
        ub = e["used_by"]
        if not isinstance(ub, list) or not ub or not all(isinstance(x, str) and x for x in ub):
            bad("used_by must be a non-empty list of names")
        sc = e["scope"]
        if not isinstance(sc, list) or not sc or any(x not in SCOPES for x in sc):
            bad("scope must be a non-empty list of host/tenant")
        if e["runs"] not in RUNS:
            bad("runs must be one of %s" % "/".join(RUNS))
        reason = e.get("reason")
        if reason is not None and (not isinstance(reason, str) or not reason.strip()):
            bad("reason, when present, must be text")
        if status == "exception":
            if not (isinstance(reason, str) and reason.strip()):
                bad("an exception needs a reason")
            if e["target"] is not None:
                bad("an exception has no target")
        else:
            if (e["tag"] or dg) and e["target"] != expected_target({"source": src, "tag": e["tag"], "digest": dg}):
                bad("target must be %s" % expected_target({"source": src, "tag": e["tag"], "digest": dg}))
            t = e["target"]
            if t is not None:
                if t in seen_target:
                    bad("target %s is also the target of %s" % (t, seen_target[t]))
                seen_target[t] = name
        if status == "approved":
            if not lic:
                bad("approved needs a licence")
            if not (isinstance(c, dict) and c.get("reviewed") is True):
                bad("approved needs contents that are reviewed")
            if dg is None:
                bad("approved needs a digest")
            if e["target"] is None:
                bad("approved needs a target")
        ident = (src, e["tag"], dg)
        if ident in seen_id:
            bad("the same image is listed twice (also %s)" % seen_id[ident])
        seen_id[ident] = name
    return errs


def plan(doc):
    """(to_copy, skipped): to_copy holds only entries whose status is exactly `approved`; skipped is [(entry, why)]."""
    to_copy, skipped = [], []
    for e in doc["images"]:
        s = e["status"]
        if s == "approved":
            to_copy.append(e)
        elif s == "waiting-licence":
            skipped.append((e, "waiting for a licence answer" + ("; note: " + e["reason"] if e.get("reason") else "")))
        elif s == "exception":
            skipped.append((e, "exception: " + e["reason"]))
        else:
            skipped.append((e, "unknown status %r" % s))
    return to_copy, skipped


def label(e):
    return "%s%s" % (e["source"], (":" + e["tag"]) if e["tag"] else "@" + (e["digest"] or "?")[:19])


def print_plan(to_copy, skipped, out=print):
    out("WOULD COPY: %d" % len(to_copy))
    for e in to_copy:
        out("  %s -> %s" % (label(e), e["target"]))
    out("SKIPPED: %d" % len(skipped))
    for e, why in skipped:
        out("  %s  [%s]  %s" % (label(e), e["status"], why))


class Refused(Exception):
    pass


def run_cmd(cmd):
    """Run a command; (exit code, stdout). Replaced in the tests."""
    p = subprocess.run(cmd, capture_output=True, text=True)
    return p.returncode, p.stdout.strip() if p.returncode == 0 else (p.stdout + p.stderr).strip()


def read_ref(e):
    """What is read at the source: copy_from by digest; else the digest when a chart pins it; else the tag (a moved tag is refused); else the digest."""
    if e.get("copy_from"):
        return e["copy_from"] + "@" + e["digest"]
    if e.get("digest_from") == "chart-pin":
        return e["source"] + "@" + e["digest"]  # the chart pulls the digest, so a tag that moved is not our concern
    if e["tag"]:
        return e["source"] + ":" + e["tag"]
    return e["source"] + "@" + e["digest"]


def check_source(e, crane):
    if e["status"] != "approved":
        raise Refused("%s is %s, not approved" % (label(e), e["status"]))
    if not e["digest"]:
        raise Refused("%s has no digest in the list" % label(e))
    rc, out = run_cmd([crane, "digest", read_ref(e)])
    if rc != 0:
        raise Refused("%s: the source did not answer: %s" % (read_ref(e), out))
    if out != e["digest"]:
        raise Refused("%s: the source serves %s, the list says %s; update the list in a reviewed change" % (read_ref(e), out, e["digest"]))


def copy_one(e, crane):
    if e["status"] != "approved":
        raise Refused("%s is %s, not approved" % (label(e), e["status"]))
    src = (e.get("copy_from") or e["source"]) + "@" + e["digest"]
    rc, out = run_cmd([crane, "copy", src, e["target"]])
    if rc != 0:
        raise Refused("copy %s -> %s failed: %s" % (src, e["target"], out))


def verify_target(e, crane):
    repo = e["target"].rsplit(":", 1)[0]
    rc, out = run_cmd([crane, "digest", e["target"]])
    if rc != 0 or out != e["digest"]:
        raise Refused("%s: the target serves %s, the list says %s" % (e["target"], out, e["digest"]))
    rc, body = run_cmd([crane, "manifest", repo + "@" + e["digest"]])
    if rc != 0:
        raise Refused("%s: the manifest does not resolve: %s" % (e["target"], body))
    try:
        children = json.loads(body).get("manifests", [])
    except ValueError:
        raise Refused("%s: the manifest is not JSON" % e["target"])
    for ch in children:
        rc, out = run_cmd([crane, "manifest", repo + "@" + ch["digest"]])
        if rc != 0:
            raise Refused("%s: child %s does not resolve: %s" % (e["target"], ch["digest"], out))
    return len(children)


def copy_all(doc, crane="crane", dry_run=False, out=print):
    to_copy, skipped = plan(doc)
    if not to_copy:
        out("nothing to copy: no entry is approved")
        return 0
    for e in to_copy:
        check_source(e, crane)  # all sources first: one difference refuses the run before any write
        out("source ok: %s serves %s" % (read_ref(e), e["digest"]))
    for e in to_copy:
        if dry_run:
            out("dry run: would copy %s@%s -> %s" % (e.get("copy_from") or e["source"], e["digest"], e["target"]))
            continue
        copy_one(e, crane)
        n = verify_target(e, crane)
        out("copied and verified: %s (%d child manifests)" % (e["target"], n))
    return len(to_copy)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("command", choices=("validate", "plan", "copy"))
    ap.add_argument("--list", default="image-mirror/images.yaml")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--crane", default="crane")
    a = ap.parse_args(argv)
    doc = load(a.list)
    errs = validate(doc)
    if errs:
        print("INVALID: %d problem(s)" % len(errs))
        for x in errs:
            print("  " + x)
        return 1
    n = len(doc["images"])
    if a.command == "validate":
        print("valid: %d entries" % n)
        return 0
    to_copy, skipped = plan(doc)
    if a.command == "plan":
        if a.json:
            print(json.dumps({"copy": [e["target"] for e in to_copy], "skipped": [{"image": label(e), "status": e["status"], "why": w} for e, w in skipped]}, indent=1))
        else:
            print_plan(to_copy, skipped)
        if os.environ.get("GITHUB_OUTPUT"):
            with open(os.environ["GITHUB_OUTPUT"], "a") as f:
                f.write("count=%d\n" % len(to_copy))
        return 0
    try:
        copy_all(doc, a.crane, a.dry_run)
    except Refused as r:
        print("REFUSED: %s" % r)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
