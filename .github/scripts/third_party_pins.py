#!/usr/bin/env python3
"""Every third-party action this repository uses is pinned by commit, with its version as the comment.

    python3 .github/scripts/third_party_pins.py [repo-root]   # self-test and control, then the scan

A tag such as `actions/checkout@v5` moves when its owner moves it, so a caller that pins one of these reusables by
commit still ran whatever the tag pointed at that day (#192). So every `uses:` here whose owner is not
krateo-platformops or krateo-blueprints must be:
  - a 40-hex lowercase commit, not a tag, a branch or an abbreviated SHA;
  - commented `# vX.Y.Z` or `# X.Y.Z` (a pre-release suffix is allowed), the exact tag that commit carries, which is
    what lets Dependabot propose the next one.
Local `./...` uses and `docker://` images are out of scope. Org-owned calls are internal_pins.py's subject (this
repository) and krateo-blueprints/charts pinned-uses' (the other orgs). This script does not check that the comment
names the right tag for the commit: that needs the network, and the scan stays offline.

Exit 0 clean, 1 a floating or uncommented third-party use, 2 a broken measurement: no file scanned, no third-party
use found (a parser that matched nothing has checked nothing), or a self-test or control that misjudged.
"""
import glob
import os
import re
import sys
import tempfile

ORG_OWNERS = ("krateo-platformops", "krateo-blueprints")
USES = re.compile(r"""^\s*(?:-\s+)?uses:\s*(['"]?)([^'"\s#]+)\1\s*(?:#\s*(.*?))?\s*$""")
SHA = re.compile(r"^[0-9a-f]{40}$")
VERSION = re.compile(r"^v?\d+\.\d+\.\d+(?:-[0-9A-Za-z.]+)?$")


def third_party(target):
    if target.startswith("./") or target.startswith("docker://"):
        return False
    return target.split("/", 1)[0].lower() not in ORG_OWNERS


def problems(lines):
    """(line number, message, is-third-party-use) for every `uses:` line; message is None when it is fine."""
    out = []
    for n, line in enumerate(lines, 1):
        if line.lstrip().startswith("#"):
            continue
        m = USES.match(line)
        if not m or not third_party(m.group(2)):
            continue
        target, comment = m.group(2), (m.group(3) or "").strip()
        ref = target.rpartition("@")[2] if "@" in target else ""
        if not SHA.match(ref):
            out.append((n, "%s is at %r, not a 40-hex commit: pin third-party actions by commit" % (target, ref)))
        elif not VERSION.match(comment):
            out.append((n, "%s has comment %r; it needs `# vX.Y.Z`, the tag that commit carries" % (target, comment)))
        else:
            out.append((n, None))
    return out


def files_under(root):
    return sorted(glob.glob(os.path.join(root, ".github", "workflows", "*.y*ml"))
                  + glob.glob(os.path.join(root, ".github", "actions", "*", "action.y*ml"))
                  + glob.glob(os.path.join(root, "workflow-templates", "*.y*ml")))


def scan(root, quiet=False):
    files = files_under(root)
    if not files:
        print("FAILED MEASUREMENT: no workflow, action or template file under %s, so nothing was checked" % root)
        return 2
    failures, seen = [], 0
    for f in files:
        for n, msg in problems(open(f, encoding="utf-8").read().split("\n")):
            seen += 1
            if msg:
                failures.append("%s:%d: %s" % (os.path.relpath(f, root), n, msg))
    if not quiet:
        for x in failures:
            print("::error::" + x)
        print("%d file(s), %d third-party uses, %d not pinned" % (len(files), seen, len(failures)))
    if seen == 0:
        print("FAILED MEASUREMENT: %d file(s) read but no third-party uses matched, so the parser checked nothing" % len(files))
        return 2
    return 1 if failures else 0


def self_test():
    S = "3d3c42e5aac5ba805825da76410c181273ba90b1"
    refused = [
        "      - uses: actions/checkout@v7",
        "      - uses: actions/checkout@v7.0.1",
        "        uses: securego/gosec@master",
        "      - uses: actions/checkout@3d3c42e",
        "      - uses: actions/checkout@%s" % S,
        "      - uses: actions/checkout@%s # latest" % S,
        "      - uses: actions/checkout@%s # v7" % S,
        "      - uses: actions/checkout@%s # v7.0.1" % S.upper(),
        "      - uses: github/codeql-action/init@v4",
        '      - uses: "actions/checkout@v7"',
        "      - uses: actions/checkout",
    ]
    accepted = [
        "      - uses: actions/checkout@%s # v7.0.1" % S,
        "      - uses: aquasecurity/trivy-action@%s # 0.36.0" % S,
        "      - uses: github/codeql-action/init@%s # v4.39.7" % S,
        "      - uses: some/action@%s # v1.2.3-rc.1" % S,
        "      # - uses: actions/checkout@v7  (a comment)",
        "      - uses: ./.github/actions/chart-push",
        "      - uses: docker://alpine:3.20",
        "    uses: krateo-platformops/.github/.github/workflows/chart-images.yaml@main",
        "        uses: Krateo-Blueprints/charts/.github/actions/index-gate@main",
    ]
    bad = [l for l in refused if not any(p[1] for p in problems([l]))]
    bad += [l for l in accepted if any(p[1] for p in problems([l]))]
    for b in bad:
        print("FAIL: self-test misjudged: %s" % b.strip())
    # The control: the scan itself, not only problems(), must fail a tree with one floating use and pass its pinned twin.
    rcs = {}
    for label, line in (("floating", refused[0]), ("pinned", accepted[0])):
        with tempfile.TemporaryDirectory() as t:
            os.makedirs(os.path.join(t, ".github", "workflows"))
            open(os.path.join(t, ".github", "workflows", "w.yaml"), "w").write(
                "on: push\njobs:\n  j:\n    runs-on: ubuntu-latest\n    steps:\n%s\n" % line)
            rcs[label] = scan(t, quiet=True)
    if rcs != {"floating": 1, "pinned": 0}:
        print("FAIL: control: the scan returned %r, want floating=1 and pinned=0" % rcs)
        bad.append("control")
    if not bad:
        print("OK: self-test, %d planted floating or uncommented uses refused, %d accepted forms passed; "
              "control: a floating tree exits 1, its pinned twin 0" % (len(refused), len(accepted)))
    return 2 if bad else 0


if __name__ == "__main__":
    sys.exit(self_test() or scan(os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else ".")))
