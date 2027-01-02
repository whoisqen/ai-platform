{{- /* Reader policy and Kubernetes auth role of every consumer namespace. */ -}}
{{- define "openbao.consumers" -}}
{{- if .Values.consumers }}
initialize "consumers" {
{{- range $namespace, $consumer := .Values.consumers }}
  request "policy-{{ $namespace }}" {
    operation = "update"
    path = "sys/policies/acl/external-secrets-{{ $namespace }}"
    data = {
      policy = <<EOT
path "secret/data/{{ $namespace }}/*" {
  capabilities = ["read"]
}
{{- range $consumer.reads }}
path "secret/data/{{ . }}" {
  capabilities = ["read"]
}
{{- end }}
EOT
    }
  }
  request "role-{{ $namespace }}" {
    operation = "update"
    path = "auth/kubernetes/role/external-secrets-{{ $namespace }}"
    data = {
      bound_service_account_names = ["external-secrets-openbao"]
      bound_service_account_namespaces = ["{{ $namespace }}"]
      audience = "openbao"
      token_policies = ["external-secrets-{{ $namespace }}"]
      token_ttl = "10m"
      token_max_ttl = "1h"
    }
  }
{{- end }}
}
{{- end }}
{{- end }}
