# H4CK3R T4M4G0TCH1

Хакерский тамагочи на Libre Computer Renegade (Armbian / Debian):
бэкенд на **Python 3 без сторонних пакетов** + веб-интерфейс на **plain HTML/CSS/JS**.

## Состав

| Файл | Назначение |
|------|------------|
| `server.py` | HTTPS-бэкенд на стандартной библиотеке (`http.server` + `ssl`) |
| `stego.py` | PNG-стеганография: compat stylesuxx + TAMA v1 (файлы/пароль/сжатие/bpc) |
| `web/index.html` | Веб-интерфейс в стиле `examle-ui.html` |
| `2077-theme-ui.html` | Источник темы Cyberpunk 2077 |
| `tamagotchi.service` | systemd-юнит |
| `install.sh` | Сертификат, пароль входа и регистрация сервиса на плате |
| `install-all.sh` | All-in-one установщик: приложение + сайт + сервисы + (опц.) GUI/USB OTG |
| `tests/test_stego.py` | Тесты стеганографии |
| `tests/test_system.py` | Тесты парсеров System dashboard |
| `tests/test_auth.py` | Тесты Basic-авторизации |
| `tests/test_desktop.py` | Тесты статуса и переключения веб/XFCE |
| `tools/make_greeter_bg.py` | Генератор фона LightDM (только stdlib, PNG вручную) |
| `assets/greeter-background.png` | Готовый фон 1920x1080 в стиле 2077 |
| `lightdm/gtk-3.0/gtk.css` | Тема GTK-гретера H4CK3R-Greeter |
| `lightdm/index.theme` | Описание темы greeter |
| `lightdm/90-h4ck3r-greeter.conf` | Настройки lightdm-gtk-greeter (фон, шрифт, панель) |
| `lightdm/90-h4ck3r.conf` | Настройки seat: greeter, сессия `tamagotchi-shell`, без гостя |
| `site/` | Информационный сайт проекта (HTTP :8080) |
| `tamagotchi-site.service` | systemd-сервис сайта (пользователь `www-data`) |
| `lightdm/tama-shell-session` | X-сессия: XFCE + полноэкранная веб-оболочка, переключение режимов |
| `lightdm/tama-kiosk-browser` | Запуск Chromium kiosk (125%, single-process) |
| `lightdm/tama-kiosk-session` | Совместимый запуск браузера без XFCE (openbox fallback) |
| `lightdm/tama-session-switch` | Переключатель `web` / `desktop` через `/run/tamagotchi/session-mode` |
| `lightdm/tamagotchi-shell.desktop` | LightDM-сессия «H4CK3R Shell» |
| `lightdm/tamagotchi-console.desktop` | Ярлык/панельная кнопка «H4CK3R Console» для возврата в веб |
| `desktop/` | Тема XFCE `H4CK3R-Flipper`, панель, горячие клавиши, обои |

## Установка на плату

### Одним скриптом (рекомендуется)

Скопируйте весь каталог проекта на плату, затем запустите `install-all.sh`
из него. Скрипт сам расставит файлы в `/opt/tamagotchi`, создаст сертификат и
учётные данные (если их ещё нет), установит и перезапустит оба systemd-сервиса.
Повторный запуск не перезатирает существующий пароль и сертификат.

```bash
# пример: каталог проекта уже скопирован в /root/h4ck3r-tamagotchi
cd /root/h4ck3r-tamagotchi
sudo bash install-all.sh            # backend + web + site (:8000, :8111, :8080)
sudo bash install-all.sh --all      # плюс apt-зависимости и LightDM/kiosk
sudo bash install-all.sh --deps --gui --usb-otg   # плюс OTG-оверлей (нужен reboot)
sudo bash install-all.sh --help
```

Опции: `--deps` (apt-пакеты), `--gui` (greeter, XFCE, сессия и автозапуск),
`--usb-otg` (перевод OTG-порта в peripheral через overlay), `--no-site`
(не ставить сайт на :8080), `--all` = `--deps --gui` (без USB OTG).

Особенности:

