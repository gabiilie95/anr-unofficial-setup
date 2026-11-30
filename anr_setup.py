#!/usr/bin/env python3
"""ANR Unofficial Setup: one-click installer for Apex Neural Rendering FG in Steam/Proton games.

Not affiliated with or endorsed by Apex Compute. https://github.com/gabiilie95/anr-unofficial-setup

It downloads the official ANR release from GitHub, checks it against the release's
SHA256SUMS, and runs Apex's own install.sh / uninstall.sh on the game folder.
It can also set the game's Steam launch options (Steam must be closed for that;
localconfig.vdf is backed up first).
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

APP_ID = "io.github.gabiilie95.anrsetup"
VERSION = "0.3.0"
REPO = "apex-compute/ANR"
SELF_REPO = "gabiilie95/anr-unofficial-setup"
SCRIPT = Path(__file__).resolve()
CACHE = Path(GLib.get_user_cache_dir()) / "anr-setup"
CONFIG = Path(GLib.get_user_config_dir()) / "anr-setup"
STEAM_ROOTS = [Path.home() / ".local/share/Steam", Path.home() / ".steam/steam",
               Path.home() / ".var/app/com.valvesoftware.Steam/.local/share/Steam"]
SKIP_APPS = re.compile(r"Steam Linux Runtime|Proton|Steamworks Common|Redistributables", re.I)
SKIP_EXE = re.compile(r"redist|setup|install|unins|crash|report|launcher|helper|dotnet|directx|"
                      r"vc_?redist|easyanticheat|battleye|(?<![a-z])eac(?![a-z])|ue4prereq|uePrereq|social-club|"
                      r"cefprocess", re.I)
ANTICHEAT = re.compile(r"^(EasyAntiCheat|BattlEye|EAAntiCheat|BEService.*|PunkBuster|nProtect|XignCode.*)$", re.I)
ADDON_RECORDS = ("custom/Apex Neural Rendering FG/nr_fg_install.json", "custom/nrfg/nr_fg_install.json")
KEEP_BACKUPS = 5
UA = {"User-Agent": f"anr-unofficial-setup/{VERSION}"}


def read_json(path):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def write_json(path, data, indent=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(json.dumps(data, indent=indent))
    os.replace(tmp, path)


# ---------------------------------------------------------------- VDF (Valve KeyValues text) ---
def vdf_parse(text):
    """Parse into nested lists of [key, value|list]; strings stay in their escaped form."""
    pos, n = 0, len(text)

    def token():
        nonlocal pos
        while pos < n:
            c = text[pos]
            if c.isspace():
                pos += 1
            elif text.startswith("//", pos):
                raise ValueError("comments are not supported")
            else:
                break
        if pos >= n:
            return None
        c = text[pos]
        if c in "{}":
            pos += 1
            return c
        if c != '"':
            raise ValueError(f"unexpected {c!r} at {pos}")
        pos += 1
        start = pos
        while pos < n and text[pos] != '"':
            pos += 2 if text[pos] == "\\" else 1
        s = text[start:pos]
        pos += 1
        return ("str", s)

    def block():
        items = []
        while True:
            t = token()
            if t is None or t == "}":
                return items, t
            if not isinstance(t, tuple):
                raise ValueError("expected a key")
            v = token()
            if v == "{":
                sub, end = block()
                if end != "}":
                    raise ValueError("unclosed block")
                items.append([t[1], sub])
            elif isinstance(v, tuple):
                items.append([t[1], v[1]])
            else:
                raise ValueError("expected a value")

    items, end = block()
    if end is not None:
        raise ValueError("stray }")
    return items


def vdf_dump(items, depth=0):
    out, ind = [], "\t" * depth
    for k, v in items:
        if isinstance(v, list):
            out.append(f'{ind}"{k}"\n{ind}{{\n{vdf_dump(v, depth + 1)}{ind}}}\n')
        else:
            out.append(f'{ind}"{k}"\t\t"{v}"\n')
    return "".join(out)


def vdf_get(items, key, create=False):
    for kv in items:
        if kv[0].lower() == key.lower():
            return kv
    if create:
        kv = [key, []]
        items.append(kv)
        return kv
    return None


def vdf_unescape(s):
    return re.sub(r"\\(.)", lambda m: {"n": "\n", "t": "\t"}.get(m.group(1), m.group(1)), s)


def vdf_escape(s):
    return s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("\t", "\\t")


# ------------------------------------------------------------------- launch-option merging ---
WDO = re.compile(r'''WINEDLLOVERRIDES=(?:"([^"]*)"|'([^']*)'|(\S*))''')


def _wdo_parts(m):
    return [p for p in next(g for g in m.groups() if g is not None).split(";") if p]


def add_override(opts, dll):
    name = dll.removesuffix(".dll")
    entry = f"{name}=n,b"
    m = WDO.search(opts)
    if m:
        parts = _wdo_parts(m)
        if any(p.split("=")[0] == name for p in parts):
            return opts
        parts.append(entry)
        return opts[:m.start()] + f'WINEDLLOVERRIDES="{";".join(parts)}"' + opts[m.end():]
    if "%command%" in opts:
        return f'WINEDLLOVERRIDES="{entry}" {opts.strip()}'
    if opts.strip():
        return f'WINEDLLOVERRIDES="{entry}" %command% {opts.strip()}'
    return f'WINEDLLOVERRIDES="{entry}" %command%'


def remove_override(opts, dll):
    """opts without dll's override, the rest left as it is."""
    entry = f'{dll.removesuffix(".dll")}=n,b'
    m = WDO.search(opts)
    parts = _wdo_parts(m) if m else []
    if entry not in parts:
        return opts
    parts = [p for p in parts if p != entry]
    if parts:
        return opts[:m.start()] + f'WINEDLLOVERRIDES="{";".join(parts)}"' + opts[m.end():]
    before, after = opts[:m.start()].rstrip(), opts[m.end():].lstrip()
    out = f"{before} {after}" if before and after else before + after
    return "" if out == "%command%" else out


