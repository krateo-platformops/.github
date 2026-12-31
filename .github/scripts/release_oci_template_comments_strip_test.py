#!/usr/bin/env python3
"""release-oci.yaml: the `template_comments_strip` input. Both statements of the packaging step are cut out of the workflow between
their BEGIN/END markers and run as written, around a loop over made-up charts.

  1. false: no chart is touched and nothing is logged.
  2. true, one chart with a comment and one without: both pass, the first is changed, the second is not, each is reported.
  3. true, no chart with a comment: exit 1, the error says that the option did nothing.
  4. true, a template that cannot be read: exit 1 with the file's name, also when another chart had a comment.
  5. The input is a boolean, not required, default false; the action is pinned by a full commit.

Run from the repository root:  python3 -I .github/scripts/release_oci_template_comments_strip_test.py [ROOT]
"""
import os
import re
import subprocess
import sys
import tempfile

ROOT = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else ".")
with open(os.path.join(ROOT, ".github/workflows/release-oci.yaml"), encoding="utf-8") as fh:
    TEXT = fh.read()
SCRIPT = os.path.join(ROOT, ".github/actions/template-comments-strip/template_comments_strip.py")
EXPECTED_ARMS = 7
bad, ran = [], []


def check(label, ok):
    ran.append(label)
    print("%s %s" % ("ok  " if ok else "FAIL", label))
    if not ok:
        bad.append(label)


def block(name):
    m = re.search(r"^ *# BEGIN %s\n(.*?)^ *# END %s\n" % (re.escape(name), re.escape(name)), TEXT, re.S | re.M)
    if not m:
        print("UNREADABLE SUITE: no block " + name)
        sys.exit(2)
    return m.group(1)


def run(flag, *templates):
    root = tempfile.mkdtemp(prefix="tcs-oci-")
    dirs = []
    for i, text in enumerate(templates):
        d = os.path.join(root, "c%d" % i)
        os.makedirs(d + "/templates")
        with open(d + "/templates/t.yaml", "w", encoding="utf-8") as fh:
            fh.write(text)
        dirs.append(d)
    script = ("set -euo pipefail\ncharts=(%s)\nfor d in \"${charts[@]}\"; do\n%s\ndone\n%s\necho PUSH\n"
              % (" ".join(dirs), block("template_comments_strip"), block("template_comments_strip total")))
    env = dict(PATH=os.environ["PATH"], TEMPLATE_COMMENTS_STRIP=flag, TEMPLATE_COMMENTS_STRIP_PY=SCRIPT, SRC_URL="https://github.com/o/r")
    r = subprocess.run(["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", script], capture_output=True, text=True, env=env)
    out = []
    for d in dirs:
        with open(d + "/templates/t.yaml", encoding="utf-8") as fh:
            out.append(fh.read())
    return r.returncode, r.stdout + r.stderr, out


WITH, WITHOUT, BROKEN = "{{/* words */}}\nx: 1\n", "x: 1\n", "x: {{ .Values.a\n"
rc, log, out = run("false", WITH, WITHOUT)
check("false: nothing touched, nothing logged", rc == 0 and log == "PUSH\n" and out == [WITH, WITHOUT])
rc, log, out = run("true", WITH, WITHOUT)
check("true: a chart with and one without pass", rc == 0 and log.endswith("PUSH\n") and "emptied 1 comment(s)" in log and "no comment found" in log)
check("true: only the first chart changes", "words" not in out[0] and out[0].endswith("x: 1\n") and out[1] == WITHOUT)
rc, log, out = run("true", WITHOUT, WITHOUT)
check("true: no chart with a comment fails before the push", rc == 1 and "PUSH" not in log and "the option did nothing" in log)
rc, log, out = run("true", WITH, BROKEN)
check("true: an unreadable template fails", rc == 1 and "PUSH" not in log and "t.yaml: an action without an end" in log)
check("the input is a boolean with default false", re.search(
    r"^      template_comments_strip:\n(?:        .*\n)*?        required: false\n        type: boolean\n        default: false\n", TEXT, re.M) is not None)
check("the action is pinned by a full commit and its path reaches the step", re.search(
    r"actions/template-comments-strip@[0-9a-f]{40} # ", TEXT) is not None and "TEMPLATE_COMMENTS_STRIP_PY: ${{ steps.comments.outputs.path }}" in TEXT)
print("arms: %d of %d" % (len(ran), EXPECTED_ARMS))
if len(ran) != EXPECTED_ARMS:
    sys.exit(2)
sys.exit(1 if bad else 0)
