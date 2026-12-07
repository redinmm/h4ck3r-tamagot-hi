#!/bin/bash
# H4CK3R T4M4G0TCH1 — all-in-one installer / updater for Armbian / Debian.
#
# Installs backend + web UI + info site + systemd services + TLS/auth bootstrap.
# Optional: apt deps, LightDM kiosk/greeter, USB OTG peripheral overlay.
#
# Usage:
#   sudo bash install-all.sh [options]
#
# Options:
#   --deps         Install recommended packages (apt)
#   --gui          Install LightDM greeter + kiosk session + autostart
#   --usb-otg      Configure RK3328 OTG port as USB peripheral (needs reboot)
#   --no-site      Skip informational site (:8080)
#   --all          Same as --deps --gui --site (USB OTG still separate)
#   --help         Show help
#
# Safe to re-run: existing tls/web.env password and TLS cert/key are preserved.
set -euo pipefail

SRC="$(cd "$(dirname "$0")" && pwd)"
DEST="/opt/tamagotchi"
TLS_DIR="$DEST/tls"
CERT="$TLS_DIR/cert.pem"
KEY="$TLS_DIR/key.pem"
ENV_FILE="$TLS_DIR/web.env"
KIOSK_USER="${KIOSK_USER:-}"
CREATED_WEB_ENV=0
DO_DEPS=0
DO_GUI=0
DO_USB_OTG=0
DO_SITE=1

usage() {
  sed -n '2,18p' "$0"
}

log() { printf '\n==> %s\n' "$*"; }
warn() { printf 'WARN: %s\n' "$*" >&2; }
die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }

for arg in "$@"; do
  case "$arg" in
    --deps) DO_DEPS=1 ;;
    --gui) DO_GUI=1 ;;
    --usb-otg) DO_USB_OTG=1 ;;
    --site) DO_SITE=1 ;;
    --no-site) DO_SITE=0 ;;
    --all) DO_DEPS=1; DO_GUI=1; DO_SITE=1 ;;
    --help|-h) usage; exit 0 ;;
    *) die "Unknown option: $arg (use --help)" ;;
  esac
done

[ "$(id -u)" -eq 0 ] || die "Run as root: sudo bash install-all.sh"
command -v python3 >/dev/null 2>&1 || die "python3 is required"
command -v openssl >/dev/null 2>&1 || die "openssl is required"
command -v systemctl >/dev/null 2>&1 || die "systemctl is required"

BOARD_IP="$(hostname -I 2>/dev/null | awk '{print $1}')"
[ -n "$BOARD_IP" ] || BOARD_IP="127.0.0.1"
HOSTNAME_SHORT="$(hostname -s 2>/dev/null || echo localhost)"

need_file() {
  [ -f "$SRC/$1" ] || die "Missing source file: $SRC/$1"
}

log "Preflight"
need_file server.py
need_file stego.py
need_file tamagotchi.service
need_file web/index.html
if [ "$DO_SITE" -eq 1 ]; then
  need_file tamagotchi-site.service
  need_file site/index.html
fi
if [ "$DO_GUI" -eq 1 ]; then
  need_file lightdm/tama-kiosk-session
  need_file lightdm/tama-kiosk-browser
  need_file lightdm/tama-shell-session
  need_file lightdm/tama-session-switch
  need_file lightdm/tamagotchi-shell.desktop
  need_file lightdm/tamagotchi-console.desktop
  need_file lightdm/90-h4ck3r.conf
  need_file lightdm/90-h4ck3r-greeter.conf
  need_file lightdm/index.theme
  need_file lightdm/gtk-3.0/gtk.css
  need_file desktop/tama-session-style
  need_file desktop/theme/index.theme
  need_file desktop/theme/gtk-3.0/gtk.css
  need_file desktop/theme/xfwm4/themerc
  need_file desktop/xfce4/xsettings.xml
  need_file desktop/xfce4/xfwm4.xml
  need_file desktop/xfce4/xfce4-panel.xml
  need_file desktop/xfce4/xfce4-keyboard-shortcuts.xml
  need_file desktop/xfce4/xfce4-session.xml
  need_file assets/greeter-background.png
