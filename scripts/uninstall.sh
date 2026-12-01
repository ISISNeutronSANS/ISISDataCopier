#!/usr/bin/env bash
set -euo pipefail

# Uninstall ISIS Data Copier systemd service.
# Usage: sudo ./scripts/uninstall.sh [--purge]

PURGE=0
for arg in "$@"; do
    case "$arg" in
        --purge)
            PURGE=1
            ;;
        -h|--help)
            echo "Usage: sudo $0 [--purge]"
            echo "  --purge  Also remove /etc/isis-data-copier and /var/lib/isis-data-copier"
            exit 0
            ;;
        *)
            echo "Unknown option: $arg" >&2
            exit 1
            ;;
    esac
done

if [[ "${EUID}" -ne 0 ]]; then
    echo "Error: please run this uninstaller with sudo or as root." >&2
    exit 1
fi

if systemctl list-unit-files | grep -q '^isis-data-copier\.service'; then
    systemctl disable --now isis-data-copier.service || true
fi

rm -f /etc/systemd/system/isis-data-copier.service
systemctl daemon-reload

rm -f /usr/local/bin/isis-data-copier
rm -rf /opt/isis-data-copier

if [[ "${PURGE}" -eq 1 ]]; then
    rm -rf /etc/isis-data-copier /var/lib/isis-data-copier
    echo "Removed service, configuration, and state."
else
    echo "Removed service and binaries. Preserved /etc/isis-data-copier and /var/lib/isis-data-copier."
fi
