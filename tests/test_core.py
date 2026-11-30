"""Tests for the non-GUI logic: VDF round-trip, launch-option merging, game detection, updates."""
import hashlib
import io
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import anr_setup as a  # noqa: E402

VDF = '''"UserLocalConfigStore"
{
\t"Software"
\t{
\t\t"Valve"
\t\t{
\t\t\t"Steam"
\t\t\t{
\t\t\t\t"apps"
\t\t\t\t{
\t\t\t\t\t"100"
\t\t\t\t\t{
\t\t\t\t\t\t"LaunchOptions"\t\t"PROTON_ENABLE_NVAPI=1 %command% -x \\"q\\""
\t\t\t\t\t}
\t\t\t\t\t"200"
\t\t\t\t\t{
\t\t\t\t\t\t"Playtime"\t\t"5"
\t\t\t\t\t}
\t\t\t\t}
\t\t\t}
\t\t}
\t}
}
'''


class Vdf(unittest.TestCase):
    def test_round_trip(self):
        self.assertEqual(a.vdf_dump(a.vdf_parse(VDF)), VDF)

    def test_escape(self):
        s = 'A="b c" %command% C:\\x\ty'
        self.assertEqual(a.vdf_unescape(a.vdf_escape(s)), s)

    def test_rejects_garbage(self):
        for bad in ('"a" {', '"a"', "}", '"a" "b" // c'):
            with self.assertRaises(ValueError):
                a.vdf_parse(bad)


class Overrides(unittest.TestCase):
    CASES = [
        ("", 'WINEDLLOVERRIDES="dxgi=n,b" %command%'),
        ("FOO=1 %command%", 'WINEDLLOVERRIDES="dxgi=n,b" FOO=1 %command%'),
        ("-novid", 'WINEDLLOVERRIDES="dxgi=n,b" %command% -novid'),
        ('WINEDLLOVERRIDES="d3d11=n" %command%', 'WINEDLLOVERRIDES="d3d11=n;dxgi=n,b" %command%'),
        ("WINEDLLOVERRIDES=d3d11=n %command%", 'WINEDLLOVERRIDES="d3d11=n;dxgi=n,b" %command%'),
    ]

    REMOVED = ["", "FOO=1 %command%", "%command% -novid", 'WINEDLLOVERRIDES="d3d11=n" %command%',
               'WINEDLLOVERRIDES="d3d11=n" %command%']

    def test_add_remove(self):
        for (old, want), removed in zip(self.CASES, self.REMOVED):
            with self.subTest(old=old):
                new = a.add_override(old, "dxgi.dll")
                self.assertEqual(new, want)
                self.assertEqual(a.add_override(new, "dxgi.dll"), new)  # idempotent
                self.assertEqual(a.remove_override(new, "dxgi.dll"), removed)

    def test_single_quotes(self):
        new = a.add_override("WINEDLLOVERRIDES='d3d11=n' %command%", "dxgi.dll")
        self.assertEqual(new, 'WINEDLLOVERRIDES="d3d11=n;dxgi=n,b" %command%')

    def test_remove_leaves_the_rest_alone(self):
        self.assertEqual(a.remove_override('A="x  y" WINEDLLOVERRIDES="dxgi=n,b" %command%  -z', "dxgi.dll"),
                         'A="x  y" %command%  -z')
        for opts in ("WINEDLLOVERRIDES=d3d11=n  %command%", "-a  -b", 'WINEDLLOVERRIDES="dxgi=b" %command%'):
            self.assertEqual(a.remove_override(opts, "dxgi.dll"), opts)

    def test_winmm(self):
        self.assertEqual(a.add_override("", "winmm.dll"), 'WINEDLLOVERRIDES="winmm=n,b" %command%')


