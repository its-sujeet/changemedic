{{- define "changemedic.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" }}
{{- end }}

{{- define "changemedic.fullname" -}}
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

{{- define "changemedic.chart" -}}
{{- printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" }}
{{- end }}

{{- define "changemedic.labels" -}}
helm.sh/chart: {{ include "changemedic.chart" . }}
{{ include "changemedic.selectorLabels" . }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end }}

{{- define "changemedic.selectorLabels" -}}
app.kubernetes.io/name: {{ include "changemedic.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end }}

{{- define "changemedic.serviceAccountName" -}}
{{- if .Values.serviceAccount.create }}
{{- default (include "changemedic.fullname" .) .Values.serviceAccount.name }}
{{- else }}
{{- default "default" .Values.serviceAccount.name }}
{{- end }}
{{- end }}

{{- define "changemedic.watchedNamespace" -}}
{{- .Values.watched.namespace | default .Release.Namespace }}
{{- end }}

{{/*
Namespaces the operator Role is bound in: the watched namespace plus every
namespace the guardrails allow. A project registered for a namespace outside
this list can be collected from but never acted on, so binding exactly this set
keeps RBAC and the policy document describing the same blast radius.
*/}}
{{- define "changemedic.operatorNamespaces" -}}
{{- $watch := include "changemedic.watchedNamespace" . -}}
{{- $allowed := .Values.guard.allowedNamespaces | default (list) -}}
{{- $all := prepend $allowed $watch | uniq | sortAlpha -}}
{{- join "," $all -}}
{{- end }}
