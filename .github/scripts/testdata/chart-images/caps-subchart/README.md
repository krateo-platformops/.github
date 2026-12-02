# caps-subchart
The only guarded image is in the vendored subchart under charts/sub.

These charts are the ONLY coverage the chart-images gate has for the API versions it declares. They are read
by .github/scripts/chart_images_test.py; do not delete them as unused test charts. No image named here exists:
the test puts a docker shim on PATH that answers "present", so the gate is observed SEEING each reference.
