#!/usr/bin/env python3
"""The index-gate release-oci pins REFUSES agent prompts, read from the pinned gate.sh itself.

gate_agreement_test.py proves release-oci's gate equals publish-chart's, and release_oci_index_test.py proves the
three krateo-blueprints/charts pins sit on one commit. Both assert AGREEMENT. A coordinated move of all three pins
to a charts commit whose gate.sh refuses nothing would pass every one of them: the guard silently un-guarded. This
check derives its verdict from CONTENT: it parses the index-gate commit out of release-oci.yaml (never hardcoded),
fetches gate.sh at that commit, and requires the three refusals the gate exists for (a prompt-file member, an Agent
with a systemMessage/systemMessageFrom, a chart sourced from krateo-agentiko).

Each refusal is keyed on its LOGIC, on code lines only (comments stripped, so a PROMPT-GUARD marker comment left
behind after the logic is deleted counts for nothing): a detector construct (the member-listing grep for prompt
files; the `kind: Agent` + systemMessage(From) awk test; the krateo-agentiko source grep) that is followed, within
a bounded window of code lines, by the line that turns the match into a refusal (`fail=1`).

Exit 0 pass, 1 FINDING (the pinned gate does not refuse a shape), 2 VOID (broken measurement: fetch failure, rate
limit, unparseable pin, missing/empty gate.sh, or a suite whose arm count is wrong). VOID is never a pass.

  python3 .github/scripts/gate_content_test.py [ROOT]
"""
import os, re, sys, types, urllib.request

ROOT = sys.argv[1] if len(sys.argv) > 1 else "."
RAW = "https://raw.githubusercontent.com/krateo-blueprints/charts/%s/%s"
GATE = ".github/actions/index-gate/gate.sh"
OLD_SHA = "f7efb919f4c8fbe37b01520e37790ab4b7404e63"  # a gate.sh with none of the refusals (6730 bytes; the fixed control)

# The number of arms this suite runs. A suite that silently stops running an arm looks exactly like a suite that
# passed, so the count is declared here and compared with the number actually executed (arms_guard, at the end).
# Adding or removing an arm means changing this number in the same commit, on purpose.
EXPECTED_ARMS = 14


def arms_guard(ran):
    """Print the count on every outcome; a mismatch is a broken instrument (exit 2, like VOID), never a finding."""
    print("arms: %d of %d" % (ran, EXPECTED_ARMS))
    if ran != EXPECTED_ARMS:
        print("UNREADABLE SUITE: it ran %d arms but declares %d. An arm was skipped or added, so a pass or a failure "
              "here says nothing about the arms that did not run. This is a broken instrument, not a failed check: "
              "do not edit the subject code to clear it; restore the arm, or change EXPECTED_ARMS if the arm list "
              "was changed on purpose." % (ran, EXPECTED_ARMS))
        sys.exit(2)


class Void(Exception):
    """The measurement itself is broken. Never a pass, never a finding."""


def parse_pin(release):
    pins = re.findall(r"uses:\s*krateo-blueprints/charts/\.github/actions/index-gate@([0-9a-f]{40})\b", release)
    if len(pins) != 1:
        raise Void("expected exactly one commit pin of krateo-blueprints/charts index-gate in release-oci.yaml, "
                   "found %d" % len(pins))
    return pins[0]


def fetch(sha, path):
    try:
        data = urllib.request.urlopen(RAW % (sha, path), timeout=30).read()
    except Exception as e:
        raise Void("cannot read %s at %s: %s" % (path, sha, e))
    if not data.strip():
        raise Void("an empty %s was read at %s" % (path, sha))
    return data


def code_lines(text):
    return [l for l in text.splitlines() if l.strip() and not l.lstrip().startswith("#")]


# shape name -> (detector regexes that must all appear, in order, on code lines; refusal window in code lines)
SHAPES = {
    "prompt-file": ([r"grep\b.*prompts.*\(ya\?ml\|md\)"], 6),
    "agent-systemMessage": ([r"kind:.*Agent", r"systemMessage\(From\)\?"], 16),
    "krateo-agentiko-source": ([r"grep\b.*krateo-agentiko/"], 6),
}


