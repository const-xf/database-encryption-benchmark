#!/usr/bin/env bash
# C2 key-management test (LUKS): passphrase change vs volume (master) key change.
#
# Works ONLY on a throw-away test image (/data/rottest.img). 
#
# Run from the repo folder (it asks for your sudo password):
#   bash scripts/keyrot_luks.sh [SIZE_GB] [REPS]
# Try   bash scripts/keyrot_luks.sh 1 1   first, then e.g.  bash scripts/keyrot_luks.sh 4 3
set -euo pipefail

SIZE_GB="${1:-2}"
REPS="${2:-1}"
IMG=/data/rottest.img
MAP=rottest
OUT=results/keyrot_luks.csv

command -v cryptsetup >/dev/null || { echo "cryptsetup not found"; exit 1; }
[ -e "$IMG" ] && { echo "$IMG already exists; remove it yourself first (sudo rm $IMG)"; exit 1; }
mkdir -p results

WORK="$(mktemp -d)"
MNT="$WORK/mnt"; mkdir -p "$MNT"
LOOP=""; CREATED=0

cleanup() {
  sudo umount "$MNT" 2>/dev/null || true
  sudo cryptsetup close "$MAP" 2>/dev/null || true
  [ -n "$LOOP" ] && sudo losetup -d "$LOOP" 2>/dev/null || true
  [ "$CREATED" = 1 ] && sudo rm -f "$IMG"
  rm -rf "$WORK"
}
trap cleanup EXIT

now()     { date +%s.%N; }
elapsed() { awk -v a="$1" -v b="$2" 'BEGIN{printf "%.2f", b-a}'; }
record()  {  # operation rep seconds
  [ -f "$OUT" ] || echo "operation,size_gb,rep,seconds,commit,timestamp" > "$OUT"
  echo "$1,$SIZE_GB,$2,$3,$(git rev-parse --short HEAD 2>/dev/null || echo none),$(date '+%Y-%m-%d %H:%M:%S')" >> "$OUT"
}

printf 'rotation-test-passphrase-A' > "$WORK/a.key"
printf 'rotation-test-passphrase-B' > "$WORK/b.key"
chmod 600 "$WORK"/*.key
KEY="$WORK/a.key"; ALT="$WORK/b.key"

echo "Creating a ${SIZE_GB} GB LUKS2 test image (aes-xts-plain64, 512-bit key)..."
sudo truncate -s "${SIZE_GB}G" "$IMG"; CREATED=1
LOOP="$(sudo losetup --find --show "$IMG")"
sudo cryptsetup luksFormat --batch-mode --type luks2 --cipher aes-xts-plain64 \
     --key-size 512 --key-file "$KEY" "$LOOP"

# put a known file on it so we can prove the data survives each operation
sudo cryptsetup open --key-file "$KEY" "$LOOP" "$MAP"
sudo mkfs.ext4 -q "/dev/mapper/$MAP"
sudo mount "/dev/mapper/$MAP" "$MNT"
sudo dd if=/dev/urandom of="$MNT/sample.bin" bs=1M count=256 status=none
SUM="$(sudo sha256sum "$MNT/sample.bin" | cut -d' ' -f1)"
sudo umount "$MNT"; sudo cryptsetup close "$MAP"

verify() {   # opens the volume with the current key and checks the sample file
  sudo cryptsetup open --key-file "$KEY" "$LOOP" "$MAP"
  sudo mount "/dev/mapper/$MAP" "$MNT"
  local got; got="$(sudo sha256sum "$MNT/sample.bin" | cut -d' ' -f1)"
  sudo umount "$MNT"; sudo cryptsetup close "$MAP"
  if [ "$got" = "$SUM" ]; then echo "  data check: OK"; else echo "  data check: FAILED"; exit 1; fi
}

LAST_REENC=0
for rep in $(seq 1 "$REPS"); do
  echo "== repetition $rep of $REPS =="

  echo "  passphrase change (luksChangeKey)..."
  t0=$(now); sudo cryptsetup luksChangeKey --key-file "$KEY" "$LOOP" "$ALT"; t1=$(now)
  tmp="$KEY"; KEY="$ALT"; ALT="$tmp"
  s=$(elapsed "$t0" "$t1"); record passphrase_change "$rep" "$s"; echo "  -> ${s} s"
  verify

  echo "  volume key change (reencrypt the whole device)..."
  t0=$(now); sudo cryptsetup reencrypt --batch-mode --key-file "$KEY" "$LOOP"; t1=$(now)
  s=$(elapsed "$t0" "$t1"); record volume_key_change "$rep" "$s"; echo "  -> ${s} s"
  LAST_REENC="$s"
  verify
done

echo
awk -v s="$LAST_REENC" -v g="$SIZE_GB" 'BEGIN{printf "Last volume key change: %.1f s for %s GB = %.1f s/GB; extrapolated to the 20 GB volume: about %.0f s (assumes time scales with device size).\n", s, g, s/g, 20*s/g}'
echo "Results appended to $OUT"
