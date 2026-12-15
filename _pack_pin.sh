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
#   floor <repo>            Copier migration (copier.yml), after every update's merge: every `<repo>/<package>` pin in
#                           apm.yml reaches FLOOR and the engineering pin's release, and the floor exits 0 whatever it
#                           finds (the migrations after it still have to run).
#                           - The engineering pin: a release below FLOOR (`<package>-vX.Y.Z`, with or without
#                             `-dev`/`-next`) is raised to it. A ref-less line or a `^X.Y.Z`/`~X.Y.Z` range is judged by
#                             the release apm.lock.yaml resolved it to, what apm installs next (with no lock entry, a
#                             range by its own version); below FLOOR, it gets an exact pin at FLOOR, a ref-less line in
#                             the `- git:` form `first` writes.
#                           - A sibling package (gatekeeper, loop, ...) is judged the same way against the target: the
#                             engineering pin if it is now an exact release, else FLOOR. Below it, the sibling is pinned
#                             at `<package>-v<the target's version>`, a tag agent-skills cuts for every package at each
#                             release. A newer pin stays: it is the project's choice.
#                           - Pins inside merge conflict markers are raised on each side, the marker lines kept byte for
#                             byte, and the floor says apm.yml has a conflict to resolve.
#                           - A branch, a commit, another range form or a ref-less line with no lock entry (apm installs
#                             the default branch) stays, with a line naming it.
#                           Each raise prints one line. Only `ref:` lines change, or a ref-less line gains one; every
#                           other byte stays. The project then re-vendors with `mise run agent:sync`; until it does,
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

