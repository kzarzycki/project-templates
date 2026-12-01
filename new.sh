#!/bin/sh
# Scaffold a project from the newest stable or dev tag of project-templates.
#
#   sh new.sh [--stable | --dev] <dest> [copier copy flags]
#
# With neither flag it asks "stable or dev?" (default stable; the answer is read from stdin, an empty one or
# end of input means stable). Copier picks the tag before it reads copier.yml, so a copier question cannot
# choose the version: this script finds the tag and passes it as --vcs-ref. Every other argument goes to
# `copier copy` unchanged. PROJECT_TEMPLATES_SRC overrides the template repository (a git URL or a local path).
set -eu

SRC=${PROJECT_TEMPLATES_SRC:-https://github.com/kzarzycki/project-templates.git}
die() { echo "new.sh: $*" >&2; exit 2; }

line=""
n=$#
while [ "$n" -gt 0 ]; do
  arg=$1; shift; n=$((n - 1))
  case $arg in
    --stable | --dev)
      [ -z "$line" ] || [ "$line" = "${arg#--}" ] || die "--stable and --dev exclude each other"
      line=${arg#--} ;;
    *) set -- "$@" "$arg" ;;
  esac
done
[ $# -gt 0 ] || die "usage: sh new.sh [--stable | --dev] <dest> [copier copy flags]"
command -v copier >/dev/null || die "copier is not installed: uv tool install copier"

if [ -z "$line" ]; then
  printf 'Which line do you want, stable or dev? [stable] ' >&2
  answer=""
  read -r answer || true
  case $(printf %s "$answer" | tr 'A-Z' 'a-z') in
    "" | s | stable) line=stable ;;
    d | dev) line=dev ;;
    *) die "answer stable or dev, not '$answer'" ;;
  esac
fi

# One line per version tag, "major.minor.patch.n tag": a stable tag counts as n=999999, so it sorts above its
# own dev tags, and the newest line is the newest tag. The stable line keeps only the stable tags.
remote=$(git ls-remote --tags --refs "$SRC") || die "cannot list the tags of $SRC"
keyed=$(printf '%s\n' "$remote" | sed 's#.*refs/tags/##' | sed -n -E \
  -e 's#^v([0-9]+)\.([0-9]+)\.([0-9]+)$#\1.\2.\3.999999 &#p' \
  -e 's#^v([0-9]+)\.([0-9]+)\.([0-9]+)-dev\.([0-9]+)$#\1.\2.\3.\4 &#p')
[ "$line" = stable ] && keyed=$(printf '%s\n' "$keyed" | grep '\.999999 ' || true)
tag=$(printf '%s\n' "$keyed" | sort -t. -k1,1n -k2,2n -k3,3n -k4,4n | tail -n 1 | cut -d' ' -f2)
[ -n "$tag" ] || die "$SRC has no $line version tag"

echo "new.sh: using $tag ($line)" >&2
exec copier copy --vcs-ref "$tag" "$SRC" "$@"
