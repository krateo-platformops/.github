# lookup-required
A chart that reads its platform settings from a CLUSTER-SCOPED object with `lookup` and calls `fail`
when it is absent. Rendered offline that is indistinguishable from a broken chart, and NO
`ci/*-values.yaml` can fix it: the settings are deliberately not values. It is the fixture for the
`ci/crds/*.yaml` + `ci/<world>-objects.yaml` convention.

It ships TWO worlds on purpose, because one object cannot express every configuration of a real chart
(mutually exclusive switches, two exposure modes). The union of their images is what the gate must
probe:

    world-a   default tag 1.0.0, and `extra` present   -> registry.invalid/looked-up:1.0.0
    world-b   default tag 2.0.0, and `extra` ABSENT    -> registry.invalid/looked-up:2.0.0
                                                       -> registry.invalid/no-extra:1.0.0

Both worlds also render `templates/crd-backed-kind.yaml`, a cert-manager Certificate, so the object
counts are 2 for world-a and 3 for world-b. It is a TRIPWIRE for the gate's helm pin, not a feature of
this chart: v3.19.0 does not map rendered kinds against the API server under `--dry-run=server`, a
newer helm does, and a bump would therefore break every world-bearing chart that renders a CRD-backed
kind. It carries no `image:` key, so it cannot change what the image arms count.

`no-extra` is a PLANTED CONTROL for per-world isolation: it renders only while `extra` does not exist,
world-a creates `extra`, and world-a renders first. Two worlds sharing one cluster therefore lose that
reference from the union, and the arm that asserts it fails. The tags do the same job for content: a
world whose object did not reach the render cannot produce its own tag.

These charts are the ONLY coverage the chart-images gate has for charts that render against cluster
objects. They are read by .github/scripts/chart_images_test.py; do not delete them as unused test
charts. No image named here exists: the test puts a docker shim on PATH that answers "present", so the
gate is observed SEEING each reference. The arm that renders the worlds needs a container runtime and
passes only where one is present (CI); the negative control and the setup-failure arm need none.
