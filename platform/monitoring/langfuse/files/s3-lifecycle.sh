#!/bin/sh
# Expires every object of the Langfuse bucket; the bucket must hold nothing else, as this replaces its rules.
set -eu


# The key goes through stdin, not the process arguments.
request() { # path curl-arguments...
  path=$1
  shift
  printf 'user = "%s:%s"\n' "$S3_ACCESS_KEY" "$S3_SECRET_KEY" |
    curl -sS --max-time 60 -K - --aws-sigv4 "aws:amz:$S3_REGION:s3" "$@" "$S3_ENDPOINT/$path"
}

code=$(request "$S3_BUCKET" -o /dev/null -w '%{http_code}' -X PUT)
# 409: the bucket exists
case $code in
  200 | 409) ;;
  *) echo "s3-lifecycle: cannot create the bucket $S3_BUCKET (HTTP $code)" >&2; exit 1 ;;
esac

body="<LifecycleConfiguration><Rule><ID>expire</ID><Status>Enabled</Status><Filter><Prefix></Prefix></Filter><Expiration><Days>$RETENTION_DAYS</Days></Expiration><NoncurrentVersionExpiration><NoncurrentDays>1</NoncurrentDays></NoncurrentVersionExpiration><AbortIncompleteMultipartUpload><DaysAfterInitiation>1</DaysAfterInitiation></AbortIncompleteMultipartUpload></Rule></LifecycleConfiguration>"
# Content-MD5 is the base64 of the binary digest; the image has md5sum but no openssl.
md5=$(for byte in $(printf '%s' "$body" | md5sum | cut -c1-32 | sed 's/../& /g'); do
  # shellcheck disable=SC2059
  printf "\\$(printf '%03o' "0x$byte")"
done | base64)
request "$S3_BUCKET?lifecycle" --fail-with-body -X PUT -H "Content-MD5: $md5" --data-binary "$body"