fi

if [ "$DO_DEPS" -eq 1 ]; then
  export DEBIAN_FRONTEND=noninteractive
  log "Installing core packages (apt)"
  apt-get update || warn "apt-get update failed; using existing package lists."
  apt-get install -y --no-install-recommends \
    python3 openssl ca-certificates curl iproute2 procps sudo \
    || warn "Core package installation incomplete; continuing."

  log "Installing optional recon / remote tools (apt)"
  # One missing package should not abort the whole installation.
  # shellcheck disable=SC2086
  apt-get install -y --no-install-recommends \
    iw wireless-tools wpasupplicant \
    usbutils util-linux \
    openssh-client sshpass x11vnc xvfb tigervnc-viewer \
    aircrack-ng arp-scan nmap tcpdump tshark dnsutils \
    xdg-utils device-tree-compiler \
    || warn "Some optional packages failed to install; attack cards will report missing tools."

  if [ "$DO_GUI" -eq 1 ]; then
    log "Installing GUI packages (apt)"
    apt-get install -y --no-install-recommends \
      lightdm lightdm-gtk-greeter chromium openbox x11-xserver-utils \
      xfce4-session xfce4-panel xfwm4 xfdesktop4 xfce4-settings \
      xfce4-terminal thunar xfconf dbus-x11 adwaita-icon-theme \
      fonts-dejavu-core \
      || warn "GUI packages incomplete; kiosk may not start until they are installed."
  fi
fi

if [ "$SRC" = "$DEST" ]; then
  log "Using existing application directory $DEST"
else
  log "Installing application files to $DEST"
  mkdir -p "$DEST/web" "$DEST/tools" "$DEST/assets" "$DEST/lightdm" "$DEST/desktop" "$DEST/site" "$DEST/tests"

  install -m 644 "$SRC/server.py" "$DEST/server.py"
  install -m 644 "$SRC/stego.py" "$DEST/stego.py"
  install -m 755 "$SRC/install.sh" "$DEST/install.sh" 2>/dev/null || true
  install -m 755 "$SRC/install-all.sh" "$DEST/install-all.sh" 2>/dev/null || true
  install -m 644 "$SRC/README.md" "$DEST/README.md" 2>/dev/null || true
  install -m 644 "$SRC/tamagotchi.service" "$DEST/tamagotchi.service"
  install -m 644 "$SRC/tamagotchi-site.service" "$DEST/tamagotchi-site.service" 2>/dev/null || true

  install -m 644 "$SRC/web/index.html" "$DEST/web/index.html"

  # Optional reference assets/tools (kept for completeness)
  for f in examle-ui.html 2077-theme-ui.html; do
    [ -f "$SRC/$f" ] && install -m 644 "$SRC/$f" "$DEST/$f" || true
  done
  if [ -d "$SRC/tools" ]; then
    cp -a "$SRC/tools/." "$DEST/tools/"
  fi
  if [ -d "$SRC/assets" ]; then
    cp -a "$SRC/assets/." "$DEST/assets/"
  fi
  if [ -d "$SRC/lightdm" ]; then
    cp -a "$SRC/lightdm/." "$DEST/lightdm/"
  fi
  if [ -d "$SRC/desktop" ]; then
    cp -a "$SRC/desktop/." "$DEST/desktop/"
  fi
  if [ -d "$SRC/tests" ]; then
    cp -a "$SRC/tests/." "$DEST/tests/"
  fi
  if [ "$DO_SITE" -eq 1 ] && [ -d "$SRC/site" ]; then
    cp -a "$SRC/site/." "$DEST/site/"
  fi
fi

