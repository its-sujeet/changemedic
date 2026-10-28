#!/usr/bin/env bash
set -euo pipefail
PROFILE="${CM_PROFILE:-changemedic}"

read -r -p "Delete minikube profile '$PROFILE'? [y/N] " answer
[[ "$answer" =~ ^[Yy]$ ]] || { echo "aborted"; exit 0; }

minikube delete -p "$PROFILE"
rm -rf ./data
