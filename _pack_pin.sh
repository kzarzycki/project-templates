#!/usr/bin/env bash
# The engineering pack's version in a generated project's apm.yml. The template names the pack with no
# ref (apm resolves that to the default branch, which moves); the project owns the ref from its first pin,
# and Renovate moves it. Run from the project root.
#   first                   Pin a ref-less pack line to the newest stable release tag (`<package>-vX.Y.Z`,
#                           no `-dev` or `-next`) at or above FLOOR, read with `git ls-remote` from
#                           github.com/<owner>/<repo>, else to FLOOR itself: the files the template renders (the
#                           loop's .gatekeeper.yml and .agents/loop.yml) are read by no older pack (#252). Called by
#                           _post_gen.sh at generation. Offline, it pins FLOOR and says so. A line that already has a
#                           ref is left alone.
#   floor <pack>            Copier migration (copier.yml), after every update's merge: a release pin below FLOOR
#                           (`<package>-vX.Y.Z`, with or without `-dev`/`-next`) is raised to FLOOR, in one line. A
#                           newer pin, a ref-less line and a ref that is no release (a branch, a commit) stay as
#                           they are. The project then re-vendors with `mise run agent:sync`; until it does,
#                           lint:pack-lock fails.
#   strip|restore <pack>    Copier migration (copier.yml) for a project generated before the template stopped
#                           setting the ref. Without it the update's three-way merge deletes the project's
#                           ref, or conflicts with the one Renovate has since moved.
#                             strip   (before the merge) apm.yml names the pack with no ref, as the new
#                                     template renders it, so the merge sees the same change on both sides.
#                             restore (after the merge) the ref is read back from apm.yml as the project last
#                                     committed it. A pack entry that is not the plain two-line form is left
#                                     alone. Idempotent.
#   preset <pack>           renovate.json follows the pack pin's release line: a `-dev` ref directly under the pack's
#                           `- git: <pack>` line moves the preset from renovate/stable to renovate/dev, and a `-next` ref
#                           (the dev line's old suffix) to renovate/next, the old name of renovate/dev, since the stable
#                           preset's pattern matches neither and Renovate would never propose their bumps. Another
#                           package's ref doesn't count. A stable ref leaves the line alone:
#                           following dev from a stable pin is the project's choice (README). Called by _post_gen.sh
#                           on copy, and by a copier migration after every update's merge: copier runs its tasks on
#                           the fresh render before it puts the project's own changes back, so only a migration sees
#                           the project's pin. An adopted repo's `-dev` or `-next` pin moves the line at its next update.
set -euo pipefail

# The oldest engineering pack release the rendered files work with: the first to read .gatekeeper.yml and
# .agents/loop.yml (kzarzycki/agent-skills#4036). The template's one statement of it; README.md names it too.
FLOOR=engineering-v0.37.45-dev

mode="${1:?first|floor|preset|strip|restore}"

# A release tag's version as a sortable key, X.Y.Z then 1 for a stable release, 0 for a -dev or -next one; empty for a
# ref that is no release of the package.
release_key() {
  [[ "$1" =~ ^[A-Za-z0-9_.-]+-v([0-9]+)\.([0-9]+)\.([0-9]+)(-(dev|next))?$ ]] || return 0
  printf '%010d.%010d.%010d.%d\n' "${BASH_REMATCH[1]}" "${BASH_REMATCH[2]}" "${BASH_REMATCH[3]}" "$([ -z "${BASH_REMATCH[4]}" ] && echo 1 || echo 0)"
}
# Whether release $1 sorts below release $2.
older() { [ "$(release_key "$1")" \< "$(release_key "$2")" ]; }
[ -f apm.yml ] || exit 0