log "TLS certificate and web credentials"
mkdir -p "$TLS_DIR"
if [ ! -f "$CERT" ] || [ ! -f "$KEY" ]; then
  openssl req -x509 -newkey rsa:2048 -sha256 -days 3650 -nodes \
    -keyout "$KEY" -out "$CERT" \
    -subj "/CN=${BOARD_IP}/O=H4CK3R T4M4G0TCH1" \
    -addext "subjectAltName=DNS:${HOSTNAME_SHORT},DNS:localhost,IP:${BOARD_IP},IP:127.0.0.1" \
    -addext "basicConstraints=critical,CA:FALSE" \
    -addext "extendedKeyUsage=serverAuth"
  chmod 644 "$CERT"
  chmod 600 "$KEY"
  echo "Created new self-signed certificate: $CERT"
else
  chmod 644 "$CERT" || true
  chmod 600 "$KEY" || true
  echo "Keeping existing certificate: $CERT"
fi

if [ ! -f "$ENV_FILE" ]; then
  WEB_USER_DEFAULT="${TAMA_USER:-h4ck3r}"
  WEB_PASSWORD_DEFAULT="${TAMA_PASSWORD:-$(python3 -c 'import secrets; print(secrets.token_urlsafe(18))')}"
  umask 077
  printf 'TAMA_USER=%s\nTAMA_PASSWORD=%s\n' "$WEB_USER_DEFAULT" "$WEB_PASSWORD_DEFAULT" > "$ENV_FILE"
  chmod 600 "$ENV_FILE"
  CREATED_WEB_ENV=1
  echo "Created web credentials: $ENV_FILE"
else
  chmod 600 "$ENV_FILE" || true
  echo "Keeping existing web credentials: $ENV_FILE"
fi

# Ensure web.env is referenced by service (service already does); keep perms strict.
WEB_USER="$(grep '^TAMA_USER=' "$ENV_FILE" | head -n 1 | cut -d= -f2- || true)"
WEB_PASSWORD="$(grep '^TAMA_PASSWORD=' "$ENV_FILE" | head -n 1 | cut -d= -f2- || true)"

log "Backend systemd service"
install -m 644 "$DEST/tamagotchi.service" /etc/systemd/system/tamagotchi.service
systemctl daemon-reload
systemctl enable tamagotchi.service
systemctl restart tamagotchi.service

if [ "$DO_SITE" -eq 1 ]; then
  log "Informational site service (:8080)"
  if id www-data >/dev/null 2>&1; then
    install -m 644 "$DEST/tamagotchi-site.service" /etc/systemd/system/tamagotchi-site.service
    systemctl daemon-reload
    systemctl enable tamagotchi-site.service
    systemctl restart tamagotchi-site.service
  else
    warn "www-data user not found; skipping tamagotchi-site.service"
  fi
else
  log "Skipping informational site (--no-site)"
fi

log "USB gadget autoload (libcomposite)"
mkdir -p /etc/modules-load.d
printf 'libcomposite\n' > /etc/modules-load.d/tamagotchi-usb-gadget.conf
if command -v modprobe >/dev/null 2>&1; then
  modprobe libcomposite 2>/dev/null || warn "Could not modprobe libcomposite now (will load on boot if available)"
fi

if [ "$DO_USB_OTG" -eq 1 ]; then
  log "USB OTG peripheral overlay (RK3328)"
  if [ ! -d /sys/firmware/devicetree/base ]; then
    warn "No device-tree runtime detected; skipping USB OTG overlay"
  elif ! command -v dtc >/dev/null 2>&1; then
    warn "dtc not found; install device-tree-compiler or run with --deps"
  else
    BOOT_ENV=""
    for p in /boot/armbianEnv.txt /boot/firmware/armbianEnv.txt; do
      [ -f "$p" ] && BOOT_ENV="$p" && break
    done
    DTB=""
    for p in /boot/dtb/rockchip/rk3328-roc-cc.dtb /boot/dtb-*/rockchip/rk3328-roc-cc.dtb; do
      [ -f "$p" ] && DTB="$p" && break
    done
    if [ -z "$BOOT_ENV" ] || [ -z "$DTB" ]; then
      warn "Armbian boot env or rk3328-roc-cc DTB not found; skipping USB OTG overlay"
      warn "BOOT_ENV=${BOOT_ENV:-missing} DTB=${DTB:-missing}"
    else
      TS="$(date +%Y%m%d-%H%M%S)"
      mkdir -p /boot/overlay-user
      cp -a "$BOOT_ENV" "$BOOT_ENV.bak-$TS"
      cp -a "$DTB" "$DTB.bak-$TS"
      cat > /tmp/tamagotchi-usb-otg.dts <<'DTS'
