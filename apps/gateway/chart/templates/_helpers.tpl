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
