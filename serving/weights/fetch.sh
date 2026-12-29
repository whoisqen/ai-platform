#!/bin/sh
# Downloads the files from SHA256SUMS, verifies checksums and only then writes the .verified version marker.
set -eu

: "${SUMS_FILE:?}" "${SUMS_SHA256:?}" "${SOURCE_URL:?}" "${TARGET_DIR:?}"
CURL_PROTO=${CURL_PROTO:-=https}
ATTEMPTS=${ATTEMPTS:-5}
RETRY_DELAY=${RETRY_DELAY:-30}
marker="$TARGET_DIR/.verified"
umask 022

die() {
  echo "fetch: $*" >&2
  exit 1
}

matches() {
  [ -f "$1" ] && [ "$(sha256sum < "$1")" = "$2  -" ]
}

# the list is validated completely before the first request
matches "$SUMS_FILE" "$SUMS_SHA256" || die "SHA256SUMS checksum does not match the catalog"
if grep -qvE '^[0-9a-f]{64}  [A-Za-z0-9._/-]+$' "$SUMS_FILE"; then
  die "SHA256SUMS: line is not in sha256sum format or has forbidden characters"
fi
listed=$(sed 's/^.\{66\}//' "$SUMS_FILE")
[ -n "$listed" ] || die "SHA256SUMS is empty"
if printf '%s\n' "$listed" | grep -qE '(^|/)(\.|\.\.)?(/|$)|(^|/)\.verified|\.part(/|$)'; then
  die "SHA256SUMS: forbidden path"
fi
[ -z "$(printf '%s\n' "$listed" | sort | uniq -d)" ] || die "SHA256SUMS: duplicate path"

mkdir -p "$TARGET_DIR"
rm -f "${marker:?}.tmp"

download() {
  file=$1 sum=$2
  target="$TARGET_DIR/$file"
  part="$target.part"
  attempt=1
  while :; do
    resumed=
    [ -s "$part" ] && resumed=1
    code=0
    curl --silent --show-error --fail --location \
      --proto "$CURL_PROTO" --proto-redir "$CURL_PROTO" \
      --connect-timeout 30 --speed-limit 1024 --speed-time 300 \
      --continue-at - --output "$part" -- "$SOURCE_URL/$file" || code=$?
    if [ "$code" -eq 0 ]; then
      if matches "$part" "$sum"; then
        mv -f "$part" "$target"
        return 0
      fi
      rm -f "${part:?}"
      # without resume a wrong checksum means a wrong source, retrying will not help
      [ -n "$resumed" ] || die "$file: checksum mismatch"
    elif [ "$code" -eq 33 ]; then
      # the server does not support Range
      rm -f "${part:?}"
    fi
    [ "$attempt" -lt "$ATTEMPTS" ] || die "$file: not downloaded after $ATTEMPTS attempts"
    attempt=$((attempt + 1))
    sleep "$RETRY_DELAY"
  done
}

# read from descriptor 3 so that commands in the loop do not consume the list
sum=
while read -r sum file <&3 || [ -n "$sum" ]; do
  if matches "$TARGET_DIR/$file" "$sum"; then
    rm -f "${TARGET_DIR:?}/${file:?}.part"
  else
    rm -f "${marker:?}"
    mkdir -p "$(dirname "$TARGET_DIR/$file")"
    download "$file" "$sum"
  fi
  sum=
done 3< "$SUMS_FILE"

# the model server reads the whole directory, so it must not contain extra files
extra=$(cd "$TARGET_DIR" && find . ! -type d ! -path ./.verified | sed 's|^\./||' |
  while read -r found; do
    printf '%s\n' "$listed" | grep -qxF -- "$found" || printf '%s ' "$found"
  done)
if [ -n "$extra" ]; then
  rm -f "${marker:?}"
  die "files not listed in SHA256SUMS: $extra"
fi

printf '%s\n' "$SUMS_SHA256" > "$marker.tmp"
mv -f "$marker.tmp" "$marker"
echo "fetch: weights verified, marker written"