/dts-v1/;
/plugin/;

/ {
	fragment@0 {
		target-path = "/usb@ff580000";
		__overlay__ {
			dr_mode = "peripheral";
		};
	};
};
DTS
      dtc -@ -I dts -O dtb -o /boot/overlay-user/usb-otg.dtbo /tmp/tamagotchi-usb-otg.dts
      # Verify by applying to a copy of the base DTB.
      cp -a "$DTB" /tmp/tamagotchi-base-test.dtb
      if command -v fdtoverlay >/dev/null 2>&1 && command -v fdtget >/dev/null 2>&1; then
        fdtoverlay -i /tmp/tamagotchi-base-test.dtb -o /tmp/tamagotchi-merged-test.dtb /boot/overlay-user/usb-otg.dtbo
        MODE="$(fdtget /tmp/tamagotchi-merged-test.dtb /usb@ff580000 dr_mode 2>/dev/null || true)"
        [ "$MODE" = "peripheral" ] || die "Overlay verification failed (dr_mode='$MODE')"
      else
        warn "fdtoverlay/fdtget not found; skipping overlay verification"
      fi
      if grep -q '^user_overlays=' "$BOOT_ENV"; then
        if ! grep -q '^user_overlays=.*usb-otg' "$BOOT_ENV"; then
          warn "user_overlays already set in $BOOT_ENV; add usb-otg manually if needed"
          grep '^user_overlays=' "$BOOT_ENV" || true
        else
          echo "user_overlays already contains usb-otg"
        fi
      else
        printf '\nuser_overlays=usb-otg\n' >> "$BOOT_ENV"
        echo "Added user_overlays=usb-otg to $BOOT_ENV"
      fi
      CURRENT_MODE="$(tr -d '\000' < /proc/device-tree/usb@ff580000/dr_mode 2>/dev/null || true)"
      if [ "$CURRENT_MODE" = "peripheral" ]; then
        echo "USB OTG is already in peripheral mode; reboot not required."
      else
        echo "USB OTG overlay installed. Reboot required to switch dr_mode to peripheral."
        USB_OTG_REBOOT_NEEDED=1
      fi
    fi
  fi
fi

