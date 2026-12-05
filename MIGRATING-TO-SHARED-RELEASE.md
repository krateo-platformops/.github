# Migrating to the shared release

`krateo-blueprints/charts` **R5** says a release is the shared one: on an `X.Y.Z` tag a repository
calls this repository's `release-oci.yaml`, and there is no repository-specific `release-tag.yaml`.
The reason R5 gives is that a fix to the shared release reaches every repository at once, and only
if no repository has its own.

R5 says what the destination is. It does not say what a repository has to change to get there, and
the mapping is not obvious, because a repository-local `release-tag.yaml` and `release-oci.yaml` do
not have the same *shape*. The local one is a workflow with jobs; the shared one is a workflow with
**inputs**. Migrating is therefore an input-to-input exercise: for each thing the local release
decided in a step, find the input that decides it now, or find out that nothing does and the
repository keeps deciding it in a job of its own. This file is that mapping.

**Every line number here is read at `fe2f082be3b4f0b854e8120e07f6c0caa008556f`, which is tag
`3.2.0`.** A citation into a branch is worthless a week later: the reader follows `:263` into a file
where something else now lives and learns nothing, with no way to tell that the number was once
right. So nothing below cites `main`. When `release-oci.yaml` changes, these numbers stay true of
`3.2.0` and the text is re-read against the new tag rather than silently drifting.

## 1. What the shared release does NOT do

This section is first because it is the half that breaks a migration. Everything the shared workflow
*does* is discoverable by reading its inputs; what it refuses to do is discoverable only by noticing
an absence, and an absence is exactly what a reader skims past.

**`release-oci.yaml` creates no GitHub Release and attaches no assets, and it cannot.** Its
workflow-level permissions are `contents: read` (`release-oci.yaml:263-264`; `packages: write`
follows on `:265`, which is the only write it holds). A called workflow's permissions are capped at
its caller's, and this one caps itself below what writing a release needs. There is no `gh release`
anywhere in the file, no `release upload`, no `action-gh-release` and no other upload action; the
only string matching `releases/download` in the whole file is the `curl` that fetches a pinned `yq`
binary from `mikefarah/yq` (`:564`). The workflow says so about itself, under *What this workflow
deliberately does not do, and where it lives instead*:

> Release notes, assets on the caller's GitHub release: a called workflow's permissions are capped
> at its caller's and this one is `contents: read`, so they are TOP-LEVEL jobs of the caller
> (krateo-platformops/.github release-notes.yaml is called that way), never nested here.
>
> — `release-oci.yaml:206-208`

This is a design decision rather than an omission waiting to be fixed, and it is worth understanding
why before trying to argue it away. A reusable workflow that could write releases would have to
demand `contents: write` from every caller that uses it, including the many callers that only want a
chart pushed to a registry. The cap is what keeps a chart push from being an operation that can
rewrite git history, tags and release bodies in the caller's repository. The cost of the cap is that
one capability has to live upstairs, in the caller, and section 2 is how.

## 2. The release-asset worked example

**The blocker this file exists to answer.** A repository whose README tells people to install from
`https://github.com/<org>/<repo>/releases/download/<version>/compositiondefinition.yaml` is a
repository where the release asset *is* the product: the CompositionDefinition is applied by hand, so
a copy that exists only inside the chart archive helps nobody. Migrating to the shared release
without a plan for that asset silently removes the documented install path — the run is green, the
chart is published, and the URL in the README 404s.

**It keeps the capability by attaching in its own downstream job, not by expecting the shared
workflow to do it.** This is the pattern the workflow's own output description prescribes, and the
shape is fixed by three things at once:

```yaml
jobs:
  release:
    permissions:
      contents: read
      packages: write
    uses: krateo-platformops/.github/.github/workflows/release-oci.yaml@fe2f082be3b4f0b854e8120e07f6c0caa008556f # 3.2.0
    with:
      index_channel: blueprints
      oci_repo: oci://ghcr.io/krateo-blueprints/charts
      chart_version: ${{ github.event_name == 'workflow_dispatch' && inputs.chart_version || github.ref_name }}
      dry_run: ${{ github.event_name == 'workflow_dispatch' && inputs.dry_run }}
    secrets:
      charts_publish_token: ${{ secrets.CHARTS_PUBLISH_TOKEN }}

  assets:
    needs: release          # strictly after the chart is published: the chart is the primary
                            # artifact and an asset problem must never block it
    runs-on: ubuntu-latest
    permissions:
      contents: write       # scoped to THIS job alone, not to the workflow
    env:
      RESOLVED_SHA: ${{ needs.release.outputs.resolved_sha }}
      SHA: ${{ github.sha }}          # or whatever commit this release's version was stamped from
      VERSION: ${{ github.ref_name }}
      DRY_RUN: ${{ ... }}             # the same value the call above received
    steps:
      - name: The commit release-oci packaged is the commit the version names
        run: |
          set -euo pipefail
          if [ -z "${RESOLVED_SHA}" ] || [ "${RESOLVED_SHA}" != "${SHA}" ]; then
            echo "::error::release-oci packaged '${RESOLVED_SHA}' but ${VERSION} was stamped from '${SHA}'. Refusing to attach an artifact whose label does not match its bytes."
            exit 1
          fi
      # ... then check out ${SHA} by SHA, stamp, assert no placeholder survived, and upload.
```

Three properties of that job are load-bearing, and each of them is the fix for a different way the
naive version goes wrong.

**`contents: write` is scoped to the job, not to the workflow.** A `permissions:` block at the top of
the caller applies to every job, including the one that calls `release-oci.yaml`, and would hand the
whole shared release path a write token it does not want and does not use. Written per-job, the
packaging and pushing run read-only and exactly one job can write a release.