- Повторный запуск идемпотентен: `/opt/tamagotchi/tls/web.env`,
  `cert.pem` и `key.pem` не перезаписываются, а пароль повторно не печатается.
- `--gui` сам выбирает первого обычного пользователя для XFCE-профиля и
  автологина; можно задать явно:
  `KIOSK_USER=matvey sudo -E bash install-all.sh --gui`.
- В конце скрипт проверяет `https://127.0.0.1:8000/api/health` и
  `http://127.0.0.1:8111/api/health` и печатает коды ответа.
- Скрипт можно запускать и из `/opt/tamagotchi`: копирование файлов тогда
  пропускается, а сервисы всё равно переустанавливаются и перезапускаются.
- `--usb-otg` делает резервные копии `/boot/armbianEnv.txt` и DTB, собирает
  overlay, проверяет его через `fdtoverlay`/`fdtget` и добавляет
  `user_overlays=usb-otg`. Если плата уже в режиме `peripheral`, перезагрузка
  не требуется.

### По шагам (старый способ)

```bash
mkdir -p /opt/tamagotchi/web
# скопировать server.py, stego.py, install.sh, tamagotchi.service в /opt/tamagotchi/
# и web/index.html в /opt/tamagotchi/web/
cd /opt/tamagotchi
bash install.sh

# Информационный сайт (порт 8080):
mkdir -p /opt/tamagotchi/site
# скопировать site/index.html, site/style.css, site/script.js в /opt/tamagotchi/site/
install -m 644 tamagotchi-site.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now tamagotchi-site
```

`install.sh` при первом запуске создаёт:

- самоподписанный сертификат `tls/cert.pem` и ключ `tls/key.pem` (режим `600`);
- файл `tls/web.env` с логином/паролем веб-интерфейса (режим `600`).

Скрипт печатает логин и пароль; позже их можно посмотреть так:

```bash
cat /opt/tamagotchi/tls/web.env
```

Информационный сайт доступен по адресу `http://<IP-платы>:8080/` — он
обслуживается отдельным лёгким сервисом `tamagotchi-site` от пользователя
`www-data` и не требует авторизации. Консоль при этом остаётся на `:8000`.

Откройте `https://<IP-платы>:8000/`. Браузер покажет предупреждение о
самоподписанном сертификате — подтвердите исключение один раз. Затем браузер
сам запросит логин и пароль (HTTP Basic Auth).

Для локальной сети также открыт обычный HTTP-порт **8111**:
`http://<IP-платы>:8111/`. Он отдаёт тот же интерфейс и API с той же
Basic-авторизацией, но без TLS — удобно, если браузер или прокси не принимает
самоподписанный сертификат. Отключить его можно через `TAMA_HTTP_PORT=0`.

Сейчас на плате заданы логин `h4ck3r` и пароль **`root`** (был сменён с
сгенерированного при установке). Для смены:

```bash
sed -i 's/^TAMA_PASSWORD=.*/TAMA_PASSWORD=новый_пароль/' /opt/tamagotchi/tls/web.env
systemctl restart tamagotchi
```

Переменные окружения (в systemd-юните и `tls/web.env`):
- `TAMA_HOST` — адрес привязки, по умолчанию `0.0.0.0`;
- `TAMA_PORT` — HTTPS-порт, по умолчанию `8000`;
- `TAMA_HTTP_PORT` — дополнительный plain-HTTP порт, по умолчанию `8111`
  (`0` отключает его);
- `TAMA_TLS_CERT` / `TAMA_TLS_KEY` — пути к сертификату и ключу;
- `TAMA_USER` / `TAMA_PASSWORD` — логин и пароль окна входа в браузере;
- `TAMA_REALM` — название области авторизации в окне входа;
- `TAMA_TOKEN` — дополнительный API-токен. Если задан, запросы должны содержать
  заголовок `X-Tamagotchi-Token: <токен>` (интерфейс сохраняет его в localStorage);