if [ "$DO_GUI" -eq 1 ]; then
  log "LightDM greeter + XFCE desktop + web shell session"
  install -d /usr/share/backgrounds /usr/share/themes/H4CK3R-Greeter/gtk-3.0 \
    /usr/share/themes/H4CK3R-Flipper/gtk-3.0 /usr/share/themes/H4CK3R-Flipper/xfwm4 \
    /usr/share/xsessions /etc/lightdm/lightdm.conf.d /etc/lightdm/lightdm-gtk-greeter.conf.d \
    /usr/local/bin /etc/tamagotchi /etc/tmpfiles.d /etc/sudoers.d

  install -m 644 "$DEST/assets/greeter-background.png" /usr/share/backgrounds/h4ck3r-greeter.png
  install -m 644 "$DEST/assets/greeter-background.png" /usr/share/backgrounds/h4ck3r-desktop.png
  install -m 644 "$DEST/lightdm/gtk-3.0/gtk.css" /usr/share/themes/H4CK3R-Greeter/gtk-3.0/gtk.css
  install -m 644 "$DEST/lightdm/index.theme" /usr/share/themes/H4CK3R-Greeter/index.theme
  install -m 644 "$DEST/lightdm/90-h4ck3r.conf" /etc/lightdm/lightdm.conf.d/90-h4ck3r.conf
  install -m 644 "$DEST/lightdm/90-h4ck3r-greeter.conf" /etc/lightdm/lightdm-gtk-greeter.conf.d/90-h4ck3r-greeter.conf

  # Flipper desktop theme: GTK controls + xfwm4 window decorations.
  install -m 644 "$DEST/desktop/theme/index.theme" /usr/share/themes/H4CK3R-Flipper/index.theme
  install -m 644 "$DEST/desktop/theme/gtk-3.0/gtk.css" /usr/share/themes/H4CK3R-Flipper/gtk-3.0/gtk.css
  XFWM_SRC=""
  for p in /usr/share/themes/Default/xfwm4 /usr/share/themes/Daloa/xfwm4 \
           /usr/share/xfwm4/themes/default/xfwm4 /usr/share/xfwm4/themes/Default/xfwm4; do
    if [ -d "$p" ]; then XFWM_SRC="$p"; break; fi
  done
  if [ -n "$XFWM_SRC" ]; then
    cp -a "$XFWM_SRC/." /usr/share/themes/H4CK3R-Flipper/xfwm4/
    echo "Copied xfwm4 decoration assets from $XFWM_SRC"
  else
    warn "Stock xfwm4 theme not found; H4CK3R-Flipper will use colour fallback"
  fi
  install -m 644 "$DEST/desktop/theme/xfwm4/themerc" /usr/share/themes/H4CK3R-Flipper/xfwm4/themerc

  # X session: XFCE stays running underneath, Chromium is the web shell on top.
  install -m 644 "$DEST/lightdm/tamagotchi-shell.desktop" /usr/share/xsessions/tamagotchi-shell.desktop
  rm -f /usr/share/xsessions/tamagotchi-session.desktop /usr/share/xsessions/tamagotchi-kiosk.desktop

  # Choose the kiosk user: explicit $KIOSK_USER, else the first regular account.
  if [ -z "$KIOSK_USER" ]; then
    KIOSK_USER="$(getent passwd | awk -F: '$3 >= 1000 && $3 < 60000 { print $1; exit }')"
    [ -n "$KIOSK_USER" ] || KIOSK_USER="root"
  fi
  KIOSK_HOME=""
  KIOSK_GROUP="root"
  if id "$KIOSK_USER" >/dev/null 2>&1; then
    KIOSK_HOME="$(getent passwd "$KIOSK_USER" | cut -d: -f6)"
    KIOSK_GROUP="$(id -gn "$KIOSK_USER")"
  fi
  KIOSK_HOME_USE="${KIOSK_HOME:-/home/matvey}"

  # Kiosk launcher: keep source file, but rewrite URL and Chromium profile path.
  # Loopback is trusted by the backend (TAMA_LOCAL_AUTH_BYPASS=1), so the
  # 7" display opens the console without an interactive Basic Auth prompt.
  KIOSK_URL="${TAMA_KIOSK_URL:-https://localhost:8000/?tab=system&orientation=portrait-ccw}"
  KIOSK_URL_SED="$(printf '%s' "$KIOSK_URL" | sed -e 's/\\/\\\\/g' -e 's/&/\\&/g' -e 's/|/\\|/g')"
  KIOSK_HOME_SED="$(printf '%s' "$KIOSK_HOME_USE" | sed -e 's/\\/\\\\/g' -e 's/&/\\&/g' -e 's/|/\\|/g')"
  sed -e "s|https://[A-Za-z0-9.]\+:8000/?tab=system&orientation=portrait-ccw|${KIOSK_URL_SED}|g" \
      -e "s|/home/matvey|${KIOSK_HOME_SED}|g" \
    "$DEST/lightdm/tama-kiosk-browser" > /usr/local/bin/tama-kiosk-browser
  chmod 755 /usr/local/bin/tama-kiosk-browser
  install -m 755 "$DEST/lightdm/tama-kiosk-session" /usr/local/bin/tama-kiosk-session
  install -m 755 "$DEST/lightdm/tama-shell-session" /usr/local/bin/tama-shell-session
  install -m 755 "$DEST/lightdm/tama-session-switch" /usr/local/bin/tama-session-switch
  install -m 755 "$DEST/desktop/tama-session-style" /usr/local/bin/tama-session-style

  if [ -n "$KIOSK_HOME" ]; then
    install -d -m 755 -o "$KIOSK_USER" -g "$KIOSK_GROUP" \
      "$KIOSK_HOME/.config/xfce4/xfconf/xfce-perchannel-xml" \
      "$KIOSK_HOME/.config/xfce4/panel/launcher-2" \
      "$KIOSK_HOME/.local/share/applications" \
      "$KIOSK_HOME/Desktop"

    # XFCE profile: theme, window manager, one locked top panel, shortcuts.
    for xf in xsettings xfwm4 xfce4-panel xfce4-keyboard-shortcuts xfce4-session; do
      sed -e "s|/home/matvey|${KIOSK_HOME_SED}|g" \
        "$DEST/desktop/xfce4/$xf.xml" > "/tmp/tama-xfce-$xf.xml"
      install -m 644 -o "$KIOSK_USER" -g "$KIOSK_GROUP" \
        "/tmp/tama-xfce-$xf.xml" \
        "$KIOSK_HOME/.config/xfce4/xfconf/xfce-perchannel-xml/$xf.xml"
      rm -f "/tmp/tama-xfce-$xf.xml"
    done

    # Panel launcher item and a desktop icon that bring the web shell back.
    install -m 644 -o "$KIOSK_USER" -g "$KIOSK_GROUP" \
      "$DEST/lightdm/tamagotchi-console.desktop" \
      "$KIOSK_HOME/.config/xfce4/panel/launcher-2/tamagotchi-console.desktop"
    install -m 644 -o "$KIOSK_USER" -g "$KIOSK_GROUP" \
      "$DEST/lightdm/tamagotchi-console.desktop" \
      "$KIOSK_HOME/.local/share/applications/tamagotchi-console.desktop"
    install -m 755 -o "$KIOSK_USER" -g "$KIOSK_GROUP" \
      "$DEST/lightdm/tamagotchi-console.desktop" \
      "$KIOSK_HOME/Desktop/H4CK3R Console.desktop"
    # Old XFCE autostart launched a second Chromium over the desktop.
    rm -f "$KIOSK_HOME/.config/autostart/tamagotchi-kiosk.desktop"

    # Best-effort: mark the desktop launcher trusted for xfdesktop.
    if command -v runuser >/dev/null 2>&1 && command -v gio >/dev/null 2>&1; then
      runuser -u "$KIOSK_USER" -- gio set \
        "$KIOSK_HOME/Desktop/H4CK3R Console.desktop" metadata::trusted true \
        >/dev/null 2>&1 || true
    fi
    echo "Installed XFCE desktop profile and console launcher for user: $KIOSK_USER"
  else
    warn "KIOSK_USER '$KIOSK_USER' not found; skipped XFCE profile"
  fi

  # Helper reads this file when launching the browser outside the wrapper.
  umask 022
  printf 'KIOSK_USER=%s\nKIOSK_GROUP=%s\nKIOSK_DISPLAY=:0\n' \
    "$KIOSK_USER" "$KIOSK_GROUP" > /etc/tamagotchi/session.conf
  chmod 644 /etc/tamagotchi/session.conf

  # The desktop launcher may only write the mode file through this one command.
  if command -v visudo >/dev/null 2>&1; then
    printf '%s ALL=(root) NOPASSWD: /usr/local/bin/tama-session-switch\n' \
      "$KIOSK_USER" > /etc/sudoers.d/tamagotchi-session
    chmod 440 /etc/sudoers.d/tamagotchi-session
    if ! visudo -cf /etc/sudoers.d/tamagotchi-session >/dev/null 2>&1; then
      warn "sudoers drop-in validation failed; removing it"
      rm -f /etc/sudoers.d/tamagotchi-session
    fi
  fi

  # /run is tmpfs: let the kiosk session own the mode file.
  printf 'd /run/tamagotchi 0775 %s %s -\n' "$KIOSK_USER" "$KIOSK_GROUP" \
    > /etc/tmpfiles.d/tamagotchi-session.conf
  chmod 644 /etc/tmpfiles.d/tamagotchi-session.conf
  systemd-tmpfiles --create /etc/tmpfiles.d/tamagotchi-session.conf >/dev/null 2>&1 || true
  install -d -m 775 -o "$KIOSK_USER" -g "$KIOSK_GROUP" /run/tamagotchi 2>/dev/null || true
  chown "$KIOSK_USER:$KIOSK_GROUP" /run/tamagotchi 2>/dev/null || true
  chmod 775 /run/tamagotchi 2>/dev/null || true
  printf 'web\n' > /run/tamagotchi/session-mode 2>/dev/null || true
  chown "$KIOSK_USER:$KIOSK_GROUP" /run/tamagotchi/session-mode 2>/dev/null || true
  chmod 664 /run/tamagotchi/session-mode 2>/dev/null || true

  # Kiosk autologin into the shell session (web shell is mode "web" on boot).
  printf '[Seat:*]\nautologin-user=%s\nautologin-user-timeout=0\nautologin-session=tamagotchi-shell\n' \
    "$KIOSK_USER" > /etc/lightdm/lightdm.conf.d/91-h4ck3r-autologin.conf
  chmod 644 /etc/lightdm/lightdm.conf.d/91-h4ck3r-autologin.conf

  systemctl enable lightdm.service >/dev/null 2>&1 || true
  systemctl set-default graphical.target >/dev/null 2>&1 || true
  # Don't force-restart lightdm automatically; it would kick active sessions.
  echo "LightDM configured. Restart display manager manually when ready: systemctl restart lightdm"