**It `needs:` the release job.** The chart is the primary artifact. An asset that fails to stamp must
not prevent the chart from being published, and an asset must never be attached for a version the
registry does not hold — a CompositionDefinition pinning a chart version that was never pushed is an
asset nobody can apply, and it is indistinguishable from a working one until someone applies it.

**It refuses unless `resolved_sha` equals the commit it stamped its version from.** This is the
assertion the shared workflow asks for in the description of that very output:

> The commit every job read and the packages were built from: `ref` when set, else github.sha. A
> caller asserts it equals the commit it stamped its version from before it attaches or announces
> anything.
>
> — `release-oci.yaml:254-256` (the output is named on `:254`; the sentence above is the
> `description:` on `:255`)

Say plainly what the assertion buys, because "assert the SHA" sounds like ceremony until the failure
is named. **It stops a CompositionDefinition stamped from one commit being attached beside a chart
published from another, and nothing checks that today.** The window is real rather than theoretical:
`release-oci.yaml` takes an optional `ref` input (`:245-248`), a caller that derives a pre-release
version from a chosen commit passes it, and the caller's own asset job starts from a *fresh checkout*
— the shared workflow packaged the commit it was handed, while the asset job stamps whatever its own
checkout resolved. If those two disagree, the release carries a CompositionDefinition claiming a
provenance its chart does not have. No step fails, no annotation appears, and the only way anyone
finds out is by diffing a published archive against an attached file. Comparing the output against
the SHA the version was stamped from turns that into a failed step before anything is attached.

A caller that passes no `ref` at all still gains from the assertion: `resolved_sha` is then
`github.sha`, so the comparison is cheap and it guards against the day someone adds a `ref`.

## 3. The input-to-input table

Each row is an input of `release-oci.yaml`, what it replaces in a typical repository-local
`release-tag.yaml`, and the trap. The traps are listed because every one of them produces a **green
run** when you get it wrong.

| Input | What it replaces | The trap |
| --- | --- | --- |
| `chart_version` (`:217-220`) | the version the local release computed from `github.ref_name` and substituted into `Chart.yaml`, `values.yaml` and the CompositionDefinition | On a tag the ref name **is** the version, so the input can stay empty. On a dispatch the ref name is a *branch*, and the input is what supplies the version. A dispatch that passes nothing is refused with the branch name as the version — which is the refusal working, not a bug. |
| `index_channel` (`:237-240`) | the local `publish-to-index` job, or the absence of one | **REQUIRED**, and required to be a statement rather than an omission. Legal values are `blueprints`, `pages`, `operators` and `none` (checked on `:361-362`). A chart left out of the index must be a deliberate `none`, not a forgotten input: an optional check silently protects nothing for a caller who forgets it, and that is how a chart ends up pushed but never indexed. |
| `oci_repo` (`:225-228`) | the registry path the local `helm push` used | **Must be overridden outside `krateo-platformops`.** Its default is `oci://ghcr.io/krateo-platformops/charts` (`:228`); left default, a repository in another organisation publishes to the wrong one. There *is* a guard, but it is narrow: `:371-377` refuses the default only for `index_channel: blueprints` and `pages`. For `operators` and for `none` nothing compares the organisation, so the default is taken and the push lands under `krateo-platformops` with every step green. |
| `chart_root` (`:229-232`) | the directory the local release `cd`'d into, or its hard-coded `helm package chart/` | The default `.` searches the whole repository minus some conventional exclusions (the prune list in the header, `:14-25`, applied by the `find` on `:636`). Naming the directory makes discovery **exact** instead of excluded-by-convention: a `Chart.yaml` added later in a directory that is not on the prune list cannot quietly become a second published chart. |
| `app_version` (`:221-224`) | the deployed image tag the local release wrote into `values.yaml` | Defaults to the latest semver tag of the application repository, derived as `<org>/<this repo minus any -chart suffix>` and read with `gh api .../tags` (`:513-520`; the input wins on `:515-516`, the fallback is the `else` branch on `:517-519`). **On a dispatch, set it explicitly.** The default is right on a tag push and wrong on a dispatch: a dispatched pre-release would publish a chart whose deployments pull the version it replaces, because the newest tag of the app repository is still the *previous* release. An enforcer for this is in flight, so treat this row as required practice rather than as a check that exists today — nothing in `3.2.0` fails a dispatch that leaves it empty. |
| `dry_run` (`:233-236`) | the local release's own publish gate | `auto \| true \| false`, default `auto`. Under `auto` a real publish happens **only** when the event is `push` **and** `ref_type` is `tag` (`:305`); every other event rehearses, `release:` and `schedule:` included. **An empty value is refused** with `exit 1`, deliberately (`:303`) — see the recipe below. |
| `preflight_working_directory` (`:241-244`) | wherever the local release ran `hack/release-preflight` from | Only needed when `hack/` is not at the repository root. |
| `ref` (`:245-248`) | nothing; new at 3.1.0 | A pre-release channel that publishes a build of a chosen commit passes it. Must be a full 40-hex lowercase SHA; refused on a tag push, and refused unless `index_channel` is `none`. A tag-driven release passes none and should keep passing none. |

### The `dry_run` recipe, and why the obvious one is wrong

Give the caller its own `workflow_dispatch` input defaulting to rehearse, and pass it through:

```yaml
on:
  push:
    tags: ["[0-9]+.[0-9]+.[0-9]+"]
  workflow_dispatch:
    inputs:
      dry_run:
        description: "Run every check and build every package -- no push, no index, no asset."
        type: boolean
        default: true          # the default is the safe value: publishing requires saying so
# ...
    with:
      dry_run: ${{ github.event_name == 'workflow_dispatch' && inputs.dry_run }}
```

