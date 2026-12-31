#!/usr/bin/env python3
"""chart-push's push.sh retries ghcr.io's tag read-after-write race and nothing else; push mode outputs the digest.

    python3 .github/actions/chart-push/push_test.py                  # every case and mutant below (needs pyyaml)
    python3 .github/actions/chart-push/push_test.py --stage DIR CASE # write CASE's stand-ins into DIR, print the digest

Part 1, the script. push.sh runs against a stand-in `helm` (each `helm push` follows a plan: succeed with a digest, fail
with the race on a digest, or fail with another error) and a stand-in `curl` (a registry with a Bearer token challenge
whose manifest or blob GET 404s until a chosen poll, and requires the token it issued). These are the 7 cases and 6
mutants of krateo-blueprints/rabbitmq-operator-blueprint hack/validate-push-chart.py at e22d03a02714e892791710dfad4beb3c9be6fc80
(sha256 7aa121f7a63202924a4ec504de0eb8a0f6e6a56eb41fc895e557707a6b6da874), unchanged:

  ok         the first push succeeds                    -> 0, one push, no poll
  race       the race, the digest served on poll 2      -> 0, two pushes, the second on the same digest
  other      the tag step denied on that digest          -> 1, one push, no poll (a near miss of the race string)
  push500    the manifest PUT "not found" on that digest -> 1, one push, no poll (another near miss)
  never      the race, the digest never served          -> 1, one push, "still not served", every poll spent
  moved      the race, the second push on another digest -> 1
  wrongbody  the race, the registry serves other bytes  -> 1 (a body is not the digest until it hashes to it)

Then the second form, "400: manifest blob unknown" on the PUT that tags the manifest. The stand-in registry serves the
blob only on its /blobs/ path, and by default through a redirect to another host, which refuses a request that carries
an Authorization header:

  blobrace       that error, the blob served on poll 2 through the redirect -> 0, two pushes; the storage host got no
                 token, and the signed URL is in no curl argv
  blobdirect     the same, the registry serving the bytes itself  -> 0, two pushes
  blobnever      the blob never served                            -> 1, one push, "still not served", every poll spent
  blobwrong      the blob served with other bytes                 -> 1, one push, "still not served"
  blobtext       a 400 on the tag PUT with another message        -> 1, one push, no poll (a near miss)
  blobstatus     the same message with status 404                 -> 1, one push, no poll (a near miss)
  blobop         the same message from another operation           -> 1, one push, no poll (a near miss)
  blobmethod     the same message from a GET                      -> 1, one push, no poll (a near miss)
  blobtwo        the error names a second blob                    -> 1, one push, no poll (a near miss)
  blobelsewhere  the error is about another repository's path     -> 1, one push, no poll (a near miss)
  blobagain      the second push fails the same way               -> 1, two pushes, never a third
  blobnodigest   the second push reports no digest                -> 1

Mutants of the script (retry keyed on any error, the ': not found' suffix dropped, the Tag operation dropped, no poll,
no digest comparison, no body hash; for the second form each part of its pattern loosened, the manifest path polled, the
redirect not followed, the token sent along it, the signed URL on argv, no blob hash, no digest required): each must
make at least one case fail. A read of a real GHCR blob with the real curl is test-chart-push.yaml's ghcr-blob-read job.

Then the cases for what push.sh changes from its source (marked "ADAPTED" there), each with a mutant where one applies:
  creds  the race with REGISTRY_USERNAME/REGISTRY_PASSWORD set -> the token request carries them, as a `-K -` config
         on curl's stdin; neither the password nor the issued token appears in the argv any curl invocation RECEIVED
         (the stand-in records "$@" on every call, after the caller's arrays are expanded), and both still reach curl:
         the parsed config carries the expected `user`, and the manifest read the `Authorization: Bearer` header. Mutants: the source's REGISTRY_USER/REGISTRY_TOKEN names; the password back on argv (`-u user:pass`);
         the Bearer token on argv (`-H`); config values not escaped (a password with a quote, backslashes and a space
         must arrive intact); credentials sent to a realm on another host (it must get none, as in guard.sh); no
         refusal of a line break in a credential (it would start another config option)
  big    an archive with 20000 entries -> 0, its name read from the first entry (no mutant: whether `| head -n1` kills
         tar depends on timing, so test-chart-push.yaml reports that, it does not gate on it)
  notgz  a file that is not a gzip archive -> 1, "not a readable chart archive" (mutant: no message)
  longrace  20000 race lines from the first push, 20000 Digest lines from the second -> 0, two pushes (mutant: the
         second push's Digest read restored to `sed ... | head -n1`, which dies under pipefail; the orphan read has no
         mutant, because under `|| true` its head form keeps head's line and behaves the same)

Part 2, the action. The push step's shell is read out of action.yml, so this tests the bytes callers run, with the env
the step maps from its inputs (checked against action.yml first). Cases: locate mode (no inputs) does nothing and
passes; credentials without a chart fail; a push outputs the digest, and logs in once with the token on stdin, never in
argv or the log; the race outputs the same digest; another error outputs nothing; a push that reports no digest fails;
an empty password or user fails before helm runs; a repository that is not oci://... fails before helm runs; 20000
Digest lines output the first (mutant: the digest read restored to `sed ... | head -n1`). Then it
deletes or replaces each marked block (mode-check, input-check, digest-check, login) and requires the cases that block
exists for to fail.

Part 3, no credential on a command line: every .sh and .y*ml under .github is scanned (comment lines skipped) for
`-u` with a password variable, `--user`, `--password` (not `--password-stdin`), `:${...PASSWORD}`, `-H`/`--header`
carrying `Authorization:` with a variable, and `--oauth2-bearer`, after a self-test that plants each spelling (a grep
for `--password` alone missed `-u user:pass`; the old push.sh had both a `-u` and an `-H "Authorization: Bearer ..."`
line, and both are planted verbatim) and accepts the stdin forms.

The source validator's last check, that every workflow's `helm push` goes through the script, is krateo-blueprints/charts
PUBLISHING.md rule 14's job: its pinned-uses.yaml refuses a bare `helm push` or `oras push` in a caller's workflows.

Fails (exit 2) when bash, tar or a file it tests is missing: a check that could not run has checked nothing.
"""
import glob
import hashlib
import re
import io
import os
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import types