# ------------------------------------------------------------------------------ Steam ---
def steam_root():
    for r in STEAM_ROOTS:
        if (r / "steamapps").is_dir():
            return r.resolve()
    return None


def steam_running():
    return subprocess.run(["pgrep", "-x", "steam"], capture_output=True).returncode == 0


def steam_libraries(root):
    libs = [root]
    f = root / "steamapps/libraryfolders.vdf"
    try:
        for m in re.finditer(r'"path"\s+"([^"]+)"', f.read_text(errors="replace")):
            p = Path(vdf_unescape(m.group(1)))
            if p.resolve() != root and (p / "steamapps").is_dir():
                libs.append(p)
    except OSError:
        pass
    return libs


def find_exe_dir(game_dir):
    """The folder of the game's main .exe: prefer UE *-Shipping.exe, else the largest .exe."""
    best, best_key, root = None, None, len(str(game_dir))
    for dirpath, dirnames, files in os.walk(game_dir):
        rel = dirpath[root:]
        if SKIP_EXE.search(rel):
            dirnames[:] = []
            continue
        if rel.count(os.sep) >= 5:
            dirnames[:] = []
        for f in files:
            if not f.lower().endswith(".exe") or SKIP_EXE.search(f):
                continue
            p = Path(dirpath) / f
            try:
                size = p.stat().st_size
            except OSError:
                continue
            key = ("-shipping" in f.lower(), size)
            if best_key is None or key > best_key:
                best, best_key = p, key
    return best.parent if best else None


def has_anticheat(game_dir):
    for dirpath, dirnames, files in os.walk(game_dir):
        if dirpath[len(str(game_dir)):].count(os.sep) >= 3:
            dirnames[:] = []
        for name in dirnames + files:
            if ANTICHEAT.match(Path(name).stem if name.lower().endswith((".exe", ".dll", ".sys")) else name):
                return True
    return False


def steam_games():
    root = steam_root()
    if not root:
        return []
    games, seen = [], set()
    for lib in steam_libraries(root):
        for acf in sorted((lib / "steamapps").glob("appmanifest_*.acf")):
            try:
                txt = acf.read_text(errors="replace")
            except OSError:
                continue
            g = {k: (re.search(rf'"{k}"\s+"([^"]*)"', txt) or [None, ""])[1] for k in ("appid", "name", "installdir")}
            if not g["installdir"] or SKIP_APPS.search(g["name"]):
                continue
            d = lib / "steamapps/common" / vdf_unescape(g["installdir"])
            if not d.is_dir() or d in seen:
                continue
            seen.add(d)
            games.append({"appid": g["appid"], "name": vdf_unescape(g["name"]), "dir": d})
    return sorted(games, key=lambda g: g["name"].lower())


def localconfig_files():
    """Every Steam user's localconfig.vdf, the one Steam wrote last (its most recent user) first."""
    root = steam_root()
    files = root.glob("userdata/*/config/localconfig.vdf") if root else []
    return sorted(files, key=lambda f: f.stat().st_mtime, reverse=True)


def _app_node(items, appid, create=False):
    """The apps/<appid> block of a parsed localconfig.vdf, or None if it has none."""
    node = items
    for k in ("UserLocalConfigStore", "Software", "Valve", "Steam", "apps", appid):
        kv = vdf_get(node, k, create)
        if kv is None:
            return None
        if not isinstance(kv[1], list):
            raise ValueError(f"unexpected structure at {k}")
        node = kv[1]
    return node


def planned_launch_options(appid, fn):
    """[(Steam user id, current options, fn(user id, current options))] for appid, most recent user first.
    Unreadable localconfig.vdf files are left out."""
    plan = []
    for f in localconfig_files():
        try:
            node = _app_node(vdf_parse(f.read_text(encoding="utf-8")), appid)
        except (OSError, ValueError):
            continue
        lo = vdf_get(node, "LaunchOptions") if node is not None else None
        old = vdf_unescape(lo[1]) if lo else ""
        plan.append((f.parent.parent.name, old, fn(f.parent.parent.name, old)))
    return plan


