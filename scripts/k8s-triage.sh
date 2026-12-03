#!/usr/bin/env bash
# k8s-triage.sh - read-only health triage of the OCS/DRA deployment of the ocs Helm chart.
#
# Answers, in one pass, the first questions of a Diameter incident: are the pods up, does
# Kubernetes publish every OCS pod to the DRA, does each DRA actually see every OCS peer,
# and is every OCS ready and connected. Nothing is modified; metrics are read from inside
# the pods with the image's Python (the image has no curl).

set -Eeuo pipefail

readonly SCRIPT_NAME="${0##*/}"

usage() {
  cat <<EOF
Usage: ${SCRIPT_NAME} [-h|--help] [NAMESPACE]

Read-only triage of the OCS (StatefulSet) and DRA (Deployment) installed by
deploy/helm/ocs. NAMESPACE defaults to "ocs".

Sections:
  1. Pods: readiness, restarts, waiting and last termination reasons
  2. Recent Warning events
  3. Workloads: OCS headless Service endpoints vs StatefulSet replicas, DRA availability
  4. PodDisruptionBudgets and HorizontalPodAutoscalers
  5. Resource usage (kubectl top, only when metrics-server is available)
  6. Diameter ring as seen by each DRA pod (dra_upstream_up, dra_failovers_total)
  7. Readiness and Diameter peers of each OCS pod (/readyz, ocs_diameter_peers_connected)

Environment:
  KUBECTL          kubectl command (default: kubectl), e.g. KUBECTL="kubectl --context lab"
  RELEASE          Helm release name used in the label selectors (default: ocs)
  ADMIN_PORT       admin port of OCS and DRA (default: 9300)
  PYTHON           interpreter inside the image (default: python)
  MAX_RESTARTS     restarts per pod reported as a problem (default: 3)
  EVENTS_LIMIT     number of Warning events shown (default: 20)
  REQUEST_TIMEOUT  kubectl --request-timeout (default: 15s)
  NO_COLOR         disable colours

Exit status: 0 healthy, 1 problems found, 2 usage or environment error.

RBAC: get/list on pods, events, services, endpointslices, statefulsets, deployments,
poddisruptionbudgets, horizontalpodautoscalers, plus create on pods/exec.
EOF
}

die() {
  printf '%s: %s\n' "${SCRIPT_NAME}" "$*" >&2
  exit 2
}

# "$?" is expanded first, so it still holds the failing command's status.
trap 'printf "%s: unexpected failure (exit %s) at line %s: %s\n" "${SCRIPT_NAME}" "$?" "${LINENO}" "${BASH_COMMAND}" >&2; exit 2' ERR

# --------------------------------------------------------------------------- arguments

NAMESPACE="ocs"
namespace_given=0
while (($# > 0)); do
  case "$1" in
    -h | --help)
      usage
      exit 0
      ;;
    -*)
      usage >&2
      die "unknown option: $1"
      ;;
    *)
      ((namespace_given == 0)) || die "only one NAMESPACE argument is accepted"
      NAMESPACE="$1"
      namespace_given=1
      ;;
  esac
  shift
done

[[ "${NAMESPACE}" =~ ^[a-z0-9]([-a-z0-9]*[a-z0-9])?$ ]] || die "invalid namespace name: ${NAMESPACE}"

RELEASE="${RELEASE:-ocs}"
ADMIN_PORT="${ADMIN_PORT:-9300}"
PYTHON="${PYTHON:-python}"
MAX_RESTARTS="${MAX_RESTARTS:-3}"
EVENTS_LIMIT="${EVENTS_LIMIT:-20}"
REQUEST_TIMEOUT="${REQUEST_TIMEOUT:-15s}"
read -r -a KUBECTL_CMD <<<"${KUBECTL:-kubectl}"

[[ "${ADMIN_PORT}" =~ ^[0-9]+$ ]] || die "ADMIN_PORT must be numeric"
[[ "${MAX_RESTARTS}" =~ ^[0-9]+$ ]] || die "MAX_RESTARTS must be numeric"
[[ "${EVENTS_LIMIT}" =~ ^[0-9]+$ ]] || die "EVENTS_LIMIT must be numeric"

