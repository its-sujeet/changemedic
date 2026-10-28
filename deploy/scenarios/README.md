# Fault scenario overlays.
#
# Every scenario is a *real* Kubernetes fault produced by Helm values — no
# runtime "pretend to be broken" flags. Apply with:
#
#   helm upgrade payments-api deploy/charts/payments-api -n demo -f deploy/scenarios/s3-oom.yaml
#
# and recover with:
#
#   helm rollback payments-api -n demo
