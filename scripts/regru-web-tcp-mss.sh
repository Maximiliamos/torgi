#!/usr/bin/env bash
# Keep HTTPS responses below the observed public-path packet-size limit.
# This changes TCP negotiation only; TLS verification and firewall policy stay intact.
set -euo pipefail

rule=(-t mangle -p tcp --dport 443 --tcp-flags SYN,RST SYN
      -m comment --comment bankrotai-web-tcp-mss -j TCPMSS --set-mss 1200)
case "${1:-}" in
  start)
    if ! iptables -C PREROUTING "${rule[@]}" 2>/dev/null; then
      iptables -I PREROUTING 1 "${rule[@]}"
    fi
    ;;
  stop)
    while iptables -C PREROUTING "${rule[@]}" 2>/dev/null; do
      iptables -D PREROUTING "${rule[@]}"
    done
    ;;
  *) printf 'Usage: %s start|stop\n' "$0" >&2; exit 2 ;;
esac
