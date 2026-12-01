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

## Re-reading this file

The facts above were read once, at one commit. Two of them are the kind that move: the narrow
`oci_repo` guard in section 3 may widen, and the `app_version` enforcer named in the same section is
in flight. When the pin a repository uses moves past `3.2.0`, re-read those two against the new tag
and update the citations to it. The point of naming the commit is that this is a mechanical check
rather than a judgement call: a line number that no longer says what this file claims is a defect
someone can find, which is not true of a citation into a branch.