- `TAMA_LOCAL_AUTH_BYPASS` — доверять запросам с loopback (`127.0.0.0/8`, `::1`),
  по умолчанию `1`. Это нужно kiosk-браузеру на самой плате, который открывает
  `https://localhost:8000/` без окна Basic Auth. Значение `0` требует авторизацию
  и для localhost.

## Разделы и API

Все запросы идут по HTTPS и требуют Basic-авторизацию браузера (кроме loopback,
если включён `TAMA_LOCAL_AUTH_BYPASS`). Большинство эндпоинтов — `POST`, ответ
JSON: `{ "ok": true, "output": "..." }` или `{ "ok": false, "error": "..." }`.

| Категория | Эндпоинты |
|-----------|-----------|
| Wireless | `/api/wireless/scan`, `/api/wireless/connect` (`ssid`, `password`, `interface`), `/api/wireless/ping` (`host`, `count`), `/api/wireless/detailed_scan`, `/api/wireless/capture_handshake` (`interface`, `channel`, `bssid`, `duration`), `/api/wireless/clients` (`interface`), `/api/wireless/link` (`interface`), `GET /api/wireless/capture_file?file=...` |
| USB | `/api/usb/list`, `/api/usb/mount_status` |
| Remote access (входящие) | `/api/remote/status`, `/api/remote/start_vnc` (`password`, `display`, `port`) |
| Remote access (исходящие) | `/api/remote/ssh_exec` (`host`, `port`, `user`, `password`, `command`), `/api/remote/probe` (`host`, `port`), `/api/remote/vnc_view` (`host`, `port`) |
| Steganography | `/api/stego/analyze` (multipart `image`/`cover`), `/api/stego/embed` (multipart `cover`, `mode`, `message` или `secret_file`, `password`, `bpc`, `compress`, `filename`), `/api/stego/decode` (multipart `image`, `password`, `mode`) |
| Network Recon | `/api/network/arp`, `/api/network/nmap` (`target`, `mode`), `/api/network/capture` (`interface`, `duration`, `packets`, `tool`), `/api/network/honeypot/start\|stop\|status` (`ports`) |
| Files | `/api/files/list` (`path`), `/api/files/upload` (multipart `path`, `file`, `overwrite`), `/api/files/run` (`path`, `confirm`, `timeout`), `/api/files/delete` (`path`, `confirm`), `GET /api/files/download?path=...` |
| Encodings | `/api/encodings/convert` (`algorithm`, `mode`, `text`, `key`, `iv`, `variant`) |
| Logs & Audit | `/api/logs/get` (`kind`), `GET /api/logs/export?kind=...` |
| System | `/api/system/metrics` или `GET /api/system/metrics` — структура `system` с метриками CPU/памяти/дисков/сети/процессов |
| Misc / Desktop | `GET /api/desktop/status`, `/api/desktop/switch` (`mode`: `web` или `desktop`) — состояние и переключение реальной X-сессии |
| Terminal | `/api/settings/exec` (`command`) — консоль самого одноплатника |
| Настройки | `/api/settings/info` |
| Служебные | `GET /`, `GET /api/health` |

`GET /api/health` возвращает hostname и IP без выполнения команд.

На плате установлены `x11vnc`, `xvfb`, `openssh-client`, `sshpass`,
`tigervnc-viewer`, `aircrack-ng`, `arp-scan`, `nmap`, `tcpdump`, `tshark`
и `util-linux-extra` (для `last`/`lastb`). Если `DISPLAY` не задан, бэкенд сам поднимает виртуальный
экран `:99`. Без пароля x11vnc слушает только `localhost`, с паролем — на всех
интерфейсах.

Раздел **Remote access** теперь включает и исходящие подключения:
SSH-команда на другом устройстве (по ключу или паролю через `sshpass`),
проверка TCP-порта и запуск `vncviewer` для подключения к чужому VNC-серверу.

