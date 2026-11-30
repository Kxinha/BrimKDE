#!/usr/bin/env bash
set -euo pipefail
src=$(cd "$(dirname "$0")/.." && pwd)
version=$(sed -n 's/^__version__ = "\(.*\)"/\1/p' "$src/brim/version.py")
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
cd "$work"
archive="brim-$version.tar.gz"
tar -C "$src" --exclude=__pycache__ --exclude='*.pyc' --transform="s|^|brim-$version/|" \
    -czf "$archive" brim data LICENSE packaging/stage.sh
hash=$(sha256sum "$archive" | cut -d' ' -f1)
sed -e "s/^pkgver=.*/pkgver=$version/" -e "s/'SKIP'/'$hash'/" "$src/packaging/PKGBUILD" > PKGBUILD
# The recipe stages architecture-independent sources. Runtime dependencies
# are resolved by pacman when installing the resulting package.
PKGDEST="$work" SRCDEST="$work" BUILDDIR="$work" PKGEXT=.pkg.tar.zst makepkg --nodeps --noconfirm --nosign
mkdir -p "$src/dist"
mv "brim-$version-1-any.pkg.tar.zst" "$src/dist/"