A manual run then rehearses and a tag push publishes, which is what a dispatchable release holding
`packages: write` should do: it is one mis-click from an unintended version, so the safe value is the
default.

The expression reads oddly until you work out what each event gives it, so here it is. On a **tag
push** `github.event_name == 'workflow_dispatch'` is false, the `&&` short-circuits to `false`, and
GitHub passes that to a string input as `"false"` — which is *publish*, as the tag push should be.
On a **dispatch** it evaluates to the caller's own input, so the untouched default rehearses and
someone who explicitly unticks the box publishes. The header notes (`:178-180`) that a caller which
wants nothing but the tag-push behaviour can now drop the expression altogether and let the default
`auto` do it; the expression is what you keep when a dispatch must be *able* to publish.

**Warn, because this is the one that bites.** The naive
`${{ github.event_name == 'workflow_dispatch' && inputs.dry_run }}` is only correct for a caller that
*declares its own* `dry_run` input with a default. A caller that copies the expression without
declaring that input hands the shared workflow an **empty string**, and an empty string is refused —
not read as `false`, not read as `auto`:

> `dry_run` received an empty value: usually a caller passes the documented expression without
> declaring its own `dry_run` input (with a default). Pass auto, true or false.
>
> — `release-oci.yaml:303`

The refusal is deliberate and the header says why (`:120-128`, `:178-180`): an empty value means a
caller expression evaluated to nothing, and **both** of the tolerant readings are worse than failing.
Reading it as `false` would publish from a manual run; reading it as `auto` would hide the broken
caller, which then behaves correctly by accident until the day its triggers change.

## 4. What to delete, and what not to

R5 is explicit that a repository calling the shared release *and* keeping its own runs things twice,
and it is specific about which "its own" it means — a repository that adopted `PUBLISHING.md` rule 12
(its own `release-preflight.yaml` call) and rule 14 (pushing through the `chart-push` action) did so
on purpose, and `release-oci.yaml` now does both itself. So migrating deletes, beside adding the
call:

- the repository-local **`release-tag.yaml`** (whatever it is named locally);
- its own **`release-preflight` job** — `release-oci.yaml` runs it as a `needs:` of the job that
  pushes (`:404-416`), so a caller cannot get the order wrong any more;
- its own **`chart-push` push path** and any **`publish-chart.yaml` or index job**.

**Grep for the old workflow's filename before deleting it, and do it first.** The shared workflow's
own migration notes put this at step 1 (`:194-197`) for a reason: a script or a check that reads the
file by path — a pin read out of it, a screen that asserts something about its contents — stops
gating the moment it is deleted, while every check stays green. Retire or re-point each one on
purpose, in the same change.

**What does not go: a `contents: write` permission may still be needed, for the release body.** Do
not drop it by reading a stale comment, and this deserves spelling out because the stale comment is
one this organisation wrote. The shared `release-notes.yaml` **retired** its CHANGELOG commit input:

> RETIRED, kept so existing callers do not break. The per-repo CHANGELOG.md commit it used to
> control is gone: default branches carry rulesets requiring a pull request, and a bot pushing to
> main is what that rule exists to prevent. The changelog now accumulates in the feed repo under
> `notes/<repo>.md`, which the `aggregate` sink writes. This input has no effect.
>
> — `release-notes.yaml:61-68`, same commit

So a caller carrying `contents: write # ... the CHANGELOG commit` describes a write that **no longer
happens**. The comment is wrong. The permission may still be required, for something else:
`release-notes.yaml` itself declares `contents: write` for the **release body** (`release-notes.yaml:107-108`,
"the release body; granted by the top-level shim. No commit is made to this repo."), and a caller
that attaches assets needs it for the upload in section 2. The correct migration step is therefore to
**fix the comment and re-derive the permission from what the repository actually writes** — the
release body, the release assets — not to delete the line because its stated reason evaporated. A
dropped `contents: write` fails at the point of the write, which on a release path is after the chart
is already published.

## 5. What the shared path adds that a local one did not

A migration goes wrong in one of two ways. It publishes nothing, which is loud, or it fails a check
the local release never had, which reads as "the shared workflow is broken" unless you know the check
exists. These are the five, so that a failure is diagnosable rather than surprising.

**An image gate.** `verify-images` (`:389-402`) calls `chart-images.yaml` at a pinned commit (`:394`)
before anything is pushed, and refuses a chart that references a container image which does not
exist. The defect it closes is that such a chart publishes cleanly and then `ImagePullBackOff`s on
every install, several layers from the cause. A repository whose chart points at an image tag built
later in the same release will meet this gate on its first run.

**A registry immutability guard.** Every package is checked against the registry before any is pushed
(`:32-52`, the loop on `:803-818`). Not published is pushed; published with the same contents is
**skipped**, deliberately, so the published artifact — built by the commit that first released it —
stays and its provenance stamp keeps being true; published with *different* contents **fails the
whole release**, and so does a check the registry could not answer, because "could not check" is
never read as "not published". The skip is a provenance guarantee rather than tidiness, which is why
it is in front of the push and not an optimisation. Contents means the files in the package, not the
`.tgz` bytes, so an unchanged chart does not read as changed because `helm package` wrote fresh
mtimes.

**Discovery pruning.** The shared release discovers what to publish from the repository layout: every
directory holding a `Chart.yaml` that is not a vendored subchart, minus a prune list of directories
that hold charts which exist to be *read* — `examples`, `fixtures`, `testdata`, `test`, `tests`,
`e2e`, `sample`, `samples`, `docs`, `node_modules` and the rest (`:14-25`, applied on `:636`). A
local release that named its chart directory explicitly never had to care. The prune list is why a
repository with a fixture chart does not publish it, and `chart_root` is how a repository narrows
discovery further.