readonly OCS_SELECTOR="app.kubernetes.io/instance=${RELEASE},app.kubernetes.io/component=ocs"
readonly DRA_SELECTOR="app.kubernetes.io/instance=${RELEASE},app.kubernetes.io/component=dra"
readonly RELEASE_SELECTOR="app.kubernetes.io/instance=${RELEASE}"
readonly OCS_CONTAINER="ocs"
readonly DRA_CONTAINER="dra"

# --------------------------------------------------------------------------- output

if [[ -t 1 && -z "${NO_COLOR:-}" ]]; then
  C_RED=$'\e[31m' C_YEL=$'\e[33m' C_GRN=$'\e[32m' C_BLD=$'\e[1m' C_OFF=$'\e[0m'
else
  C_RED="" C_YEL="" C_GRN="" C_BLD="" C_OFF=""
fi

PROBLEMS=0
WARNINGS=0

section() { printf '\n%s== %s ==%s\n' "${C_BLD}" "$*" "${C_OFF}"; }
ok() { printf '  %sOK%s    %s\n' "${C_GRN}" "${C_OFF}" "$*"; }
warn() {
  WARNINGS=$((WARNINGS + 1))
  printf '  %sWARN%s  %s\n' "${C_YEL}" "${C_OFF}" "$*"
}
problem() {
  PROBLEMS=$((PROBLEMS + 1))
  printf '  %sFAIL%s  %s\n' "${C_RED}" "${C_OFF}" "$*"
}
info() { printf '        %s\n' "$*"; }
indent() { sed 's/^/        /'; }

# --------------------------------------------------------------------------- kubectl

kc() { "${KUBECTL_CMD[@]}" --request-timeout="${REQUEST_TIMEOUT}" "$@"; }
kn() { kc --namespace "${NAMESPACE}" "$@"; }

ERR_FILE="$(mktemp)"
trap 'rm -f "${ERR_FILE}"' EXIT

# Runs a Python snippet inside a pod and prints its stdout. Stderr goes to ERR_FILE, read
# back by last_error (the caller runs this in a command substitution, so variables set here
# would not survive).
pod_python() {
  local pod="$1" container="$2" snippet="$3"
  kn exec "${pod}" -c "${container}" -- "${PYTHON}" -c "${snippet}" "${ADMIN_PORT}" 2>"${ERR_FILE}"
}

last_error() {
  local line
  line="$(tail -n 1 "${ERR_FILE}" 2>/dev/null || true)"
  printf '%s' "${line:-exec failed}"
}

is_zero() { awk -v v="$1" 'BEGIN { exit !(v + 0 == 0) }'; }

# Prints the admin metrics of a DRA pod that describe the Diameter ring.
read -r -d '' PY_DRA_METRICS <<'PY' || true
import sys
import urllib.request

url = "http://127.0.0.1:%s/metrics" % sys.argv[1]
try:
    body = urllib.request.urlopen(url, timeout=5).read().decode()
except Exception as exc:  # noqa: BLE001 - any failure is reported to the caller
    sys.exit("metrics endpoint unreachable: %s" % exc)
for line in body.splitlines():
    if line.startswith(("dra_upstream_up", "dra_failovers_total", "dra_client_connections")):
        print(line)
PY

# Prints "<readyz status> <ocs_ready> <peers> <sessions> <reservations>" for an OCS pod.
read -r -d '' PY_OCS_STATUS <<'PY' || true
import sys
import urllib.error
import urllib.request

base = "http://127.0.0.1:%s" % sys.argv[1]


def fetch(path):
    try:
        with urllib.request.urlopen(base + path, timeout=5) as resp:
            return resp.status, resp.read().decode()
    except urllib.error.HTTPError as exc:
        return exc.code, ""
    except Exception:  # noqa: BLE001 - connection refused, timeout
        return 0, ""


names = ("ocs_ready", "ocs_diameter_peers_connected", "ocs_active_sessions", "ocs_active_reservations")
status, _ = fetch("/readyz")
_, body = fetch("/metrics")
values = {}
for line in body.splitlines():
    if not line or line.startswith("#"):
        continue
    name = line.split("{", 1)[0].split(" ", 1)[0]
    if name in names:
        values[name] = line.rsplit(" ", 1)[-1]
print(status, *(values.get(n, "?") for n in names))
PY

# --------------------------------------------------------------------------- preflight

