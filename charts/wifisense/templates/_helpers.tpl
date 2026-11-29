{{- define "wifisense.fullname" -}}
{{- if contains .Chart.Name .Release.Name -}}
{{- .Release.Name | trunc 63 | trimSuffix "-" -}}
{{- else -}}
{{- printf "%s-%s" .Release.Name .Chart.Name | trunc 63 | trimSuffix "-" -}}
{{- end -}}
{{- end -}}

{{- define "wifisense.selectorLabels" -}}
app.kubernetes.io/name: {{ .Chart.Name }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end -}}

{{- define "wifisense.labels" -}}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" }}
{{ include "wifisense.selectorLabels" . }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end -}}

{{- define "wifisense.serviceAccountName" -}}
{{- if .Values.serviceAccount.create -}}
{{- default (include "wifisense.fullname" .) .Values.serviceAccount.name -}}
{{- else -}}
{{- default "default" .Values.serviceAccount.name -}}
{{- end -}}
{{- end -}}

{{- define "wifisense.config" -}}
{{- $config := deepCopy .Values.config -}}
{{- $sources := get $config "sources" | default dict -}}
{{- $monitor := get $sources "monitor" | default dict -}}
{{- $_ := set $monitor "enabled" .Values.monitor.enabled -}}
{{- $_ := set $monitor "accept_unknown" false -}}
{{- $_ := set $sources "monitor" $monitor -}}
{{- $_ := set $config "sources" $sources -}}
{{- toYaml $config -}}
{{- end -}}