def shape_findings(gate, shapes=None):
    """Names of the refusal shapes the gate text does NOT implement."""
    shapes = SHAPES if shapes is None else shapes
    code = code_lines(gate)
    missing = []
    for name, (detectors, window) in shapes.items():
        ok = False
        for i, line in enumerate(code):
            if not re.search(detectors[0], line):
                continue
            j, good = i, True
            for d in detectors[1:]:  # remaining detector constructs follow the first, close by
                nxt = next((k for k in range(j, min(j + 8, len(code))) if re.search(d, code[k])), None)
                if nxt is None:
                    good = False
                    break
                j = nxt
            # the refusal must come before ANY OTHER shape's detector: a neighbour's `fail=1` is not this shape's
            others = [d[0][0] for n, d in shapes.items() if n != name]
            span = code[j:j + window]
            cut = next((k for k, l in enumerate(span) if any(re.search(o, l) for o in others)), len(span))
            if good and any("fail=1" in l for l in span[:cut]):
                ok = True
                break
        if not ok:
            missing.append(name)
    return missing


def measure(release, fetcher=fetch):
    """('pass'|'finding', message, missing) for release-oci.yaml's text; raises Void when unmeasurable."""
    sha = parse_pin(release)
    gate = fetcher(sha, GATE).decode("utf-8", "replace")
    missing = shape_findings(gate)
    if missing:
        return "finding", "index-gate %s does not refuse: %s" % (sha[:12], ", ".join(missing)), missing
    return "pass", "index-gate %s refuses a prompt file, an Agent with a systemMessage and a krateo-agentiko source" % sha[:12], []


CANNED_PASS = """\
set -euo pipefail
fail=0
for tgz in a; do
  prompt_files="$(grep -Ei '(^|/)prompts[^/]*\\.(ya?ml|md)$' <<< "$members" || true)"
  if [ -n "$prompt_files" ]; then
    fail=1
  fi
  while IFS= read -r member; do
    if awk 'function flush() { if (agent && sm) hit = 1 }
            /^kind:[ \\t]*Agent/ { agent = 1 }
            /^[ \\t]*systemMessage(From)?[ \\t]*:/ { sm = 1 }
            END { exit hit ? 0 : 1 }' < x; then
      agent_with_prompt="$member"
    fi
  done < <(y)
  if [ -n "$agent_with_prompt" ]; then
    fail=1
  fi
  agentiko_refs="$(echo | grep -Ei '^krateo-agentiko/' || true)"
  if [ -n "$agentiko_refs" ]; then
    fail=1
  fi
done
"""


def drop_shape(text, marker):
    """The canned gate with the refusing `fail=1` after the line containing marker removed."""
    out, armed = [], False
    for l in text.splitlines():
        if marker in l:
            armed = True
        if armed and "fail=1" in l and not l.lstrip().startswith("#"):
            armed = False
            continue
        out.append(l)
    return "\n".join(out) + "\n"


def run_arms(m, cache, release):
    """Run the four arms (plus canned shape arms) against measure namespace m; return {arm name: ok}."""
    res = {}
    cached = lambda sha, path: cache[(sha, path)] if (sha, path) in cache else cache.setdefault((sha, path), fetch(sha, path))
    cur = m.parse_pin(release)
    # arm 1: the current pin passes
    try:
        v = m.measure(release, cached)
        res["1 current pin passes"] = v[0] == "pass"
    except m.Void:
        res["1 current pin passes"] = False
    # arm 2: the OLD gate fails, and fails for every one of the three shapes (the discriminating arm)
    old_release = release.replace(cur, OLD_SHA)
    try:
        v = m.measure(old_release, cached)
        res["2 old SHA fails, all three shapes"] = (v[0] == "finding" and
                                                    sorted(v[2]) == ["agent-systemMessage", "krateo-agentiko-source", "prompt-file"])
    except m.Void:
        res["2 old SHA fails, all three shapes"] = False
    # arm 3: an absent or ambiguous pin is VOID
    bad = [release.replace(cur, "main"), "name: x\n", release + "\n" + release]
    ok3 = True
    for b in bad:
        try:
            m.measure(b, cached); ok3 = False
        except m.Void:
            pass
    res["3 unparseable pin is void"] = ok3
    # arm 4: fetch failures are VOID (a raised error, a 404, an empty file), and a void is not a finding
    def boom(sha, path): raise m.Void("simulated rate limit")
    def empty(sha, path): raise m.Void("an empty gate.sh was read")
    ok4 = True
    for f in (boom, empty):
        try:
            m.measure(release, f); ok4 = False
        except m.Void:
            pass
    res["4 fetch failure is void"] = ok4
    # arms 5-8: canned gates, the shapes one at a time
    res["5 canned full gate passes"] = m.shape_findings(CANNED_PASS) == []
    for n, (name, marker) in enumerate([("prompt-file", "prompt_files="), ("agent-systemMessage", "agent_with_prompt\" ]"),
                                         ("krateo-agentiko-source", "agentiko_refs=")], 6):
        res["%d canned gate without %s fails" % (n, name)] = m.shape_findings(drop_shape(CANNED_PASS, marker)) == [name]
    return res


