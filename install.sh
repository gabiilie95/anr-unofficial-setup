#!/bin/sh
# Installs ANR Unofficial Setup for the current user (no root needed):
#   sh install.sh
# or, without cloning:
#   curl -fsSL https://raw.githubusercontent.com/gabiilie95/anr-unofficial-setup/main/install.sh | sh
set -eu
REPO_RAW="https://raw.githubusercontent.com/gabiilie95/anr-unofficial-setup/main"
APP_ID="io.github.gabiilie95.anrsetup"
bin="${XDG_BIN_HOME:-$HOME/.local/bin}"
apps="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
mkdir -p "$bin" "$apps"

here=$(cd "$(dirname "$0")" 2>/dev/null && pwd || echo "")
if [ -n "$here" ] && [ -f "$here/anr_setup.py" ]; then
    cp "$here/anr_setup.py" "$bin/anr-setup"
else
    curl -fsSL "$REPO_RAW/anr_setup.py" -o "$bin/anr-setup"
fi
chmod +x "$bin/anr-setup"

cat > "$apps/$APP_ID.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=ANR Setup (Unofficial)
Comment=Install Apex Neural Rendering frame generation into your Proton games
Exec=python3 "$bin/anr-setup"
Icon=applications-games
Terminal=false
Categories=Game;Utility;
EOF
if command -v update-desktop-database >/dev/null 2>&1; then update-desktop-database "$apps" 2>/dev/null || true; fi

if ! python3 -c 'import gi; gi.require_version("Gtk","4.0"); gi.require_version("Adw","1"); from gi.repository import Gtk, Adw' 2>/dev/null; then
    echo "Installed, but GTK4/libadwaita for Python is missing. Install it with one of:"
    echo "  Ubuntu/Debian: sudo apt install python3-gi gir1.2-gtk-4.0 gir1.2-adw-1"
    echo "  Fedora:        sudo dnf install python3-gobject gtk4 libadwaita"
    echo "  Arch/SteamOS:  sudo pacman -S python-gobject gtk4 libadwaita"
    exit 0
fi
echo "Installed. Open \"ANR Setup (Unofficial)\" from your app menu, or run: $bin/anr-setup"