ACTION_DIR = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(ACTION_DIR, "push.sh")
ACTION = os.path.join(ACTION_DIR, "action.yml")


def measurement_failed(msg):
    print("FAILED MEASUREMENT: " + msg)
    sys.exit(2)


BODY = b'{"schemaVersion":2,"stand-in":"manifest"}'
DIGEST = "sha256:" + hashlib.sha256(BODY).hexdigest()
OTHER = "sha256:" + "0" * 64
RACE = 'Error: failed to perform "Tag" on destination: %s: not found'
BLOB_BODY = b"stand-in chart layer"
BLOB = "sha256:" + hashlib.sha256(BLOB_BODY).hexdigest()
# The line GHCR and helm produced in run 53009757386, with the stand-in's host, path and tag.
BLOB_ERR = ('failed to perform "Tag" on destination: PUT "https://reg.stand.in/v2/org/charts/demo/manifests/0.1.0": '
            'response status code 400: manifest blob unknown: blob unknown to registry: ' + BLOB)
SIGNATURE = "sig=stand-in-signature"
TOKEN = "stand-in-registry-token-5f2c"
USER = "stand-in-user"
REPO = "oci://reg.stand.in/org/charts"

# The source's stand-in helm, plus two additions for the action's step: `helm registry login` records its argv and its
# stdin (the token must arrive there, never in argv), and a `nodigest` plan line succeeds without a Digest line.
HELM = r'''#!/usr/bin/env bash
# stand-in helm: `helm push` follows $STUB/plan, one line per call; `helm registry login` records argv and stdin
if [ "${1:-} ${2:-}" = "registry login" ]; then
  shift 2; printf '%s\n' "$*" > "$STUB/login.args"; cat > "$STUB/login.stdin"
  n=$(( $(cat "$STUB/login.calls" 2>/dev/null || echo 0) + 1 )); echo "$n" > "$STUB/login.calls"
  echo "Login Succeeded"; exit 0
fi
[ "$1" = push ] || { echo "stand-in helm: unexpected $*" >&2; exit 99; }
n=$(( $(cat "$STUB/helm.calls" 2>/dev/null || echo 0) + 1 )); echo "$n" > "$STUB/helm.calls"
line="$(sed -n "${n}p" "$STUB/plan")"
case "$line" in
  ok\ *) echo "Pushed: x"; echo "Digest: ${line#ok }" ;;
  nodigest) echo "Pushed: x" ;;
  okmany\ *) echo "Pushed: x"; for _ in $(seq 1 20000); do echo "Digest: ${line#okmany }"; done ;;
  racemany\ *) for _ in $(seq 1 20000); do echo "Error: failed to perform \"Tag\" on destination: ${line#racemany }: not found"; done >&2; exit 1 ;;
  race\ *) echo "Error: failed to perform \"Tag\" on destination: ${line#race }: not found" >&2; exit 1 ;;
  err\ *) echo "Error: ${line#err }" >&2; exit 1 ;;
  *) echo "stand-in helm: no plan for call $n" >&2; exit 98 ;;
esac
'''

CURL = r'''#!/usr/bin/env bash
# stand-in curl: a registry with a Bearer challenge; $STUB/kind (manifests or blobs) is served from poll $STUB/at on,
# through a redirect to storage.elsewhere when $STUB/redirect exists, which -w reports. It records its argv,
# one line per call, in $STUB/curl.argv (the arguments it RECEIVED, after the caller's shell expanded every array), and
# reads `-K -` config lines (KEY = "VALUE", backslash escapes; a value ends
# at its first unescaped quote, as curl's parser does) from stdin: `user` is recorded, `header` can carry the Bearer.
printf '%s\n' "$*" >> "$STUB/curl.argv"
out="" headers=0 url="" auth="" conf=0 report=0
while [ $# -gt 0 ]; do
  case "$1" in
    -o) out="$2"; shift ;;
    -D) headers=1; shift ;;
    -w) [ "$2" = '%{redirect_url}' ] || { echo "stand-in curl: unexpected -w $2" >&2; exit 98; }; report=1; shift ;;
    -H) case "$2" in "Authorization: Bearer "*) auth="${2#Authorization: Bearer }"; printf '%s\n' "$2" > "$STUB/curl.header" ;; esac; shift ;;
    -u) printf '%s\n' "$2" > "$STUB/curl.cred"; shift ;;
    -K) [ "$2" = - ] && conf=1; shift ;;
    --data-urlencode) shift ;;
    -*) ;;
    *) url="$1" ;;
  esac
  shift
done
if [ "$conf" = 1 ]; then
  while IFS= read -r line || [ -n "$line" ]; do
    [ -n "$line" ] || continue
    key="${line%% =*}"; rest="${line#*= }"
    [ "${rest:0:1}" = '"' ] || { echo "stand-in curl: unquoted config value: $line" >&2; exit 98; }
    v="" i=1 n=${#rest}
    while [ "$i" -lt "$n" ]; do
      c="${rest:$i:1}"
      if [ "$c" = '\' ]; then i=$((i + 1)); v+="${rest:$i:1}"
      elif [ "$c" = '"' ]; then break
      else v+="$c"; fi
      i=$((i + 1))
    done
    case "$key" in
      user) printf '%s\n' "$v" > "$STUB/curl.cred" ;;
      header) case "$v" in "Authorization: Bearer "*) auth="${v#Authorization: Bearer }"; printf '%s\n' "$v" > "$STUB/curl.header" ;; esac ;;
      url) url="$v" ;;
      *) echo "stand-in curl: unexpected config key $key" >&2; exit 98 ;;
    esac
  done
fi
realm="${STANDIN_REALM:-https://reg.stand.in/token}"
case "$url" in
  https://reg.stand.in/token*|https://auth.elsewhere/token*) echo '{"token":"issued-token"}'; exit 0 ;;
  https://reg.stand.in/v2/*/manifests/*) kind=manifests ;;
  https://reg.stand.in/v2/*/blobs/*) kind=blobs ;;
  https://storage.elsewhere/*)
    n=$(( $(cat "$STUB/storage.calls" 2>/dev/null || echo 0) + 1 )); echo "$n" > "$STUB/storage.calls"
    [ -z "$auth" ] || { echo "$auth" > "$STUB/storage.auth"; exit 22; }
    cat "$STUB/body" > "$out"; exit 0 ;;
  *) echo "stand-in curl: unexpected url $url" >&2; exit 99 ;;
esac
if [ "$headers" = 1 ]; then
  printf 'HTTP/2 401\r\nwww-authenticate: Bearer realm="%s",service="reg.stand.in",scope="repository:org/charts/demo:pull"\r\n\r\n' "$realm"
  exit 0
fi
[ "$auth" = issued-token ] || exit 22
[ "$kind" = "$(cat "$STUB/kind")" ] || exit 22
n=$(( $(cat "$STUB/get.calls" 2>/dev/null || echo 0) + 1 )); echo "$n" > "$STUB/get.calls"
[ "$n" -ge "$(cat "$STUB/at")" ] || exit 22
if [ -f "$STUB/redirect" ]; then
  : > "$out"
  [ "$report" = 0 ] || cat "$STUB/redirect"
  exit 0
fi
cat "$STUB/body" > "$out"
'''

