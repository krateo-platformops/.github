#!/usr/bin/env python3
"""chart-creates: what a chart creates, as the value of the `krateo.io/creates` Chart.yaml annotation.

Usage: python3 -I chart_creates.py <chart-dir> [--max-lines N] [--max-bytes N]

Renders the chart with `helm template` (default values, hooks excluded, subcharts included, no cluster: `lookup` returns
nothing, and CRDs under crds/ are not rendered, so they are not counted) and prints one line per kind, sorted by group then
kind:

    2 apps/Deployment
    1 ConfigMap                              (a core kind has no group)
    1 rbac.authorization.k8s.io/Role

Output contract: exit 0 always for a chart that was looked at. Standard output is EITHER the lines (no trailing newline)
OR empty, which means "omit the annotation": the chart did not render, rendered nothing, or the answer is over the limits
(40 lines, 2048 bytes by default). A cut list would state a false total, so an over-limit answer is omitted, never
truncated. The reason goes to standard error as a `::notice::` line so the job log says why a chart has no annotation.
Exit 2 is a usage error (the chart directory is missing). The caller writes the annotation (or removes an authored one)
from this output; nothing is authored by a chart's maintainers.
"""
import os
import re
import subprocess
import sys

MAX_LINES, MAX_BYTES = 40, 2048
DOC_SPLIT = re.compile(r"^---[ \t]*$", re.M)
API = re.compile(r"^apiVersion:[ \t]*['\"]?([^\s'\"#]+)", re.M)
KIND = re.compile(r"^kind:[ \t]*['\"]?([^\s'\"#]+)", re.M)


def kinds(rendered):
    """(group, kind) -> count over the top-level apiVersion/kind of every document."""
    counts = {}
    for doc in DOC_SPLIT.split(rendered):
        api, kind = API.search(doc), KIND.search(doc)
        if not api or not kind:
            continue
        group = api.group(1).rsplit("/", 1)[0] if "/" in api.group(1) else ""
        counts[(group, kind.group(1))] = counts.get((group, kind.group(1)), 0) + 1
    return counts


def lines_of(counts):
    return [f"{n} {g + '/' if g else ''}{k}" for (g, k), n in sorted(counts.items())]


def main(argv):
    args, opts = [], {"--max-lines": MAX_LINES, "--max-bytes": MAX_BYTES}
    it = iter(argv)
    for a in it:
        if a in opts:
            try:
                opts[a] = int(next(it))
            except (StopIteration, ValueError):
                print(f"{a} needs a number", file=sys.stderr)
                return 2
        else:
            args.append(a)
    if len(args) != 1:
        print(__doc__.split("\n\n")[0], file=sys.stderr)
        return 2
    chart = args[0]
    if not os.path.isdir(chart):
        print(f"::error::chart-creates: {chart} is not a directory", file=sys.stderr)
        return 2
    p = subprocess.run(["helm", "template", "creates-probe", chart, "--no-hooks"], capture_output=True, text=True, check=False)
    if p.returncode != 0:
        reason = (p.stderr.strip().splitlines() or ["helm template failed"])[-1][:200]
        print(f"::notice::{chart}: krateo.io/creates omitted, the chart does not render with its default values ({reason})", file=sys.stderr)
        return 0
    out = lines_of(kinds(p.stdout))
    if not out:
        print(f"::notice::{chart}: krateo.io/creates omitted, the default render holds no resources", file=sys.stderr)
        return 0
    text = "\n".join(out)
    if len(out) > opts["--max-lines"] or len(text.encode()) > opts["--max-bytes"]:
        print(f"::notice::{chart}: krateo.io/creates omitted, {len(out)} kinds / {len(text.encode())} bytes is over the limit "
              f"({opts['--max-lines']} lines, {opts['--max-bytes']} bytes); a cut list would state a false total", file=sys.stderr)
        return 0
    sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
