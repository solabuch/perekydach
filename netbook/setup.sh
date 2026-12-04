#!/bin/bash
# Встановлення/оновлення Перекидача на нетбуці, без sudo: venv, обгортка, автозапуск в i3, перезапуск.
# Запускає deploy-netbook.ps1 з ноута після розпакування коду в ~/.local/share/perekydach/app.
set -euo pipefail
base=$HOME/.local/share/perekydach
venv=$base/venv

# venv поверх системних пакетів (Pillow, python-xlib з apt); з PyPI – лише pystray
if [ ! -x "$venv/bin/python" ]; then
	python3 -m venv --system-site-packages "$venv"
fi
"$venv/bin/python" -c 'import pystray' 2>/dev/null ||
	"$venv/bin/pip" install -q --disable-pip-version-check 'pystray>=0.19'

mkdir -p "$HOME/.local/bin"
cat >"$HOME/.local/bin/perekydach" <<EOF
#!/bin/sh
# Перекидач: текст і фото ноут ⇄ нетбук (код – $base/app)
cd "$base/app" && exec "$venv/bin/python" -m perekydach "\$@"
EOF
chmod +x "$HOME/.local/bin/perekydach"

# автозапуск у сесії i3
cfg=$HOME/.config/i3/config
line='exec --no-startup-id ~/.local/bin/perekydach'
if ! grep -qxF "$line" "$cfg"; then
	printf '\n# Перекидач (текст і фото ноут ⇄ нетбук)\n%s\n' "$line" >>"$cfg"
	echo "i3: додано автозапуск"
fi

# перезапуск: старий процес геть, новий – через i3, щоб мав DISPLAY і D-Bus сесії
pkill -u "$USER" -f -- '-m perekydach' || true
sleep 1
rm -f "/run/user/$(id -u)/perekydach/http.sock" # після SIGTERM лишається – інакше перевірка нижче збреше
sock=$(ls -t "/run/user/$(id -u)/i3/"ipc-socket.* 2>/dev/null | head -1 || true)
if [ -z "$sock" ]; then
	echo "i3 не запущений – Перекидач стартує з наступним входом"
	exit 0
fi
i3-msg -s "$sock" -q exec ~/.local/bin/perekydach
for _ in 1 2 3 4 5 6 7 8 9 10; do
	sleep 1
	if [ -S "/run/user/$(id -u)/perekydach/http.sock" ]; then
		echo "Перекидач працює"
		exit 0
	fi
done
echo "Перекидач не стартував – лог: /run/user/$(id -u)/perekydach/perekydach.log" >&2
exit 1