Категории расположены вертикально слева. Выбранная вкладка отражается в URL
как `?tab=system` (и для остальных разделов тоже). Доступны семь тем оформления
(Phosphor Terminal, Cyberpunk Neon, Ice Blue Recon, Flipper, Cyberpunk 2077,
Blueprint Drafting, Bioluminescent Reef); выбор сохраняется в `localStorage`.
Тема 2077 взята из `2077-theme-ui.html` (жёлтый/циан, скошенные углы,
глитч-заголовок, сканлайны). **Flipper** — оранжево-чёрная тема в духе Flipper
One с мягкими карточками и подсветкой; **Blueprint Drafting** — синька с
миллиметровой сеткой и пунктирными рамками, **Bioluminescent Reef** —
глубоководное свечение с бирюзовыми капсулами и коралловыми акцентами.

### Misc — XFCE Desktop Environment

Вкладка **Misc** (`?tab=misc`) переключает реальную графическую сессию между
двумя режимами. По умолчанию работает полноэкранная **веб-оболочка** (Chromium
`--kiosk`), а под ней уже запущен настоящий рабочий стол **XFCE**. Кнопка
«Открыть рабочий стол» закрывает Chromium и показывает XFCE с панелью, меню
Flipper, Thunar и терминалом. Возврат — значок **H4CK3R Console** на рабочем
столе/панели, `Super+W`, `Ctrl+Alt+W` или `sudo tama-session-switch web`.
Перезагрузка и повторный вход не нужны.

Состояние хранится в `/run/tamagotchi/session-mode` (tmpfs, после загрузки
всегда `web`). API: `GET /api/desktop/status`,
`POST /api/desktop/switch` с `{"mode":"web"|"desktop"}`. Оформление XFCE —
тема `H4CK3R-Flipper`: тёмные панели, оранжевый акцент Flipper One, обои
H4CK3R, один закреплённый верхний panel, отключены blanking/DPMS.

Это не веб-макет: переключение управляет LightDM/X-сессией через
`/usr/local/bin/tama-session-switch`, а ярлык рабочего стола использует
узкое NOPASSWD-правило sudoers только для этой команды.

В разделе **Настройки → Мануал** встроена полная инструкция по консоли:
19 раскрывающихся разделов, оглавление, поиск по тексту и кнопка печати/PDF.
Подвкладка **Параметры** содержит System Info, API-токен и настройки
ориентации/масштаба.

### Экран 7" 1024x600 / вертикальная ориентация

В сайдбаре под выбором темы добавлен переключатель **«Ориентация экрана»**:

- `Авто` — компактные правила включаются через `matchMedia`, когда окно узкое/низкое;
- `Горизонтально (компактно)` — принудительно сайдбар 150 px и плотные элементы;
- `Вертикально` — сайдбар становится горизонтальной панелью сверху, `.layout: column`;
- `Вертикально + поворот ↺ / ↻` — дополнительно поворачивает весь интерфейс на
  90° (для панели, физически развёрнутой вертикально).

Выбор сохраняется в `localStorage`; начальный режим можно задать параметром
`?orientation=portrait-ccw` (именно с ним запускается киоск). Если текст вверх
ногами — выберите `↻` вместо `↺`; если панель сама поворачивает изображение —
используйте `Вертикально` без поворота. Смена темы не сбрасывает ориентацию.

Компактные правила: узкий сайдбар 150 px, уменьшенные шрифты, уплотнённые
карточки/таблицы, `<pre>` до 160 px, скрытый футер; в портрете сайдбар сверху,
`<pre>` до 130 px. Проверено на вьюпортах 1024x600, 600x1024 и 1920x1080 с
принудительным поворотом: горизонтального переполнения нет, дашборд загружает
все 9 карточек и таблицы.

### Управление стрелками и Enter/OK

Интерфейс полностью управляется с клавиатуры или D-pad:

- `↑` `↓` `←` `→` — перемещают фокус к ближайшему видимому элементу в выбранном
  направлении: вкладки, кнопки, поля, ссылки, раскрывающиеся разделы мануала;
- `Enter` или `OK` — нажимает выбранную кнопку/вкладку, открывает ссылку,
  переключает чекбокс;
