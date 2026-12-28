{{- /* шаблон Job незмінний, тому назва містить хеш усього, що його змінює */}}
{{- define "weights.name" -}}
{{- $inputs := printf "%s %s %s %s %s %s %s %s %s %s" (toString .Values.name) .Chart.Version (toJson .Values.resources) .Values.revision .Values.sha256 .Values.sourceRepo .Values.endpoint .Values.image .Values.claimName (.Files.Get "fetch.sh") -}}
{{- printf "weights-%s" (.Values.name | trunc 46 | trimSuffix "-") -}}-{{ sha256sum $inputs | trunc 8 }}
{{- end }}

{{- define "weights.labels" -}}
app.kubernetes.io/name: model-weights
app.kubernetes.io/instance: {{ .Values.name | quote }}
{{- end }}
