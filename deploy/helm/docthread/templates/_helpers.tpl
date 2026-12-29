{{/* Chart name, trimmed to the 63 characters Kubernetes allows in names. */}}
{{- define "docthread.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/* Release-scoped base name, e.g. "prod-docthread". */}}
{{- define "docthread.fullname" -}}
{{- if .Values.fullnameOverride }}
{{- .Values.fullnameOverride | trunc 63 | trimSuffix "-" }}
{{- else }}
{{- $name := default .Chart.Name .Values.nameOverride }}
{{- if contains $name .Release.Name }}
{{- .Release.Name | trunc 63 | trimSuffix "-" }}
{{- else }}
{{- printf "%s-%s" .Release.Name $name | trunc 63 | trimSuffix "-" }}
{{- end }}
{{- end }}
{{- end }}

{{- define "docthread.chart" -}}
{{- printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" }}
{{- end }}

{{- define "docthread.selectorLabels" -}}
app.kubernetes.io/name: {{ include "docthread.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end }}

{{- define "docthread.labels" -}}
helm.sh/chart: {{ include "docthread.chart" . }}
{{ include "docthread.selectorLabels" . }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
app.kubernetes.io/part-of: docthread
{{- with .Values.commonLabels }}
{{ toYaml . }}
{{- end }}
{{- end }}

{{/* Component name and labels. Call with (dict "root" $ "component" "api"). */}}
{{- define "docthread.componentName" -}}
{{- printf "%s-%s" (include "docthread.fullname" .root) .component | trunc 63 | trimSuffix "-" }}
{{- end }}

{{- define "docthread.componentSelector" -}}
{{ include "docthread.selectorLabels" .root }}
app.kubernetes.io/component: {{ .component }}
{{- end }}

{{- define "docthread.componentLabels" -}}
{{ include "docthread.labels" .root }}
app.kubernetes.io/component: {{ .component }}
{{- end }}

{{/* Image reference. Call with (dict "root" $ "image" .componentImage). Component values override .Values.image. */}}
{{- define "docthread.image" -}}
{{- $img := mergeOverwrite (deepCopy .root.Values.image) (.image | default dict) -}}
{{- $registry := .root.Values.global.imageRegistry | default "" -}}
{{- $repo := $img.repository -}}
{{- if $registry }}{{- $repo = printf "%s/%s" (trimSuffix "/" $registry) $repo -}}{{- end }}
{{- if $img.digest }}
{{- printf "%s@%s" $repo $img.digest }}
{{- else }}
{{- printf "%s:%s" $repo (toString ($img.tag | default .root.Chart.AppVersion)) }}
{{- end }}
{{- end }}

{{- define "docthread.imagePullPolicy" -}}
{{- $img := mergeOverwrite (deepCopy .root.Values.image) (.image | default dict) -}}
{{- $img.pullPolicy | default "IfNotPresent" }}
{{- end }}

{{- define "docthread.serviceAccountName" -}}
{{- if .Values.serviceAccount.create }}
{{- default (include "docthread.fullname" .) .Values.serviceAccount.name }}
{{- else }}
{{- default "default" .Values.serviceAccount.name }}
{{- end }}
{{- end }}

{{/* Name of the Secret holding DOCTHREAD_* secrets: an existing one, one synced by External Secrets, or ours. */}}
{{- define "docthread.secretName" -}}
{{- if .Values.secrets.existingSecret }}
{{- .Values.secrets.existingSecret }}
{{- else }}
{{- printf "%s-secrets" (include "docthread.fullname" .) }}
{{- end }}
{{- end }}

{{- define "docthread.podSecurityContext" -}}
{{- $ctx := deepCopy .Values.podSecurityContext -}}
{{- if .Values.openshift }}
{{- $_ := unset $ctx "runAsUser" }}{{- $_ := unset $ctx "runAsGroup" }}{{- $_ := unset $ctx "fsGroup" }}
{{- end }}
{{- toYaml $ctx }}
{{- end }}

{{- define "docthread.containerSecurityContext" -}}
{{- $ctx := deepCopy .Values.containerSecurityContext -}}
{{- if .Values.openshift }}
{{- $_ := unset $ctx "runAsUser" }}{{- $_ := unset $ctx "runAsGroup" }}
{{- end }}
{{- toYaml $ctx }}
{{- end }}

{{/* Environment shared by every Python component: config map, secret, and URLs of bundled stores. */}}
{{- define "docthread.env" -}}
envFrom:
  - configMapRef:
      name: {{ include "docthread.fullname" . }}-config
  - secretRef:
      name: {{ include "docthread.secretName" . }}
      optional: true
env:
  - name: POD_NAME
    valueFrom: {fieldRef: {fieldPath: metadata.name}}
  - name: POD_NAMESPACE
    valueFrom: {fieldRef: {fieldPath: metadata.namespace}}
{{- if .Values.postgresql.enabled }}
  - name: POSTGRES_PASSWORD
    valueFrom:
      secretKeyRef: {name: {{ include "docthread.secretName" . }}, key: POSTGRES_PASSWORD}
  - name: DOCTHREAD_DATABASE_URL
    value: "postgresql://docthread:$(POSTGRES_PASSWORD)@{{ include "docthread.fullname" . }}-postgresql:5432/docthread"
{{- end }}
{{- if .Values.redis.enabled }}
  - name: DOCTHREAD_REDIS_URL
    value: "redis://{{ include "docthread.fullname" . }}-redis:6379/0"
{{- end }}
{{- if .Values.qdrant.enabled }}
  - name: DOCTHREAD_VECTOR_STORE
    value: qdrant
  - name: DOCTHREAD_VECTOR_URL
    value: "http://{{ include "docthread.fullname" . }}-qdrant:6333"
{{- end }}
{{- with .Values.extraEnv }}
{{ toYaml . | indent 2 }}
{{- end }}
{{- end }}

{{/* Spread pods over zones and nodes when the cluster allows it. Call with (dict "root" $ "component" "api"). */}}
{{- define "docthread.topologySpread" -}}
{{- if .root.Values.topologySpread.enabled }}
topologySpreadConstraints:
  - maxSkew: 1
    topologyKey: topology.kubernetes.io/zone
    whenUnsatisfiable: ScheduleAnyway
    labelSelector:
      matchLabels:
        {{- include "docthread.componentSelector" . | nindent 8 }}
  - maxSkew: 1
    topologyKey: kubernetes.io/hostname
    whenUnsatisfiable: ScheduleAnyway
    labelSelector:
      matchLabels:
        {{- include "docthread.componentSelector" . | nindent 8 }}
{{- end }}
{{- end }}

{{- define "docthread.components" -}}
api worker scheduler web mcp
{{- end }}
