#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
#
# techo5-tree.sh — print the folder of the techo5 checkout this repository builds with, fetching it first
# if it is not there. TECHO5_VERSION names the release and its commit. What the Lenovo devices share with the
# Echos (slotctl, bootctl, techo5-lib.sh, the base root filesystem, deploy-rootfs.sh) is used from there, so
# there is no second copy of it here.
#
# TECHO5_TREE: a techo5 checkout to use as it is instead, for work on both at once.
set -euo pipefail
if [ -n "${TECHO5_TREE:-}" ]; then
	[ -f "$TECHO5_TREE/tools/linux/techo5-lib.sh" ] || { echo "techo5-tree: $TECHO5_TREE is not a techo5 checkout" >&2; exit 1; }
	cd "$TECHO5_TREE" && pwd
	exit
fi
ROOT=$(cd "$(dirname "$0")/.." && pwd)
read -r VERSION COMMIT < "$ROOT/TECHO5_VERSION"
T=$ROOT/.techo5/$VERSION
if [ ! -d "$T" ]; then
	mkdir -p "$ROOT/.techo5"
	N=$(mktemp -d "$ROOT/.techo5/new.XXXXXX")
	trap 'rm -rf "$N"' EXIT
	git clone -q -c advice.detachedHead=false -c core.autocrlf=false --depth 1 --branch "$VERSION" \
		"${TECHO5_REPO:-https://github.com/HuskerMinion/techo5.git}" "$N/t" >&2
	mv "$N/t" "$T"
fi
[ "$(git -C "$T" rev-parse HEAD)" = "$COMMIT" ] || { echo "techo5-tree: $T is not at $COMMIT, which TECHO5_VERSION names" >&2; exit 1; }
[ -z "$(git -C "$T" status --porcelain)" ] || { echo "techo5-tree: $T has changes: use TECHO5_TREE for work on techo5 itself" >&2; exit 1; }
echo "$T"
