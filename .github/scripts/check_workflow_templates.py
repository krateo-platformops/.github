#!/usr/bin/env python3
"""Validate the starter workflow templates in workflow-templates/*.yml against the reusables they call.

A parse-only check cannot see a template that is valid YAML and wrong (a misspelled `with:` key, a choice whose
default is not among its options), so each template is compared with the reusable's real schema, read at the ref the
template names - not at main, unless the template itself names main.

Rules, per template file:
  R1  the file parses as YAML and is a mapping with `jobs`
  R2  every key under a calling job's `with:` is an input the reusable declares under on.workflow_call.inputs
  R3  every input the reusable declares `required: true` is present in that `with:`
  R4  every workflow_dispatch input of `type: choice` has its `default` (if any) among its `options`

Only calls of krateo-platformops/.github/.github/workflows/<X>@<ref> are resolved; any other `uses:` is listed as
SKIPPED, never silently passed. A floating ref (a branch name rather than a tag/SHA) is printed, because the template's
validity is then a function of when the check ran.

  python3 -I .github/scripts/check_workflow_templates.py [ROOT]    check ROOT/workflow-templates (network)
  python3 -I .github/scripts/check_workflow_templates.py --self-test   offline fixture arms
Env: GITHUB_TOKEN / GH_TOKEN is used for the fetch when set.
"""
import json, os, re, sys, tempfile, urllib.request, urllib.error
import yaml

SELF = "krateo-platformops/.github"
USES_RE = re.compile(r"^%s/\.github/workflows/([A-Za-z0-9._-]+\.ya?ml)@(.+)$" % re.escape(SELF))
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
TAG_RE = re.compile(r"^v?\d+(\.\d+)*$")


class FetchError(Exception):
    pass


def fetch_reusable(name, ref):
    """Text of .github/workflows/<name> at <ref> in SELF. Raises FetchError - never returns empty on failure."""
    url = "https://api.github.com/repos/%s/contents/.github/workflows/%s?ref=%s" % (SELF, name, ref)
    hdr = {"Accept": "application/vnd.github.raw+json", "User-Agent": "workflow-templates-check"}
    tok = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if tok:
        hdr["Authorization"] = "Bearer " + tok
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=hdr), timeout=30) as r:
            text = r.read().decode("utf-8")
    except (urllib.error.URLError, OSError) as e:
        raise FetchError("%s@%s: %s" % (name, ref, e))
    if not text.strip():
        raise FetchError("%s@%s: empty body" % (name, ref))
    return text


def on_block(doc):
    # PyYAML (YAML 1.1) reads the bare key `on` as boolean True.
    if not isinstance(doc, dict):
        return {}
    v = doc.get("on", doc.get(True))
    return v if isinstance(v, dict) else {}


def declared_inputs(text, label):
    """(inputs dict, error). An error means the schema could not be read - never an empty schema."""
    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError as e:
        return None, "reusable %s does not parse: %s" % (label, str(e).splitlines()[0])
    wc = on_block(doc).get("workflow_call")
    if wc is None and "workflow_call" not in on_block(doc):
        return None, "reusable %s has no on.workflow_call" % label
    ins = (wc or {}).get("inputs") or {}
    if not isinstance(ins, dict):
        return None, "reusable %s: workflow_call.inputs is not a mapping" % label
    return ins, None


