"""The per-workload "agent": what a developer installs on their deployment.

ChangeMedic is not a sidecar and not a DaemonSet — it reads the cluster and
replays a request. But a workload still needs two things before it is monitored
in real time:

  * alerts that carry `service` and `namespace`, so Alertmanager can reach the
    right project;
  * a probe, so "broken" has a definition that stage 2, 6 and 8 all measure.

This module renders both as one applyable manifest, scoped to one service by the
same `app.kubernetes.io/name` label the collector already uses. It is generated
from the project, so the console can hand the developer a file instead of a
document that drifts from what the system actually does.
"""

from __future__ import annotations

import json
from typing import Any

import yaml


class _Dumper(yaml.SafeDumper):
    """Emit multi-line strings as literal blocks.

    A PromQL expression dumped as a double-quoted scalar is a wall of `\n` and
    escaped quotes: still correct, and unreadable in the pull request where
    someone is supposed to review it. The same expression as `|` is the thing
    they wrote.
    """


def _literal(dumper: yaml.SafeDumper, data: str):
    return dumper.represent_scalar(
        "tag:yaml.org,2002:str", data, style="|" if "\n" in data else None
    )


_Dumper.add_representer(str, _literal)

def _camel(service: str) -> str:
    """`orders-api` -> `OrdersApi`: alert names cannot contain a dash."""
    return "".join(part.capitalize() for part in service.replace("_", "-").split("-"))


def _rules(service: str, namespace: str) -> list[dict[str, Any]]:
    """The five Kubernetes-visible fault classes, plus the traffic one.

    Every expression is a join against `kube_pod_labels` on
    `app.kubernetes.io/name`, not a namespace-wide `sum`: a namespace can hold
    several services, and an alert that cannot name the service is one this
    system would attribute to the wrong project.
    """

    def labels(severity: str) -> dict[str, str]:
        # `namespace` is on the kube-state-metrics series too; setting it here
        # means an alert is still attributable if a recording rule drops it.
        return {"severity": severity, "service": service, "namespace": namespace}

    def rule(
        alert: str,
        expr: str,
        summary: str,
        runbook: str,
        severity: str = "critical",
        for_: str = "1m",
    ) -> dict[str, Any]:
        return {
            "alert": alert,
            "expr": expr,
            "for": for_,
            "labels": labels(severity),
            "annotations": {"summary": summary, "runbook": runbook},
        }

    def waiting(reason: str) -> str:
        return (
            "max by (namespace, pod) (\n"
            f'  kube_pod_container_status_waiting_reason{{namespace="{namespace}", '
            f'reason=~"{reason}"}}\n'
            "  * on (namespace, pod) group_left()\n"
            f'  kube_pod_labels{{namespace="{namespace}", '
            f'label_app_kubernetes_io_name="{service}"}}\n'
            ") > 0"
        )

    return [
        rule(
            f"{_camel(service)}CrashLooping",
            waiting("CrashLoopBackOff"),
            "Pod {{ $labels.pod }} is in CrashLoopBackOff",
            "Read the previous container log; check the last deploy report for this project.",
        ),
        rule(
            f"{_camel(service)}OOMKilled",
            (
                "max by (namespace, pod, container) (\n"
                f'  kube_pod_container_status_last_terminated_reason{{namespace="{namespace}", '
                'reason="OOMKilled"}\n'
                "  * on (namespace, pod) group_left()\n"
                f'  kube_pod_labels{{namespace="{namespace}", '
                f'label_app_kubernetes_io_name="{service}"}}\n'
                ") > 0"
            ),
            "Container {{ $labels.container }} in {{ $labels.pod }} was OOMKilled",
            "Compare the limit with the working set; the policy may patch resources.",
        ),
        rule(
            f"{_camel(service)}ImagePullFailing",
            waiting("ImagePullBackOff|ErrImagePull"),
            "Pod {{ $labels.pod }} cannot pull its image",
            "Check the image reference and tag in the deployed values.",
        ),
        rule(
            f"{_camel(service)}NoReadyEndpoints",
            (
                f'kube_endpoint_address_available{{namespace="{namespace}", '
                f'endpoint="{service}"}} == 0\n'
                f'and on (namespace, endpoint) kube_endpoint_info{{namespace="{namespace}", '
                f'endpoint="{service}"}} == 1'
            ),
            "Service {{ $labels.endpoint }} has no ready endpoints",
            "Readiness probes are failing; check the probe path against the running image.",
            severity="warning",
        ),
        rule(
            f"{_camel(service)}ReplicasMismatch",
            (
                f'kube_deployment_spec_replicas{{namespace="{namespace}", '
                f'deployment="{service}"}}\n'
                f'!= kube_deployment_status_replicas_available{{namespace="{namespace}", '
                f'deployment="{service}"}}'
            ),
            "Deployment {{ $labels.deployment }} has not converged",
            "Check rollout status and the Progressing condition.",
            severity="warning",
            for_="5m",
        ),
        rule(
            f"{_camel(service)}HighErrorRate",
            (
                "(\n"
                f'  sum by (namespace) (rate(http_requests_total{{namespace="{namespace}", '
                'status=~"5.."}[5m]))\n'
                "  /\n"
                f'  clamp_min(sum by (namespace) (rate(http_requests_total{{namespace="{namespace}"}}'
                "[5m])), 0.001)\n"
                ") > 0.2"
            ),
            "More than 20% of requests in {{ $labels.namespace }} are failing",
            "Pods are Ready; this is a code or configuration regression. "
            "Requires the workload to export http_requests_total.",
            severity="warning",
            for_="2m",
        ),
    ]