class LaunchOptions(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.f = self.user_config("111", VDF)
        self.files = [self.f]
        self._lc, self._cfg = a.localconfig_files, a.CONFIG
        a.localconfig_files = lambda: self.files
        a.CONFIG = self.tmp / "cfg"

    def user_config(self, user, text):
        f = self.tmp / "userdata" / user / "config/localconfig.vdf"
        f.parent.mkdir(parents=True)
        f.write_text(text)
        return f

    def options(self, f, appid="100"):
        return a.planned_launch_options(appid, lambda u, o: o)[self.files.index(f)][1]

    def tearDown(self):
        a.localconfig_files, a.CONFIG = self._lc, self._cfg
        shutil.rmtree(self.tmp)

    def test_set_and_restore_exactly(self):
        for app in ("100", "200", "300"):
            self.assertIn("dxgi=n,b", a.set_anr_launch_options(app, "dxgi.dll"))
        self.assertIn('-x \\"q\\"', self.f.read_text())
        for app in ("100", "200", "300"):
            a.clear_anr_launch_options(app, "dxgi.dll")
        text = self.f.read_text()
        self.assertEqual(a.vdf_dump(a.vdf_parse(text)), text)
        self.assertNotIn("dxgi", text)
        self.assertEqual(self.options(self.f), 'PROTON_ENABLE_NVAPI=1 %command% -x "q"')
        self.assertTrue(list(self.f.parent.glob("localconfig.vdf.anr-backup-*")))

    def test_each_steam_user_gets_their_own_options_back(self):
        other = self.user_config("222", VDF.replace("PROTON_ENABLE_NVAPI=1 %command% -x", "-novid  -y"))
        self.files.append(other)
        a.set_anr_launch_options("100", "dxgi.dll")
        self.assertEqual(self.options(other), 'WINEDLLOVERRIDES="dxgi=n,b" %command% -novid  -y "q"')
        a.clear_anr_launch_options("100", "dxgi.dll")
        self.assertEqual(self.f.read_text(), VDF)
        self.assertEqual(self.options(other), '-novid  -y "q"')

    def test_record_from_0_2_0(self):
        novid = VDF.replace('PROTON_ENABLE_NVAPI=1 %command% -x \\"q\\"', "-novid")
        self.f.write_text(novid)
        a.set_anr_launch_options("100", "dxgi.dll")
        a.write_json(a.CONFIG / "launch-options.json", {"100": a.saved_launch_options()["100"]["111"]})
        a.clear_anr_launch_options("100", "dxgi.dll")
        self.assertEqual(self.f.read_text(), novid)  # not "%command% -novid", which removing the override gives

    def test_options_changed_since_last_install(self):
        a.set_anr_launch_options("100", "dxgi.dll")
        a.clear_anr_launch_options("100", "dxgi.dll")
        a.set_anr_launch_options("100", "dxgi.dll")
        self.f.write_text(VDF.replace('PROTON_ENABLE_NVAPI=1 %command% -x \\"q\\"', "-novid"))
        a.set_anr_launch_options("100", "dxgi.dll")
        a.clear_anr_launch_options("100", "dxgi.dll")
        self.assertEqual(self.options(self.f), "-novid")

    def test_override_the_user_already_had_is_kept(self):
        own = VDF.replace("PROTON_ENABLE_NVAPI=1", 'WINEDLLOVERRIDES=\\"dxgi=n,b\\"')
        self.f.write_text(own)
        a.set_anr_launch_options("100", "dxgi.dll")
        a.clear_anr_launch_options("100", "dxgi.dll")
        self.assertEqual(self.f.read_text(), own)

    def test_clear_with_nothing_saved(self):
        a.clear_anr_launch_options("100", "dxgi.dll")
        self.assertEqual(self.f.read_text(), VDF)

    def test_nothing_written_if_any_file_is_unreadable(self):
        self.files.append(self.user_config("222", '"UserLocalConfigStore" { // x\n}'))
        with self.assertRaises(RuntimeError):
            a.set_anr_launch_options("100", "dxgi.dll")
        self.assertEqual(self.f.read_text(), VDF)

    def test_old_backups_pruned(self):
        for i in range(8):
            (self.f.parent / f"localconfig.vdf.anr-backup-2020010{i}-000000").write_text("old")
        a.set_anr_launch_options("100", "dxgi.dll")
        kept = sorted(p.name[-15:] for p in self.f.parent.glob("localconfig.vdf.anr-backup-*"))
        self.assertEqual(len(kept), 1 + a.KEEP_BACKUPS)
        self.assertEqual(kept[0], "20200100-000000")


class Games(unittest.TestCase):
    def setUp(self):
        self.g = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.g)

    def touch(self, rel, size=1):
        p = self.g / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"x" * size)

    def test_exe_dir_prefers_shipping_and_skips_redist(self):
        self.touch("Game.exe", 10)
        self.touch("Game/Binaries/Win64/Game-Win64-Shipping.exe", 5)
        self.touch("_CommonRedist/vcredist_x64.exe", 999)
        self.assertEqual(a.find_exe_dir(self.g), self.g / "Game/Binaries/Win64")

    def test_eac_only_as_a_word(self):
        self.touch("HaloReach/Binaries/Win64/Reach.exe", 5)
        self.touch("EAC/eac_launcher.exe", 999)
        self.assertEqual(a.find_exe_dir(self.g), self.g / "HaloReach/Binaries/Win64")

    def test_no_exe_is_native(self):
        self.touch("game.x86_64")
        self.assertIsNone(a.find_exe_dir(self.g))

    def test_anticheat(self):
        self.assertFalse(a.has_anticheat(self.g))
        self.touch("EasyAntiCheat/EasyAntiCheat_EOS_Setup.exe")
        self.assertTrue(a.has_anticheat(self.g))

    def test_states(self):
        self.assertEqual(a.game_state(self.g), ("none", None))
        self.touch("OptiScaler.ini")
        self.assertEqual(a.game_state(self.g)[0], "own-optiscaler")
        self.touch("OptiScaler/custom/Apex Neural Rendering FG/nr_fg_install.json")
        self.assertEqual(a.game_state(self.g)[0], "addon")
        (self.g / "OptiScaler/nr_fg_install.json").write_text('{"originals": {}, "proxy": "winmm.dll"}')
        self.assertEqual(a.game_state(self.g), ("full", "winmm.dll"))

    def test_addon_where_apex_uninstaller_looks(self):
        for rel, found in (("custom/nrfg", True), ("plugins/custom/Apex Neural Rendering FG", True),
                           ("a/b/custom/Apex Neural Rendering FG", False)):
            with self.subTest(rel=rel):
                g = self.g / rel.replace("/", "_")
                (g / rel).mkdir(parents=True)
                (g / rel / "nr_fg_install.json").write_text("{}")
                self.assertEqual(a.game_state(g)[0] == "addon", found)