def norm(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    return str(v)


def check_text(fname, text, fetch, out):
    """Return a list of violation strings; append informational lines to out."""
    v = []
    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError as e:
        return ["%s: R1 does not parse as YAML: %s" % (fname, str(e).splitlines()[0])]
    if not isinstance(doc, dict) or not isinstance(doc.get("jobs"), dict):
        return ["%s: R1 not a workflow mapping with `jobs`" % fname]
    # R4
    wd = on_block(doc).get("workflow_dispatch")
    for k, spec in ((wd or {}).get("inputs") or {}).items():
        if isinstance(spec, dict) and spec.get("type") == "choice":
            opts = [norm(o) for o in (spec.get("options") or [])]
            if not opts:
                v.append("%s: R4 workflow_dispatch input %r is a choice with no options" % (fname, k))
            elif "default" in spec and norm(spec["default"]) not in opts:
                v.append("%s: R4 workflow_dispatch input %r default %r not in options %s"
                         % (fname, k, norm(spec["default"]), opts))
    cache = {}
    for job, jd in doc["jobs"].items():
        uses = jd.get("uses") if isinstance(jd, dict) else None
        if not uses:
            continue
        m = USES_RE.match(str(uses).split("#")[0].strip())
        if not m:
            out.append("SKIPPED %s job %s: uses %s (not a %s reusable)" % (fname, job, uses, SELF))
            continue
        name, ref = m.group(1), m.group(2).strip()
        kind = "pinned" if SHA_RE.match(ref) or TAG_RE.match(ref) else "FLOATING"
        out.append("%s job %s: %s@%s (%s%s)" % (fname, job, name, ref, kind,
                   "; validity depends on when this check ran" if kind == "FLOATING" else ""))
        if (name, ref) not in cache:
            try:
                cache[(name, ref)] = declared_inputs(fetch(name, ref), "%s@%s" % (name, ref))
            except FetchError as e:
                cache[(name, ref)] = (None, "could not fetch reusable: %s" % e)
        ins, err = cache[(name, ref)]
        if err:
            v.append("%s: job %s: UNVERIFIABLE %s" % (fname, job, err))
            continue
        w = jd.get("with") or {}
        if not isinstance(w, dict):
            v.append("%s: job %s: `with:` is not a mapping" % (fname, job))
            continue
        for key in w:
            if key not in ins:
                v.append("%s: job %s: R2 key %r is not an input of %s@%s (declared: %s)"
                         % (fname, job, key, name, ref, ", ".join(sorted(ins)) or "none"))
        for key, spec in ins.items():
            if isinstance(spec, dict) and spec.get("required") is True and key not in w:
                v.append("%s: job %s: R3 required input %r of %s@%s is missing" % (fname, job, key, name, ref))
    return v


def check_dir(root, fetch):
    d = os.path.join(root, "workflow-templates")
    files = sorted(f for f in os.listdir(d) if f.endswith(".yml"))
    out, viol = [], []
    for f in files:
        with open(os.path.join(d, f), encoding="utf-8") as fh:
            viol += check_text(f, fh.read(), fetch, out)
    return files, out, viol


# ---------------------------------------------------------------- self-test
REUSABLE = """\
on:
  workflow_call:
    inputs:
      tag: {type: string, default: ""}
      announce: {type: string, required: true}
      slack: {type: boolean, default: true}
jobs: {x: {runs-on: ubuntu-latest, steps: [{run: "true"}]}}
"""
CALL = "krateo-platformops/.github/.github/workflows/rn.yaml@%s"


def tpl(with_lines="      announce: auto\n      tag: x", uses=None, dispatch=None):
    dispatch = dispatch if dispatch is not None else (
        "      mode:\n        type: choice\n        default: a\n        options: [a, b]")
    return ("name: t\non:\n  workflow_dispatch:\n    inputs:\n%s\njobs:\n  j:\n    uses: %s\n    with:\n%s\n"
            % (dispatch, uses or CALL % "1.2.3", with_lines))


def self_test():
    seen = []

    def fetch(name, ref):
        seen.append((name, ref))
        if name != "rn.yaml":
            raise FetchError("no such reusable " + name)
        if ref == "broken":
            return "on: [: not yaml"
        return REUSABLE

    results, bad = [], []

    def arm(label, text, want_substr, f=fetch):
        out = []
        v = check_text("fx.yml", text, f, out)
        if want_substr is None:
            ok = (v == [])
        else:  # must be rejected, and for exactly the named rule and nothing else
            ok = len(v) >= 1 and all(want_substr in x for x in v)
        print("%s %s%s" % ("ok  " if ok else "FAIL", label, "" if ok else "\n      got: %r" % v))
        results.append(ok)
        if not ok:
            bad.append(label)
        return v, out

    # Constructed positive control: clean in all four rules.
    arm("control: clean template accepted", tpl(), None)
    arm("control: required input only, optional omitted", tpl("      announce: auto"), None)
    # R1
    arm("R1: invalid YAML rejected", "on: [unclosed\njobs: {", "R1")
    arm("R1: valid YAML but no jobs rejected", "name: x\non: push\n", "R1")
    # R2: a template identical to the control except one misspelled key. Parses fine - the parse-only gate passes it.
    v, _ = arm("R2: misspelled with: key rejected", tpl("      announce: auto\n      tagg: x"), "R2")
    ok = any("'tagg'" in x for x in v)
    print("%s R2: violation names the key" % ("ok  " if ok else "FAIL")); results.append(ok)
    if not ok: bad.append("R2 names key")
    # R3
    arm("R3: missing required input rejected", tpl("      tag: x"), "R3")
    # R4: default not in options, everything else the control.
    arm("R4: choice default not in options rejected",
        tpl(dispatch="      mode:\n        type: choice\n        default: c\n        options: [a, b]"), "R4")
    arm("R4: unquoted bool option vs string default is compared as the same value",
        tpl(dispatch="      mode:\n        type: choice\n        default: \"true\"\n        options: [auto, true, false]"),
        None)
    arm("R4: non-choice input with odd default not flagged",
        tpl(dispatch="      n:\n        type: string\n        default: zzz"), None)
    # Ref handling: the fetch must be made at the ref the template names.
    seen.clear()
    arm("ref: fetched at the named ref", tpl(uses=CALL % "9.9.9"), None)
    ok = seen == [("rn.yaml", "9.9.9")]
    print("%s ref: fetch recorded %r" % ("ok  " if ok else "FAIL", seen)); results.append(ok)
    if not ok: bad.append("ref")
    _, out = arm("ref: floating @main is printed as FLOATING", tpl(uses=CALL % "main"), None)
    ok = any("FLOATING" in l for l in out)
    print("%s ref: floating label present" % ("ok  " if ok else "FAIL")); results.append(ok)
    if not ok: bad.append("floating")
    # An unreadable reusable must not read as clean.
    arm("unverifiable: unparseable reusable is a violation", tpl(uses=CALL % "broken"), "UNVERIFIABLE")
    arm("unverifiable: fetch failure is a violation",
        tpl(uses="krateo-platformops/.github/.github/workflows/nope.yaml@1.0.0"), "UNVERIFIABLE")
    # Other-org uses is skipped but reported.
    _, out = arm("skip: foreign uses not validated, but listed",
                 tpl(uses="actions/checkout@v4"), None)
    ok = any(l.startswith("SKIPPED") for l in out)
    print("%s skip: SKIPPED line present" % ("ok  " if ok else "FAIL")); results.append(ok)
    if not ok: bad.append("skip")
    # Directory driver: a bad file among good ones fails the run; the dir walk sees it.
    with tempfile.TemporaryDirectory() as d:
        os.makedirs(os.path.join(d, "workflow-templates"))
        for n, t in (("a.yml", tpl()), ("b.yml", tpl("      announce: auto\n      tagg: 1"))):
            with open(os.path.join(d, "workflow-templates", n), "w") as fh:
                fh.write(t)
        files, _, viol = check_dir(d, fetch)
        ok = files == ["a.yml", "b.yml"] and len(viol) == 1 and viol[0].startswith("b.yml")
        print("%s dir: only the bad file is reported (%r)" % ("ok  " if ok else "FAIL", viol)); results.append(ok)
        if not ok: bad.append("dir")
    print("%d arms, %d failed" % (len(results), len(bad)))
    return 1 if bad else 0


def main(argv):
    if "--self-test" in argv:
        return self_test()
    root = argv[0] if argv else "."
    files, out, viol = check_dir(root, fetch_reusable)
    for l in out:
        print(l)
    print("checked %d template(s): %s" % (len(files), ", ".join(files)))
    if not files:
        print("FAIL: no templates found - refusing to pass an empty set")
        return 1
    for x in viol:
        print("VIOLATION " + x)
    print("%d violation(s)" % len(viol))
    return 1 if viol else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
