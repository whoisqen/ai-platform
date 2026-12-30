{{/* Servers the Envoy sends requests to: backend name to namespace. */}}
{{- define "gateway.backends" -}}
{{- if .Values.auth.enabled }}
{{- range $name, $backend := .Values.departments.backends }}
{{ $name }}: {{ $backend.namespace }}
{{- end }}
{{- else }}
{{- range .Values.routes }}
{{ .model }}: {{ .namespace }}
{{- end }}
{{- end }}
{{- end }}

{{/* tracing.yaml with values overrides applied per key, so a lone enabled=true keeps env. */}}
{{- define "gateway.tracing" -}}
{{- $tracing := (.Files.Get "tracing.yaml" | fromYaml).tracing }}
{{- range $key, $value := .Values.tracing }}
{{- $_ := set $tracing $key $value }}
{{- end }}
{{- toYaml $tracing }}
{{- end }}