def edit_launch_options(appid, fn):
    """Apply fn(Steam user id, old options) -> new options to appid in every Steam user's localconfig.vdf.
    Nothing is written unless every file can be edited. Returns the most recent user's new options."""
    edits, results = [], []
    for f in localconfig_files():
        text = f.read_text(encoding="utf-8")
        try:
            items = vdf_parse(text)
            if vdf_dump(items) != text:
                raise ValueError("uses VDF formatting this app can't round-trip safely")
            node = _app_node(items, appid, create=True)
        except ValueError as e:
            raise RuntimeError(f"{f}: {e}; set the launch options by hand") from None
        lo = vdf_get(node, "LaunchOptions")
        old = vdf_unescape(lo[1]) if lo else ""
        new = fn(f.parent.parent.name, old)
        results.append(new)
        if new == old:
            continue
        if lo and not new:
            node.remove(lo)
        elif lo:
            lo[1] = vdf_escape(new)
        else:
            node.append(["LaunchOptions", vdf_escape(new)])
        edits.append((f, items))
    for f, items in reversed(edits):  # most recent user last, so its file stays the newest
        backup = f.with_name(f"{f.name}.anr-backup-{time.strftime('%Y%m%d-%H%M%S')}")
        if not backup.exists():
            shutil.copy2(f, backup)
        # keep the first backup, from before ANR Setup changed anything, and the latest few
        for stale in sorted(f.parent.glob(f"{f.name}.anr-backup-*"))[1:-KEEP_BACKUPS]:
            stale.unlink(missing_ok=True)
        tmp = f.with_name(f"{f.name}.anr-tmp")
        tmp.write_text(vdf_dump(items), encoding="utf-8")
        os.replace(tmp, f)
    return results[0] if results else None


def saved_launch_options():
    """{appid: {Steam user id: {"original": options before ANR, "set": options with ANR's override}}}."""
    saved = read_json(CONFIG / "launch-options.json")
    # 0.2.0 and earlier kept one record per game for all Steam users
    return {appid: {"*": rec} if "set" in rec else rec for appid, rec in saved.items()}


def restored_options(recs, user, old, proxy):
    """old without ANR's override: exactly what the user had before, if old is still what ANR Setup set."""
    rec = recs.get(user) or recs.get("*")
    return rec["original"] if rec and old == rec["set"] else remove_override(old, proxy)


def set_anr_launch_options(appid, proxy):
    """Add the override to each Steam user's options, remembering them so removal restores them exactly.
    An override the user already had is remembered as theirs and kept on removal."""
    saved = saved_launch_options()
    recs = saved.setdefault(appid, {})

    def fn(user, old):
        new = add_override(old, proxy)
        if new != old or not (recs.get(user) or recs.get("*")):
            recs[user] = {"original": old, "set": new}
        return new
    new = edit_launch_options(appid, fn)
    write_json(CONFIG / "launch-options.json", saved, indent=1)
    return new


def clear_anr_launch_options(appid, proxy):
    saved = saved_launch_options()
    recs = saved.pop(appid, {})
    new = edit_launch_options(appid, lambda user, old: restored_options(recs, user, old, proxy))
    write_json(CONFIG / "launch-options.json", saved, indent=1)
    return new


# ------------------------------------------------------------- multiplayer detection ---
# Steam store category ids that mean a game can be played with/against others.
MULTIPLAYER_CATEGORIES = {1: "Multi-player", 9: "Co-op", 20: "MMO", 27: "Cross-Platform Multiplayer",
                          36: "Online PvP", 38: "Online Co-op", 47: "LAN PvP", 48: "LAN Co-op", 49: "PvP"}
APPINFO_TTL = 30 * 24 * 3600
_appinfo_lock = threading.Lock()


def store_categories(appid):
    """The Steam store's category ids for an app, or None if the store can't say."""
    url = f"https://store.steampowered.com/api/appdetails?appids={appid}&filters=categories"
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=15) as r:
            d = json.load(r)
    except (OSError, ValueError):
        return None
    d = d.get(str(appid)) if isinstance(d, dict) else None
    if not isinstance(d, dict) or not d.get("success"):
        return None
    return [c["id"] for c in (d.get("data") or {}).get("categories", [])]


def multiplayer_modes(appids, fetch=True):
    """{appid: its multiplayer category names ([] if single-player only), or None if unknown}."""
    f = CACHE / "appinfo.json"
    cache, now = read_json(f), time.time()
    cats = {}
    for a in appids:
        hit = cache.get(str(a))
        if hit and now - hit["t"] < APPINFO_TTL:
            cats[a] = hit["cats"]
    todo = list(dict.fromkeys(a for a in appids if a not in cats)) if fetch else []
    if todo:
        with ThreadPoolExecutor(4) as pool:
            fetched = {a: c for a, c in zip(todo, pool.map(store_categories, todo)) if c is not None}
        if fetched:
            with _appinfo_lock:
                cache = read_json(f)
                cache.update({str(a): {"cats": c, "t": now} for a, c in fetched.items()})
                write_json(f, cache)
            cats.update(fetched)
    return {a: [MULTIPLAYER_CATEGORIES[c] for c in cats[a] if c in MULTIPLAYER_CATEGORIES] if a in cats else None
            for a in appids}


# ---------------------------------------------------------------------- ANR packages ---
def latest_release():
    req = urllib.request.Request(f"https://api.github.com/repos/{REPO}/releases?per_page=10", headers=UA)
    with urllib.request.urlopen(req, timeout=20) as r:
        releases = json.load(r)
    for rel in releases:
        names = {a["name"]: a["browser_download_url"] for a in rel["assets"]}
        if any(n.endswith("-full.zip") for n in names) and "SHA256SUMS.txt" in names:
            return rel["tag_name"], names
    raise RuntimeError("no ANR FG release with a full package found")


