# Recut consequences

What a fresh-history recut does to packages and pins. The windows themselves are in `windows.json`; for repositories whose visibility is a standing decision, see `DECISIONS.md`.

## A recut may rename the chart, so consumers repin by NAME

Measured 2026-12-03 on `krateo-blueprints/zendesk-provider-kog`:

    helm/zendesk-kog/Chart.yaml            -> name: zendesk-kog
    helm/zendesk-organisations/Chart.yaml  -> name: zendesk-organisations
    charts/zendesk-provider-kog            -> 403 at the token endpoint, no such package

The package path moved. A consumer pinned to the old name does not get a stale version: it gets **nothing, permanently**.

**The trap:** GHCR answers **403 at the token endpoint for a package path that does not exist**, and **404 at the manifest for a version missing from a package that does**. Two sessions read a 403 on a retired name as a visibility fault. Re-measured 2026-12-03:

    existing package, existing version     token=200  manifest=200
    existing package, missing version      token=200  manifest=404
    nonexistent package path               token=403  no token issued

So a 403 here means check the name first. Derive the chart name from `Chart.yaml` `name:`, never from the repository name: a repository is not a chart, and after a recut it may be two.

## "Public" and "pullable" are different states

`windows.json` records the sequence: *"fresh-history recut (rename -> new public repo -> first publish re-links the GHCR packages -> flip public)"*. The window exists to cover the gap between the repository being public and the packages being linked to it. This sequence is the recorded procedure; it was not re-measured when this was written.
