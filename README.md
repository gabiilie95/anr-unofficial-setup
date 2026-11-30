# ANR Setup (Unofficial)

[![CI](https://github.com/gabiilie95/anr-unofficial-setup/actions/workflows/ci.yml/badge.svg)](https://github.com/gabiilie95/anr-unofficial-setup/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/gabiilie95/anr-unofficial-setup?include_prereleases)](https://github.com/gabiilie95/anr-unofficial-setup/releases)

A small Linux GUI that installs [Apex Neural Rendering (ANR)](https://apexcompute.com/neural-rendering) frame generation into your Steam (Proton) games in one click, and sets the Steam launch options for you.

> **Unofficial.** This project is not affiliated with or endorsed by Apex Compute. It downloads ANR from the [official ANR releases](https://github.com/apex-compute/ANR/releases) and runs Apex's own install scripts. ANR itself is beta software; report ANR bugs to Apex, and bugs in this installer here.

![ANR Setup](screenshot.png)

## What it does

- **Finds your Steam games** in every Steam library and works out each game's `.exe` folder (for example `bin64` or `Binaries/Win64`). Native Linux games are greyed out because ANR needs Proton.
- **Downloads the latest ANR FG release** and checks it against the release's `SHA256SUMS.txt`. It tells you when a newer beta is out.
- **Installs, updates or removes ANR with one button.** It runs the official `install.sh` and `uninstall.sh`, which back up and restore the game's original files. Games that already have their own OptiScaler get the add-on package instead.
- **Sets the Steam launch option** (`WINEDLLOVERRIDES="dxgi=n,b" %command%`, or `winmm` for Vulkan games). It adds the override to the launch options you already have, for each Steam account on the PC, and puts each account's options back exactly when you remove ANR. If you edit them in between, only the override is taken out, and an override you had before ANR is left in place. Steam has to be closed for this, and the app offers to close it. `localconfig.vdf` is backed up before every change. You can turn this off and paste the line yourself instead: the copied line includes your existing options.
- **Warns about multiplayer games and anti-cheat, and confirms twice.** The app looks up each game's Steam store categories (Multi-player, Online Co-op, PvP, MMO and so on), caches them for 30 days, and checks the game folder for anti-cheat (EasyAntiCheat, BattlEye and others). Any game with multiplayer or anti-cheat, or whose multiplayer status can't be checked, is flagged in the list. Installing into one takes two confirmations: a warning about the ban risk, then a second dialog whose Install button stays disabled until you tick "I accept the ban risk". Only use ANR offline or in single-player, and remove it before playing online.
- **Supports non-Steam games** (Heroic, Lutris and others) through the folder button. You add the launch option in that launcher yourself.
- **Updates itself.** On start it checks this repository's releases. When a newer one is out, a banner offers to update: the app downloads the release's `anr_setup.py`, checks it against the release's `SHA256SUMS.txt`, replaces itself and restarts. Run from a git checkout, it links to the release instead (use `git pull`). The updater arrived in 0.3.0, so from 0.2.0 or earlier, update once by running the installer again.

## Install

```sh
curl -fsSL https://raw.githubusercontent.com/gabiilie95/anr-unofficial-setup/main/install.sh | sh
```

Or download the archive from [Releases](https://github.com/gabiilie95/anr-unofficial-setup/releases) (checksums are in `SHA256SUMS.txt`), extract it, and run `sh install.sh`. You can also clone the repo and run it from there. Either way it installs for your user only, needs no root, and adds **ANR Setup (Unofficial)** to your app menu.

It needs Python 3.10+ with GTK 4 and libadwaita 1.5+:

| Distro | Command |
|---|---|
| Ubuntu / Debian | `sudo apt install python3-gi gir1.2-gtk-4.0 gir1.2-adw-1` |
| Fedora | `sudo dnf install python3-gobject gtk4 libadwaita` |
| Arch / SteamOS | `sudo pacman -S python-gobject gtk4 libadwaita` |

To uninstall, first remove ANR from your games in the app, then run `sh uninstall.sh`.

## Usage

1. Open the app and click **Download** to get the ANR package.
2. Click **Install** next to a game. If you left automatic launch options on, let the app close Steam when it asks.
3. Start the game and turn on frame generation in its graphics settings. If there's a choice, pick the NVIDIA (DLSS) option.

ANR only helps games that **already have a frame generation option** (DLSS-FG, FSR-FG or XeFG).

## Requirements (from Apex)

- **GPU:** NVIDIA RTX 20 series or newer, or GTX 16 series; AMD RX 5000 series or newer, or Steam Deck; Intel Arc A or B series.
- **System:** Linux or SteamOS with Proton.

## Where files go

| What | Where |
|---|---|
| App | `~/.local/bin/anr-setup` |
| Downloaded ANR package, Steam category cache | `~/.cache/anr-setup/` |
| Remembered launch options and added folders | `~/.config/anr-setup/` |
| Steam config backups (the first and the 5 latest) | `<Steam>/userdata/<id>/config/localconfig.vdf.anr-backup-*` |

## Development

```sh
python3 -m unittest discover -s tests -v   # tests (need python3-gi installed)
python3 anr_setup.py                       # run from the checkout
```

CI (`.github/workflows/ci.yml`) runs ruff, shellcheck, the unit tests and an installer smoke test on every push and pull request. To publish a release, bump `VERSION` in `anr_setup.py`, commit, and push a matching tag:

```sh
git tag v0.2.0 && git push origin v0.2.0
```

`release.yml` then runs CI again, builds `anr-unofficial-setup-<tag>.tar.gz` with `SHA256SUMS.txt`, and publishes the GitHub release with auto-generated notes. `0.x` versions are marked as pre-releases.

## License

MIT for this installer (see [LICENSE](LICENSE)). ANR is distributed by Apex Compute under its own terms. OptiScaler, which the ANR packages include, is GPL-3.0. Neither is included in this repository.
