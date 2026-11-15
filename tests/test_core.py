"""Tests for the non-GUI logic: VDF round-trip, launch-option merging, game detection."""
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

    def test_add_remove(self):
        for old, want in self.CASES:
            with self.subTest(old=old):
                new = a.add_override(old, "dxgi.dll")
                self.assertEqual(new, want)
                self.assertEqual(a.add_override(new, "dxgi.dll"), new)  # idempotent
                self.assertNotIn("dxgi=n,b", a.remove_override(new, "dxgi.dll"))

    def test_winmm(self):
        self.assertEqual(a.add_override("", "winmm.dll"), 'WINEDLLOVERRIDES="winmm=n,b" %command%')


class LaunchOptions(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.f = self.tmp / "localconfig.vdf"
        self.f.write_text(VDF)
        self._lc, self._cfg = a.localconfig_files, a.CONFIG
        a.localconfig_files = lambda: [self.f]
        a.CONFIG = self.tmp / "cfg"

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
        self.assertEqual(a.current_launch_options("100"), 'PROTON_ENABLE_NVAPI=1 %command% -x "q"')
        self.assertTrue(list(self.tmp.glob("localconfig.vdf.anr-backup-*")))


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
                else {appid: {"success": False}}
            return io.BytesIO(json.dumps(body).encode())
        a.urllib.request.urlopen = fake_open

    def tearDown(self):
        a.CACHE, a.urllib.request.urlopen = self._cache, self._open
        shutil.rmtree(self.tmp)

    def test_modes_and_cache(self):
        self.assertIsNone(a.multiplayer_modes("1", fetch=False))
        self.assertEqual(a.multiplayer_modes("1"), ["Multi-player", "Online Co-op"])
        self.assertEqual(a.multiplayer_modes("2"), [])
        self.assertIsNone(a.multiplayer_modes("3"))  # store doesn't know it -> unknown
        calls = self.calls
        self.assertEqual(a.multiplayer_modes("1", fetch=False), ["Multi-player", "Online Co-op"])
        self.assertEqual(a.multiplayer_modes("1"), ["Multi-player", "Online Co-op"])
        self.assertEqual(self.calls, calls)  # served from cache


if __name__ == "__main__":
    unittest.main()
