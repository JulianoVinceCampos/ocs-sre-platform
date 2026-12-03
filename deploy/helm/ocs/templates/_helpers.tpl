{{/*
Chart name, truncated to the DNS label limit.
*/}}
{{- define "ocs.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/*
Fully qualified resource prefix. With release "ocs" and chart "ocs" it is "ocs", which makes
the StatefulSet pods ocs-0..N and their Diameter Origin-Host ocs-N.<realm>.
*/}}
{{- define "ocs.fullname" -}}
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

{{- define "ocs.chart" -}}
{{- printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/*
StatefulSet name. Limited to 52 characters: the controller-revision-hash label of the pods
is "<name>-<10 char hash>" and must fit in 63.
*/}}
{{- define "ocs.ocsName" -}}
{{- include "ocs.fullname" . | trunc 52 | trimSuffix "-" }}
{{- end }}

{{- define "ocs.headlessName" -}}
{{- printf "%s-headless" (include "ocs.fullname" . | trunc 54 | trimSuffix "-") }}
{{- end }}

{{- define "ocs.nchfName" -}}
{{- printf "%s-nchf" (include "ocs.fullname" . | trunc 58 | trimSuffix "-") }}
{{- end }}

{{- define "ocs.draName" -}}
{{- printf "%s-dra" (include "ocs.fullname" . | trunc 59 | trimSuffix "-") }}
{{- end }}

{{- define "ocs.tariffsName" -}}
{{- printf "%s-tariffs" (include "ocs.fullname" . | trunc 55 | trimSuffix "-") }}
{{- end }}

