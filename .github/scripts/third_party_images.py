#!/usr/bin/env python3
"""Third-party images: validate the list of third-party images that our charts run.

    python3 -I .github/scripts/third_party_images.py validate [--list third-party-images/images.yaml]

The list is third-party-images/images.yaml; third-party-images/README.md says what it means. Needs PyYAML.

validate  exit 0 when the list is well formed, 1 with every problem printed, 2 when it cannot be read.
          It only reads the list: nothing here talks to a registry or copies an image.
"""
import argparse
import datetime
import re
import sys

try:
    import yaml
except ImportError:  # pragma: no cover
    print("PyYAML is required by third_party_images.py", file=sys.stderr)
    sys.exit(2)

RUNS = ("default", "feature", "named-only")
SCOPES = ("host", "tenant")
GPL = ("yes", "no", "unknown")
DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
TAG_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]{0,127}$")
REPO_RE = re.compile(r"^[a-z0-9]([a-z0-9.-]*[a-z0-9])?(:[0-9]+)?(/[a-z0-9]+([._-][a-z0-9]+)*)+$")
SPDX_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.+-]*$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
REQUIRED = ("source", "tag", "digest", "licence", "contents", "used_by", "scope", "runs")
OPTIONAL = ("digest_from", "digest_read", "same_digest_at", "also_named_as", "note")


def load(path):
    try:
        with open(path, encoding="utf-8") as f:
            return yaml.safe_load(f)
    except (OSError, yaml.YAMLError) as e:
        print("cannot read %s: %s" % (path, e), file=sys.stderr)
        sys.exit(2)


def validate(doc):
    """Every problem found, as a list of strings. An empty list means the list is well formed."""
    errs = []
    if not isinstance(doc, dict):
        return ["the file is not a mapping"]
    if doc.get("schema") != 1:
        errs.append("schema must be 1")
    imgs = doc.get("images")
    if not isinstance(imgs, list) or not imgs:
        errs.append("images must be a non-empty list")
        return errs
    seen_id = {}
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
        if dg is not None:
            if e.get("digest_from") not in ("chart-pin", "registry"):
                bad("digest_from must be chart-pin or registry")
            d = e.get("digest_read")
            ds = d.isoformat() if isinstance(d, datetime.date) else d
            if not isinstance(ds, str) or not DATE_RE.match(ds):
                bad("digest_read must be a date YYYY-MM-DD")
        if e["tag"] is None and dg is None and not (isinstance(e.get("note"), str) and e["note"].strip()):
            bad("an entry needs a tag or a digest, or a note that says why it has neither")
        sd = e.get("same_digest_at")
        if sd is not None:
            if not isinstance(sd, str) or not REPO_RE.match(sd) or "@" in sd or sd == src:
                bad("same_digest_at must be another repository, host/path, no tag or digest: %r" % (sd,))
            elif dg is None:
                bad("same_digest_at needs a digest to check against")
        an = e.get("also_named_as", [])
        if not isinstance(an, list) or not all(isinstance(x, str) and x for x in an):
            bad("also_named_as must be a list of names")
        lic = e["licence"]
        if lic is not None and (not isinstance(lic, str) or not SPDX_RE.match(lic)):
            bad("licence must be an SPDX id or null: %r" % (lic,))
        c = e["contents"]
        if c is not None:
            if not isinstance(c, dict) or set(c) != {"base", "gpl", "summary"}:
                bad("contents must be null or have exactly base, gpl, summary")
            else:
                if c["gpl"] not in GPL:
                    bad("contents.gpl must be one of yes/no/unknown")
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
        note = e.get("note")
        if note is not None and (not isinstance(note, str) or not note.strip()):
            bad("note, when present, must be text")
        ident = (src, e["tag"], dg)
        if ident in seen_id:
            bad("the same image is listed twice (also %s)" % seen_id[ident])
        seen_id[ident] = name
    return errs


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("command", choices=("validate",))
    ap.add_argument("--list", default="third-party-images/images.yaml")
    a = ap.parse_args(argv)
    doc = load(a.list)
    errs = validate(doc)
    if errs:
        print("INVALID: %d problem(s)" % len(errs))
        for x in errs:
            print("  " + x)
        return 1
    print("valid: %d entries" % len(doc["images"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