# case: (helm plan, the poll the manifest is first served on, the bytes served)
CASES = {
    "ok": (["ok " + DIGEST], 1, BODY),
    "race": (["race " + DIGEST, "ok " + DIGEST], 2, BODY),
    # Near misses, on the same digest, with the digest servable at once: a script keyed on less than the whole race
    # string retries them and succeeds.
    "other": (["err " + (RACE % DIGEST)[len("Error: "):].replace(": not found", ": denied"), "ok " + DIGEST], 1, BODY),
    "push500": (["err failed to perform \"Push\" on destination: %s: not found" % DIGEST, "ok " + DIGEST], 1, BODY),
    "never": (["race " + DIGEST, "ok " + DIGEST], 999, BODY),
    "moved": (["race " + DIGEST, "ok " + OTHER], 1, BODY),
    "wrongbody": (["race " + DIGEST, "ok " + DIGEST], 1, b"other bytes"),
    "blobrace": (["err " + BLOB_ERR, "ok " + DIGEST], 2, BLOB_BODY),
    "blobdirect": (["err " + BLOB_ERR, "ok " + DIGEST], 1, BLOB_BODY),
    "blobnever": (["err " + BLOB_ERR, "ok " + DIGEST], 999, BLOB_BODY),
    "blobwrong": (["err " + BLOB_ERR, "ok " + DIGEST], 1, b"other bytes"),
    # Near misses, with the blob servable at once, as above.
    "blobtext": (["err " + BLOB_ERR.replace("manifest blob unknown: blob unknown to registry", "manifest invalid: manifest invalid"),
                  "ok " + DIGEST], 1, BLOB_BODY),
    "blobstatus": (["err " + BLOB_ERR.replace("status code 400", "status code 404"), "ok " + DIGEST], 1, BLOB_BODY),
    "blobop": (["err " + BLOB_ERR.replace('"Tag"', '"Push"'), "ok " + DIGEST], 1, BLOB_BODY),
    "blobmethod": (["err " + BLOB_ERR.replace("PUT ", "GET "), "ok " + DIGEST], 1, BLOB_BODY),
    "blobtwo": (["err " + BLOB_ERR + "; blob unknown to registry: " + OTHER, "ok " + DIGEST], 1, BLOB_BODY),
    "blobelsewhere": (["err " + BLOB_ERR.replace("/charts/demo/", "/charts/another/"), "ok " + DIGEST], 1, BLOB_BODY),
    "blobagain": (["err " + BLOB_ERR, "err " + BLOB_ERR, "ok " + DIGEST], 1, BLOB_BODY),
    "blobnodigest": (["err " + BLOB_ERR, "nodigest"], 1, BLOB_BODY),
}
STAGE_ONLY = {
    "nodigest": (["nodigest"], 1, BODY),
    "creds": (["race " + DIGEST, "ok " + DIGEST], 2, BODY),
    "big": (["ok " + DIGEST], 1, BODY),
    "notgz": (["ok " + DIGEST], 1, BODY),
    # Far more output than one pipe write: 20000 race lines from the first push, 20000 Digest lines from the second.
    "longrace": (["racemany " + DIGEST, "okmany " + DIGEST], 1, BODY),
    "manydigest": (["okmany " + DIGEST], 1, BODY),
}
BIG_ENTRIES = 20000


def stage(stub, case):
    """Write CASE's stand-in helm and curl, its plan and a chart archive into stub; return the archive's path."""
    plan, at, body = {**CASES, **STAGE_ONLY}[case]
    bindir = os.path.join(stub, "bin")
    os.makedirs(bindir, exist_ok=True)
    for name, src in (("helm", HELM), ("curl", CURL)):
        p = os.path.join(bindir, name)
        open(p, "w").write(src)
        os.chmod(p, os.stat(p).st_mode | stat.S_IEXEC)
    open(os.path.join(stub, "plan"), "w").write("\n".join(plan) + "\n")
    open(os.path.join(stub, "at"), "w").write(str(at))
    open(os.path.join(stub, "body"), "wb").write(body)
    open(os.path.join(stub, "kind"), "w").write("blobs" if case.startswith("blob") else "manifests")
    if case.startswith("blob") and case != "blobdirect":
        open(os.path.join(stub, "redirect"), "w").write("https://storage.elsewhere/blob?" + SIGNATURE)
    tgz = os.path.join(stub, "demo-0.1.0.tgz")
    if case == "notgz":
        open(tgz, "w").write("not a gzip archive\n")
        return tgz
    with tarfile.open(tgz, "w:gz") as t:
        data = b"name: demo\nversion: 0.1.0\n"
        info = tarfile.TarInfo("demo/Chart.yaml")
        info.size = len(data)
        t.addfile(info, io.BytesIO(data))
        # A listing far larger than one pipe write, as a chart that vendors helm-toolkit has.
        for k in range(BIG_ENTRIES if case == "big" else 0):
            info = tarfile.TarInfo("demo/templates/generated-file-with-a-long-name-%05d.yaml" % k)
            info.size = 0
            t.addfile(info, io.BytesIO(b""))
    return tgz