def manifest(project: Any, probe: Any | None) -> dict[str, Any]:
    """Render the agent manifest for one project as text plus metadata."""
    service = project.service
    namespace = project.namespace
    name = f"{service}-changemedic"
    group = f"changemedic.{service}"

    documents: list[dict[str, Any]] = [
        {
            "apiVersion": "monitoring.coreos.com/v1",
            "kind": "PrometheusRule",
            "metadata": {
                "name": name,
                "namespace": namespace,
                "labels": {
                    "app.kubernetes.io/part-of": "changemedic",
                    "app.kubernetes.io/name": service,
                },
            },
            "spec": {
                "groups": [
                    {
                        "name": group,
                        "rules": _rules(service, namespace),
                    }
                ]
            },
        }
    ]

    probe_doc = probe.as_dict() if probe is not None else None
    documents.append(
        {
            "apiVersion": "v1",
            "kind": "ConfigMap",
            "metadata": {
                "name": f"{name}-probe",
                "namespace": namespace,
                "labels": {"app.kubernetes.io/part-of": "changemedic"},
            },
            "data": {
                # The same document PATCH /projects/<slug> accepts, so the file
                # and the project cannot describe different requests.
                "probe.json": json.dumps(probe_doc or {}, indent=2) + "\n",
                "README": (
                    "probe.json is the request ChangeMedic replays in stages 2, 6 "
                    "and 8. It is documentation here; the project holds the copy "
                    "that runs. Keep them the same or 'fixed' stops meaning "
                    "anything.\n"
                ),
            },
        }
    )

    header = [
        f"# changemedic-agent.yaml — generated for {service} in {namespace}",
        "#",
        "#   kubectl apply -f changemedic-agent.yaml",
        "#",
        "# Installs:",
        "#   1. PrometheusRule — the Kubernetes-side fault classes, labelled with",
        f"#      service={service} and namespace={namespace}, so Alertmanager can",
        "#      route them to this project.",
        "#   2. ConfigMap — the probe, so the request is reviewable next to the code.",
        "#",
        "# Alertmanager still has to be told where to send them. Its route needs:",
        "#",
        "#   routes:",
        f"#     - matchers: [service={service}]",
        "#       receiver: changemedic",
        "#   receivers:",
        "#     - name: changemedic",
        "#       webhook_configs:",
        f"#         - url: {_webhook_url()}",
        "#           send_resolved: true",
    ]
    # `width` is raised so a long single-line scalar is not folded, and the
    # custom dumper keeps multi-line expressions as `|` blocks instead of
    # quoted strings full of escapes.
    text = "\n".join(header) + "\n" + yaml.dump_all(
        documents,
        Dumper=_Dumper,
        sort_keys=False,
        default_flow_style=False,
        width=4096,
    )

    notes = [
        f"Alert labels carry service={service}, namespace={namespace}.",
        "Expressions join kube_pod_labels on app.kubernetes.io/name, so a "
        "namespace with several services does not cross-attribute.",
        "HighErrorRate needs the workload to export http_requests_total; the "
        "probe measures the same thing without it.",
    ]
    if probe is None:
        notes.append(
            "No probe is configured for this project: traffic measurements and "
            "code_regression reproduction stay unavailable until one is set."
        )
    return {
        "manifest": text,
        "filename": f"{service}-{namespace}-changemedic-agent.yaml",
        "namespace": namespace,
        "service": service,
        "alerts": [rule["alert"] for rule in _rules(service, namespace)],
        "probe": probe_doc,
        "notes": notes,
    }


def _webhook_url() -> str:
    from .config import get_settings

    return get_settings().external_url.rstrip("/") + "/webhooks/alertmanager"
