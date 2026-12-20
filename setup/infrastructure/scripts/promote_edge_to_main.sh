#!/bin/sh
#
# promote_edge_to_main.sh — promote the latest edge packages to the main APK repository.
#
# Run ON THE SERVER (alefbet.net), as a user with write access to the
# repository directories and read access to the signing key directory.
# It mirrors the .github/actions/publish mechanism: the APKINDEX is rebuilt
# and signed inside a local alpine:3.24 docker container. The signing keys
# never leave the server.
#
# Usage:
#   promote_edge_to_main.sh <saphir|safecor> [--dry-run] [--arch=ARCH]
#
# Policy:
#   - The main repository receives only the LATEST version of each package
#     found in edge (superseded development builds are dropped from edge).
#   - Existing packages in the main repository are NEVER deleted (append-only).
#   - After the run, the edge repository keeps only the latest version of
#     each package.
#   - APKINDEX.tar.gz is rebuilt and signed in both repositories.
#
# Exit codes: 0 success, 1 error, 2 usage error.

set -u

usage() {
    cat <<EOF
Usage: $(basename "$0") <saphir|safecor> [--dry-run] [--arch=ARCH]

Promote the latest edge packages to the main APK repository, prune the edge
repository to the latest version of each package, and rebuild the signed
APKINDEX in both repositories.

Options:
  --dry-run     Show the promotion/deletion plan without changing anything
  --arch=ARCH   Architecture directory (default: x86_64)
EOF
}

[ $# -ge 1 ] || { usage; exit 2; }

PRODUCT="$1"
shift

DRY_RUN=0
ARCH=x86_64
for arg in "$@"; do
    case "$arg" in
        --dry-run) DRY_RUN=1 ;;
        --arch=*)  ARCH="${arg#--arch=}" ;;
        -h|--help) usage; exit 0 ;;
        *) echo "Error: unknown option '$arg'" >&2; usage; exit 2 ;;
    esac
done

case "$PRODUCT" in
    saphir|safecor) ;;
    *) echo "Error: product must be 'saphir' or 'safecor'" >&2; usage; exit 2 ;;
esac

BASE="/var/www/www.alefbet.net/github/$PRODUCT"
MAIN_DIR="$BASE/$ARCH"
EDGE_DIR="$BASE/edge/$ARCH"
KEY_DIR="/home/github-$PRODUCT"
KEY_NAME="$PRODUCT.rsa"

case "$PRODUCT" in
    saphir)  ORIGIN="Saphir" ;;
    safecor) ORIGIN="Safecor" ;;
esac

# --- Pre-checks ------------------------------------------------------------
[ -d "$MAIN_DIR" ] || { echo "Error: main repository directory not found: $MAIN_DIR" >&2; exit 1; }
[ -d "$EDGE_DIR" ] || { echo "Error: edge repository directory not found: $EDGE_DIR" >&2; exit 1; }
command -v docker >/dev/null 2>&1 || { echo "Error: docker is required on this host" >&2; exit 1; }
# The docker daemon runs as root and can read the key directory even when the
# host user cannot, so a host-invisible key falls back to a container check.
if [ ! -f "$KEY_DIR/$KEY_NAME" ]; then
    docker run --rm -v "$KEY_DIR:/mnt/keys:ro" alpine:3.24 \
        sh -c "test -f /mnt/keys/$KEY_NAME" >/dev/null 2>&1 || {
        echo "Error: signing key not found: $KEY_DIR/$KEY_NAME" >&2; exit 1; }
    echo "Note: key directory not host-readable but accessible from the docker container (signing OK)."
fi

echo "Product : $PRODUCT"
echo "Main    : $MAIN_DIR"
echo "Edge    : $EDGE_DIR"
if [ "$DRY_RUN" = "1" ]; then
    echo "Mode    : DRY-RUN (no change applied)"
else
    echo "Mode    : LIVE"
fi
echo

docker run --rm -i \
    -e PRODUCT="$PRODUCT" \
    -e ORIGIN="$ORIGIN" \
    -e DRY_RUN="$DRY_RUN" \
    -v "$MAIN_DIR":/mnt/main \
    -v "$EDGE_DIR":/mnt/edge \
    -v "$KEY_DIR":/mnt/keys:ro \
    alpine:3.24 sh -s <<'INNER'
set -eu

KEY="/mnt/keys/$PRODUCT.rsa"
[ -f "$KEY" ] || { echo "ERROR: signing key not found: $KEY" >&2; exit 1; }