- активный элемент обведён контрастной рамкой;
- в текстовых полях, `textarea` и `select` стрелки работают штатно
  (курсор/значение), а `Tab`/`Shift+Tab` переключают фокус дальше.

Навигация не зависит от темы и ориентации экрана.

X11 на плате отдаёт только `1920x1080`, а `xrandr --output default --rotate left`
драйвером не поддерживается. Поэтому поворот реализован на уровне CSS; саму
разрешающую способность/поворот панели нужно задавать на стороне дисплея или
в device tree.

### LightDM, XFCE и переключение режимов

`--gui` устанавливает `lightdm`, `lightdm-gtk-greeter`, `chromium`, XFCE
(`xfce4-session`, `xfce4-panel`, `xfwm4`, `xfdesktop4`, `xfce4-settings`,
`xfce4-terminal`, `thunar`, `xfconf`) и `openbox` как аварийный fallback.
LightDM включён в `graphical.target`, сессия по умолчанию —
`tamagotchi-shell`, гость отключён. Для kiosk-пользователя создаётся
автологин в эту сессию (`91-h4ck3r-autologin.conf`); если автологин отключить,
появится greeter и пароль вводится вручную.

X-сессия `/usr/local/bin/tama-shell-session`:

1. запускает настоящий `xfce4-session` и ждёт появления панели/рабочего стола;
2. запускает `tama-kiosk-browser` — Chromium `--kiosk` поверх XFCE (режим `web`);
3. каждую секунду читает `/run/tamagotchi/session-mode`: значение `desktop`
   закрывает Chromium, `web` — снова запускает его. XFCE не перезапускается,
   поэтому переключение занимает около секунды.

Файлы на плате:

- `/etc/lightdm/lightdm.conf.d/90-h4ck3r.conf` — greeter и `user-session=tamagotchi-shell`;
- `/etc/lightdm/lightdm.conf.d/91-h4ck3r-autologin.conf` — автологин kiosk-пользователя;
- `/usr/share/xsessions/tamagotchi-shell.desktop` — сессия «H4CK3R Shell»;
- `/usr/local/bin/tama-shell-session` — XFCE + веб-оболочка, цикл переключения;
- `/usr/local/bin/tama-kiosk-browser` — Chromium kiosk на `https://localhost:8000/?tab=system&orientation=portrait-ccw`
  (через `--host-resolver-rules=MAP localhost 127.0.0.1`, чтобы не зависеть от DHCP и IPv6).
  Loopback доверяется бэкендом, поэтому на 7" экране не появляется запрос Basic Auth;
  адрес можно переопределить через `TAMA_KIOSK_URL`;
- `/usr/local/bin/tama-kiosk-session` — совместимый запуск без XFCE (openbox fallback);
- `/usr/local/bin/tama-session-switch` — `web|desktop`, пишет mode-файл;
- `/usr/local/bin/tama-session-style` — ставит обои H4CK3R на все мониторы XFCE;
- `/etc/tamagotchi/session.conf` — `KIOSK_USER`, `KIOSK_GROUP`, `KIOSK_DISPLAY`;
- `/etc/tmpfiles.d/tamagotchi-session.conf` — владелец `/run/tamagotchi`;
- `/etc/sudoers.d/tamagotchi-session` — NOPASSWD только для `tama-session-switch`;
- `/home/<user>/.config/xfce4/xfconf/xfce-perchannel-xml/` — тема, панель, xfwm4,
  горячие клавиши, сессия (`xsettings`, `xfwm4`, `xfce4-panel`,
  `xfce4-keyboard-shortcuts`, `xfce4-session`);
- `/home/<user>/.config/xfce4/panel/launcher-2/tamagotchi-console.desktop` и
  `/home/<user>/Desktop/H4CK3R Console.desktop` — возврат в веб-оболочку;
- `/usr/share/themes/H4CK3R-Flipper/` — GTK3-тема и цвета xfwm4;
- `/usr/share/backgrounds/h4ck3r-desktop.png` — обои рабочего стола;
- `/etc/lightdm/lightdm-gtk-greeter.conf.d/90-h4ck3r-greeter.conf` — фон
  `/usr/share/backgrounds/h4ck3r-greeter.png`, моноширинный шрифт, нижняя панель;