fi

log "Status"
systemctl --no-pager --full status tamagotchi.service | sed -n '1,18p' || true
if [ "$DO_SITE" -eq 1 ] && systemctl list-unit-files | grep -q '^tamagotchi-site.service'; then
  systemctl --no-pager --full status tamagotchi-site.service | sed -n '1,12p' || true
fi

log "Health check"
if command -v curl >/dev/null 2>&1; then
  HTTPS_CODE=""
  HTTP_CODE=""
  i=0
  while [ "$i" -lt 20 ]; do
    HTTPS_CODE="$(curl -sk -o /dev/null -w '%{http_code}' -u "${WEB_USER}:${WEB_PASSWORD}" https://127.0.0.1:8000/api/health 2>/dev/null || true)"
    [ "$HTTPS_CODE" = "200" ] && break
    i=$((i + 1))
    sleep 0.5
  done
  i=0
  while [ "$i" -lt 20 ]; do
    HTTP_CODE="$(curl -s -o /dev/null -w '%{http_code}' -u "${WEB_USER}:${WEB_PASSWORD}" http://127.0.0.1:8111/api/health 2>/dev/null || true)"
    [ "$HTTP_CODE" = "200" ] && break
    i=$((i + 1))
    sleep 0.5
  done
  printf '  HTTPS :8000 -> %s\n' "${HTTPS_CODE:-no response}"
  printf '  HTTP  :8111 -> %s\n' "${HTTP_CODE:-no response}"
else
  warn "curl not found; skipping health check"
fi

echo
echo "=============================================="
echo " H4CK3R T4M4G0TCH1 installed"
echo " Console HTTPS : https://${BOARD_IP}:8000/"
echo " Console HTTP  : http://${BOARD_IP}:8111/"
if [ "$DO_SITE" -eq 1 ]; then
echo " Info site     : http://${BOARD_IP}:8080/"
fi
echo " Login         : ${WEB_USER}"
if [ "$CREATED_WEB_ENV" -eq 1 ]; then
echo " Password      : ${WEB_PASSWORD}"
else
echo " Password      : (unchanged; see ${ENV_FILE})"
fi
echo " Creds file    : ${ENV_FILE}"
echo "----------------------------------------------"
echo " Health check  : curl -sk -u '${WEB_USER}:<password>' https://127.0.0.1:8000/api/health"
if [ "${USB_OTG_REBOOT_NEEDED:-0}" -eq 1 ]; then
echo " USB OTG       : reboot required (overlay installed)"
fi
echo "=============================================="