def count(stub, f):
    p = os.path.join(stub, f)
    return int(open(p).read()) if os.path.exists(p) else 0


def stub_env(stub):
    env = dict(os.environ, STUB=stub, PATH=os.path.join(stub, "bin") + os.pathsep + os.environ["PATH"],
               PUSH_POLL_ATTEMPTS="4", PUSH_POLL_INTERVAL="0")
    for k in ("REGISTRY_PASSWORD", "REGISTRY_USERNAME", "REGISTRY_TOKEN", "REGISTRY_USER", "CHART", "REPOSITORY",
              "GITHUB_OUTPUT", "GITHUB_ACTION_PATH"):
        env.pop(k, None)
    return env


# ---- part 1: the script -------------------------------------------------------------------------------------------

def run_case(script, case, tmp, env_extra=None):
    stub = tempfile.mkdtemp(dir=tmp)
    tgz = stage(stub, case)
    env = stub_env(stub)
    env.update(env_extra or {})
    r = subprocess.run(["bash", script, tgz, REPO], env=env, capture_output=True, text=True)
    def read(f):
        q = os.path.join(stub, f)
        return open(q).read() if os.path.exists(q) else ""
    sent = types.SimpleNamespace(cred=read("curl.cred").rstrip("\n"), argv=read("curl.argv"),
                                 header=read("curl.header").rstrip("\n"),
                                 storage=count(stub, "storage.calls"), storage_auth=read("storage.auth"))
    return r.returncode, count(stub, "helm.calls"), count(stub, "get.calls"), r.stdout + r.stderr, sent


def storage_clean(s):
    """The redirect was followed once, without a token, and the signed URL was on no curl command line."""
    return s.storage == 1 and s.storage_auth == "" and SIGNATURE not in s.argv


def case_failures(script, tmp):
    out = []
    for case in CASES:
        rc, pushes, gets, log, sent = run_case(script, case, tmp)
        near_miss = rc == 1 and pushes == 1 and gets == 0 and "not retrying" in log
        retried = rc == 0 and pushes == 2 and ("Digest: " + DIGEST) in log
        want = {
            "ok": rc == 0 and pushes == 1 and gets == 0,
            "race": rc == 0 and pushes == 2 and gets == 2 and ("Digest: " + DIGEST) in log,
            "other": rc == 1 and pushes == 1 and gets == 0 and "not retrying" in log,
            "push500": rc == 1 and pushes == 1 and gets == 0 and "not retrying" in log,
            "never": rc == 1 and pushes == 1 and gets == 4 and "still not served" in log,
            "moved": rc == 1 and pushes == 2 and "not " + DIGEST in log,
            "wrongbody": rc == 1 and pushes == 1 and "still not served" in log,
            "blobrace": retried and gets == 2 and storage_clean(sent),
            "blobdirect": retried and gets == 1 and sent.storage == 0,
            "blobnever": rc == 1 and pushes == 1 and gets == 4 and "still not served" in log,
            "blobwrong": rc == 1 and pushes == 1 and gets == 4 and "still not served" in log,
            "blobtext": near_miss,
            "blobstatus": near_miss,
            "blobop": near_miss,
            "blobmethod": near_miss,
            "blobtwo": near_miss,
            "blobelsewhere": near_miss,
            "blobagain": rc == 1 and pushes == 2 and "the second push of" in log,
            "blobnodigest": rc == 1 and pushes == 2 and "reported no 'Digest" in log,
        }[case]
        if not want:
            out.append("case %s: rc %d, %d push(es), %d registry GET(s); log tail: %s"
                       % (case, rc, pushes, gets, " | ".join(log.strip().splitlines()[-3:])))
    return out


SCRIPT_MUTANTS = [
    ("retry keyed on any error (the race string dropped)", "RACE='failed to perform \"Tag\" on destination: sha256:[0-9a-f]{64}: not found'",
     "RACE='sha256:[0-9a-f]{64}'"),
    ("the ': not found' suffix dropped", ': sha256:[0-9a-f]{64}: not found\'', ': sha256:[0-9a-f]{64}\''),
    ("the Tag operation dropped", "RACE='failed to perform \"Tag\" on", "RACE='failed to perform \"[A-Za-z]*\" on"),
    ("no poll", '  if "$probe" "$wanted"; then served=$i; break; fi', "  served=$i; break"),
    ("no digest comparison", '[ "$again" = "$orphan" ] \\\n  || die', 'true \\\n  || die'),
    ("no body hash", '[ "sha256:$(sha256_of "$work/manifest")" = "$digest" ]', "true"),
    ("blob: the message dropped", "400: manifest blob unknown: blob unknown to registry: sha256:[0-9a-f]{64}$'",
     "400: .*sha256:[0-9a-f]{64}$'"),
    ("blob: the status dropped", "code 400: manifest blob unknown: blob unknown to registry: sha256:[0-9a-f]{64}$'",
     "code [0-9]+: manifest blob unknown: blob unknown to registry: sha256:[0-9a-f]{64}$'"),
    ("blob: the Tag operation dropped", "BLOB_UNKNOWN='failed to perform \"Tag\" on", "BLOB_UNKNOWN='failed to perform \"[A-Za-z]*\" on"),
    ("blob: the PUT dropped", 'destination: PUT "https://[^"]+', 'destination: [A-Z]+ "https://[^"]+'),
    ("blob: the end of the line dropped", "{64}$'", "{64}'"),
    ("blob: any repository's path", 'ours="$(grep -F "\\"https://${host}/v2/${path}/manifests/" "$work/first" || true)"',
     'ours="$(cat "$work/first")"'),
    ("blob: the manifest path polled", "/v2/${path}/blobs/${1}", "/v2/${path}/manifests/${1}"),
    ("blob: the redirect not followed", 'if [ -n "$location" ]; then', "if false; then"),
    ("blob: the token sent along the redirect", 'cfg_line url "$location" | curl',
     """{ cfg_line url "$location"; printf '%s\\n' "$conf"; } | curl"""),
    ("blob: the signed URL on curl's argv", 'cfg_line url "$location" | curl -fsS -K - -o "$work/blob"',
     'curl -fsS -o "$work/blob" "$location"'),
    ("blob: no blob hash", '[ "sha256:$(sha256_of "$work/blob")" = "$digest" ]', "true"),
    ("blob: no digest required of the second push", """[ -n "$again" ] || die""", "true || die"),
]