command -v "${KUBECTL_CMD[0]}" >/dev/null 2>&1 || die "${KUBECTL_CMD[0]} not found in PATH"
context="$(kc config current-context 2>/dev/null || echo '<none>')"
kc get namespace "${NAMESPACE}" >/dev/null 2>&1 ||
  die "namespace ${NAMESPACE} not found or not readable (context: ${context})"

printf '%sOCS/DRA triage%s  context=%s  namespace=%s  release=%s  %s\n' \
  "${C_BLD}" "${C_OFF}" "${context}" "${NAMESPACE}" "${RELEASE}" "$(date -u +%Y-%m-%dT%H:%M:%SZ)"

# --------------------------------------------------------------------------- 1. pods

section "1. Pods"

pods_raw="$(kn get pods -l "${RELEASE_SELECTOR}" -o jsonpath='{range .items[*]}{.metadata.name}{"|"}{.metadata.labels.app\.kubernetes\.io/component}{"|"}{.status.phase}{"|"}{.spec.nodeName}{"|"}{.metadata.deletionTimestamp}{"|"}{range .status.containerStatuses[*]}{.name}{":"}{.ready}{":"}{.restartCount}{":"}{.state.waiting.reason}{":"}{.lastState.terminated.reason}{";"}{end}{"\n"}{end}')"

if [[ -z "${pods_raw}" ]]; then
  problem "no pods with ${RELEASE_SELECTOR}: is the release installed in ${NAMESPACE}?"