def cached_tag():
    tags = sorted((p for p in CACHE.glob("*") if (p / "full/install.sh").exists()),
                  key=lambda p: p.stat().st_mtime, reverse=True)
    return tags[0].name if tags else None


def download_release(tag, assets, log):
    dest = CACHE / tag
    tmp = CACHE / f".{tag}.part"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    sums = sha256sums(assets["SHA256SUMS.txt"])
    for kind in ("full", "addon"):
        name = next(n for n in assets if n.endswith(f"-{kind}.zip"))
        log(f"Downloading {name}…")
        z = tmp / name
        h = hashlib.sha256()
        req = urllib.request.Request(assets[name], headers=UA)
        with urllib.request.urlopen(req, timeout=60) as r, open(z, "wb") as out:
            while chunk := r.read(1 << 16):
                h.update(chunk)
                out.write(chunk)
        if sums.get(name) != h.hexdigest():
            raise RuntimeError(f"{name}: SHA256 does not match the release's SHA256SUMS.txt")
        log(f"  SHA256 OK ({h.hexdigest()[:16]}…)")
        with zipfile.ZipFile(z) as zf:
            for m in zf.namelist():
                if m.startswith("/") or ".." in Path(m).parts:
                    raise RuntimeError(f"unsafe path in {name}: {m}")
            zf.extractall(tmp / kind)
        z.unlink()
    shutil.rmtree(dest, ignore_errors=True)
    tmp.rename(dest)
    for old in CACHE.iterdir():
        if old.is_dir() and old.name != tag and not old.name.startswith("."):
            shutil.rmtree(old, ignore_errors=True)
    return dest


def sha256sums(url):
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=20) as r:
        return dict(reversed(line.split()) for line in r.read().decode().splitlines() if line.strip())


# ------------------------------------------------------------------ ANR Setup updates ---
def version_key(v):
    return tuple(int(n) for n in re.findall(r"\d+", v))


def app_update():
    """The newest ANR Setup release newer than this one, as {"version", "url", "assets"}, or None."""
    req = urllib.request.Request(f"https://api.github.com/repos/{SELF_REPO}/releases?per_page=10", headers=UA)
    with urllib.request.urlopen(req, timeout=20) as r:
        releases = json.load(r)
    best = None
    for rel in releases:
        assets = {a["name"]: a["browser_download_url"] for a in rel["assets"]}
        v = rel["tag_name"].removeprefix("v")
        if (not rel.get("draft") and {"anr_setup.py", "SHA256SUMS.txt"} <= assets.keys()
                and version_key(v) > version_key(best["version"] if best else VERSION)):
            best = {"version": v, "url": rel["html_url"], "assets": assets}
    return best


def can_update_self():
    """Whether ANR Setup may replace its own file: not when it runs from a git checkout or a read-only folder."""
    return not (SCRIPT.parent / ".git").exists() and os.access(SCRIPT.parent, os.W_OK)


def install_app_update(assets):
    """Replace this script with the release's anr_setup.py, checked against the release's SHA256SUMS.txt."""
    sums = sha256sums(assets["SHA256SUMS.txt"])
    with urllib.request.urlopen(urllib.request.Request(assets["anr_setup.py"], headers=UA), timeout=60) as r:
        data = r.read()
    if hashlib.sha256(data).hexdigest() != sums.get("anr_setup.py"):
        raise RuntimeError("anr_setup.py: SHA256 does not match the release's SHA256SUMS.txt; nothing changed")
    tmp = SCRIPT.with_name(f".{SCRIPT.name}.update")
    tmp.write_bytes(data)
    tmp.chmod(SCRIPT.stat().st_mode)
    os.replace(tmp, SCRIPT)


# ---------------------------------------------------------------------- game status ---
def game_state(exe_dir):
    """('full', proxy) | ('addon', None) | ('own-optiscaler', None) | ('none', None)."""
    rec = exe_dir / "OptiScaler/nr_fg_install.json"
    if rec.exists():
        m = re.search(r'"proxy":\s*"([^"]+)"', rec.read_text(errors="replace"))
        return "full", (m.group(1) if m else "dxgi.dll")
    # where Apex's add-on uninstall.sh looks for it: up to 4 levels below the folder
    if any((exe_dir / r).exists() or any(exe_dir.glob(f"*/{r}")) for r in ADDON_RECORDS):
        return "addon", None
    if (exe_dir / "OptiScaler.ini").exists():
        return "own-optiscaler", None
    return "none", None


def run_script(script, folder, log):
    p = subprocess.run(["sh", str(script), str(folder)], capture_output=True, text=True,
                       stdin=subprocess.DEVNULL, cwd=str(script.parent))
    for line in (p.stdout + p.stderr).strip().splitlines():
        log("  " + line)
    if p.returncode != 0:
        raise RuntimeError(f"{script.name} failed (exit {p.returncode})")
    return p.stdout


