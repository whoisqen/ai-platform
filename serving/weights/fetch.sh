#!/bin/sh
# Завантажує файли з SHA256SUMS, звіряє суми й лише тоді ставить позначку версії .verified.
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

# список перевіряється повністю до першого запиту
matches "$SUMS_FILE" "$SUMS_SHA256" || die "сума SHA256SUMS не збігається з каталогом"
if grep -qvE '^[0-9a-f]{64}  [A-Za-z0-9._/-]+$' "$SUMS_FILE"; then
  die "SHA256SUMS: рядок не у форматі sha256sum або з недозволеними символами"
fi
listed=$(sed 's/^.\{66\}//' "$SUMS_FILE")
[ -n "$listed" ] || die "SHA256SUMS порожній"
if printf '%s\n' "$listed" | grep -qE '(^|/)(\.|\.\.)?(/|$)|(^|/)\.verified|\.part(/|$)'; then
  die "SHA256SUMS: недозволений шлях"
fi
[ -z "$(printf '%s\n' "$listed" | sort | uniq -d)" ] || die "SHA256SUMS: повторний шлях"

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
      # без докачування хибна сума означає хибне джерело, повтор не допоможе
      [ -n "$resumed" ] || die "$file: сума не збігається"
    elif [ "$code" -eq 33 ]; then
      # сервер не підтримує Range
      rm -f "${part:?}"
    fi
    [ "$attempt" -lt "$ATTEMPTS" ] || die "$file: не завантажено за $ATTEMPTS спроб"
    attempt=$((attempt + 1))
    sleep "$RETRY_DELAY"
  done
}

# читання з дескриптора 3, щоб команди в циклі не з'їли список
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

# сервер моделі читає весь каталог, тому зайвих файлів у ньому бути не може
extra=$(cd "$TARGET_DIR" && find . ! -type d ! -path ./.verified | sed 's|^\./||' |
  while read -r found; do
    printf '%s\n' "$listed" | grep -qxF -- "$found" || printf '%s ' "$found"
  done)
if [ -n "$extra" ]; then
  rm -f "${marker:?}"
  die "файли поза SHA256SUMS: $extra"
fi

printf '%s\n' "$SUMS_SHA256" > "$marker.tmp"
mv -f "$marker.tmp" "$marker"
echo "fetch: ваги перевірено, позначку записано"
