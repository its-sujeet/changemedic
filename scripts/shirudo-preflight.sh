#!/usr/bin/env bash
# Report whether this host could be a Shirudo target. Read-only; no install.
# Production needs the signed-loader ABI + shirudo's kernel patches + TPM 2.0.
set -uo pipefail

ok()   { printf '  ok   %s\n' "$1"; }
bad()  { printf '  FAIL %s\n' "$1"; }
note() { printf '%s\n' "$1"; }

note "kernel: $(uname -r)"
if grep -q 'shirudo\|bpf_prog_load' /proc/kallsyms 2>/dev/null; then
  ok "kernel symbols readable"
else
  bad "signed-loader ABI symbol not visible in /proc/kallsyms"
fi
if [[ -e /dev/tpm0 ]]; then
  ok "/dev/tpm0 present"
else
  bad "no TPM 2.0 device (/dev/tpm0)"
fi
if command -v shirudo >/dev/null 2>&1; then
  shirudo version 2>&1 | head -2
else
  bad "shirudo binary not installed"
fi
note ""
note "Use the upstream quickstart VM (software TPM) for development:"
note "  https://docs.shirudo.dev/start/quickstart.html"
