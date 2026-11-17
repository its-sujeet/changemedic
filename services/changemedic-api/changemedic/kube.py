"""Cluster clients, one per project.

The kubernetes client keeps its credentials in module-global configuration:
``load_kube_config()`` rewrites that global for the whole process. With one
watched service that is harmless; with several projects — possibly in several
clusters — it is a race, because two concurrent investigations would overwrite
each other's credentials between the load and the first call.

So every entry point here builds its own ``ApiClient`` from the project's
kubeconfig and hands that object to the typed clients. Nothing global is
mutated, and a named kubeconfig pins the call to the cluster it belongs to.

``kubeconfig=""`` keeps the old behaviour — in-cluster service account when
running in a pod, otherwise ``$KUBECONFIG``/``~/.kube/config`` — but reads it
into a private configuration rather than the shared one.
"""

from __future__ import annotations

from typing import Any


def api_client(kubeconfig: str = "") -> Any:
    """A Kubernetes API client for one project's cluster."""
    from kubernetes import client, config

    configuration = client.Configuration()
    if kubeconfig:
        config.load_kube_config(config_file=kubeconfig, client_configuration=configuration)
    else:
        try:
            config.load_incluster_config(client_configuration=configuration)
        except Exception:  # noqa: BLE001 - not in a pod, fall back to a kubeconfig
            config.load_kube_config(client_configuration=configuration)
    return client.ApiClient(configuration=configuration)


def core_v1(kubeconfig: str = "") -> Any:
    from kubernetes import client

    return client.CoreV1Api(api_client(kubeconfig))


def apps_v1(kubeconfig: str = "") -> Any:
    from kubernetes import client

    return client.AppsV1Api(api_client(kubeconfig))


def networking_v1(kubeconfig: str = "") -> Any:
    from kubernetes import client

    return client.NetworkingV1Api(api_client(kubeconfig))