- `/usr/share/themes/H4CK3R-Greeter/gtk-3.0/gtk.css` — чёрно-жёлто-циановый
  стиль greeter в духе Cyberpunk 2077.

Старый автозапуск `~/.config/autostart/tamagotchi-kiosk.desktop` удаляется при
обновлении: иначе XFCE запускал бы второй Chromium. Возврат из рабочего стола:
ярлык **H4CK3R Console**, `Super+W`, `Ctrl+Alt+W` или
`sudo tama-session-switch web`.

Масштаб: Chromium запускается с `--force-device-scale-factor=1.25`
(эквивалент 125%), плюс в сайдбаре есть селект «Масштаб» (100/110/125/150%) или
параметр `?zoom=125` для обычного браузера. Обои генерируются локально:

```bash
python3 tools/make_greeter_bg.py   # -> assets/greeter-background.png
```

Проверка: `systemctl is-active lightdm`, `cat /run/tamagotchi/session-mode`,
`pgrep -af 'tama-shell-session|tamagotchi-chromium'`; логи —
`/var/log/lightdm/seat0-greeter.log` и `~/.xsession-errors`. Принудительное
переключение: `sudo tama-session-switch desktop` / `web`.

### Оптимизация ОЗУ

- Теперь поверх XFCE работает полноэкранный Chromium: так реализован настоящий
  рабочий стол. XFCE (`xfce4-panel`, `xfdesktop`, `xfsettingsd`, `xfwm4`)
  потребляет дополнительно ~120–180 МиБ; это осознанный компромисс.
  Если XFCE не установлен, `tama-shell-session` падает обратно к `openbox`
  (~18 МиБ RSS) и веб-оболочка продолжает работать.
- Chromium запускается в режиме `--single-process`: суммарный RSS ~330 МиБ вместо
  ~820 МиБ при обычном multi-process. Дополнительно `--no-zygote`,
  `--disable-breakpad`, `--disable-crash-reporter`, `--renderer-process-limit=1`,
  `--disable-extensions`, `--disable-sync`, `--disable-background-networking`,
  `--disable-component-update`, дисковый кэш 8 МиБ. `--ignore-certificate-errors`
  убирает interstitial самоподписанного сертификата (Basic Auth остаётся).
- Из `web/index.html` удалён внешний Google Fonts: офлайн-плата не загружает
  шрифты, а `@font-face` в single-process давал ошибки и расходовал память.
- Бэкенд запускается как `/usr/bin/python3 -S -u` (без загрузки `site`), стек
  потока уменьшен до 512 КБ (`threading.stack_size` в `server.py`).
- Greeter и Xorg остаются основными потребителями до входа (~110 и ~90 МиБ RSS);
  после входа основную память занимает браузер. Проверено в Xvfb: окно kiosk
  1024x600 в размер экрана, страница дашборда загружается, `free` показывает
  ~400 МиБ использованной памяти вместе с greeter.

### Wireless

Renegade **не имеет встроенного Wi-Fi**. Нужен USB Wi-Fi адаптер.
Сканирование идёт через `iw dev <iface> scan`, подключение — через
`wpa_passphrase` + `wpa_supplicant`, адрес выдаёт systemd-networkd
(создаётся `/etc/systemd/network/99-tamagotchi-wlan.network` для `wlan*`).

Дополнительно в разделе Wireless:
- **Ping** — `ping -c N -W 2 <host>`.
- **Детальный скан** — `nmcli -f BSSID,SSID,CHAN,FREQ,SIGNAL,SECURITY,WPS dev wifi list`;
  если NetworkManager не используется, колонки BSSID/канал/ширина/шифр/WPS
  извлекаются из `iw dev <iface> scan`.
- **Захват handshake** — `airodump-ng` с временным переводом интерфейса в
  monitor mode (пакет `aircrack-ng`). Результат — файлы в `/tmp/tamagotchi-captures`,
  их можно скачать ссылками в интерфейсе и проверить `aircrack-ng <cap>`.
