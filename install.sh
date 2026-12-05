#!/bin/bash
# Установка бэкенда как systemd-сервиса на Armbian / Debian.
# Файлы server.py, stego.py, install.sh, tamagotchi.service должны уже лежать в /opt/tamagotchi.
# При первом запуске генерирует самоподписанный TLS-сертификат и пароль для входа.
set -e

DIR="$(cd "$(dirname "$0")" && pwd)"
TLS_DIR="$DIR/tls"
CERT="$TLS_DIR/cert.pem"
KEY="$TLS_DIR/key.pem"
ENV_FILE="$TLS_DIR/web.env"
BOARD_IP="$(hostname -I | awk '{print $1}')"
[ -n "$BOARD_IP" ] || BOARD_IP="127.0.0.1"

mkdir -p "$TLS_DIR"

if [ ! -f "$CERT" ] || [ ! -f "$KEY" ]; then
    echo "Генерация самоподписанного сертификата..."
    openssl req -x509 -newkey rsa:2048 -sha256 -days 3650 -nodes \
        -keyout "$KEY" -out "$CERT" \
        -subj "/CN=${BOARD_IP}/O=H4CK3R T4M4G0TCH1" \
        -addext "subjectAltName=DNS:$(hostname),DNS:localhost,IP:${BOARD_IP}" \
        -addext "basicConstraints=critical,CA:FALSE" \
        -addext "extendedKeyUsage=serverAuth"
    chmod 644 "$CERT"
    chmod 600 "$KEY"
fi

if [ ! -f "$ENV_FILE" ]; then
    WEB_USER="${TAMA_USER:-h4ck3r}"
    WEB_PASSWORD="${TAMA_PASSWORD:-$(python3 -c 'import secrets; print(secrets.token_urlsafe(18))')}"
    umask 077
    printf 'TAMA_USER=%s\nTAMA_PASSWORD=%s\n' "$WEB_USER" "$WEB_PASSWORD" > "$ENV_FILE"
    chmod 600 "$ENV_FILE"
    echo "Пароль веб-интерфейса сгенерирован и сохранён в $ENV_FILE"
else
    chmod 600 "$ENV_FILE"
fi

install -m 644 "$DIR/tamagotchi.service" /etc/systemd/system/tamagotchi.service
systemctl daemon-reload
systemctl enable tamagotchi.service
systemctl restart tamagotchi.service
sleep 1

WEB_USER="$(grep '^TAMA_USER=' "$ENV_FILE" | head -n 1 | cut -d= -f2-)"
WEB_PASSWORD="$(grep '^TAMA_PASSWORD=' "$ENV_FILE" | head -n 1 | cut -d= -f2-)"

echo "--- статус ---"
systemctl --no-pager status tamagotchi.service || true
echo
echo "Откройте: https://${BOARD_IP}:8000/"
echo "Логин: ${WEB_USER}"
echo "Пароль: ${WEB_PASSWORD}"
echo "При первом входе браузер предупредит о самоподписанном сертификате — подтвердите исключение."
