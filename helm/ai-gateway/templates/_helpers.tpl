{{- define "ai-gateway.labels" -}}
app.kubernetes.io/name: ai-gateway
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/version: {{ .Values.image.tag | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end }}

{{/* Datadog unified service tagging: gives every metric and log env, service and version tags. */}}
{{- define "ai-gateway.datadogLabels" -}}
tags.datadoghq.com/env: {{ .Values.environment | quote }}
tags.datadoghq.com/service: ai-gateway
tags.datadoghq.com/version: {{ .Values.image.tag | quote }}
{{- end }}

{{- define "ai-gateway.image" -}}
{{ required "image.repository is required" .Values.image.repository }}:{{ required "image.tag is required" .Values.image.tag }}
{{- end }}

{{/* Environment variables shared by the API and the ingestion job (database auth differs per workload). */}}
{{- define "ai-gateway.commonEnv" -}}
- name: ENVIRONMENT
  value: {{ required "environment is required" .Values.environment | quote }}
- name: AWS_REGION
  value: {{ .Values.bedrock.region | quote }}
- name: BEDROCK_CHAT_MODEL_ID
  value: {{ .Values.bedrock.chatModelId | quote }}
- name: BEDROCK_EMBEDDING_MODEL_ID
  value: {{ .Values.bedrock.embeddingModelId | quote }}
- name: EMBEDDING_DIMENSIONS
  value: {{ .Values.bedrock.embeddingDimensions | quote }}
- name: DB_HOST
  value: {{ required "database.host is required" .Values.database.host | quote }}
- name: DB_NAME
  value: {{ .Values.database.name | quote }}
- name: LOG_FORMAT
  value: json
{{- end }}
