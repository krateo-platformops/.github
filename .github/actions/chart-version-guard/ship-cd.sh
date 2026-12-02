#!/usr/bin/env bash
# Ships a chart's CompositionDefinition inside its package, stamped with the version it installs.
# release-oci.yaml runs it on every chart it publishes, and chart-version-guard.yaml runs it on a
# pull request, so a release and a pull request package a chart the same way.
#
#   ship-cd.sh source  <chart dir>               prints the CompositionDefinition the chart ships, or
#                                                nothing when it ships none
#   ship-cd.sh prepare <chart dir> [<version>]   stamps CHART_VERSION and SOURCE_REF in it with
#                                                <version> (left alone when omitted), puts it at
#                                                <chart dir>/compositiondefinition.yaml, and stops the
#                                                chart's .helmignore excluding it
#   ship-cd.sh verify  <chart.tgz> <oci repo>    refuses a package whose CompositionDefinition is
#                                                missing, or installs another chart or another version
#
# Why: the Marketplace installs from the krateo-blueprints helm index, and the index takes the
# archive GHCR holds (krateo-blueprints/charts PUBLISHING.md, rules 1 and 3). That archive has to
# carry the CompositionDefinition that registers it, at <name>/compositiondefinition.yaml, pinned
# to its own version. Before this, release-oci packaged without it and builder repositories packaged
# a second, different archive for the index (event-feedback 0.1.1: GHCR sha256 11b7f74e..., index
# 5f6dfa83...).
#
# Which file: <chart dir>/compositiondefinition.yaml, else the one in the chart directory's parent.
# Those are the two layouts that carry one:
#   - a builder repository (krateo-blueprints/builder-scaffold): the chart IS the repository root,
#     and the file sits beside Chart.yaml. Its .helmignore excluded the file, so `prepare` removes
#     that exclusion in the release's checkout. A seeded repository never receives scaffold updates,
#     so this is the only way the file reaches the ones already out there.
#   - a blueprint repository: blueprints/<name>/compositiondefinition.yaml beside the chart in
#     blueprints/<name>/chart/.
# A chart with neither ships none and is not touched: `source` prints nothing and callers skip the
# rest.
#
# A file found this way is not trusted to be about this chart. `verify` requires it to install
# exactly <oci repo>/<name> at the package's version, so a CompositionDefinition beside a chart for a
# different reason refuses the release, loudly, instead of shipping inside the wrong chart. When the
# file was the parent's and the chart has none of its own, the refusal says so and names both
# directories (krateo-platformops/.github#144); what is refused, and when, is the same either way.
#
# Needs: bash, tar, awk, GNU sed, yq v4.
set -euo pipefail

die() {
  echo "::error::$*" >&2
  exit 1
}

# Which of the two places held the file: own, parent, or none. `source` prints only the path, and a
# caller that has the path cannot tell the branches apart -- which is how a chart that ships NO
# CompositionDefinition, and was handed a neighbour's from the shared parent directory, was refused
# with a message about an install URL (krateo-keycloak-blueprint: nine siblings inherited `keycloak`'s
# and `keycloak-operator` was sent to inspect its own, nonexistent, file). Selection is unchanged;
# this only says where it looked.
origin_of() { # $1=chart dir
  if [ -f "$1/compositiondefinition.yaml" ]; then
    echo own
  elif [ -f "$(dirname "$1")/compositiondefinition.yaml" ]; then
    echo parent
  else
    echo none
  fi
}

source_of() { # $1=chart dir
  case "$(origin_of "$1")" in
    own) printf '%s\n' "$1/compositiondefinition.yaml" ;;
    parent) printf '%s\n' "$(dirname "$1")/compositiondefinition.yaml" ;;
  esac
}

# `verify` is handed only the package, and by then `prepare` has copied an inherited file into the
# chart directory, so the package looks identical whichever branch supplied it. `prepare` is the last
# step that knows, so it leaves a note keyed by chart name for `verify` to read when it must refuse.
# A missing or stale-looking note falls back to the plain wording: the note only ever adds a cause, it
# never changes what is refused.
origin_note() { # $1=chart name
  printf '%s/%s\n' "${SHIP_CD_STATE:-${RUNNER_TEMP:-${TMPDIR:-/tmp}}/ship-cd-origin}" "$1"
}

chart_name_of() { # $1=chart dir ; Chart.yaml's top-level name, quotes stripped; empty when unreadable
  { sed -n 's/^name:[[:space:]]*//p' "$1/Chart.yaml" 2>/dev/null || true; } | head -n1 | tr -d "\"'\r " || true
}

# A .helmignore line that excludes exactly this file: with or without the leading slash, with
# surrounding blanks. Anything broader (a glob) is not edited; `verify` then refuses the package,
# naming the file, because what the glob was meant to exclude is not this script's to decide.
unexclude() { # $1=chart dir
  local hi="$1/.helmignore"
  [ -f "$hi" ] || return 0
  awk '{ l = $0; gsub(/^[ \t]+|[ \t\r]+$/, "", l) } l != "/compositiondefinition.yaml" && l != "compositiondefinition.yaml"' \
    "$hi" >"$hi.ship-cd"
  if cmp -s "$hi" "$hi.ship-cd"; then
    rm -f "$hi.ship-cd"
  else
    mv "$hi.ship-cd" "$hi"
    echo "${hi}: no longer excludes compositiondefinition.yaml (in this checkout only), so the package carries it"
  fi
}

