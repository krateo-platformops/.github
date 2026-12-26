#!/usr/bin/env python3
"""This repository's root Markdown files: relative links resolve, and the dead-org ban holds.

    python3 .github/scripts/root_md.py [repo-root]

CONTRIBUTING.md and the other root *.md files are the contract three organisations read, and no other check opens
them: lint-docs reads a consumer's docs bundle (README.md, docs/, examples/), not these. For every root *.md:
  - every inline link `[text](target)` that is not a URL, a mailto or an anchor names a file or directory that
    exists inside the repository. A link inside inline code or a fenced block is text, not a link, and is skipped.
  - the ban lint-docs applies (`krateoplatformops/`, `github.com/braghettos`), honouring the same
    `<!-- lint-docs: allow-banned -->` marker. The ban is lint-docs' own code, read out of lint-docs.yaml at run
    time, so the two cannot drift apart.
Exits 1 on a finding. Exits 2 when there is no root *.md or the ban cannot be read out of lint-docs.yaml: a check
that read nothing has checked nothing.
"""
import os
import re
import sys
import textwrap
import urllib.parse

LINK = re.compile(r"\[[^\]]*\]\(([^)#\s]+)(?:#[^)]*)?\)")
FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
CODE_SPAN = re.compile(r"(`+)(?:.+?)\1")
EXTERNAL = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")


def void(msg):
    print("VOID (broken measurement, not a pass): " + msg)
    sys.exit(2)


def load_ban(root):
    """BANNED and banned_hits, executed from lint-docs.yaml's inline checker."""
    path = os.path.join(root, ".github", "workflows", "lint-docs.yaml")
    try:
        text = open(path).read()
    except OSError as e:
        void("cannot read %s: %s" % (path, e))
    blocks = re.findall(r"python3 - <<'PYEOF'\n(.*?)\n[ \t]*PYEOF\n", text, re.S)
    if len(blocks) != 1:
        void("lint-docs.yaml does not hold exactly one inline checker")
    body = textwrap.dedent(blocks[0])
    start, end = body.find("BANNED = "), body.find("def check_banned")
    if start < 0 or end < start:
        void("lint-docs.yaml's checker has no BANNED ... check_banned region to read the ban from")
    ns = {"re": re}
    exec(body[start:end], ns)
    if not ns.get("BANNED") or not callable(ns.get("banned_hits")):
        void("lint-docs.yaml's ban region defines no BANNED list or banned_hits")
    return ns


def links(text):
    """(line number, target) of every inline link outside code."""
    out, fence = [], None
    for n, line in enumerate(text.splitlines(), 1):
        m = FENCE.match(line)
        if fence is None and m:
            fence = m.group(1)
            continue
        if fence is not None:
            bare = line.strip()
            if m and set(bare) == {fence[0]} and len(bare) >= len(fence):
                fence = None
            continue
        for lm in LINK.finditer(CODE_SPAN.sub("", line)):
            out.append((n, lm.group(1)))
    return out


def main():
    root = os.path.realpath(sys.argv[1] if len(sys.argv) > 1 else ".")
    files = sorted(f for f in os.listdir(root) if f.endswith(".md") and os.path.isfile(os.path.join(root, f)))
    if not files:
        void("no *.md at the root of %s" % root)
    ban = load_ban(root)
    errors, notices, checked = [], [], 0
    for name in files:
        text = open(os.path.join(root, name), encoding="utf-8", errors="replace").read()
        for n, target in links(text):
            if EXTERNAL.match(target):
                continue
            checked += 1
            rel = urllib.parse.unquote(target.split("?", 1)[0])
            resolved = os.path.realpath(os.path.join(root, rel))
            if resolved != root and not resolved.startswith(root + os.sep):
                errors.append((name, n, "link '%s' leaves the repository" % target))
            elif not os.path.exists(resolved):
                errors.append((name, n, "broken relative link '%s'" % target))
        for n, b, exempt in ban["banned_hits"](text):
            if exempt:
                notices.append((name, n, "banned reference '%s' allowed by its lint-docs: allow-banned marker" % b))
            else:
                errors.append((name, n, "banned reference '%s' (dead org); if this line cites it rather than points "
                                        "at it, mark the line <!-- lint-docs: allow-banned -->" % b))
    for f, n, msg in notices:
        print("::notice file=%s,line=%d::%s:%d: %s" % (f, n, f, n, msg))
    for f, n, msg in errors:
        print("::error file=%s,line=%d::%s:%d: %s" % (f, n, f, n, msg))
    print("root markdown: %d file(s) (%s), %d relative link(s) checked, %d error(s), %d allowed citation(s)"
          % (len(files), ", ".join(files), checked, len(errors), len(notices)))
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