**A `release-preflight` hook.** The repository's own `hack/release-preflight <version>` runs strictly
before anything is pushed, by construction, because the job that runs it is a `needs:` of the job
that pushes (`:404-416`, `:419`). A caller no longer wires that order itself. A repository that had
no preflight gains the hook and nothing else; a repository that had one stops wiring it.

**Since 3.2.0: a `type: library` chart is skipped by the image gate with a stated reason rather than
refused.** A library chart can never render — `helm template` refuses it whatever the values — so the
gate's cannot-render refusal used to block every library-chart repository from the shared release
path altogether. The gate now reads `type:` from each chart's own `Chart.yaml` (missing means
`application`) and skips the image check for a library chart with
`skipped: library chart (not installable by design), ships no images`. The skip is logged, counted
apart from verified charts, and named in the final OK line, so "not verified" is visible rather than
inferred. Any **non-library** chart that does not render is still refused, unchanged. Tag `3.2.0` is
the version that carries this to callers: the change landed in `chart-images.yaml` and `3.2.0` is the
pin bump that lets a caller of `release-oci.yaml` see it.

## 6. An end-to-end migration, as a checklist

Sections 1-5 map inputs. This section is the order of work that took one repository from a
repository-local `release-tag.yaml` to a published release on the shared path. The repository is
`krateo-blueprints/krateo-keycloak-blueprint`, which has two charts in two channels
(`helm/keycloak` to `blueprints`, `helm/keycloak-operator` to `operators`). It was migrated on
`index_channel: auto` on 2026-12-02. **Line numbers in this section are read at tag `3.6.0`
(`36959c09771caaa981bb4b51816ccc15fec844d1`)**, not at `3.2.0` like the sections above. The
rehearsal record is that repository's PR #34 and scratch PR #36.

Each step names what went wrong when it was skipped, because the failures are what make the steps
worth keeping.

### 6.1 Before writing any workflow: where is the CompositionDefinition?

`ship-cd.sh` looks for `<chart dir>/compositiondefinition.yaml`, then for one in the chart directory's
**parent**, and never higher (`.github/actions/chart-version-guard/ship-cd.sh:22`, `:48-49`). A
repository-local release often staged the file itself (krateo-keycloak-blueprint's old release ran
`cp compositiondefinition.yaml helm/keycloak/compositiondefinition.yaml`). The shared release does not
stage it. So **a CompositionDefinition two or more levels above its chart worked for every past release
and fails at exactly the moment of migration.**

How it fails depends on the channel input:

- **A fixed `index_channel: blueprints`:** the index gate derives the channel itself, reads "no
  CompositionDefinition" as `operators`, and refuses the mismatch (`krateo-blueprints/charts`
  `.github/actions/index-gate/gate.sh:112-122`, PUBLISHING.md rule 2). It fails loudly.
- **`index_channel: auto`, before `3.6.0`:** the workflow derives `evidence=no-cd`, so `operators`. The gate
  derives `operators` from the same missing file, so the two **agree**, and the gate then skips every
  CompositionDefinition check for that channel. The release goes **green and wrong**, into the
  operators index. Two instruments that read the same broken input agree with each other; only the
  repository's inventory of CompositionDefinitions shows the contradiction.
- **`index_channel: auto`, since `3.6.0`:** that inventory is checked, and the release is refused
  (`release-oci.yaml:1348`) with a message that names both paths.

Do not rely on the refusal. Check first:

```sh
# every CompositionDefinition, and the chart(s) that can reach it (own dir, or parent)
git ls-files '*compositiondefinition.yaml'
git ls-files '*Chart.yaml'
```

If a CompositionDefinition is not in its chart's directory, `git mv` it there. Put it in the chart's
**own** directory, not the parent, when the parent holds another chart: every chart in that directory
would find the file, and each chart it does not name is refused at packaging. Then delete the local
staging step and fix the README's apply instructions. Point them at the stamped file attached to each
GitHub release, not the unstamped repository copy.

### 6.2 Make the chart render at its defaults, or give it `ci/*-values.yaml`

The image gate renders each chart with only its own `ci/*-values.yaml`
(`.github/workflows/chart-images.yaml:380`). A chart whose defaults do not render (a required value
with no default) fails the release before anything is pushed. Add `helm/<chart>/ci/render-values.yaml`
with the smallest valid values, and a `.helmignore` line `ci/` so the file stays out of the package.
(`krateo-keycloak-realm` needed this: `parentClient.redirectUris` has no default.)

### 6.3 Rehearse from a draft PR, not a dispatch

`workflow_dispatch` only runs a workflow that is already on the default branch, so a new caller
cannot be rehearsed that way before it is merged. A `pull_request` trigger runs from the PR's own
branch. Open a **draft** PR whose caller is the future `release.yaml`, triggered on `pull_request`:

```yaml
on:
  pull_request:
jobs:
  rehearse:
    uses: krateo-platformops/.github/.github/workflows/release-oci.yaml@<40-hex> # X.Y.Z
    permissions:
      contents: read
      packages: write          # release-oci's jobs inherit it; a caller cannot grant less and still run
    with:
      chart_version: "0.4.3"   # REHEARSAL ONLY: remove when this becomes release.yaml
      dry_run: "true"          # a string; explicit, so a later tag trigger cannot publish from this file
      index_channel: auto
      index_charts: "keycloak keycloak-operator"
      oci_repo: oci://ghcr.io/krateo-blueprints/charts   # the default is krateo-platformops: wrong org here
    secrets:
      charts_publish_token: ${{ secrets.PACKAGES_TOKEN }}
```