# The oldest engineering pack release the rendered files work with: ships gatekeeper's stdlib pre-push guards
# (.agents/skills/gatekeeper/scripts/{push_merge_guard,hold_guard}.py) and gatekeeper-hooks (kzarzycki/agent-skills#4238).
# The template's one statement of it; README.md names it too.
FLOOR=engineering-v0.37.68-dev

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
    # apm.lock.yaml's entries as `<repo_url>/<virtual_path><TAB><resolved_ref>` lines, read from its plain YAML lines as
    # lint:pack-lock reads them.
    locks=""
    rm -f apm.yml.new 2>/dev/null || true
    [ ! -f apm.lock.yaml ] || locks=$(awk '
      function flush() { if (url != "" && resolved != "") print url (path == "" ? "" : "/" path) "\t" resolved; url = path = resolved = "" }
      /^- / { flush(); entry = 1; $0 = "  " substr($0, 3) }
      /^[^ ]/ && !/^- / { flush(); entry = 0 }
      entry && /^  (repo_url|virtual_path|resolved_ref):/ {
        key = $0; sub(/^  /, "", key); sub(/:.*/, "", key)
        value = $0; sub(/^  [a-z_]+:[ \t]*/, "", value); sub(/[ \t]+$/, "", value); gsub(/^["'\'']|["'\'']$/, "", value)
        if (key == "repo_url") url = value; else if (key == "virtual_path") path = value; else resolved = value
      }
      END { flush() }
    ' apm.lock.yaml) || locks=""
    PACK_LOCKS="$locks" awk -v repo="$pack" -v floor="$FLOOR" '
      # A release tag`s sortable key (X.Y.Z, then 1 for stable, 0 for -dev/-next); empty for any other ref.
      function release_key(ref,   v) {
        if (ref !~ /^[A-Za-z0-9_.-]+-v[0-9]+\.[0-9]+\.[0-9]+(-dev|-next)?$/) return ""
        v = ref; sub(/^.*-v/, "", v)
        return version_key(v)
      }
      function version_key(v,   part, stable) {
        stable = (v !~ /-(dev|next)$/); sub(/-(dev|next)$/, "", v)
        split(v, part, ".")
        return sprintf("%010d.%010d.%010d.%d", part[1], part[2], part[3], stable)
      }
      function is_marker(line) { return line ~ /^(<<<<<<<|\|\|\|\|\|\|\||=======|>>>>>>>)/ }
      function indent(line) { match(line, /^ */); return RLENGTH }
      function say(text) { print "  → apm.yml" text }
      # Judge pin p against bound (a release tag): sets new_ref[p] below it, else notes why it stays.
      function judge(p, bound, why,   ref, locked, key, desc, target, pkg, src) {
        ref = pin_ref[p]; locked = (pin_src[p] in lock) ? lock[pin_src[p]] : ""
        desc = ref == "" ? "<no ref>" : ref
        if (ref != "" && release_key(ref) != "") { key = release_key(ref); exact[p] = 1 }
        else if (ref == "" || ref ~ /^[\^~][0-9]+\.[0-9]+\.[0-9]+$/) {
          if (locked != "") {
            desc = desc " (apm.lock.yaml: " locked ")"
            key = release_key(locked)
            if (key == "") { left[p] = "'"'"'s " pin_src[p] " pin " desc " is locked at no release, so the floor can'"'"'t judge it: left as it is; this template'"'"'s files need " floor " or newer"; return }
          } else if (ref == "") {
            left[p] = "'"'"'s " pin_src[p] " has no ref and apm.lock.yaml no entry for it, so apm installs its default branch: left as it is; this template'"'"'s files need " floor " or newer"; return
          } else key = version_key(substr(ref, 2))
        } else {
          left[p] = "'"'"'s " pin_src[p] " pin " desc " is no release and no ^ or ~ range (a branch or a commit?): left as it is; this template'"'"'s files need " floor " or newer"; return
        }
        if (key >= release_key(bound)) return
        pkg = pin_pkg[p]; src = pin_src[p]
        if (pkg == "engineering-hooks" && release_key(bound) >= release_key("engineering-v0.37.68-dev")) {
          pkg = "gatekeeper-hooks"; src = repo "/gatekeeper-hooks"
          new_src[p] = src
        }
        target = bound; sub(/^.*-v/, "", target); target = pkg "-v" target
        new_ref[p] = target; exact[p] = 1
        if (p in new_src) {
          raised[p] = "'"'"'s " pin_src[p] " pin " desc " is below " bound ", " why ": renamed to " src " and raised to " target "; run mise run agent:sync and commit its output"
        } else {
          raised[p] = "'"'"'s " pin_src[p] " pin " desc " is below " bound ", " why ": raised to " target "; run mise run agent:sync and commit its output"
        }
      }
      NR == FNR {
        line[FNR] = $0; lines = FNR
        if (is_marker($0)) { if ($0 ~ /^<<<<<<</) conflict = 1; next }
        if (held && $0 ~ /^ *ref:/ && indent($0) > held_indent) {
          ref = $0; sub(/^ *ref:[ \t]*/, "", ref); sub(/[ \t]+#.*$/, "", ref); sub(/[ \t]+$/, "", ref); gsub(/^["'\'']|["'\'']$/, "", ref)
          pins++; pin_line[pins] = FNR; pin_item[pins] = held; pin_ref[pins] = ref; has_ref[held] = 1
          pin_src[pins] = item_src[held]; pin_pkg[pins] = item_pkg[held]
          next
        }
        if (held && ($0 ~ /^[ \t]*$/ || indent($0) > held_indent)) next
        held = 0
        if ($0 !~ /^ *- /) next
        source = $0; sub(/^ *- /, "", source); form = "short"
        if (source ~ /^git:[ \t]/) { form = "git"; sub(/^git:[ \t]+/, "", source) }
        # a YAML comment after the source is kept on write, never read as part of it
        comment = ""; if (match(source, /[ \t]+#.*$/)) { comment = substr(source, RSTART); source = substr(source, 1, RSTART - 1) }
        sub(/[ \t]+$/, "", source); gsub(/^["'\'']|["'\'']$/, "", source)
        if (index(source, repo "/") != 1) next
        rest = substr(source, length(repo) + 2)
        if (form == "short" && index(rest, "#")) {
          say("'"'"'s " source " is pinned in the <source>#<ref> form, which the floor doesn'"'"'t read: left as it is; this template'"'"'s files need " floor " or newer")
          next
        }
        if (rest !~ /^[A-Za-z0-9_.-]+(\/[A-Za-z0-9_.-]+)*$/) next
        items++; item_line[items] = FNR; item_form[items] = form; item_src[items] = source; item_comment[items] = comment
        item_pkg[items] = rest; sub(/\/.*/, "", item_pkg[items]); item_indent[items] = indent($0)
        if (form == "git") { held = items; held_indent = indent($0) }
        next
      }
      FNR == 1 {
        count = split(ENVIRON["PACK_LOCKS"], entries, "\n")
        for (i = 1; i <= count; i++) if (split(entries[i], field, "\t") == 2) lock[field[1]] = field[2]
        # A ref-less item is a pin of its own, on its own line.
        for (i = 1; i <= items; i++) if (!has_ref[i]) {
          pins++; pin_line[pins] = item_line[i]; pin_item[pins] = i; pin_ref[pins] = ""
          pin_src[pins] = item_src[i]; pin_pkg[pins] = item_pkg[i]; bare[pins] = 1
        }
        why = "the oldest release that reads this template'"'"'s files"
        target = floor
        for (p = 1; p <= pins; p++) if (pin_pkg[p] == "engineering") {
          judge(p, floor, why)
          final = (p in new_ref) ? new_ref[p] : pin_ref[p]
          if (exact[p] && release_key(final) > release_key(target)) target = final
        }
        if (target != floor) why = "the engineering pack'"'"'s release"
        for (p = 1; p <= pins; p++) if (pin_pkg[p] != "engineering") judge(p, target, why)
        # In file order: one line per raise or ref left as it is.
        for (n = 1; n <= lines; n++) for (p = 1; p <= pins; p++) if (pin_line[p] == n) {
          if (p in raised) {
            say(raised[p]); changed = 1; at[n] = p
            if ((p in new_src) && !bare[p]) rename_src[item_line[pin_item[p]]] = p
          }
          else if (p in left) say(left[p])
        }
        if (conflict) say(" has merge conflict markers: each side'"'"'s pins were judged on their own; resolve the conflict, then run mise run agent:sync and commit its output")
        if (!changed) exit
      }
      {
        if (FNR in rename_src) {
          p = rename_src[FNR]; out = $0
          sub(pin_src[p], new_src[p], out)
          print out > (FILENAME ".new"); next
        }
        if (!(FNR in at)) { print > (FILENAME ".new"); next }
        p = at[FNR]; pad = sprintf("%" item_indent[pin_item[p]] "s", "")
        src = (p in new_src) ? new_src[p] : pin_src[p]
        if (!bare[p]) { comment = ""; if (match($0, /[ \t]+#.*$/)) comment = substr($0, RSTART); match($0, /^ */); print substr($0, 1, RLENGTH) "ref: " new_ref[p] comment > (FILENAME ".new") }
        else if (item_form[pin_item[p]] == "git") {
          out = $0
          if (p in new_src) sub(pin_src[p], src, out)
          print out > (FILENAME ".new"); print pad "  ref: " new_ref[p] > (FILENAME ".new")
        }
        else { print pad "- git: " src item_comment[pin_item[p]] > (FILENAME ".new"); print pad "  ref: " new_ref[p] > (FILENAME ".new") }
      }
      END { if (changed) close(FILENAME ".new") }
    ' apm.yml apm.yml || true
    [ ! -f apm.yml.new ] || mv apm.yml.new apm.yml || true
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