if [ "$mode" = first ]; then
  pack=$(sed -n 's|^    - \([A-Za-z0-9_.-]*/[A-Za-z0-9_.-]*/[A-Za-z0-9_.-]*\)$|\1|p' apm.yml | head -1)
  [ -n "$pack" ] || exit 0
  package="${pack##*/}"
  floor="$FLOOR"
  [ "$package" = engineering ] || floor=""
  tag=$(GIT_TERMINAL_PROMPT=0 git ls-remote --tags --refs "https://github.com/${pack%/*}" "refs/tags/$package-v*" 2>/dev/null \
    | sed 's|.*refs/tags/||' | grep -E "^$package-v[0-9]+\.[0-9]+\.[0-9]+$" | sort -V | tail -1 || true)
  if [ -n "$floor" ] && { [ -z "$tag" ] || older "$tag" "$floor"; }; then
    [ -n "$tag" ] || echo "  → could not read $pack's release tags (offline?): pinning the floor release" >&2
    tag="$floor"
  fi
  if [ -z "$tag" ]; then
    echo "  → could not read $pack's release tags (offline?): apm.yml names it with no ref, which installs the default branch; add 'ref: $package-vX.Y.Z' under it" >&2
    exit 0
  fi
  awk -v pack="$pack" -v tag="$tag" '$0 == "    - " pack { print "    - git: " pack; print "      ref: " tag; next } { print }' apm.yml > apm.yml.new
  mv apm.yml.new apm.yml
  echo "  → pinned $pack to $tag"
  exit 0
fi

pack="${2:?the pack source}"
# The ref on the line under `- git: <pack>`, in the apm.yml on stdin; empty when the pack has none.
pack_ref() {
  awk -v pack="$pack" '
    held { if ($0 ~ /^      ref:/) { sub(/^      ref:[ \t]*/, ""); sub(/[ \t]+$/, ""); print; exit } held = 0 }
    $0 == "    - git: " pack { held = 1 }
  '
}

case "$mode" in
  floor)
    ref="$(pack_ref < apm.yml)"
    { [ -n "$ref" ] && [ -n "$(release_key "$ref")" ] && older "$ref" "$FLOOR"; } || exit 0
    awk -v pack="$pack" -v ref="$FLOOR" '
      held { held = 0; if ($0 ~ /^      ref:/) { print "      ref: " ref; next } }
      $0 == "    - git: " pack { held = 1 }
      { print }
    ' apm.yml > apm.yml.new
    mv apm.yml.new apm.yml
    echo "  → apm.yml's $pack pin $ref is below $FLOOR, the oldest release that reads this template's files: raised to it; run mise run agent:sync and commit its output"
    ;;
  preset)
    [ -f renovate.json ] || exit 0
    [[ "$(pack_ref < apm.yml)" =~ -v[0-9]+\.[0-9]+\.[0-9]+-(dev|next)$ ]] || exit 0
    line="${BASH_REMATCH[1]}"
    grep -q '//renovate/stable"' renovate.json || exit 0
    sed "s|//renovate/stable\"|//renovate/$line\"|" renovate.json > renovate.json.new
    mv renovate.json.new renovate.json
    echo "  → renovate.json follows the pack's $line line, as its -$line pin in apm.yml does"
    ;;
  strip)
    awk -v pack="$pack" '
      skip { skip = 0; if ($0 ~ /^      ref:/) next }
      $0 == "    - git: " pack { print "    - " pack; skip = 1; next }
      { print }
    ' apm.yml > apm.yml.new
    mv apm.yml.new apm.yml
    # Copier diffs the index, so the edit has to be staged to count.
    git add apm.yml 2>/dev/null || true
    ;;
  restore)
    ref=$(git show HEAD:apm.yml 2>/dev/null | pack_ref) || true
    [ -n "$ref" ] || exit 0
    awk -v pack="$pack" -v ref="$ref" '
      skip { skip = 0; if ($0 ~ /^      ref:/) next }
      $0 == "    - " pack || $0 == "    - git: " pack { print "    - git: " pack; print "      ref: " ref; skip = 1; next }
      { print }
    ' apm.yml > apm.yml.new
    mv apm.yml.new apm.yml
    ;;
  *) echo "usage: $0 first, or $0 floor|preset|strip|restore <pack>" >&2; exit 2 ;;
esac