- **`chart_version` is required in a rehearsal.** Empty, it falls back to the ref
  (`release-oci.yaml:790`, `CHART_VERSION="${CHART_VERSION_INPUT:-${GITHUB_REF_NAME}}"`). On a pull
  request the ref is `<n>/merge`, and release-preflight refuses: `release version '34/merge' is not a
  plain X.Y.Z`. Use the unpublished version you will actually cut, so the stamp checks see real values.
- **The pin comment must be true.** The org pinned-uses lint accepts `# X.Y.Z`, `# main YYYY-MM-DD` or
  `# floating: …`, and refuses `# floating` on a 40-hex pin. A rehearsal against an **unmerged** commit
  has no honest passing form. Leave pinned-uses red on the draft rather than write `# main` for a commit
  that is not on main.

### 6.4 What a rehearsal can and cannot prove

A dry run stops before any push. `collect`, `publish-index-blueprints`, `publish-index-pages`,
`publish-index-operators` and `index-report` are all gated on `dry_run != 'true'`
(`collect` is gated directly, `release-oci.yaml:1837`; the `publish-index*` jobs and `index-report` are gated through `collect`'s result, `:1918-:1967`, and none of them reads `dry_run` itself). **No rehearsal exercises the index
half of the release.** The first real tag is its first execution. Assert in a rehearsal:

- the rehearse job's **conclusion** AND the `derivation` output, **together**. A green run with a wrong
  derivation is the defect, not a pass. Label such a run in the PR body so it is never cited as a pass.
- the per-chart `derive: chart=… channel=… evidence=…` lines, **anchored on the log's timestamp
  prefix**. The log also echoes the workflow's own shell source (`release-oci.yaml:1366`), so an
  unanchored count includes the program.
- every index job as **positively `skipped`** in the jobs API (`gh api repos/<o>/<r>/actions/runs/<id>/jobs`),
  not inferred from its absence.
- GHCR: the rehearsed version is **absent**, and the previous version is present as a control.

Read job logs with `gh run view <run> --job <id> --log`. `gh api …/logs --allow-escape-sequences` does
not exist on every `gh` (absent on 2.86.0). A script using it fails as an empty read and never
reaches its assertion.

A useful three-arm record when the CompositionDefinition moves:

1. **BEFORE:** the old layout on the old pin, to record whatever it does today. Expected: green.
2. **REFUSAL:** the old layout on a pin that refuses it.
3. **MOVED:** the new layout, giving the right derivation and green.

### 6.5 Convert the rehearsal into the release

- Trigger on `push: tags: ["[0-9]+.[0-9]+.[0-9]+"]` only, and pin a **tag**. Do not pin a real release to
  an untagged commit.
- **Remove `chart_version`.** A real release takes its version from the tag. A leftover hardcode stamps
  every future release with one number while looking correct, and a published version is immutable.
  Check its absence with a **paired control**, on the committed file:
  ```sh
  S=$(git rev-parse HEAD); f=.github/workflows/release.yaml
  absent=$(git show "${S}:${f}" | grep -c chart_version || true)    # must be 0
  control=$(git show "${S}:${f}" | grep -c index_channel || true)   # must be > 0, else the check is INVALID
  ```
  A comment that mentions `chart_version` counts too. Reword it.
- Remove `dry_run` from `release.yaml` (the default `auto` publishes on a tag push). Do not delete the
  rehearsal: it moves to its own file (6.7).
- Keep, as caller jobs:
  - a `preflight` that the commit's lint run concluded success, which release-oci `needs`;
  - a `packages-are-our-charts` that the `release-oci-charts` artifact is exactly the expected archives,
    each declaring its name and version;
  - a `release-assets` that attaches the stamped CompositionDefinition to the GitHub release
    (release-oci is `contents: read`).
- Delete `release-tag.yaml` and anything that asserted it, such as a local `check-chart-push.py`.

### 6.6 Assert on the published artefacts, not on the run

A green run and "published" in `index-report` are the workflow's opinion of itself. Check what was
published:

- **GHCR:** the new version of every chart is present. The previous version is present (control), and
  an impossible version is absent (control).
- **Each channel's served index lists the version**, with `sources:` naming the repository. Read the index
  at `https://krateo-blueprints.github.io/charts/<channel>/index.yaml`, the file the Marketplace reads.
  "Resolves anonymously from GHCR" and "the index lists it" are different claims.
  `krateo-openstack-blueprint` had only the first one true from 2026-10-09 to 0.3.36: every release
  succeeded while the Marketplace installed 0.2.0.
- **Cross-channel absence:** each chart is **not** listed in the other channels' indexes. Without
  this, "each index lists its chart" is also satisfied by publishing everything everywhere, and that
  is the one thing `auto` exists to decide.
- **Bytes:** the archive the index points at is byte-identical (sha256) to `helm pull` from GHCR.
- **Version came from the tag:** `Chart.yaml` inside the published archive reads the tag's version. This
  checks the effect, which the absence-grep in 6.5 cannot.
- **Content, for the consumer:** `helm template` the previous and new versions at the same values and
  diff them. Mask values a chart generates per render (random passwords, secrets) before diffing, and
  never print them. When nothing functional changed, say so: consumers then need no pin change.

An extractor that finds nothing in a multi-megabyte index is more likely broken than right. Give it a
must-be-present control (a chart and version you know is listed) before trusting an absence.

### 6.7 Keep the rehearsal: as a second file, not as the one you converted

6.5 turns the rehearsal into `release.yaml`, and if that is all you do the repository ends with **no
PR-time packaging check at all.** Packaging then runs for the first time on the tag push, where a
refusal is no longer cheap. The incident: `krateo-selfservice-blueprint` tag `0.2.84` died at
`package-and-push`. A newly added chart had no `.helmignore`, so its test script was swept into the
package, and that script contained the literal `CHART_VERSION`. The guard refused with *"about to
publish an unstamped placeholder"*. Nothing was published and the guard was right. **But the tag number
is burned.** Tag numbers are shared sequential state: a hole reads as a downgrade to anything that
orders by version, and re-cutting it later would carry whatever else merged in the meantime. A
rehearsal on the pull request that added the chart would have failed the same way, on a branch, for
free.

So keep the rehearsal, **as a separate file**:

| File | Trigger | `chart_version` | `dry_run` |
| --- | --- | --- | --- |
| `.github/workflows/release-rehearsal.yaml` | `on: pull_request` | a synthetic constant | `"true"` |
| `.github/workflows/release.yaml` | `on: push: tags` | **absent** | `auto`, or omitted |

The caller in `release-rehearsal.yaml` is the one in 6.3, unchanged except that it now lives on the
default branch. Pin it to a tag as `release.yaml` does, which also removes the pinned-uses problem 6.3
warns about, because the pin is no longer an unmerged commit. The constant is any plain `X.Y.Z`: the header's own rehearsal example uses
`"0.0.1"` (`release-oci.yaml:419` at `3.6.0`), and preflight's only requirement is the plain form,
which is why `<n>/merge` is refused. Pick one that cannot be mistaken for a real release of the
repository (`0.0.99` and `0.99.0` both passed preflight in rehearsals on 2026-12-03, a figure carried
over, not re-measured here), because a constant that looks like the next version is a trap of its own.

**The separation is structural, not stylistic.** The thing that makes the PR check work, a hardcoded
`chart_version` (on a pull request the ref is `<n>/merge`, see 6.3), is the thing that must never
appear in the real release: a hardcoded version *"freezes every future release at that number while
looking entirely correct, and a published version is immutable"* (`release-oci.yaml:405-406` at
`3.6.0`; 6.5 says the same). In one file, "remove `chart_version` when this becomes the release" is a
comment the next person has to obey, with the constant one paste away from the real thing. In two
files the release has no `chart_version` to get wrong, and 6.5's paired-control check stays a check on
a file that has no legitimate reason to carry one.

