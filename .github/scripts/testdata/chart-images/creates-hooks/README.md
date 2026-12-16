# creates-hooks
Two ordinary objects in different API groups plus one `helm.sh/hook` Job, so the `krateo.io/creates`
census (krateo-blueprints/charts PUBLISHING.md rule 20) can be observed doing three things at once:

    1 apps/Deployment      <- grammar: <count> <group>/<Kind>
    1 core/ConfigMap       <- the core group is written `core`, and apps/ sorts before core/

and NOT counting the Job, because rule 20 excludes documents carrying `helm.sh/hook`: a hook is not
what an install leaves behind.

The Deployment and the Job reference the same image on purpose, so the image census is unaffected by
the hook exclusion and the two gates cannot be confused for one another.

Read by .github/scripts/chart_images_test.py; do not delete as an unused test chart. No image named
here exists: the test puts a docker shim on PATH that answers "present".