def load(src):
    ns = types.SimpleNamespace()
    d = {"__name__": "mutant", "__file__": __file__}
    exec(compile(src, "<gate_content mutant>", "exec"), d)
    ns.__dict__.update({k: d[k] for k in ("measure", "shape_findings", "parse_pin", "Void", "SHAPES")})
    return ns


MUTANTS = [  # (name, old text, new text, the arm that must catch it)
    ("content check always passes", "    missing = shape_findings(gate)\n", "    missing = []\n", "2 old SHA fails"),
    ("fetch failure returns pass", "    gate = fetcher(sha, GATE).decode(\"utf-8\", \"replace\")\n",
     "    try:\n        gate = fetcher(sha, GATE).decode(\"utf-8\", \"replace\")\n    except Void:\n"
     "        return \"pass\", \"mutant\", []\n", "4 fetch failure"),
    ("prompt-file shape dropped from the required set", '    "prompt-file": ([r"grep\\b.*prompts.*\\(ya\\?ml\\|md\\)"], 6),\n', "", "2 old SHA fails"),
    ("agent shape dropped from the required set", '    "agent-systemMessage": ([r"kind:.*Agent", r"systemMessage\\(From\\)\\?"], 16),\n', "", "2 old SHA fails"),
    ("agentiko shape dropped from the required set", '    "krateo-agentiko-source": ([r"grep\\b.*krateo-agentiko/"], 6),\n', "", "2 old SHA fails"),
]


def main():
    try:
        release = open(os.path.join(ROOT, ".github", "workflows", "release-oci.yaml")).read()
    except OSError as e:
        print("VOID (broken measurement, not a finding): " + str(e)); sys.exit(2)
    src = open(__file__).read()
    cache, ran, bad = {}, 0, []
    try:
        res = run_arms(load(src), cache, release)  # also the mutation control: unmutated source, same environment
        for name, ok in res.items():
            ran += 1
            print("%s  arm %s" % ("ok  " if ok else "FAIL", name))
            if not ok: bad.append(name)
        ran += 1
        print("ok    control: the unmutated suite passes every arm in this environment" if not bad else "FAIL  control")
        for mname, old, new, arm in MUTANTS:
            if src.count(old) != 1:
                raise Void("mutant '%s' does not apply: its target text occurs %d times; the fixture cannot express it"
                           % (mname, src.count(old)))
            r = run_arms(load(src.replace(old, new)), cache, release)
            failed = [k for k, v in r.items() if not v]
            ran += 1
            if any(k.startswith(arm) for k in failed):
                print("ok    mutant caught by arm %s: %s" % (arm, mname))
            else:
                print("FAIL  mutant SURVIVED (arm %s did not fail): %s" % (arm, mname)); bad.append(mname)
        # the real verdict, once, last
        verdict = measure(release, lambda s, p: cache.get((s, p)) or fetch(s, p))
    except Void as e:
        print("VOID (broken measurement, not a finding): %s" % e); sys.exit(2)
    print("%s: %s" % ("PASS" if verdict[0] == "pass" else "FINDING", verdict[1]))
    if bad or verdict[0] != "pass":
        print("FAIL: " + ("the suite's own arms failed: %s" % bad if bad else "the pinned gate does not refuse agent prompts. "
              "Move the three charts pins to a commit whose gate.sh does."))
        arms_guard(ran) if not bad else None
        sys.exit(1)
    arms_guard(ran)


if __name__ == "__main__":
    main()