Three things to get right:

1. **Pass `dry_run: "true"`, not `auto`**, in the rehearsal file, although a `pull_request` event
   already resolves `auto` to a dry run (section 3). The header says why (`release-oci.yaml:409-410`
   at `3.6.0`): pass it explicitly *"so that the file cannot publish if a tag trigger is added to it
   later."* The action guarded is irreversible, so the file does not lean on a default that a later
   edit to `on:` would silently change. Belt and braces.
2. **It inherits 6.4's limit permanently.** A dry run skips `collect`, the three `publish-index-*` jobs
   and `index-report`, so a green rehearsal says nothing about the index, on every pull request, for
   as long as the file exists. The first real tag still is the index's first execution. 6.4 has what
   to assert and what stays unproven; it is not repeated here.
3. **What it does catch** is everything before the push: a file swept into a package that should not be
   there (the missing `.helmignore` above, which nobody predicts because the chart renders and the
   script is no part of it), a chart that fails to render at its defaults (6.2), and an unstamped
   placeholder. That is the `0.2.84` class, found on a pull request instead of on a tag.

**Scope: it protects what goes into a package, not whether a publisher exists.** The rehearsal catches
the `0.2.84` class and nothing else. A second burned tag is outside it. In
`krateo-blueprints/zendesk-provider-kog`, tag `0.3.4` points at `762fa368`, committed
2026-12-01T20:34:43Z, and the workflows directory at that commit holds `release-tag.yaml` but **no
`release-oci.yaml`**: the migration to the shared release merged afterwards. The tag was pushed into a
world with no publisher, and no workflow run was ever created for it. Measured on 2026-12-03: the
repository's runs carry no `head_branch` of `0.3.4`, and its only `release-oci` runs are a
`workflow_dispatch` on `main` and a push of the later tag `0.3.5`. The caller *does* trigger on
`push: tags: ["[0-9]+.[0-9]+.[0-9]+"]`, and that pattern matches `0.3.4` perfectly. **The trigger was
not there when the tag was pushed.** Packaging was never the problem, so a dry run of it is green and
says nothing.

The check that would catch this is a different one: before cutting a tag, assert that the release
workflow exists on the commit the tag points at. That check is **a gap, not a feature of this
section**. It has not been designed here, and the standing rehearsal must not be read as covering it.
It is specific to migration, because it is the migration's own merge order (tag first, workflow
later) that opens it.

### 6.8 A repository that has only ever published by dispatch has never run its release path

6.7 closes the gap before a tag: packaging, on a pull request. This is a different gap, and a
rehearsal does not close it either, because the gap is not in packaging. It is in **which event
the run was triggered by.** A `workflow_dispatch` and a tag push differ in exactly the two places
that decide a release:

1. **`dry_run: auto` publishes only on a tag push.** The "resolve mode" step reads
   `if [ "${EVENT_NAME}" = push ] && [ "${REF_TYPE}" = tag ]; then dry=false; else dry=true; fi`
   (`release-oci.yaml:588` at `3.8.0`). A dispatch publishes only when the caller passes
   `dry_run: "false"` explicitly, which is a different code path from the one a tag takes.