NAME_LINE = """name="$(tar -tzf "$tgz" | awk -F/ 'NR == 1 { print $1 }')\""""
QUOTED_PW = 'p"a\\ss w\\"rd'  # a quote, backslashes and a space: what curl's config syntax must escape
TOKEN_CALL = '''printf '%s\\n' "$cred" | curl -fsS -K - -G "$realm"'''
MANIFEST_CALL = '''printf '%s\\n' "$conf" | curl -fsS -K - \\'''
BLOB_CALL = '''printf '%s\\n' "$conf" | curl -fsS -K - -o "$work/blob"'''
CRED_SET = '''if [ "$send" = 1 ] && [ -n "${REGISTRY_PASSWORD:-}" ]; then
      cred="$(cfg_user "${REGISTRY_USERNAME:-token}" "${REGISTRY_PASSWORD}")"'''
NEWLINE_GUARD = '''case "${REGISTRY_USERNAME:-}${REGISTRY_PASSWORD:-}" in
  *$'\\n'* | *$'\\r'*) die "REGISTRY_USERNAME or REGISTRY_PASSWORD contains a line break; refusing it" ;;
esac
'''


BEARER = "Authorization: Bearer issued-token"


def off_argv(s):
    """Neither the password nor the issued token appears in any curl argv, and the token still reached curl: the
    manifest read carried the Bearer header (so a version that stopped authenticating cannot pass)."""
    return TOKEN not in s.argv and QUOTED_PW not in s.argv and "issued-token" not in s.argv and s.header == BEARER


CREDS = {"REGISTRY_USERNAME": USER, "REGISTRY_PASSWORD": TOKEN}
# (case, env, check(rc, pushes, gets, log, sent), mutant label, anchor, replacement); label None: no mutant.
# sent.cred is the `user` curl received (config or -u); sent.argv every curl argv, one call per line.
ADAPTED = [
    ("creds", CREDS, lambda rc, p, g, log, s: rc == 0 and p == 2 and s.cred == "%s:%s" % (USER, TOKEN) and off_argv(s),
     "reads the source's REGISTRY_USER/REGISTRY_TOKEN",
     CRED_SET, CRED_SET.replace("REGISTRY_PASSWORD", "REGISTRY_TOKEN").replace("REGISTRY_USERNAME", "REGISTRY_USER")),
    ("creds", CREDS, lambda rc, p, g, log, s: rc == 0 and p == 2 and s.cred == "%s:%s" % (USER, TOKEN) and off_argv(s),
     "the password on curl's argv (-u user:password, the source's form)",
     TOKEN_CALL, '''curl -fsS -u "${REGISTRY_USERNAME:-token}:${REGISTRY_PASSWORD}" -G "$realm"'''),
    ("creds", CREDS, lambda rc, p, g, log, s: rc == 0 and p == 2 and s.cred == "%s:%s" % (USER, TOKEN) and off_argv(s),
     "the Bearer token on curl's argv (-H)",
     MANIFEST_CALL, '''curl -fsS -H "Authorization: Bearer ${token}" \\'''),
    ("blobrace", CREDS,
     lambda rc, p, g, log, s: rc == 0 and p == 2 and s.cred == "%s:%s" % (USER, TOKEN) and off_argv(s) and storage_clean(s),
     "the Bearer token on curl's argv (-H) in the blob read",
     BLOB_CALL, '''curl -fsS -H "Authorization: Bearer ${token}" -o "$work/blob"'''),
    ("creds", {"REGISTRY_USERNAME": USER, "REGISTRY_PASSWORD": QUOTED_PW},
     lambda rc, p, g, log, s: rc == 0 and p == 2 and s.cred == "%s:%s" % (USER, QUOTED_PW) and off_argv(s),
     "config values not escaped",
     '''cfg_line() { local s="${2//\\\\/\\\\\\\\}"; s="${s//\\"/\\\\\\"}"; printf '%s = "%s"\\n' "$1" "$s"; }''',
     '''cfg_line() { printf '%s = "%s"\\n' "$1" "$2"; }'''),
    # A realm on another host gets no credentials (guard.sh's rule); the read-back still works anonymously.
    ("creds", dict(CREDS, STANDIN_REALM="https://auth.elsewhere/token"),
     lambda rc, p, g, log, s: rc == 0 and p == 2 and s.cred == "" and off_argv(s),
     "credentials sent to a realm on another host", "BLOCK:realm-host", None),
    ("nodigest", dict(CREDS, REGISTRY_PASSWORD="tok\nen"),
     lambda rc, p, g, log, s: rc == 1 and p == 0 and "contains a line break" in log,
     "no refusal of a line break in a credential", NEWLINE_GUARD, ""),
    ("big", {}, lambda rc, p, g, log, s: rc == 0 and p == 1 and ("Digest: " + DIGEST) in log, None, None, None),
    ("notgz", {}, lambda rc, p, g, log, s: rc == 1 and p == 0 and "not a readable chart archive" in log,
     "no message for an unreadable archive",
     NAME_LINE + ' || die "${tgz} is not a readable chart archive"', NAME_LINE),
    # Capture, then match. The second push's Digest read restored to `sed ... | head -n1` must die on 20000 lines. The
    # orphan read has no mutant: under `|| true` the head form keeps head's line, so no case can tell the two apart; the
    # case still proves a long race log is retried.
    ("longrace", {}, lambda rc, p, g, log, s: rc == 0 and p == 2,
     "the second push's Digest read through | head -n1",
     '''digests="$(sed -n 's/^Digest: \\(sha256:[0-9a-f]\\{64\\}\\)$/\\1/p' "$work/second")"
again="$(sed -n 1p <<<"$digests")"''',
     '''again="$(sed -n 's/^Digest: \\(sha256:[0-9a-f]\\{64\\}\\)$/\\1/p' "$work/second" | head -n1)"'''),
]


