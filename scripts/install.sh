#!/usr/bin/env bash
set -euo pipefail

# Install ISIS Data Copier as a systemd service configured from /etc.
# Usage: sudo ./scripts/install.sh [--force-config]

FORCE_CONFIG=0
for arg in "$@"; do
    case "$arg" in
        --force-config)
            FORCE_CONFIG=1
            ;;
        -h|--help)
            echo "Usage: sudo $0 [--force-config]"
            echo "  --force-config  Overwrite existing /etc/isis-data-copier/config.toml"
            exit 0
            ;;
        *)
            echo "Unknown option: $arg" >&2
            exit 1
            ;;
    esac
done

if [[ "${EUID}" -ne 0 ]]; then
    echo "Error: please run this installer with sudo or as root." >&2
    exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

INSTALL_DIR="/opt/isis-data-copier"
BIN_PATH="/usr/local/bin/isis-data-copier"
ETC_DIR="/etc/isis-data-copier"
CONFIG_DEST="${ETC_DIR}/config.toml"
STATE_DIR="/var/lib/isis-data-copier"
SERVICE_DEST="/etc/systemd/system/isis-data-copier.service"

echo "Checking Python 3.11+..."
PYTHON_BIN="$(command -v python3)"
"${PYTHON_BIN}" -c 'import sys; assert sys.version_info >= (3, 11), f"Python 3.11+ required, found {sys.version}"'

echo "Setting up service user 'isis-copier'..."
if ! id -u isis-copier &>/dev/null; then
    useradd -r -s /bin/false -d "${INSTALL_DIR}" -c "ISIS Data Copier Service User" isis-copier
fi

echo "Installing application files to ${INSTALL_DIR}..."
mkdir -p "${INSTALL_DIR}/src"
rm -rf "${INSTALL_DIR}/src/isis_data_copier"
cp -r "${REPO_ROOT}/src/isis_data_copier" "${INSTALL_DIR}/src/"
cp "${REPO_ROOT}/README.md" "${INSTALL_DIR}/README.md"
chown -R isis-copier:isis-copier "${INSTALL_DIR}"

echo "Installing launcher script to ${BIN_PATH}..."
cat > "${BIN_PATH}" <<EOF
#!/usr/bin/env bash
set -euo pipefail
export PYTHONPATH="${INSTALL_DIR}/src\${PYTHONPATH:+:\${PYTHONPATH}}"
exec "${PYTHON_BIN}" -m isis_data_copier "\$@"
EOF
chmod 0755 "${BIN_PATH}"

echo "Configuring ${ETC_DIR}..."
mkdir -p "${ETC_DIR}" "${STATE_DIR}"
chown -R isis-copier:isis-copier "${STATE_DIR}"
if [[ -d "/LocalData" ]]; then
    chown -R isis-copier:isis-copier "/LocalData" 2>/dev/null || true
fi
if [[ ! -f "${CONFIG_DEST}" || "${FORCE_CONFIG}" -eq 1 ]]; then
    cp "${REPO_ROOT}/config/config.toml" "${CONFIG_DEST}"
    chmod 0644 "${CONFIG_DEST}"
    echo "Installed configuration file to ${CONFIG_DEST}"
else
    echo "Preserving existing configuration at ${CONFIG_DEST} (use --force-config to overwrite)"
fi

echo "Validating configuration..."
"${BIN_PATH}" --config "${CONFIG_DEST}" --validate-config

echo "Installing systemd unit to ${SERVICE_DEST}..."
cp "${REPO_ROOT}/systemd/isis-data-copier.service" "${SERVICE_DEST}"
chmod 0644 "${SERVICE_DEST}"

echo "Reloading systemd and enabling service..."
systemctl daemon-reload
systemctl enable --now isis-data-copier.service

echo ""
echo "Installation complete!"
echo "  Config:  ${CONFIG_DEST}"
echo "  Service: ${SERVICE_DEST}"
echo "  Status:  systemctl status isis-data-copier.service"
echo "  Logs:    journalctl -u isis-data-copier.service -f"