# ----------------------------------------------------------------------------- GUI ---
class Window(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="ANR Setup", default_width=760, default_height=720)
        tag = cached_tag()
        self.pkg = CACHE / tag if tag else None
        self.latest = None
        self.busy = False
        self.extra = [Path(p) for p in read_json(CONFIG / "folders.json")]
        self.mp = {}  # appid -> multiplayer modes list, or None if unknown
        self.mp_tried = set()
        self.scans = {}  # game folder -> (folder of its .exe or None, has anti-cheat)
        self.scanning = False

        view = Adw.ToolbarView()
        header = Adw.HeaderBar(title_widget=Adw.WindowTitle(title="ANR Setup", subtitle="Unofficial"))
        refresh = Gtk.Button(icon_name="view-refresh-symbolic", tooltip_text="Rescan games")
        refresh.connect("clicked", lambda *_: self.refresh(rescan=True))
        add = Gtk.Button(icon_name="folder-new-symbolic", tooltip_text="Add a game folder (non-Steam)")
        add.connect("clicked", self.on_add_folder)
        header.pack_start(refresh)
        header.pack_start(add)
        view.add_top_bar(header)
        self.update = None  # the newer ANR Setup release, once found
        self.banner = Adw.Banner()
        self.banner.connect("button-clicked", self.on_app_update)
        view.add_top_bar(self.banner)

        self.toasts = Adw.ToastOverlay()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.page = Adw.PreferencesPage()
        scroller_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, vexpand=True)
        scroller_box.append(self.page)
        box.append(scroller_box)

        self.log_view = Gtk.TextView(editable=False, monospace=True, wrap_mode=Gtk.WrapMode.WORD_CHAR,
                                     top_margin=6, bottom_margin=6, left_margin=10, right_margin=10)
        log_scroll = Gtk.ScrolledWindow(min_content_height=140, child=self.log_view)
        exp = Gtk.Expander(label="Log", expanded=True, child=log_scroll, margin_start=12, margin_end=12,
                           margin_bottom=8)
        box.append(exp)
        self.toasts.set_child(box)
        view.set_content(self.toasts)
        self.set_content(view)

        self.pkg_group = Adw.PreferencesGroup(title="ANR package")
        self.pkg_row = Adw.ActionRow(title="Checking…")
        self.pkg_btn = Gtk.Button(label="Download", valign=Gtk.Align.CENTER, css_classes=["suggested-action"])
        self.pkg_btn.connect("clicked", self.on_download)
        self.pkg_row.add_suffix(self.pkg_btn)
        self.pkg_group.add(self.pkg_row)
        self.auto_launch = Adw.SwitchRow(title="Set Steam launch options automatically",
                                         subtitle="Needs Steam closed; ANR Setup offers to close it. "
                                                  "localconfig.vdf is backed up first.", active=True)
        self.pkg_group.add(self.auto_launch)
        self.page.add(self.pkg_group)

        self.games_group = None
        self.update_pkg_row()
        self.refresh()
        threading.Thread(target=self.check_latest, daemon=True).start()

    # -- helpers
    def log(self, msg):
        def do():
            buf = self.log_view.get_buffer()
            buf.insert(buf.get_end_iter(), msg + "\n")
            self.log_view.scroll_to_iter(buf.get_end_iter(), 0, False, 0, 0)
        GLib.idle_add(do)

    def toast(self, msg):
        GLib.idle_add(lambda: self.toasts.add_toast(Adw.Toast(title=msg, timeout=4)))

    def bg(self, fn, *args, done=None):
        def run():
            try:
                fn(*args)
            except Exception as e:  # noqa: BLE001
                self.log(f"Error: {e}")
                self.toast(str(e))
            finally:
                GLib.idle_add(self.set_busy, False)
                if done:
                    GLib.idle_add(done)
        self.set_busy(True)
        threading.Thread(target=run, daemon=True).start()

    def set_busy(self, busy):
        self.busy = busy
        self.pkg_btn.set_sensitive(not busy)
        self.banner.set_sensitive(not busy)
        if self.games_group:
            self.games_group.set_sensitive(not busy)

    def save_extra(self):
        write_json(CONFIG / "folders.json", [str(p) for p in self.extra])

    def copy_text(self, text, msg):
        Gdk.Display.get_default().get_clipboard().set(text)
        self.toast(msg)

    # -- package
    def check_latest(self):
        try:
            self.latest = latest_release()
        except Exception as e:  # noqa: BLE001
            self.log(f"Couldn't check GitHub for the latest ANR release: {e}")
        GLib.idle_add(self.update_pkg_row)
        try:
            update = app_update()
        except Exception as e:  # noqa: BLE001
            self.log(f"Couldn't check GitHub for ANR Setup updates: {e}")
        else:
            if update:
                GLib.idle_add(self.offer_app_update, update)

    def offer_app_update(self, update):
        self.update = update
        self.banner.set_title(f"ANR Setup {update['version']} is available (you have {VERSION})")
        self.banner.set_button_label("Update" if can_update_self() else "View release")
        self.banner.set_revealed(True)

    def on_app_update(self, *_):
        if self.update.get("installed"):
            os.execv(sys.executable, [sys.executable, str(SCRIPT)])
        if not can_update_self():
            try:
                Gio.AppInfo.launch_default_for_uri(self.update["url"], None)
            except GLib.Error:
                self.copy_text(self.update["url"], "Release link copied")
            return
        version = self.update["version"]

        def work():
            self.log(f"Updating ANR Setup to {version}…")
            install_app_update(self.update["assets"])
            self.update["installed"] = True
            self.log(f"ANR Setup {version} installed. Restart it to use the new version.")

        def done():
            if self.update.get("installed"):
                self.banner.set_title(f"ANR Setup {version} is installed")
                self.banner.set_button_label("Restart")
        self.bg(work, done=done)

    def update_pkg_row(self):
        have = self.pkg.name.removeprefix("FG-") if self.pkg else None
        latest = self.latest[0].removeprefix("FG-") if self.latest else None
        if have and (not latest or latest == have):
            self.pkg_row.set_title(f"ANR FG {have}")
            self.pkg_row.set_subtitle("Up to date" if latest else "Downloaded (couldn't check for updates)")
            self.pkg_btn.set_visible(False)
        elif have:
            self.pkg_row.set_title(f"ANR FG {have}")
            self.pkg_row.set_subtitle(f"{latest} is available. Update, then click Update on each game.")
            self.pkg_btn.set_label(f"Get {latest}")
            self.pkg_btn.set_visible(True)
        else:
            self.pkg_row.set_title("ANR FG not downloaded")
            self.pkg_row.set_subtitle(f"Latest: {latest}" if latest else "Checking GitHub…")
            self.pkg_btn.set_label("Download")
            self.pkg_btn.set_visible(bool(latest))
        return False

    def on_download(self, *_):
        tag, assets = self.latest

        def work():
            self.pkg = download_release(tag, assets, self.log)
            self.log(f"ANR FG {tag} ready in {self.pkg}")
            self.toast(f"ANR FG {tag} downloaded")
        self.bg(work, done=self.downloaded)

    def downloaded(self):
        self.update_pkg_row()
        self.refresh()

    # -- games
    def refresh(self, rescan=False):
        if rescan:
            self.scans.clear()
            self.mp_tried.clear()
        if self.games_group:
            self.page.remove(self.games_group)
        self.games_group = Adw.PreferencesGroup(
            title="Games", description="Only games with a frame generation option (DLSS-FG, FSR-FG, XeFG) benefit.")
        self.page.add(self.games_group)
        games = steam_games() + [{"appid": None, "name": p.name, "dir": p} for p in self.extra if p.is_dir()]
        todo = [g for g in games if g["dir"] not in self.scans]
        if todo:
            self.games_group.add(Adw.ActionRow(title="Scanning game folders…"))
            if not self.scanning:
                self.scanning = True
                threading.Thread(target=self.scan_games, args=(todo,), daemon=True).start()
        elif not games:
            self.games_group.add(Adw.ActionRow(title="No Steam games found", subtitle="Add a folder with the + button"))
        new = [g["appid"] for g in games if g["appid"] and g["appid"] not in self.mp]
        if new:
            self.mp.update(multiplayer_modes(new, fetch=False))
        for g in games:
            if g["dir"] in self.scans:
                self.games_group.add(self.game_row(g))
        self.games_group.set_sensitive(not self.busy)
        missing = [g["appid"] for g in games if g["appid"] and self.mp.get(g["appid"]) is None
                   and g["appid"] not in self.mp_tried]
        if missing:
            self.mp_tried.update(missing)
            threading.Thread(target=self.fetch_multiplayer, args=(missing,), daemon=True).start()

    def scan_games(self, games):
        found = {}
        for g in games:
            exe_dir = g["dir"] if g["appid"] is None else find_exe_dir(g["dir"])
            found[g["dir"]] = (exe_dir, exe_dir is not None and has_anticheat(g["dir"]))
        GLib.idle_add(self.scanned, found)

    def scanned(self, found):
        self.scans.update(found)
        self.scanning = False
        self.refresh()

    def fetch_multiplayer(self, appids):
        GLib.idle_add(self.got_multiplayer, multiplayer_modes(appids))

    def got_multiplayer(self, found):
        self.mp.update(found)
        if any(v is not None for v in found.values()):
            self.refresh()

    def risks(self, g):
        """Reasons installing ANR in this game could get the player banned."""
        out = []
        scan = self.scans.get(g["dir"])
        if scan[1] if scan else has_anticheat(g["dir"]):
            out.append("It ships anti-cheat software.")
        mp = self.mp.get(g["appid"]) if g["appid"] else None
        if mp:
            out.append(f"It has multiplayer ({', '.join(mp)}).")
        elif mp is None:
            out.append("ANR Setup couldn't check whether it has multiplayer"
                       + (" (not a Steam game)." if not g["appid"] else " (Steam store unreachable)."))
        return out

    def game_row(self, g):
        exe_dir, ac = self.scans[g["dir"]]
        row = Adw.ActionRow(title=GLib.markup_escape_text(g["name"]))
        if exe_dir is None:
            row.set_subtitle("Native Linux game (no Windows .exe): ANR needs Proton")
            row.set_sensitive(False)
            return row
        state, proxy = game_state(exe_dir)
        rel = exe_dir.relative_to(g["dir"]) if exe_dir != g["dir"] else Path(".")
        status = {"full": f"Installed (OptiScaler as {proxy})", "addon": "Installed (add-on to your OptiScaler)",
                  "own-optiscaler": "Has its own OptiScaler: will add ANR as an add-on",
                  "none": "Not installed"}[state]
        sub = status + ("" if rel == Path(".") else f"  ·  {rel}")
        mp = self.mp.get(g["appid"]) if g["appid"] else None
        if mp:
            sub += f"\n⚠ Multiplayer game ({', '.join(mp)}): risk of a ban if you play online with ANR"
        if ac:
            sub += "\n⚠ Anti-cheat detected: injected DLLs may get you banned online"
        if (mp or ac) and state in ("full", "addon"):
            sub += "\n→ Remove ANR before playing online"
        row.set_subtitle(GLib.markup_escape_text(sub))
        row.set_subtitle_lines(3)

        if state in ("full", "addon"):
            if g["appid"] and state == "full":
                copy = Gtk.Button(icon_name="edit-copy-symbolic", valign=Gtk.Align.CENTER, css_classes=["flat"],
                                  tooltip_text="Copy the launch options")
                copy.connect("clicked", lambda *_: self.copy_launch_line(proxy, g["appid"]))
                row.add_suffix(copy)
            upd = Gtk.Button(label="Update", valign=Gtk.Align.CENTER, sensitive=self.pkg is not None)
            upd.connect("clicked", lambda *_: self.install(g, exe_dir, confirmed=True))
            rm = Gtk.Button(label="Remove", valign=Gtk.Align.CENTER, css_classes=["destructive-action"])
            rm.connect("clicked", lambda *_: self.uninstall(g, exe_dir, state, proxy))
            row.add_suffix(upd)
            row.add_suffix(rm)
        else:
            btn = Gtk.Button(label="Install", valign=Gtk.Align.CENTER, css_classes=["suggested-action"],
                             sensitive=self.pkg is not None,
                             tooltip_text=None if self.pkg else "Download the ANR package first")
            btn.connect("clicked", lambda *_: self.install(g, exe_dir))
            row.add_suffix(btn)
        if g["appid"] is None:
            forget = Gtk.Button(icon_name="list-remove-symbolic", valign=Gtk.Align.CENTER, css_classes=["flat"],
                                tooltip_text="Remove this folder from the list")
            forget.connect("clicked", lambda *_: (self.extra.remove(g["dir"]), self.save_extra(), self.refresh()))
            row.add_suffix(forget)
        return row

    def copy_launch_line(self, proxy, appid=None):
        """Copy the launch options with ANR's override: the Steam game's current ones plus the override."""
        plan = planned_launch_options(appid, lambda _user, old: add_override(old, proxy)) if appid else []
        self.copy_text(plan[0][2] if plan else add_override("", proxy), "Launch options copied")

    def on_add_folder(self, *_):
        dlg = Gtk.FileDialog(title="Select the folder that contains the game's .exe")

        def picked(d, res):
            try:
                f = d.select_folder_finish(res)
            except GLib.Error:
                return
            p = Path(f.get_path())
            if not any(p.glob("*.exe")):
                self.toast("No .exe in that folder: pick the folder with the game's main .exe")
                return
            if p not in self.extra:
                self.extra.append(p)
                self.save_extra()
            self.refresh()
        dlg.select_folder(self, None, picked)

    def confirm(self, heading, body, ok_label, then, destructive=False):
        d = Adw.AlertDialog(heading=heading, body=body)
        d.add_response("cancel", "Cancel")
        d.add_response("ok", ok_label)
        d.set_response_appearance("ok", Adw.ResponseAppearance.DESTRUCTIVE if destructive
                                  else Adw.ResponseAppearance.SUGGESTED)
        d.connect("response", lambda _d, r: then() if r == "ok" else None)
        d.present(self)

    def with_steam_closed(self, title, then_launch, manual):
        """Run then_launch() (edits localconfig) once Steam is closed, asking to close it if needed;
        manual() if the user would rather change the launch options in Steam."""
        if not steam_running():
            self.bg(then_launch)
            return
        d = Adw.AlertDialog(heading="Steam is running",
                            body=f"{title}\n\nSteam overwrites its settings when it exits, so ANR Setup needs to close "
                                 "Steam to edit the launch options. Or do it yourself: right-click the game in Steam → "
                                 "Properties → Launch Options.")
        d.add_response("skip", "I'll do it myself")
        d.add_response("apply", "Close Steam & apply")
        d.set_response_appearance("apply", Adw.ResponseAppearance.SUGGESTED)
        d.set_close_response("skip")

        def resp(_d, r):
            if r == "apply":
                def work():
                    self.log("Closing Steam…")
                    subprocess.Popen(["steam", "-shutdown"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    for _ in range(60):
                        time.sleep(0.5)
                        if not steam_running():
                            break
                    else:
                        raise RuntimeError("Steam didn't close within 30 s; set the launch options by hand")
                    time.sleep(1)
                    then_launch()
                    self.log("Done. You can start Steam again.")
                self.bg(work)
            else:
                manual()
        d.connect("response", resp)
        d.present(self)

    def offer_launch_options(self, g, plan, apply, title):
        """Write the planned launch options with apply(), or show the most recent Steam user's new options to
        enter by hand. Returns False if no Steam user's launch options would change."""
        if all(old == new for _, old, new in plan):
            return False

        def manual():
            new = plan[0][2]
            if new:
                self.copy_text(new, "Launch options copied")
                self.log(f"Set {g['name']}'s Steam Launch Options to: {new}  (copied to the clipboard)")
            else:
                self.log(f"Clear {g['name']}'s Steam Launch Options.")
        if self.auto_launch.get_active():
            self.with_steam_closed(title, apply, manual)
        else:
            manual()
        return True

    def double_confirm(self, g, risks, then):
        """Two dialogs: a warning, then an explicit 'I understand' tick box before Install is enabled."""
        name = g["name"]
        first = Adw.AlertDialog(
            heading="Ban risk: multiplayer / online game",
            body=f"Before installing ANR in {name}:\n\n• " + "\n• ".join(risks) + "\n\n"
                 "ANR works by loading extra DLLs into the game. Anti-cheat systems and online services can treat "
                 "that as cheating and permanently ban your account, even if you only use it for frame generation.\n\n"
                 "Only use ANR in single-player or offline modes, and remove it before playing online.")
        first.add_response("cancel", "Cancel")
        first.add_response("continue", "I understand, continue…")
        first.set_response_appearance("continue", Adw.ResponseAppearance.DESTRUCTIVE)
        first.set_default_response("cancel")
        first.set_close_response("cancel")

        def second(*_):
            d = Adw.AlertDialog(
                heading=f"Install ANR in {name}?",
                body="Second confirmation. ANR Setup and Apex Compute can't undo a ban.")
            tick = Gtk.CheckButton(label="I accept the ban risk and will only play offline or single-player "
                                         "while ANR is installed")
            d.set_extra_child(tick)
            d.add_response("cancel", "Cancel")
            d.add_response("install", "Install ANR")
            d.set_response_appearance("install", Adw.ResponseAppearance.DESTRUCTIVE)
            d.set_response_enabled("install", False)
            d.set_default_response("cancel")
            d.set_close_response("cancel")
            tick.connect("toggled", lambda b: d.set_response_enabled("install", b.get_active()))
            d.connect("response", lambda _d, r: then() if r == "install" else None)
            d.present(self)
        first.connect("response", lambda _d, r: GLib.idle_add(second) if r == "continue" else None)
        first.present(self)

    def install(self, g, exe_dir, confirmed=False):
        if not confirmed:
            risks = self.risks(g)
            if risks:
                self.log(f"{g['name']}: " + " ".join(risks))
                self.double_confirm(g, risks, lambda: self.install(g, exe_dir, confirmed=True))
                return
        state, _ = game_state(exe_dir)
        kind = "addon" if state in ("addon", "own-optiscaler") else "full"
        script = self.pkg / kind / "install.sh"
        result = {}

        def work():
            self.log(f"Installing ANR FG {self.pkg.name} ({kind}) into {exe_dir}")
            run_script(script, exe_dir, self.log)
            proxy = result["proxy"] = game_state(exe_dir)[1]
            if kind == "full" and proxy and g["appid"]:
                plan = result["plan"] = planned_launch_options(g["appid"], lambda _u, old: add_override(old, proxy))
                if all(old == new for _, old, new in plan):
                    set_anr_launch_options(g["appid"], proxy)  # writes nothing to Steam: only remembers the options

        def after():
            self.refresh()
            proxy = result.get("proxy")
            if kind != "full" or not proxy:
                if kind == "addon":
                    self.toast(f"ANR added to {g['name']}'s OptiScaler")
                return
            if not g["appid"]:
                self.copy_launch_line(proxy)
                self.log("Non-Steam game: add WINEDLLOVERRIDES to its launcher's environment (copied).")
                return

            def apply():
                new = set_anr_launch_options(g["appid"], proxy)
                self.log(f"Steam launch options for {g['name']}: {new}")
                self.toast(f"ANR installed in {g['name']}. In-game, turn on frame generation (NVIDIA option).")
            if not self.offer_launch_options(g, result.get("plan", []), apply,
                                             f"ANR FG is installed in {g['name']}."):
                self.toast(f"ANR installed in {g['name']}")
        self.bg(work, done=after)

    def uninstall(self, g, exe_dir, state, proxy):
        def go():
            script = (self.pkg / ("full" if state == "full" else "addon") / "uninstall.sh") if self.pkg else None
            if script is None:
                self.toast("Download the ANR package first (it holds the uninstaller)")
                return

            result = {}

            def work():
                self.log(f"Removing ANR FG from {exe_dir}")
                run_script(script, exe_dir, self.log)
                result["removed"] = True
                if state == "full" and g["appid"]:
                    recs = saved_launch_options().get(g["appid"], {})
                    plan = result["plan"] = planned_launch_options(
                        g["appid"], lambda user, old: restored_options(recs, user, old, proxy))
                    if all(old == new for _, old, new in plan):
                        clear_anr_launch_options(g["appid"], proxy)  # writes nothing to Steam: only forgets them

            def after():
                self.refresh()
                if not result.get("removed"):
                    return

                def apply():
                    new = clear_anr_launch_options(g["appid"], proxy)
                    self.log(f"Steam launch options for {g['name']}: {new or '(empty)'}")
                    self.toast(f"ANR removed from {g['name']}")
                if not self.offer_launch_options(g, result.get("plan", []), apply,
                                                 f"ANR FG was removed from {g['name']}."):
                    self.toast(f"ANR removed from {g['name']}")
            self.bg(work, done=after)
        self.confirm(f"Remove ANR from {g['name']}?",
                     "The game's original files are restored from the backup made at install.", "Remove", go,
                     destructive=True)


class App(Adw.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.DEFAULT_FLAGS)

    def do_activate(self):
        (self.props.active_window or Window(self)).present()


if __name__ == "__main__":
    App().run()
