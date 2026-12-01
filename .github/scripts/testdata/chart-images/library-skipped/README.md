# library-skipped

The SAME chart as required-refuses (same template, same `required` that cannot be satisfied) with one line added,
`type: library`. A library chart can never render, so the gate must skip it, say so, and count it apart from the
verified charts. Paired with required-refuses: that one proves an application chart that does not render is still
refused, so the skip is narrow. Read by .github/scripts/chart_images_test.py.