- **Список клиентов AP** — `iw dev wlan0 station dump` (MAC, сигнал, время,
  rx/tx).
- **Мощность сигнала** — `iw dev wlan0 link`, с опцией автообновления раз в 2 с.

### Steganography

Раздел содержит три подвкладки: **Encode**, **Decode** и **Анализ**.
Поддерживаются два формата.

**Compat** — полная совместимость с <https://stylesuxx.github.io/steganography/>:

1. все нечётные значения R/G/B контейнера уменьшается на 1 (нормализация);
2. каждый символ сообщения превращается в UTF-16 code unit и дополняется
   нулями **минимум** до 8 бит (как `charCodeAt().toString(2)` в JS);
3. биты записываются по одному в младшие разряды R, G, B в порядке пикселей;
4. декодирование читает младшие разряды R/G/B и группирует их по 8 бит.

Заголовка длины и пароля нет — это особенность оригинального сайта.
Поэтому при декодировании хвостовые нули (незанятая ёмкость) отбрасываются.

**TAMA v1** — расширенный формат с заголовком:

- произвольный файл (имя сохраняется в контейнере) или текст;
- необязательное zlib-сжатие;
- необязательное шифрование паролем: PBKDF2-HMAC-SHA256 (120 000 итераций,
  случайные salt/nonce) + потоковый шифр на HMAC-SHA256 + HMAC-тег целостности;
- 1–4 бита на канал R/G/B (чем больше, тем выше ёмкость и заметнее шум);
- точная длина полезной нагрузки и автоматическое определение формата
  при декодировании (`auto`), с явным выбором `extended`/`compat`.

Подвкладка **Анализ** показывает размеры PNG, число каналов и оценку ёмкости
для compat и для каждого значения `bpc`. На входе и выходе только PNG
(JPEG теряет младшие биты при сжатии). Интерфейс показывает бинарное и hex-
представление, позволяет скачать готовый PNG или извлечённый файл.

### Network Recon

Раздела работает по Gigabit Ethernet:

- **ARP-скан** — `arp-scan --localnet`; если инструмент недоступен, разбор
  `ip neigh show`.
- **Nmap** — обнаружение хостов (`-sn`) или 100 популярных TCP-портов;
  по умолчанию берётся локальная подсеть из `ip -4 addr`.
- **Мониторинг трафика** — короткий захват `tcpdump`/`tshark` в `.pcap`,
  сводка по протоколам и активным IP выводится в `<pre>`, файл можно скачать.
- **Honeypot** — фоновые слушатели на портах 23/21/80/554 с записью
  времени, IP:порта и первых байт запроса; статус можно обновлять автоматически.

### Атаки по категориям

Вкладки Wireless, Network Recon, USB и Remote Access содержат карточки атак.
Каталог приходит с `POST /api/attacks/list`, параметры проверяются на бэкенде
(MAC, IP/подсеть, канал, интерфейс, порт, путь, URL), а команда собирается
только из whitelist-шаблонов `ATTACKS` в `server.py`. Кнопка **«Команда»**
показывает готовую команду и недостающие инструменты, **«Запустить»** —
выполняет её с таймаутом 5..180 с. Для скриптовых вариантов текст сохраняется
в `/tmp/tamagotchi-attacks/<attack>-<variant>.sh`.

Карточки атак используют тот же размер шрифта, что и остальные элементы
интерфейса (общие стили `h4`, `label`, `.hint`, `pre`), без мелких
специальных переопределений.

| Категория | Атаки |
|-----------|-------|
| Wireless | Evil Twin (`hostapd-wpe` / `wifiphisher` / `fluxion`), Deauth Flood, Handshake Sniffing, PMKID Harvesting, WPS PIN Bruteforce |
| Network Recon | ARP Scan (`arp-scan` / `netdiscover`), Nmap Port Scan, ARP Spoofing, DNS Spoofing |
| USB | BadUSB (HID Injection через configfs), Data Exfiltration (Mass Storage gadget), Autorun Payload (`autorun.inf` / udev) |
| Remote Access | Credential Bruteforce (`hydra` / `crowbar`), Reverse Shell Dropper (`msfvenom`), Web Shell Upload (`curl` / `wget` / Python), Exploit Delivery (`searchsploit` / `curl` / `msfconsole`) |

