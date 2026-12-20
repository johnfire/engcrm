#!/usr/bin/env bash
# Issue a full-access EngCRM key on the VPS and save it straight into Grendel's key file.
# The key is never printed.  Usage: scripts/issue_agent_key.sh <your EngCRM login email> [label]
set -euo pipefail
email=${1:?usage: issue_agent_key.sh <EngCRM login email> [label]}
label=${2:-Qwen4}
[[ $email =~ ^[A-Za-z0-9._+-]+@[A-Za-z0-9.-]+$ && $label =~ ^[A-Za-z0-9._-]+$ ]] || { echo "bad email or label" >&2; exit 1; }
out=$(ssh claude@82.165.32.162 "sudo docker exec engcrm-app python scripts/mcp_token.py create --email '$email' --label '$label' --full" 2>&1) || true
key=$(grep -oE 'engcrm_[A-Za-z0-9_-]{30,}' <<<"$out" | head -1 || true)
[[ -n $key ]] || { echo "No key was made:" >&2; echo "$out" >&2; exit 1; }
printf '%s\n' "$key" | ssh pi@192.168.0.106 'umask 077; mkdir -p ~/.config/grendel; cat > ~/.config/grendel/engcrm.key'
echo "Key saved on the Pi (~/.config/grendel/engcrm.key). Restart Grendel to use it."
