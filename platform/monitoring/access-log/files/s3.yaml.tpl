# A Helm template, added when s3.enabled; the key can only upload, so the sink never lists or reads the bucket.
sinks:
  access_s3:
    type: aws_s3
    inputs: [access_log]
    endpoint: {{ required "s3.endpoint is required" .Values.s3.endpoint | quote }}
    bucket: {{ required "s3.bucket is required" .Values.s3.bucket | quote }}
    region: {{ .Values.s3.region | quote }}
    force_path_style: true
    key_prefix: "access-log/%Y/%m/%d/"
    compression: gzip
    framing: {method: newline_delimited}
    encoding: {codec: json}
    batch: {timeout_secs: 300}
    # Kept on the node until the storage accepts it; 268435488 bytes is the smallest disk buffer of Vector.
    buffer: {type: disk, max_size: 268435488, when_full: block}
    healthcheck: {enabled: false}