cmd="${1:-}"
case "$cmd" in
  source)
    [ $# -eq 2 ] || die "usage: ship-cd.sh source <chart dir>"
    source_of "$2"
    ;;

  prepare)
    [ $# -eq 2 ] || [ $# -eq 3 ] || die "usage: ship-cd.sh prepare <chart dir> [<version>]"
    d="$2"
    version="${3:-}"
    src="$(source_of "$d")"
    [ -n "$src" ] || exit 0
    # Record where the file came from before it is copied over (see origin_note). Always rewritten, so
    # a note left by an earlier run on this chart cannot outlive the layout it described.
    cname="$(chart_name_of "$d")"
    if [ -n "$cname" ]; then
      note="$(origin_note "$cname")"
      mkdir -p "$(dirname "$note")"
      if [ "$(origin_of "$d")" = parent ]; then
        printf '%s\n%s\n' "$d" "$src" >"$note"
      else
        rm -f "$note"
      fi
    fi
    # The same stamp release-oci applies to Chart.yaml, so chart and CompositionDefinition carry one
    # number. The file is in the release's own checkout; nothing is written back to the repository.
    if [ -n "$version" ]; then
      # Edited through a temp file, not sed's in-place flag: bare -i is GNU-only (BSD sed takes the script as
      # its backup suffix). cp -p gives the temp file the original's mode, which the redirect keeps; the mv
      # then replaces the path, as the in-place flag does.
      t="$(mktemp "$src.XXXXXX")"
      cp -p "$src" "$t"
      sed "s/CHART_VERSION/${version}/g; s/SOURCE_REF/${version}/g" "$src" >"$t" && mv "$t" "$src" || { rm -f "$t"; die "cannot stamp ${src}"; }
    fi
    dst="$d/compositiondefinition.yaml"
    if ! [ "$src" -ef "$dst" ]; then
      cp "$src" "$dst"
    fi
    unexclude "$d"
    echo "${d}: ships ${src}${version:+, stamped ${version}}"
    ;;

  verify)
    [ $# -eq 3 ] || die "usage: ship-cd.sh verify <chart.tgz> <oci repo>"
    tgz="$2"
    oci="${3%/}"
    command -v yq >/dev/null 2>&1 || die "ship-cd.sh needs yq v4"
    [ -f "$tgz" ] || die "no such package: $tgz"
    # Read the listing once and match with here-strings: `tar | grep -q` can kill tar with SIGPIPE,
    # and under pipefail that fails the test exactly when the file IS there.
    members="$(tar tzf "$tgz")"
    top="$(head -n1 <<<"$members" | cut -d/ -f1)"
    chart_yaml="$(tar -xzOf "$tgz" "${top}/Chart.yaml")"
    name="$(yq -r '.name' <<<"$chart_yaml")"
    version="$(yq -r '.version' <<<"$chart_yaml")"
    base="$(basename "$tgz")"
    grep -qxF "${name}/compositiondefinition.yaml" <<<"$members" ||
      die "${base}: no ${name}/compositiondefinition.yaml in the package. Is it excluded by a .helmignore pattern? Refusing to push."
    cd_yaml="$(tar -xzOf "$tgz" "${name}/compositiondefinition.yaml")"
    count="$(yq ea -r '[select(.kind == "CompositionDefinition")] | length' <<<"$cd_yaml")"
    [ "$count" = 1 ] ||
      die "${base}: ${name}/compositiondefinition.yaml holds ${count} CompositionDefinitions, not one. Refusing to push."
    cd_url="$(yq ea -r 'select(.kind == "CompositionDefinition") | .spec.chart.url' <<<"$cd_yaml")"
    cd_ver="$(yq ea -r 'select(.kind == "CompositionDefinition") | .spec.chart.version' <<<"$cd_yaml")"
    want_url="${oci}/${name}"
    if [ "$cd_url" != "$want_url" ]; then
      note="$(origin_note "$name")"
      if [ -f "$note" ]; then
        inh_dir="$(sed -n 1p "$note")"
        inh_src="$(sed -n 2p "$note")"
        die "${base}: ${inh_dir} ships no compositiondefinition.yaml of its own, so it inherited ${inh_src}, which installs '${cd_url}', not ${want_url}, where this package is pushed. Give ${inh_dir} its own compositiondefinition.yaml, or move the shared one into the chart that owns it. Refusing to push."
      fi
      die "${base}: its CompositionDefinition installs '${cd_url}', not ${want_url}, where this package is pushed. Refusing to push."
    fi
    [ "$cd_ver" = "$version" ] ||
      die "${base}: its CompositionDefinition installs version '${cd_ver}', not ${version}. Refusing to push."
    echo "${base}: carries ${name}/compositiondefinition.yaml installing ${want_url} ${version}"
    ;;

  *) die "usage: ship-cd.sh source|prepare|verify ..." ;;
esac