def part1(tmp):
    failures = []
    for f in case_failures(SCRIPT, tmp):
        failures.append("push.sh " + f)
        print("FAIL  script " + f)
    if not failures:
        print("ok    script: %d stand-in cases" % len(CASES))
    src = open(SCRIPT).read()
    killed = 0
    for label, a, b in SCRIPT_MUTANTS:
        if src.count(a) != 1:
            failures.append("cannot plant mutant '%s': its anchor occurs %d times" % (label, src.count(a)))
            print("FAIL  script mutant %s: anchor occurs %d times" % (label, src.count(a)))
            continue
        p = os.path.join(tmp, "mutant.sh")
        open(p, "w").write(src.replace(a, b))
        caught = case_failures(p, tmp)
        if caught:
            killed += 1
            print("ok    script mutant %-52s caught by: %s" % (label, "; ".join(c.split(":")[0] for c in caught)))
        else:
            failures.append("no case notices push.sh with %s" % label)
            print("FAIL  script mutant %-52s NOT CAUGHT" % label)
    # What push.sh changes from its source, each case on the real script, then on its mutant where one applies.
    for name, env, check, label, a, b in ADAPTED:
        rc, pushes, gets, log, sent = run_case(SCRIPT, name, tmp, env)
        good = check(rc, pushes, gets, log, sent)
        print("%s  adapted %-8s rc=%d pushes=%d" % ("ok  " if good else "FAIL", name, rc, pushes))
        if not good:
            failures.append("adapted case %s: rc %d, %d push(es); log tail: %s"
                            % (name, rc, pushes, " | ".join(log.strip().splitlines()[-3:])))
        if label is None:
            continue
        if a.startswith("BLOCK:"):
            mutated = edit_block(src, a[len("BLOCK:"):])
            if mutated is None:
                failures.append("cannot plant mutant '%s': block %s is not marked exactly once" % (label, a))
                print("FAIL  adapted mutant %s: block not marked exactly once" % label)
                continue
        elif src.count(a) != 1:
            failures.append("cannot plant mutant '%s': its anchor occurs %d times" % (label, src.count(a)))
            print("FAIL  adapted mutant %s: anchor occurs %d times" % (label, src.count(a)))
            continue
        else:
            mutated = src.replace(a, b)
        p = os.path.join(tmp, "mutant.sh")
        open(p, "w").write(mutated)
        rc, pushes, gets, log, sent = run_case(p, name, tmp, env)
        caught = not check(rc, pushes, gets, log, sent)
        print("%s  adapted mutant %-46s %s" % ("ok  " if caught else "FAIL", label, "caught by " + name if caught else "NOT CAUGHT"))
        if not caught:
            failures.append("adapted mutant %s not caught by %s" % (label, name))
    return failures, killed


# ---- part 2: the action's step ------------------------------------------------------------------------------------

STEP_ENV = {
    "CHART": "${{ inputs.chart }}",
    "REPOSITORY": "${{ inputs.repository }}",
    "REGISTRY_USERNAME": "${{ inputs.registry-username }}",
    "REGISTRY_PASSWORD": "${{ inputs.registry-password }}",
}


def action_step():
    import yaml
    a = yaml.safe_load(open(ACTION))
    problems = []
    if a.get("runs", {}).get("using") != "composite":
        problems.append("runs.using is not composite")
    if sorted(a.get("inputs", {})) != sorted(["chart", "repository", "registry-username", "registry-password"]):
        problems.append("inputs are %s" % sorted(a.get("inputs", {})))
    for k, v in a.get("inputs", {}).items():
        if v.get("required") is not False or v.get("default") != "":
            problems.append("input %s is not optional with default '': locate mode (release-oci.yaml) passes none" % k)
    if a.get("outputs", {}).get("digest", {}).get("value") != "${{ steps.push.outputs.digest }}":
        problems.append("outputs.digest does not read steps.push.outputs.digest")
    if a.get("outputs", {}).get("path", {}).get("value") != "${{ steps.locate.outputs.path }}":
        problems.append("outputs.path does not read steps.locate.outputs.path, which release-oci.yaml runs")
    steps = [s for s in a.get("runs", {}).get("steps", []) if s.get("id") == "push"]
    if len(steps) != 1:
        problems.append("expected one step with id push, found %d" % len(steps))
        return None, problems
    s = steps[0]
    if s.get("shell") != "bash":
        problems.append("step shell is %r, not bash" % s.get("shell"))
    if s.get("env") != STEP_ENV:
        problems.append("step env is %r, not %r: the cases below would test other wiring than the action's" % (s.get("env"), STEP_ENV))
    return s["run"], problems


# name: (plan case, env overrides, check(rc, pushes, logins, output, log, stub) -> bool, block it tests)
def outputs(path):
    return open(path).read() if os.path.exists(path) else ""


def login_clean(stub, log):
    args = open(os.path.join(stub, "login.args")).read() if os.path.exists(os.path.join(stub, "login.args")) else ""
    stdin = open(os.path.join(stub, "login.stdin")).read() if os.path.exists(os.path.join(stub, "login.stdin")) else ""
    return (stdin == TOKEN and TOKEN not in args and "--password-stdin" in args and args.startswith("reg.stand.in ")
            and ("--username " + USER) in args and TOKEN not in log)