#### USB OTG / gadget-режим

USB-атаки работают только через нижний USB 2.0 Type-A порт рядом с Ethernet
(контроллер `usb@ff580000`, OTG). Для этого порт переведён из `host` в
`peripheral`: user-overlay `/boot/overlay-user/usb-otg.dtbo` выставляет
`dr_mode = "peripheral"`, а в `/boot/armbianEnv.txt` добавлена строка
`user_overlays=usb-otg`. Модуль `libcomposite` загружается автоматически через
`/etc/modules-load.d/tamagotchi-usb-gadget.conf`. Проверка:

```sh
cat /proc/device-tree/usb@ff580000/dr_mode   # peripheral
ls /sys/class/udc                            # ff580000.usb
```

В device-режиме этот порт нельзя использовать как обычный USB-хост, зато
`BadUSB` создаёт HID-клавиатуру (`/dev/hidg0`), а `Data Exfiltration` —
Mass Storage LUN. Откат: удалить строку `user_overlays=usb-otg` из
`/boot/armbianEnv.txt` (резервные копии `*.bak-*` лежат рядом) и перезагрузить
плату.

Большинство инструментов не входят в базовый образ Armbian — ставьте их на
плату отдельно (`apt-get install ...`). Внедрение идёт по шаблонам, свободный
shell из браузера по-прежнему недоступен.

### Files

Базовый менеджер для `/root` (`~`), `/home`, `/opt/tamagotchi`, `/tmp`, `/mnt`,
`/media`: список каталога, загрузка через multipart, скачивание, удаление и
запуск `.sh` через `bash` только с подтверждением. Имена файлов очищаются,
пути вне разрешённых каталогов отклоняются.

### Encodings

- Base16/32/64/58/85, ROT13, Atbash, Vigenère — на чистом Python.
- AES-256-CBC, DES-CBC, 3DES-CBC и Blowfish-CBC — через `openssl enc`
  (PBKDF2 + salt), шифротекст в base64.
- GOST 28147-89 / Magma — реализация на чистом Python: CBC, PKCS#7,
  варианты S-боксов `magma` и `cryptopro`, ключ 32 байта hex и IV 8 байт hex.
  Проверено на тестовом векторе RFC 8891.

### Logs & Audit

`dmesg -T` (последние 100 строк), `journalctl -n 50`, `last -n 10`, `lastb`,
`who`, `w`. Любой лог (или все сразу) можно скачать как `.txt`.

### System

Дашборд в вкладке **System** (открывается также по `https://<плата>:8000/?tab=system`)
показывает hostname/OС/ядро, uptime, загрузку CPU и load average, память и swap,
температуру по thermal-zone, использование дисков, сетевые интерфейсы с IP/MAC
и счётчиками RX/TX, число запущенных сервисов, онлайн-пользователей и топ процессов.
Данные приходят с `GET /api/system/metrics` в поле `system` ответа; если ответ
пустой или не JSON, интерфейс автоматически повторяет запрос через
`POST /api/system/metrics`. Автообновление — раз в 5 секунд.

### Terminal

В отдельной вкладке **Terminal** находится быстрая консоль самого одноплатника.
Выполняются **только команды из whitelist** (`CONSOLE_COMMANDS` в `server.py`) —
произвольный ввод не выполняется.

## Логин на плату

На свежей Armbian пользователь `root`, пароль по умолчанию `1234`.
Попытка заменить пароль на `12345678` в консоли не удалась, поэтому
действующий пароль остался `1234`. Рекомендуется задать новый сложный
пароль через `passwd root` (вводить с **английской раскладкой**).

## Тесты

На рабочей машине (нужен только Python 3):

```bash
python -m unittest discover -s tests -v
```