2. **`chart_version` falls back to the ref name on a tag and must be passed on a dispatch**:
   `CHART_VERSION="${CHART_VERSION_INPUT:-${GITHUB_REF_NAME}}"` (`release-oci.yaml:823` at `3.8.0`). The fallback
   is what every real release depends on, and a dispatch never exercises it.

A green dispatch that published therefore proves that the packaging, the push and the index work
when told the version and told to publish. It does not prove that a tag does either.

**Measured on 2026-12-03, four repositories published only by dispatch.** Counts of
`release-oci.yaml` runs by event, over all pages:

| Repository | `release-oci` runs | by `workflow_dispatch` | by tag push |
| --- | --- | --- | --- |
| `krateo-blueprints/krateo-auth-blueprint` | 2 | 2 | 0 |
| `krateo-blueprints/kyverno-blueprint` | 1 | 1 | 0 |
| `krateo-blueprints/cloudnative-pg-blueprint` | 4 | 4 | 0 |
| `krateo-blueprints/external-secrets-blueprint` | 2 | 2 | 0 |
| control: `krateo-blueprints/zendesk-provider-kog` | 2 | 1 | 1 (tag `0.3.5`) |

The control shows the count can see a tag push when there is one. In `krateo-auth-blueprint` the
`0.1.6` tag push ran only `release-tag` and `release-notes`; `release-oci` was added later. This
says nothing about any repository not in the table.

**The consequence.** The first time these repositories take their real release path, it will be on
a tag, and a tag is the one place a failure cannot be retried without burning a version number
(6.7 has what a burned number costs).

**The sharper half, for the two upstream-mirror repositories.** The tag must equal the wrapped
upstream version, and both of those versions are already published. Their first tag push therefore
does not exercise publishing at all: it takes `release-oci`'s identical-content skip path
(`skipped: ... is already published, contents identical; the published artifact stays`,
`release-oci.yaml:1538` at `3.8.0`), which is also untested there. **A mirror repository's first green tag push
proves the skip, not the publish.** Do not read it as evidence the publish path works.

There is no remedy in this section. Do not cut a throwaway tag to test: the number is permanent
shared state. The plan is to exercise the real path on each repository's next genuine release and
not to tag for the sake of testing.

## 7. Sweeping a fix in a shared workflow: key on the file the commit touched

The rest of this file is about the repository that *calls* the shared release. This section is the
question from the other side, asked after a fix lands in a shared workflow: **which repositories still
lack it?** Key the sweep on the pin of **the file the commit touched**, not on the pin of the workflow
you happen to own.