STEP_CASES = [
    ("many Digest lines: outputs the first", "manydigest", {},
     lambda rc, p, l, o, log, stub: rc == 0 and p == 1 and o == "digest=%s\n" % DIGEST, None),
    ("locate mode: no inputs, nothing pushed", "ok", {"CHART": "", "REPOSITORY": "", "REGISTRY_USERNAME": "", "REGISTRY_PASSWORD": ""},
     lambda rc, p, l, o, log, stub: rc == 0 and p == 0 and l == 0 and o == "", None),
    ("credentials without a chart: fails", "ok", {"CHART": ""},
     lambda rc, p, l, o, log, stub: rc != 0 and p == 0 and l == 0 and "given without chart" in log, "mode-check"),
    ("pushes and outputs the digest", "ok", {},
     lambda rc, p, l, o, log, stub: rc == 0 and p == 1 and l == 1 and o == "digest=%s\n" % DIGEST and login_clean(stub, log),
     "login"),
    ("race: outputs the same digest", "race", {},
     lambda rc, p, l, o, log, stub: rc == 0 and p == 2 and o == "digest=%s\n" % DIGEST, None),
    ("blob race: outputs the second push's digest", "blobrace", {},
     lambda rc, p, l, o, log, stub: rc == 0 and p == 2 and o == "digest=%s\n" % DIGEST, None),
    ("another error: fails, no output", "other", {},
     lambda rc, p, l, o, log, stub: rc != 0 and p == 1 and o == "" and "not retrying" in log, None),
    ("no Digest line: fails, no output", "nodigest", {},
     lambda rc, p, l, o, log, stub: rc != 0 and p == 1 and o == "" and "reported no 'Digest" in log, "digest-check"),
    ("empty password: fails before helm", "ok", {"REGISTRY_PASSWORD": ""},
     lambda rc, p, l, o, log, stub: rc != 0 and p == 0 and l == 0 and o == "" and "input for REGISTRY_PASSWORD is empty" in log,
     "input-check"),
    ("empty user: fails before helm", "ok", {"REGISTRY_USERNAME": ""},
     lambda rc, p, l, o, log, stub: rc != 0 and p == 0 and l == 0 and "input for REGISTRY_USERNAME is empty" in log,
     "input-check"),
    ("repository not oci://: fails before helm", "ok", {"REPOSITORY": "ghcr.io/krateo-blueprints/charts"},
     lambda rc, p, l, o, log, stub: rc != 0 and p == 0 and l == 0 and "must be oci://REGISTRY/PATH" in log, None),
]

LOGIN_ARGV = 'helm registry login "$host" --username "$REGISTRY_USERNAME" --password "$REGISTRY_PASSWORD"'


def run_step(script, case, overrides, tmp):
    stub = tempfile.mkdtemp(dir=tmp)
    tgz = stage(stub, case)
    out = os.path.join(stub, "github_output")
    env = stub_env(stub)
    env.update(CHART=tgz, REPOSITORY=REPO, REGISTRY_USERNAME=USER, REGISTRY_PASSWORD=TOKEN, GITHUB_OUTPUT=out,
               GITHUB_ACTION_PATH=ACTION_DIR)
    env.update(overrides)
    p = os.path.join(stub, "step.sh")
    open(p, "w").write(script)
    # How the runner invokes a composite step with `shell: bash`.
    r = subprocess.run(["bash", "--noprofile", "--norc", "-eo", "pipefail", p], env=env, capture_output=True, text=True)
    return r.returncode, count(stub, "helm.calls"), count(stub, "login.calls"), outputs(out), r.stdout + r.stderr, stub


def edit_block(script, block, body=None):
    lines = script.split("\n")
    b = [i for i, l in enumerate(lines) if "# BEGIN %s" % block in l]
    e = [i for i, l in enumerate(lines) if "# END %s" % block in l]
    if len(b) != 1 or len(e) != 1 or b[0] >= e[0]:
        return None
    pad = lines[b[0]][:len(lines[b[0]]) - len(lines[b[0]].lstrip(" "))]
    new = [] if body is None else [pad + body]
    return "\n".join(lines[:b[0]] + new + lines[e[0] + 1:])


def part2(tmp):
    failures = []
    script, problems = action_step()
    for pr in problems:
        failures.append("action.yml: " + pr)
        print("FAIL  action.yml " + pr)
    if script is None:
        return failures
    for name, case, ov, check, _ in STEP_CASES:
        rc, p, l, o, log, stub = run_step(script, case, ov, tmp)
        good = check(rc, p, l, o, log, stub)
        print("%s  step  %-42s rc=%d pushes=%d logins=%d output=%r" % ("ok  " if good else "FAIL", name, rc, p, l, o.strip()))
        if not good:
            failures.append("step case %s" % name)
            print("      log: " + log.strip().replace("\n", "\n           "))
    mutants = [
        ("mode-check", "without mode-check", None),
        ("input-check", "without input-check", None),
        ("digest-check", "without digest-check", None),
        ("login", "without login", None),
        ("login", "token in argv", LOGIN_ARGV),
    ]
    for block, label, body in mutants:
        mutant = edit_block(script, block, body)
        if mutant is None:
            failures.append("block %s is not marked exactly once in action.yml's step" % block)
            print("FAIL  block %s is not marked exactly once" % block)
            continue
        tested = [c for c in STEP_CASES if c[4] == block]
        if not tested:
            failures.append("block %s has no case that tests it" % block)
            print("FAIL  block %s has no case that tests it" % block)
        for name, case, ov, check, _ in tested:
            rc, p, l, o, log, stub = run_step(mutant, case, ov, tmp)
            caught = not check(rc, p, l, o, log, stub)
            print("%s  step mutant %-22s %-42s %s" % ("ok  " if caught else "FAIL", label, name,
                                                     "caught" if caught else "NOT CAUGHT: the case does not test this block"))
            if not caught:
                failures.append("step mutant %s not caught by %s" % (label, name))
    # Capture, then match, in the step: the digest read restored to `sed ... | head -n1` must die on 20000 Digest lines.
    anchor = '''digests="$(sed -n 's/^Digest: \\(sha256:[0-9a-f]\\{64\\}\\)$/\\1/p' "$log")"
digest="$(sed -n 1p <<<"$digests")"'''
    head_form = '''digest="$(sed -n 's/^Digest: \\(sha256:[0-9a-f]\\{64\\}\\)$/\\1/p' "$log" | head -n1)"'''
    if script.count(anchor) != 1:
        failures.append("cannot plant the step's head-form mutant: its anchor occurs %d times" % script.count(anchor))
        print("FAIL  step head-form mutant: anchor occurs %d times" % script.count(anchor))
    else:
        case = [c for c in STEP_CASES if c[0] == "many Digest lines: outputs the first"][0]
        rc, p, l, o, log, stub = run_step(script.replace(anchor, head_form), case[1], case[2], tmp)
        caught = not case[3](rc, p, l, o, log, stub)
        print("%s  step mutant %-22s %-42s %s" % ("ok  " if caught else "FAIL", "digest read | head -n1", case[0],
                                                 "caught" if caught else "NOT CAUGHT"))
        if not caught:
            failures.append("step mutant digest read | head -n1 not caught by %s" % case[0])
    return failures