{{/*
Common labels.
*/}}
{{- define "ocs.labels" -}}
helm.sh/chart: {{ include "ocs.chart" . }}
{{ include "ocs.selectorLabels" . }}
app.kubernetes.io/version: {{ .Values.image.tag | default .Chart.AppVersion | trunc 63 | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
app.kubernetes.io/part-of: ocs-sre-platform
{{- with .Values.commonLabels }}
{{ toYaml . }}
{{- end }}
{{- end }}

{{- define "ocs.selectorLabels" -}}
app.kubernetes.io/name: {{ include "ocs.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end }}

{{/*
Component labels. Usage: include "ocs.componentLabels" (dict "ctx" $ "component" "ocs")
*/}}
{{- define "ocs.componentLabels" -}}
{{ include "ocs.labels" .ctx }}
app.kubernetes.io/component: {{ .component }}
{{- end }}

{{- define "ocs.componentSelectorLabels" -}}
{{ include "ocs.selectorLabels" .ctx }}
app.kubernetes.io/component: {{ .component }}
{{- end }}

{{/*
Container image reference; a digest wins over the tag.
*/}}
{{- define "ocs.image" -}}
{{- if .Values.image.digest }}
{{- printf "%s@%s" .Values.image.repository .Values.image.digest }}
{{- else }}
{{- printf "%s:%s" .Values.image.repository (.Values.image.tag | default .Chart.AppVersion) }}
{{- end }}
{{- end }}

{{- define "ocs.serviceAccountName" -}}
{{- if .Values.ocs.serviceAccount.create }}
{{- default (include "ocs.ocsName" .) .Values.ocs.serviceAccount.name }}
{{- else }}
{{- default "default" .Values.ocs.serviceAccount.name }}
{{- end }}
{{- end }}

{{- define "ocs.draServiceAccountName" -}}
{{- if .Values.dra.serviceAccount.create }}
{{- default (include "ocs.draName" .) .Values.dra.serviceAccount.name }}
{{- else }}
{{- default "default" .Values.dra.serviceAccount.name }}
{{- end }}
{{- end }}

{{/*
FQDN:port resolved by the DRA (DRA_UPSTREAM_DNS). The headless Service only publishes Ready
pods, so a pod leaves the DRA ring as soon as it stops being Ready.
*/}}
{{- define "ocs.upstreamDNS" -}}
{{- printf "%s.%s.svc.%s:%d" (include "ocs.headlessName" .) .Release.Namespace .Values.clusterDomain (int .Values.ocs.ports.diameter) }}
{{- end }}

{{/*
FQDN of the DRA Service, used by the helm test.
*/}}
{{- define "ocs.draFQDN" -}}
{{- printf "%s.%s.svc.%s" (include "ocs.draName" .) .Release.Namespace .Values.clusterDomain }}
{{- end }}

{{/*
topologySpreadConstraints with the component labelSelector injected.
Usage: include "ocs.topologySpread" (dict "ctx" $ "component" "dra" "constraints" .Values.dra.topologySpreadConstraints "matchLabelKeys" (list "pod-template-hash"))
*/}}
{{- define "ocs.topologySpread" -}}
{{- range .constraints }}
- {{ toYaml (omit . "labelSelector" "matchLabelKeys") | indent 2 | trim }}
  labelSelector:
    matchLabels:
      {{- include "ocs.componentSelectorLabels" (dict "ctx" $.ctx "component" $.component) | nindent 6 }}
  {{- with $.matchLabelKeys }}
  matchLabelKeys:
    {{- toYaml . | nindent 4 }}
  {{- end }}
{{- end }}
{{- end }}

{{/*
NetworkPolicy peer for a {namespaceSelector, podSelector} pair from values; an empty
podSelector is omitted so the peer means "every pod of the matching namespaces".
*/}}
{{- define "ocs.namespacedPeer" -}}
- namespaceSelector:
    {{- toYaml .namespaceSelector | nindent 4 }}
  {{- with .podSelector }}
  podSelector:
    {{- toYaml . | nindent 4 }}
  {{- end }}
{{- end }}

{{/*
Render-time guards. Included by the StatefulSet template so that every install, upgrade and
`helm template` evaluates them.
*/}}
{{- define "ocs.validateValues" -}}
{{- $ocs := .Values.ocs }}
{{- if eq $ocs.store "oracle" }}
  {{- if not $ocs.oracle.dsn }}
    {{- fail "ocs.store=oracle requires ocs.oracle.dsn (e.g. oracle-db.oracle.svc.cluster.local:1521/OCSPDB)" }}
  {{- end }}
  {{- if not $ocs.oracle.existingSecret }}
    {{- fail (printf "ocs.store=oracle requires ocs.oracle.existingSecret: a Secret with keys %q and %q (credentials are never taken from plain values)" $ocs.oracle.usernameKey $ocs.oracle.passwordKey) }}
  {{- end }}
  {{- if and .Values.networkPolicy.enabled (empty $ocs.oracle.egressCidrs) }}
    {{- fail "ocs.store=oracle with networkPolicy.enabled requires ocs.oracle.egressCidrs: without it the OCS egress policy blocks the database and every pod stays NotReady" }}
  {{- end }}
{{- end }}
{{- if and $ocs.autoscaling.enabled (ne $ocs.store "oracle") }}
  {{- fail "ocs.autoscaling.enabled requires ocs.store=oracle. With store=memory each pod holds its own balances and reservations in RAM and nothing reshards them: scale-in discards the state of the removed pod and scale-out starts a pod with freshly seeded balances. Scale the memory store manually, or move balances to Oracle." }}
{{- end }}
{{- $ocsMin := int $ocs.replicaCount }}
{{- if $ocs.autoscaling.enabled }}
  {{- $ocsMin = int $ocs.autoscaling.minReplicas }}
{{- end }}
{{- if and $ocs.pdb.enabled (or (kindIs "float64" $ocs.pdb.minAvailable) (kindIs "int64" $ocs.pdb.minAvailable) (kindIs "int" $ocs.pdb.minAvailable)) }}
  {{- if ge (int $ocs.pdb.minAvailable) $ocsMin }}
    {{- fail (printf "ocs.pdb.minAvailable (%d) must be lower than the OCS replica count (%d): a PDB that allows zero disruptions blocks every node drain" (int $ocs.pdb.minAvailable) $ocsMin) }}
  {{- end }}
{{- end }}
{{- $ocsNeeded := add (int $ocs.preStopSleepSeconds) (int $ocs.drainSeconds) 5 }}
{{- if lt (int $ocs.terminationGracePeriodSeconds) (int $ocsNeeded) }}
  {{- fail (printf "ocs.terminationGracePeriodSeconds (%d) must be >= preStopSleepSeconds + drainSeconds + 5s margin (%d): otherwise the kubelet SIGKILLs the OCS mid-drain and in-flight CCRs are lost" (int $ocs.terminationGracePeriodSeconds) (int $ocsNeeded)) }}
{{- end }}
{{- if lt (int $ocs.minReadySeconds) (int .Values.dra.discoveryInterval) }}
  {{- fail (printf "ocs.minReadySeconds (%d) must be >= dra.discoveryInterval (%d): the rollout would replace the next pod before the DRAs have discovered the previous one" (int $ocs.minReadySeconds) (int .Values.dra.discoveryInterval)) }}
{{- end }}
{{- if and .Values.networkPolicy.enabled (eq .Values.dra.service.type "LoadBalancer") .Values.dra.service.aws.enabled (empty .Values.dra.service.healthCheckCidrs) }}
  {{- fail "dra.service.healthCheckCidrs is required with a LoadBalancer Service and networkPolicy.enabled: NLB health checks come from the NLB ENIs (VPC CIDR) and would be dropped, marking every DRA target unhealthy" }}
{{- end }}
{{- if and .Values.dra.service.aws.enabled (ne .Values.dra.service.aws.targetType "ip") .Values.dra.service.aws.preserveClientIp (eq .Values.dra.service.externalTrafficPolicy "Cluster") }}
  {{- fail "dra.service.aws.targetType=instance with externalTrafficPolicy=Cluster SNATs the client address on the node: set externalTrafficPolicy=Local or use targetType=ip" }}
{{- end }}
{{- end }}