# Preserve the ownership pattern of the existing repository files (published
# via SSH by the service account, e.g. github-saphir:github-saphir).
OWNER="$(stat -c '%u:%g' /mnt/main/APKINDEX.tar.gz 2>/dev/null || true)"

cd /mnt/edge

# --- Compute the latest version of each package present in edge ---
BEST=/tmp/best.txt
: > "$BEST"
for f in *.apk; do
    [ -f "$f" ] || continue
    b="${f%.apk}"
    rev="${b##*-}"; b="${b%-*}"
    ver="${b##*-}"; name="${b%-*}"
    fv="$ver-$rev"
    prev="$(awk -v n="$name" '$1==n{print $2}' "$BEST")"
    if [ -z "$prev" ] || [ "$(apk version -t "$prev" "$fv")" = "<" ]; then
        awk -v n="$name" '$1!=n' "$BEST" > "$BEST.tmp"
        mv "$BEST.tmp" "$BEST"
        echo "$name $fv $f" >> "$BEST"
    fi
done

[ -s "$BEST" ] || { echo "ERROR: no .apk found in $PWD" >&2; exit 1; }

# --- Build the plan ---
: > /tmp/promote.txt
: > /tmp/skip.txt
: > /tmp/delete.txt

while read -r name fv f; do
    if [ -f "/mnt/main/$f" ]; then
        echo "$name $fv $f" >> /tmp/skip.txt
    else
        echo "$name $fv $f" >> /tmp/promote.txt
    fi
done < "$BEST"

for f in *.apk; do
    [ -f "$f" ] || continue
    if ! awk -v f="$f" '$3==f{found=1} END{exit !found}' "$BEST"; then
        echo "$f" >> /tmp/delete.txt
    fi
done

echo "Latest version of each package (edge):"
cat "$BEST"
echo

if [ "$DRY_RUN" = "1" ]; then
    echo "=== DRY RUN — no change applied ==="
    echo "--- Promote to main ($(wc -l < /tmp/promote.txt | tr -d ' ')) ---"
    cat /tmp/promote.txt
    echo "--- Already in main, skipped ($(wc -l < /tmp/skip.txt | tr -d ' ')) ---"
    cat /tmp/skip.txt
    echo "--- Delete from edge ($(wc -l < /tmp/delete.txt | tr -d ' ')) ---"
    cat /tmp/delete.txt
    exit 0
fi

# --- Apply the plan (main is append-only: copy, never delete) ---
while read -r name fv f; do
    cp "$f" "/mnt/main/$f"
    echo "PROMOTED: $f ($fv) -> main"
done < /tmp/promote.txt

while read -r f; do
    rm -f "/mnt/edge/$f"
    echo "DELETED : $f (edge, superseded)"
done < /tmp/delete.txt

# --- Rebuild and sign the index in both repositories ---
cp "/mnt/keys/$PRODUCT.rsa.pub" /etc/apk/keys/
# abuild-sign comes from alpine-sdk (same dependency as the publish action).
apk add --no-cache alpine-sdk >/dev/null
for repo in /mnt/main /mnt/edge; do
    cd "$repo"
    if ls *.apk >/dev/null 2>&1; then
        apk index -d "$ORIGIN" -o APKINDEX.tar.gz *.apk
        abuild-sign -k "$KEY" -p "/mnt/keys/$PRODUCT.rsa.pub" APKINDEX.tar.gz
        # Keep the ownership of the files published by the service account.
        if [ -n "$OWNER" ]; then
            chown "$OWNER" *
        fi
        chmod 644 *
        echo "INDEX   : APKINDEX.tar.gz rebuilt and signed in $repo"
    else
        echo "WARNING : no .apk in $repo, index not rebuilt" >&2
    fi
done
INNER
status=$?

[ $status -eq 0 ] || { echo "Error: promotion failed (exit $status)" >&2; exit 1; }

echo
echo "Verify the publication:"
echo "  curl -s https://www.alefbet.net/github/$PRODUCT/$ARCH/ | grep -oE '[a-z0-9.-]+\\.apk' | sort -u"
echo "  curl -s https://www.alefbet.net/github/$PRODUCT/edge/$ARCH/ | grep -oE '[a-z0-9.-]+\\.apk' | sort -u"
echo "On a test appliance: apk update && apk add --simulate --no-scripts <pkg>=<version>"
