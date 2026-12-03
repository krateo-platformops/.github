# Recut consequences

Name a chart from its `Chart.yaml` `name:`, **never from the repository name.** A repository is not a chart, and after a recut it may be two. For repositories whose visibility is a standing decision, see `DECISIONS.md`.

Measured 2026-12-03, `krateo-blueprints/zendesk-provider-kog`:

    helm/zendesk-kog/Chart.yaml            -> name: zendesk-kog
    helm/zendesk-organisations/Chart.yaml  -> name: zendesk-organisations

The packages are `charts/zendesk-kog` and `charts/zendesk-organisations`. `charts/zendesk-provider-kog`, the name the repository suggests, does not exist today — and **it did**: a consumer's CI pulled `zendesk-provider-kog` 0.2.2 successfully on 2026-11-10, before the repository was renamed (11-22) and recut (12-01). Which of those removed it is unverified. So a repository-derived name may be not merely wrong but *retired*, and a consumer's working pin can stop resolving without anything being misconfigured.

**Why this is written down:** probing that name returned a 403, and two sessions read it as a visibility fault. It was not one. GHCR answers **403 at the token endpoint for a package path that does not exist**, and **404 at the manifest for a version missing from a package that does**:

    existing package, existing version     token=200  manifest=200
    existing package, missing version      token=200  manifest=404
    nonexistent package path               token=403  no token issued

So a 403 on a name derived from a repository tells you the name is wrong, nothing about the repository.