# ---- part 3: no credential on a command line, anywhere in this repository's shell and workflow files ---------------

# A password or token on a command line is readable by every process in the job (/proc/<pid>/cmdline, ps) and can reach
# crash dumps. Both spellings: a grep for `--password` alone missed `-u user:password` (the nova-kog session, 2026-11-18).
ARGV_CRED = [
    ("-u with a password variable", re.compile(r"""(?:^|\s)-u\s+\S*\$\{?[A-Za-z_]*(?:PASSWORD|PASS|SECRET)\b""")),
    ("--user", re.compile(r"""(?:^|\s)--user(?:\s|=|$)""")),
    ("--password (not --password-stdin)", re.compile(r"""(?:^|\s)--password(?!-stdin)(?:\s|=|$)""")),
    ("user:${...PASSWORD} joined", re.compile(r""":\$\{?[A-Za-z_]*(?:PASSWORD|PASS|SECRET)\b""")),
    # The second exposure (the github-provider-kog session): a token in an Authorization header on argv.
    ("-H/--header Authorization with a variable", re.compile(r"""(?:^|[\s(])(?:-H|--header)(?:\s+|=)["']?[Aa]uthorization:.*\$""")),
    ("--oauth2-bearer", re.compile(r"""(?:^|\s)--oauth2-bearer(?:\s|=|$)""")),
]
ARGV_PLANTED = [
    'cred=(-u "${REGISTRY_USERNAME:-token}:${REGISTRY_PASSWORD}")',
    'curl -fsS -u "$REGISTRY_USERNAME:$REGISTRY_PASSWORD" -G "$realm"',
    'curl --user "x:${REGISTRY_PASSWORD}" https://example.invalid',
    'curl --user=x https://example.invalid',
    'helm registry login ghcr.io --username u --password "$REGISTRY_PASSWORD"',
    'oras login --password="$REGISTRY_PASSWORD" ghcr.io',
    'curl -u x:$GHCR_PASS https://example.invalid',
    'auth=(-H "Authorization: Bearer ${token}")',
    'curl -fsS -H "Authorization: Bearer ${token}" \\',
    'curl --header "Authorization: token $GH_TOKEN" https://api.github.com',
    'curl --header="Authorization: Basic ${B64}" https://example.invalid',
    "curl -H 'Authorization: Bearer '\"$T\" https://example.invalid",
    'curl --oauth2-bearer "$TOKEN" https://example.invalid',
]
ARGV_ACCEPTED = [
    'printf \'%s\' "$REGISTRY_PASSWORD" | helm registry login "$host" --username "$REGISTRY_USERNAME" --password-stdin',
    'echo "${{ secrets.GITHUB_TOKEN }}" | helm registry login ghcr.io -u "${{ github.actor }}" --password-stdin',
    'cred="$(cfg_user "${REGISTRY_USERNAME:-token}" "${REGISTRY_PASSWORD}")"',
    "          REGISTRY_PASSWORD: ${{ secrets.GITHUB_TOKEN }}",
    '# curl -u "$U:$REGISTRY_PASSWORD"  (a comment)',
    "    -H 'Accept: application/vnd.oci.image.manifest.v1+json, application/vnd.docker.distribution.manifest.v2+json' \\",
    'conf="$(cfg_line header "Authorization: Bearer ${token}")"',
]


def argv_cred_hits(text):
    hits = []
    for n, line in enumerate(text.split("\n"), 1):
        if line.lstrip().startswith("#"):
            continue
        for label, rx in ARGV_CRED:
            if rx.search(line):
                hits.append((n, label, line.strip()))
    return hits


def part3():
    failures = []
    bad = [l for l in ARGV_PLANTED if not argv_cred_hits(l)] + [l for l in ARGV_ACCEPTED if argv_cred_hits(l)]
    for b in bad:
        failures.append("credential-on-argv self-test misjudged: %s" % b)
        print("FAIL  argv-cred self-test misjudged: %s" % b)
    root = os.path.abspath(os.path.join(ACTION_DIR, "..", ".."))
    files = sorted(glob.glob(os.path.join(root, "**", "*.sh"), recursive=True)
                   + glob.glob(os.path.join(root, "**", "*.y*ml"), recursive=True))
    if not files:
        failures.append("no shell or workflow file under %s, so the credential scan checked nothing" % root)
    for f in files:
        for n, label, line in argv_cred_hits(open(f, encoding="utf-8").read()):
            failures.append("%s:%d: %s on a command line: %s" % (os.path.relpath(f, os.path.dirname(root)), n, label, line))
            print("FAIL  %s:%d: %s" % (os.path.relpath(f, os.path.dirname(root)), n, label))
    if not failures:
        print("ok    argv-cred: self-test %d planted refused, %d accepted passed; %d file(s) under .github, none puts a "
              "credential on a command line" % (len(ARGV_PLANTED), len(ARGV_ACCEPTED), len(files)))
    return failures


def main():
    if len(sys.argv) == 4 and sys.argv[1] == "--stage":
        stage(sys.argv[2], sys.argv[3])
        print(DIGEST if sys.argv[3] in ("ok", "race") else "")
        return 0
    if not os.path.isfile(SCRIPT):
        measurement_failed("%s is missing" % SCRIPT)
    if not os.path.isfile(ACTION):
        measurement_failed("%s is missing" % ACTION)
    for tool in ("bash", "tar"):
        if shutil.which(tool) is None:
            measurement_failed("%s not on PATH" % tool)
    with tempfile.TemporaryDirectory() as tmp:
        failures, killed = part1(tmp)
        failures += part2(tmp)
        failures += part3()
    if failures:
        for f in failures:
            print("FAIL: " + f)
        return 1
    print("OK: push.sh passes %d stand-in cases, %d/%d script mutants caught, and %d adapted cases with their mutants; "
          "the action's push step passes %d cases and every step mutant is caught"
          % (len(CASES), killed, len(SCRIPT_MUTANTS), len(ADAPTED), len(STEP_CASES)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
