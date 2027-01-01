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
{{- if $tracing.enabled }}
{{- /* Every entry of these names must keep message text out, and each name must be present. */}}
{{- $required := dict "AI_GATEWAY_TRACING_SEMCONV" "gen_ai" "OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT" "false" }}
{{- $seen := dict }}
{{- range $item := $tracing.env }}
{{- if hasKey $required $item.name }}
{{- if ne (toString $item.value) (get $required $item.name) }}
{{- fail (printf "tracing: %s must be %s to keep message content out of traces" $item.name (get $required $item.name)) }}
{{- end }}
{{- $_ := set $seen $item.name true }}
{{- end }}
{{- end }}
{{- if ne (len $seen) (len $required) }}
{{- fail "tracing: env must set the semantic convention and the capture switch that keep message content out of traces" }}
{{- end }}
{{- end }}
{{- toYaml $tracing }}
{{- end }}

{{/* One rule of an AIGatewayRoute. */}}
{{- define "gateway.rule" -}}
{{- $rule := .rule }}
{{- $salts := .salts }}
{{- $queue := .queue }}
{{- $limits := .limits }}
{{- $files := .files -}}
- matches:
    - headers:
        - {type: Exact, name: x-ai-eg-model, value: {{ $rule.model | quote }}}
        {{- range $name, $value := $rule.headers }}
        - {type: Exact, name: {{ $name }}, value: {{ $value | quote }}}
        {{- end }}
  {{- if $rule.name }}
  name: {{ $rule.name }}
  {{- end }}
  backendRefs:
    {{- range $priority, $ref := $rule.refs }}
    - name: {{ $ref.backend }}
      {{- if gt (len $rule.refs) 1 }}
      priority: {{ $priority }}
      {{- end }}
      {{- if $ref.kwargs }}
      {{- $salt := default (index $salts $rule.model) $ref.salt }}
      {{- $record := $files.Get (printf "catalog/%s.yaml" ($ref.server | default $ref.backend)) | fromYaml }}
      {{- if not $record.repetitionDetection }}
      {{- fail (printf "catalog: no entry with repetitionDetection for the server %s" $ref.backend) }}
      {{- end }}
      {{- $repeats := $record.repetitionDetection }}
      modelNameOverride: {{ $ref.modelName | default $ref.backend }}
      bodyMutation:
        # A top-level reasoning_effort or chat_template would override the mode below.
        remove: [reasoning_effort, chat_template{{ if not $salt }}, cache_salt{{ end }}]
        set:
          - path: chat_template_kwargs
            value: {{ toJson $ref.kwargs | quote }}
          - path: priority
            value: {{ (hasKey $queue.models $rule.model | ternary (index $queue.models $rule.model) $queue.default) | toString | quote }}
          - path: repetition_detection
            value: {{ dict "min_pattern_size" (int $repeats.minPatternSize) "max_pattern_size" (int $repeats.maxPatternSize) "min_count" (int $repeats.minCount) | toJson | quote }}
          {{- if $salt }}
          - path: cache_salt
            value: {{ toJson $salt | quote }}
          {{- end }}
          {{- if has $rule.model $limits.models }}
          - path: thinking_token_budget
            value: {{ required (printf "catalog: %s has no thinkingTokenBudget" $ref.backend) $record.thinkingTokenBudget | int | toString | quote }}
          {{- end }}
      {{- end }}
    {{- end }}
  {{- if $rule.headers }}
  excludeFromModelsEndpoint: true
  {{- end }}
  timeouts:
    request: {{ .timeout }}
{{- end }}

{{/* Semantic cache settings with the values override; empty while the cache is off. */}}
{{- define "gateway.semanticCache" -}}
{{- $cache := .Files.Get "semantic-cache.yaml" | fromYaml }}
{{- if not (hasKey $cache "enabled") }}
{{- fail "semantic-cache.yaml is missing or has no enabled switch" }}
{{- end }}
{{- range $key, $value := .Values.semanticCache }}
{{- $_ := set $cache $key $value }}
{{- end }}
{{- if and .Values.auth.enabled (not .Values.canaryOnly) $cache.enabled }}
{{- toYaml $cache }}
{{- end }}
{{- end }}