Measured 2026-12-02 across all 90 non-archived repositories of `krateo-blueprints`,
`krateo-platformops` and `krateo-agentiko`. Commit `8ab4a302` (#139) made `release-notes.yaml`
announce feed and Slack failures instead of swallowing them. It changes **only**
`.github/workflows/release-notes.yaml` (+37/-4), and `release-oci.yaml` never calls it: its header says
release notes are top-level jobs of the caller, *"never nested here"* (`:442` at `3.6.0`). Where each
repository's reference to `release-notes.yaml` stood:

| Reference to `release-notes.yaml` | Repositories |
| --- | --- |
| SHA-pinned **below** the fix | 55 |
| at or above it | 1 |
| floating on `@main` | 33 |
| defines it (the host) | 1 |

A first sweep keyed on the `release-oci` pin read "11 of 12". Wrong set and wrong magnitude: a
repository's `release-oci` pin says nothing about whether *its release-notes failures are silent*.

**The 33 floating on `@main` got the fix with no work. The 55 that pinned traded automatic fixes for
reproducibility, and paid for it with a failure mode nobody could see.** That is a trade with a cost,
not an argument against pinning: pinning stays right at a publisher boundary, and nothing here reverses
that. What it records is that the price of a pin is every fix to that file you did not take, and the
only way to learn the size of the bill is to sweep for it.

**Sweep on the call, not on a filename.** One repository called the reusable from `release-tag.yaml`
rather than `release-notes.yaml`, and a filename-keyed sweep missed it. 58 of 59 call sites were in the
conventionally named file: a convention true for 58 of 59 sites reads as a rule until it isn't. Search
workflow contents for `uses: .../release-notes.yaml@`, and give the extractor a control, a call site you
already know, so that an empty result reads as a broken extractor rather than as a clean org.

## 8. Taking or closing a bump PR on your pin: check the ancestry first

A caller that pins `release-oci.yaml` by SHA gets bump PRs from Dependabot, and neither a blanket
close nor a blanket merge is right. The check, the argument order that matters, and the measured
case are in the header of `release-oci.yaml`, under *CHECK THE ANCESTRY BEFORE CLOSING OR TAKING A
BUMP PR ON THIS PIN*. The short form:

```
gh api repos/krateo-platformops/.github/compare/<YOUR CURRENT PIN SHA>...<OFFERED TAG>
```

Read `status`, not `behind_by` alone, and **write your own pin first**. Measured by a caller
repository on a real `2.3.2` -> `3.8.0` offer, 2026-12-05: `compare/<pin>...3.8.0` said
`status=ahead, ahead_by=67, behind_by=0` (a true descendant), while the reversed
`compare/3.8.0...<pin>` said `status=behind, behind_by=67`, which reads as a refusal. Same two
commits, opposite conclusion.

| `status` | Meaning | Action |
| --- | --- | --- |
| `ahead` with `behind_by=0` | a true descendant | take it |
| `identical` | a relabel of the same commit | a no-op, not an upgrade |
| `behind` or `diverged` | moves the pin backwards or sideways | close the PR |

Ancestry is also not adoption and not reachability. A tag can pass the check above, be widely
adopted, and still not be offered to a caller yet. The usual cause is mundane: Dependabot applies a
cooldown to a new version (about three days by default; see the caveat below) and offers the newest *eligible*
tag meanwhile. Measured 2026-12-05 across four callers, two releases of this workflow had been offered
to nobody, and two callers opening PRs 11 hours apart were offered different older tags; tag age alone
predicts all of it. **So a bump PR naming an older tag than the newest is usually correct behaviour,
not a fault: check the offered tag's age before concluding anything is wrong.** Do not re-tag a
release to make it visible, because a fresh tag restarts the cooldown and is strictly less reachable
than the one it replaces. The three days is Dependabot's documented default, not a figure these observations measured: they
bound it only to roughly 2.9 to 3.3 days, and any value in that window fits all of them. Treat the
mechanism as established and the threshold as not, and do not compute an eligibility time to the hour.
Check whether the tag is days old rather than hours; if a bump PR still names an older tag well after
that, the question is worth asking.

A note on how the cause was found, because it generalises. The earlier explanation (tag type) and the
cooldown explained the headline correlation equally well: two releases offered to nobody is consistent
with either. Only the cooldown explained why two callers eleven hours apart were offered *different*
older tags. A hypothesis consistent with all of your data can still be the wrong one, if the
observation that discriminates is the one it says nothing about.

Before reporting a zero, ask what would have to be true for a positive result to be *possible*, and
check that precondition separately. A control proving your instrument works says nothing about
whether the phenomenon had a chance to occur.

When two tags point at the same commit, write the newest accurate one beside your SHA. Both labels are
true, so the newer one costs nothing in correctness and leaves nothing newer for an automated bump to
propose. That is a fact about your file, not a prediction about a tool's behaviour. The cooldown does
not bear on this choice: it governs when Dependabot *proposes* a version, not when you may pin one,
and a hand-pin never waits for an offer. A correct measurement can be entirely irrelevant to the
action you are deciding.

Tags are still cut annotated, and the header says which endpoint resolves a
SHA to a tag and which one audits the tag type: two endpoints for two questions, and the one that is
right for resolving cannot see annotation. That is a resolution concern, not the cause of anything
above.

The header also gives a one-command check, `git ls-remote <repo> 'refs/tags/<T>'` and the same with
`^{}` appended, with the rule that an empty `^{}` means lightweight if the plain ref is non-empty and
"no such tag" only if both are empty. It is a resolution tool and says nothing about why a bump PR
names the tag it does.

## 9. Moving to the shared workflow adds SHA-pinned refs: check Dependabot still covers them

Everything above assumes the bump PR can be opened at all. Moving to the shared workflow adds
SHA-pinned refs, and a SHA pin is only half of a trade: it is what stops a moving tag from handing a
token to unreviewed code, and its cost is that nothing updates it. Dependabot is the other half, so
capping it caps the protection, and a repository where it is absent has the cost with none of the
protection.

There are **two different failure modes**, not two points on one scale. They have different symptoms,
and the second has none. A reader who thinks there is only one will check the limit and conclude they
are fine.

### Mode 1: configured, but the budget is full

`open-pull-requests-limit` **defaults to 5 whether or not anyone writes it down**, which is how a
repository ends up over the cap without anyone having decided to be. SHA-pinned refs alone can fill
it, and then a major-version bump on any other ref (a tag-pinned action, say) **cannot surface at
all** until some of the open PRs close.

**Its tell is visible:** a standing queue of bump PRs sitting at exactly the limit.

Measured 2026-12-05:

| Repository | `open-pull-requests-limit` | Distinct SHA-pinned refs | State |
| --- | --- | --- | --- |
| caller A | 5 (explicit) | 5 | saturated |
| caller B | 5 (default) | 6 | over |
| caller C | 5 (default) | 7 | over |

The repositories in both tables are not named here because this document is public; the owning teams were told
directly.

### Mode 2: not configured at all, so nothing is tracked

Dependabot **security** updates run with no config; **version** updates require one. A repository
with no `dependabot.yml` gets no version-update offers for its action refs, and **nobody is waiting
for one**: there is no queue to notice and no symptom at all. That absence is the point.

Measured 2026-12-05:

| Repository | `dependabot.yml` | Distinct SHA-pinned refs | Version offers ever |
| --- | --- | --- | --- |
| caller D | none | 10 | zero |
| caller E | none | 14 | zero |

What hid this: those two repositories show 31 and 1 Dependabot pull requests respectively, **none of
them for actions** (javascript and go, which are security updates). **A stream of Dependabot PRs is
not evidence that your action pins are tracked. Check for a `github-actions` entry in
`dependabot.yml`, never for Dependabot activity.**

### Counting your own refs

**The ref columns count SHA-pinned refs only, and are not the tracked count.** Dependabot tracks every
`github-actions` ref, tag-pinned ones included, so for a configured repository the true tracked count
is higher and the real saturation is worse than the tables show. One caller measured 5 SHA-pinned
plus 6 tag-pinned, 11 tracked against a limit of 5. The one measured exception is the two
unconfigured cases: both had zero tag-pinned refs, so the SHA count was the tracked count there and the
understatement does not rescue them. Count all the `uses:` refs in your own repository, both pin
styles, deduplicated, and compare that number to your limit.

## Re-reading this file

The facts above were read once, at one commit. Two of them are the kind that move: the narrow
`oci_repo` guard in section 3 may widen, and the `app_version` enforcer named in the same section is
in flight. When the pin a repository uses moves past `3.2.0`, re-read those two against the new tag
and update the citations to it. The point of naming the commit is that this is a mechanical check
rather than a judgement call: a line number that no longer says what this file claims is a defect
someone can find, which is not true of a citation into a branch.
