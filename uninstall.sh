#!/bin/sh
# Removes ANR Unofficial Setup (the app only). Remove ANR from your games in the app first;
# this does not touch game folders or Steam settings.
set -eu
bin="${XDG_BIN_HOME:-$HOME/.local/bin}"
apps="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
rm -f "$bin/anr-setup" "$apps/io.github.gabiilie95.anrsetup.desktop"
rm -rf "${XDG_CACHE_HOME:-$HOME/.cache}/anr-setup"
echo "Removed the app and its download cache."
echo "Settings (remembered launch options, added folders) are kept in ${XDG_CONFIG_HOME:-$HOME/.config}/anr-setup; delete it if you no longer need it."