else
  printf '  %-36s %-6s %-10s %-6s %-9s %s\n' POD ROLE PHASE READY RESTARTS NODE
  while IFS='|' read -r name component phase node deleting containers; do
    [[ -n "${name}" ]] || continue
    # Completed helm test pods are history, not health.
    if [[ "${component}" == "test" && "${phase}" == "Succeeded" ]]; then
      continue
    fi

    ready_count=0 container_count=0 restarts=0
    reasons=()
    statuses=()
    IFS=';' read -r -a statuses <<<"${containers}"
    # ${a[@]+...}: an empty array is "unbound" for set -u on bash < 4.4 (macOS).
    for status in ${statuses[@]+"${statuses[@]}"}; do
      [[ -n "${status}" ]] || continue
      IFS=':' read -r cname cready crestarts cwaiting clast <<<"${status}"
      container_count=$((container_count + 1))
      if [[ "${cready}" == "true" ]]; then
        ready_count=$((ready_count + 1))
      fi
      restarts=$((restarts + ${crestarts:-0}))
      if [[ -n "${cwaiting}" ]]; then
        reasons+=("${cname} waiting: ${cwaiting}")
      fi
      if [[ -n "${clast}" ]]; then
        reasons+=("${cname} last exit: ${clast}")
      fi
    done

    printf '  %-36s %-6s %-10s %-6s %-9s %s\n' "${name}" "${component:-?}" "${phase}" \
      "${ready_count}/${container_count}" "${restarts}" "${node:-<unscheduled>}"

    if [[ -n "${deleting}" ]]; then
      if [[ "${component}" == "ocs" ]]; then
        warn "${name} is terminating (OCS drain: DPR sent to the DRAs, /readyz 503)"
      else
        warn "${name} is terminating"
      fi
    elif [[ "${phase}" != "Running" ]]; then
      problem "${name} is ${phase}"
    elif ((container_count == 0 || ready_count < container_count)); then
      problem "${name} is not Ready (${ready_count}/${container_count} containers)"
    fi
    if ((restarts >= MAX_RESTARTS)); then
      problem "${name} restarted ${restarts} times"
    elif ((restarts > 0)); then
      warn "${name} restarted ${restarts} time(s)"
    fi
    if ((${#reasons[@]} > 0)); then
      for reason in "${reasons[@]}"; do
        if [[ "${reason}" == *OOMKilled* ]]; then
          problem "${name}: ${reason} (memory limit too low for the balance/session footprint?)"
        else
          info "${name}: ${reason}"
        fi
      done
    fi
  done <<<"${pods_raw}"
fi

# --------------------------------------------------------------------------- 2. events

section "2. Recent Warning events (last ${EVENTS_LIMIT})"

events="$(kn get events --field-selector type=Warning --sort-by=.metadata.creationTimestamp \
  -o custom-columns='LAST:.lastTimestamp,REASON:.reason,OBJECT:.involvedObject.name,COUNT:.count,MESSAGE:.message' \
  --no-headers 2>/dev/null || true)"

if [[ -z "${events}" ]]; then
  ok "no Warning events retained in ${NAMESPACE}"
else
  printf '%s\n' "${events}" | tail -n "${EVENTS_LIMIT}" | cut -c1-200 | indent
  summary="$(printf '%s\n' "${events}" | awk '{ count[$2]++ } END { sep = ""; for (r in count) { printf "%s%s=%d", sep, r, count[r]; sep = " " } }')"
  warn "Warning events by reason: ${summary}"
fi

# --------------------------------------------------------------------------- 3. workloads

section "3. Workloads and Diameter discovery"

ocs_replicas=0
sts_raw="$(kn get statefulsets -l "${OCS_SELECTOR}" -o jsonpath='{range .items[*]}{.metadata.name}{"|"}{.spec.replicas}{"|"}{.status.readyReplicas}{"|"}{.status.currentRevision}{"|"}{.status.updateRevision}{"|"}{.spec.serviceName}{"\n"}{end}')"

if [[ -z "${sts_raw}" ]]; then
  problem "no OCS StatefulSet with ${OCS_SELECTOR}"
else
  while IFS='|' read -r sts replicas ready_replicas current_rev update_rev headless; do
    [[ -n "${sts}" ]] || continue
    replicas="${replicas:-0}"
    ready_replicas="${ready_replicas:-0}"
    ocs_replicas="${replicas}"

    if ((ready_replicas < replicas)); then
      problem "StatefulSet ${sts}: ${ready_replicas}/${replicas} ready"
    else
      ok "StatefulSet ${sts}: ${ready_replicas}/${replicas} ready"
    fi
    if [[ -n "${update_rev}" && "${current_rev}" != "${update_rev}" ]]; then
      warn "StatefulSet ${sts}: rollout in progress or partitioned canary (current ${current_rev}, update ${update_rev})"
    fi

    svc_spec="$(kn get service "${headless}" -o jsonpath='{.spec.clusterIP}{"|"}{.spec.publishNotReadyAddresses}' 2>/dev/null || true)"
    if [[ -z "${svc_spec}" ]]; then
      problem "governing Service ${headless} not found: the DRA has nothing to resolve"
      continue
    fi
    IFS='|' read -r cluster_ip publish_not_ready <<<"${svc_spec}"
    if [[ "${cluster_ip}" != "None" ]]; then
      problem "Service ${headless} is not headless (clusterIP ${cluster_ip}): the DRA would get one VIP instead of one address per OCS"
    fi
    if [[ "${publish_not_ready}" == "true" ]]; then
      problem "Service ${headless} publishes not-ready addresses: the DRA would connect to draining or booting pods"
    fi

    # One line per (pod, address family); keep pods whose endpoint is ready.
    endpoints="$(kn get endpointslices -l "kubernetes.io/service-name=${headless}" -o jsonpath='{range .items[*]}{range .endpoints[*]}{.targetRef.name}{"|"}{.conditions.ready}{"|"}{.addresses[0]}{"\n"}{end}{end}')"
    published="$(printf '%s\n' "${endpoints}" | awk -F'|' '$2 == "true" { print $1 }' | sort -u)"
    published_count="$(printf '%s' "${published}" | grep -c . || true)"

    if ((published_count < replicas)); then
      problem "${headless}: ${published_count}/${replicas} OCS pods published to the DRA (DNS discovery)"
      for ((i = 0; i < replicas; i++)); do
        grep -qx "${sts}-${i}" <<<"${published}" || info "missing: ${sts}-${i} (not Ready or not scheduled)"
      done
      info "runbook: docs/runbooks/diameter-peer-down.md"
    else
      ok "${headless}: ${published_count}/${replicas} OCS pods published to the DRA"
    fi
    printf '%s\n' "${endpoints}" | awk -F'|' 'NF == 3 { printf "%s %s ready=%s\n", $1, $3, $2 }' | sort -u | indent
  done <<<"${sts_raw}"
fi

dra_available=0
deploy_raw="$(kn get deployments -l "${DRA_SELECTOR}" -o jsonpath='{range .items[*]}{.metadata.name}{"|"}{.spec.replicas}{"|"}{.status.availableReplicas}{"|"}{.status.updatedReplicas}{"\n"}{end}')"
if [[ -z "${deploy_raw}" ]]; then
  problem "no DRA Deployment with ${DRA_SELECTOR}"
else
  while IFS='|' read -r deploy replicas available updated; do
    [[ -n "${deploy}" ]] || continue
    replicas="${replicas:-0}"
    available="${available:-0}"
    updated="${updated:-0}"
    dra_available="${available}"
    if ((available < replicas)); then
      problem "Deployment ${deploy}: ${available}/${replicas} available"
    else
      ok "Deployment ${deploy}: ${available}/${replicas} available"
    fi
    if ((updated < replicas)); then
      warn "Deployment ${deploy}: rollout in progress (${updated}/${replicas} updated)"
    fi
  done <<<"${deploy_raw}"
fi

lb_raw="$(kn get services -l "${DRA_SELECTOR}" -o jsonpath='{range .items[?(@.spec.type=="LoadBalancer")]}{.metadata.name}{"|"}{.status.loadBalancer.ingress[0].hostname}{.status.loadBalancer.ingress[0].ip}{"\n"}{end}')"
while IFS='|' read -r svc address; do
  [[ -n "${svc}" ]] || continue
  if [[ -z "${address}" ]]; then
    warn "Service ${svc}: load balancer not provisioned (check the AWS Load Balancer Controller events)"
  else
    ok "Service ${svc}: Diameter entry point ${address}:3868"
  fi
done <<<"${lb_raw}"

# --------------------------------------------------------------------------- 4. pdb / hpa

section "4. PodDisruptionBudgets and autoscalers"

pdb_raw="$(kn get poddisruptionbudgets -o jsonpath='{range .items[*]}{.metadata.name}{"|"}{.status.currentHealthy}{"|"}{.status.desiredHealthy}{"|"}{.status.disruptionsAllowed}{"|"}{.status.expectedPods}{"\n"}{end}')"
if [[ -z "${pdb_raw}" ]]; then
  warn "no PodDisruptionBudget in ${NAMESPACE}: a node drain may evict every OCS at once"
else
  while IFS='|' read -r pdb healthy desired allowed expected; do
    [[ -n "${pdb}" ]] || continue
    line="${pdb}: healthy ${healthy:-0}/${expected:-0} (minimum ${desired:-0}), disruptions allowed ${allowed:-0}"
    if ((${healthy:-0} < ${desired:-0})); then
      problem "${line}"
    elif ((${allowed:-0} == 0)); then
      warn "${line}: node drains block until a pod recovers"
    else
      ok "${line}"
    fi
  done <<<"${pdb_raw}"
fi

hpa_raw="$(kn get horizontalpodautoscalers -o jsonpath='{range .items[*]}{.metadata.name}{"|"}{.spec.scaleTargetRef.kind}{"/"}{.spec.scaleTargetRef.name}{"|"}{.status.currentReplicas}{"|"}{.spec.minReplicas}{"|"}{.spec.maxReplicas}{"|"}{.status.currentMetrics[0].resource.current.averageUtilization}{"|"}{.status.conditions[?(@.type=="AbleToScale")].status}{"|"}{.status.conditions[?(@.type=="ScalingActive")].status}{"\n"}{end}')"
if [[ -z "${hpa_raw}" ]]; then
  info "no HorizontalPodAutoscaler in ${NAMESPACE}"
else
  while IFS='|' read -r hpa target current min max cpu able active; do
    [[ -n "${hpa}" ]] || continue
    line="${hpa} -> ${target}: ${current:-?} replicas (min ${min:-1}, max ${max}), CPU ${cpu:-?}%"
    if [[ "${active}" == "False" ]]; then
      problem "${line}: ScalingActive=False (metrics unavailable: metrics-server, resource requests?)"
    elif [[ "${able}" == "False" ]]; then
      problem "${line}: AbleToScale=False"
    elif [[ -n "${current}" && "${current}" == "${max}" ]]; then
      warn "${line}: at maxReplicas"
    else
      ok "${line}"
    fi
  done <<<"${hpa_raw}"
fi

# --------------------------------------------------------------------------- 5. usage

section "5. Resource usage"

metrics_api="$(kc get apiservices v1beta1.metrics.k8s.io -o jsonpath='{.status.conditions[?(@.type=="Available")].status}' 2>/dev/null || true)"
if [[ "${metrics_api}" == "True" ]]; then
  if ! kn top pods -l "${RELEASE_SELECTOR}" --containers 2>/dev/null | indent; then
    warn "kubectl top failed although metrics.k8s.io is available"
  fi
else
  info "metrics-server not available: skipped"
fi

# --------------------------------------------------------------------------- 6. dra view

section "6. Diameter ring seen by each DRA"

dra_pods="$(kn get pods -l "${DRA_SELECTOR}" --field-selector=status.phase=Running -o jsonpath='{range .items[*]}{.metadata.name}{"\n"}{end}')"
if [[ -z "${dra_pods}" ]]; then
  problem "no running DRA pod: no Diameter client can reach the OCS"
fi
while read -r pod; do
  [[ -n "${pod}" ]] || continue
  if ! out="$(pod_python "${pod}" "${DRA_CONTAINER}" "${PY_DRA_METRICS}")"; then
    problem "${pod}: cannot read :${ADMIN_PORT}/metrics ($(last_error))"
    continue
  fi
  up=0 failovers="?" clients="?"
  down=()
  while read -r metric value; do
    case "${metric}" in
      dra_upstream_up*)
        upstream="${metric#*upstream=\"}"
        upstream="${upstream%%\"*}"
        if is_zero "${value}"; then
          down+=("${upstream}")
        else
          up=$((up + 1))
        fi
        ;;
      dra_failovers_total*) failovers="${value}" ;;
      dra_client_connections*) clients="${value}" ;;
    esac
  done <<<"${out}"

  line="${pod}: ${up} OCS upstream(s) up, client connections ${clients}, failovers since start ${failovers}"
  if ((${#down[@]} > 0)); then
    problem "${line}; DOWN: ${down[*]}"
  elif ((up < ocs_replicas)); then
    problem "${line}; expected ${ocs_replicas} (StatefulSet replicas): discovery or CER failing"
  else
    ok "${line}"
  fi
done <<<"${dra_pods}"

# --------------------------------------------------------------------------- 7. ocs view

section "7. OCS readiness and Diameter peers"

ocs_pods="$(kn get pods -l "${OCS_SELECTOR}" --field-selector=status.phase=Running -o jsonpath='{range .items[*]}{.metadata.name}{"\n"}{end}')"
if [[ -z "${ocs_pods}" ]]; then
  problem "no running OCS pod"
fi
while read -r pod; do
  [[ -n "${pod}" ]] || continue
  if ! out="$(pod_python "${pod}" "${OCS_CONTAINER}" "${PY_OCS_STATUS}")"; then
    problem "${pod}: cannot query the admin port ($(last_error))"
    continue
  fi
  read -r readyz ready peers sessions reservations <<<"${out}"
  line="${pod}: /readyz ${readyz}, ocs_ready ${ready}, peers ${peers}, sessions ${sessions}, reservations ${reservations}"
  if [[ "${readyz}" != "200" ]]; then
    problem "${line} (not serving: booting, draining or dependency down)"
  elif [[ "${peers}" == "?" ]]; then
    warn "${line} (metric ocs_diameter_peers_connected missing)"
  elif is_zero "${peers}" && ((dra_available > 0)); then
    problem "${line}: no DRA connected (runbook: docs/runbooks/diameter-peer-down.md)"
  elif awk -v p="${peers}" -v d="${dra_available}" 'BEGIN { exit !(p + 0 < d + 0) }'; then
    warn "${line}: fewer peers than available DRA pods (${dra_available})"
  else
    ok "${line}"
  fi
done <<<"${ocs_pods}"

# --------------------------------------------------------------------------- summary

section "Summary"
if ((PROBLEMS > 0)); then
  printf '  %s%d problem(s)%s, %d warning(s) in namespace %s\n' "${C_RED}" "${PROBLEMS}" "${C_OFF}" "${WARNINGS}" "${NAMESPACE}"
  exit 1
fi
printf '  %shealthy%s, %d warning(s) in namespace %s\n' "${C_GRN}" "${C_OFF}" "${WARNINGS}" "${NAMESPACE}"
exit 0