class Multiplayer(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self._cache, self._open = a.CACHE, a.urllib.request.urlopen
        a.CACHE = self.tmp
        self.calls = 0

        def fake_open(req, timeout=None):
            self.calls += 1
            appid = req.full_url.split("appids=")[1].split("&")[0]
            cats = {"1": [2, 1, 38], "2": [2, 22]}.get(appid)
            body = {appid: {"success": True, "data": {"categories": [{"id": c} for c in cats]}}} if cats \
                else None if appid == "4" else {appid: {"success": False}}
            return io.BytesIO(json.dumps(body).encode())
        a.urllib.request.urlopen = fake_open

    def tearDown(self):
        a.CACHE, a.urllib.request.urlopen = self._cache, self._open
        shutil.rmtree(self.tmp)

    def test_modes_and_cache(self):
        self.assertEqual(a.multiplayer_modes(["1"], fetch=False), {"1": None})
        # 3: the store doesn't know it, 4: the store answers null -> unknown
        self.assertEqual(a.multiplayer_modes(["1", "2", "3", "4"]),
                         {"1": ["Multi-player", "Online Co-op"], "2": [], "3": None, "4": None})
        calls = self.calls
        self.assertEqual(a.multiplayer_modes(["1", "2"], fetch=False), {"1": ["Multi-player", "Online Co-op"], "2": []})
        self.assertEqual(a.multiplayer_modes(["1"]), {"1": ["Multi-player", "Online Co-op"]})
        self.assertEqual(self.calls, calls)  # served from cache


class AppUpdate(unittest.TestCase):
    NEW = b"VERSION = '9.0.0'\n"

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.script = self.tmp / "anr-setup"
        self.script.write_text("old")
        self.script.chmod(0o755)
        self._script, self._open = a.SCRIPT, a.urllib.request.urlopen
        a.SCRIPT = self.script
        self.sums = f"{hashlib.sha256(self.NEW).hexdigest()}  anr_setup.py\n"

        def release(tag, names=("anr_setup.py", "SHA256SUMS.txt"), draft=False):
            return {"tag_name": tag, "draft": draft, "html_url": f"https://example.invalid/{tag}",
                    "assets": [{"name": n, "browser_download_url": f"https://example.invalid/{tag}/{n}"}
                               for n in names]}
        self.releases = [release("v9.1.0", draft=True), release("v9.0.0"), release("v8.0.0"),
                         release("v9.0.5", names=("anr_setup.py",)), release("v0.0.1")]

        def fake_open(req, timeout=None):
            url = req.full_url
            body = (json.dumps(self.releases).encode() if url.endswith("per_page=10")
                    else self.sums.encode() if url.endswith("SHA256SUMS.txt") else self.NEW)
            return io.BytesIO(body)
        a.urllib.request.urlopen = fake_open

    def tearDown(self):
        a.SCRIPT, a.urllib.request.urlopen = self._script, self._open
        shutil.rmtree(self.tmp)

    def test_newest_complete_release(self):
        self.assertEqual(a.app_update()["version"], "9.0.0")
        self.releases = self.releases[-1:]
        self.assertIsNone(a.app_update())
        self.assertGreater(a.version_key("0.10.0"), a.version_key("0.9.1"))

    def test_install_replaces_the_script(self):
        a.install_app_update(a.app_update()["assets"])
        self.assertEqual(self.script.read_bytes(), self.NEW)
        self.assertEqual(self.script.stat().st_mode & 0o777, 0o755)

    def test_checksum_mismatch_changes_nothing(self):
        self.sums = "0" * 64 + "  anr_setup.py\n"
        with self.assertRaises(RuntimeError):
            a.install_app_update(a.app_update()["assets"])
        self.assertEqual(self.script.read_text(), "old")
        self.assertEqual(list(self.tmp.iterdir()), [self.script])

    def test_no_self_update_in_a_git_checkout(self):
        self.assertTrue(a.can_update_self())
        (self.tmp / ".git").mkdir()
        self.assertFalse(a.can_update_self())


if __name__ == "__main__":
    unittest.main()
