import importlib.util
import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock

AUTH_PATH = Path(__file__).resolve().parents[1] / "src" / "cloud_music_mcp" / "auth.py"


class _FakeCookies(dict):
    def get_dict(self):
        return dict(self)


class _FakeSession:
    def __init__(self, cookies=None, csrf_token="", login_info=None, eapi_config=None):
        self.cookies = _FakeCookies(cookies or {})
        self.csrf_token = csrf_token
        self.login_info = login_info or {"success": False, "content": None}
        self.eapi_config = eapi_config or {}


def _load_auth_module():
    current = {"session": _FakeSession()}

    def get_current():
        return current["session"]

    def set_current(sess):
        current["session"] = sess

    def dump_session(sess):
        return "PYNCM:" + json.dumps({
            "cookies": sess.cookies.get_dict(),
            "csrf_token": sess.csrf_token,
            "login_info": sess.login_info,
            "eapi_config": sess.eapi_config,
        })

    def load_session_str(data):
        if not data.startswith("PYNCM:"):
            raise ValueError("invalid session dump")
        raw = json.loads(data[len("PYNCM:"):])
        return _FakeSession(
            cookies=raw["cookies"],
            csrf_token=raw["csrf_token"],
            login_info=raw["login_info"],
            eapi_config=raw["eapi_config"],
        )

    pyncm = types.ModuleType("pyncm")
    pyncm.apis = MagicMock()
    pyncm.GetCurrentSession = get_current
    pyncm.SetCurrentSession = set_current
    pyncm.DumpSessionAsString = dump_session
    pyncm.LoadSessionFromString = load_session_str

    qrcode_mod = types.ModuleType("qrcode")
    pil_mod = types.ModuleType("PIL")
    pil_mod.Image = MagicMock()

    saved = {}
    for name, mod in {
        "pyncm": pyncm,
        "qrcode": qrcode_mod,
        "PIL": pil_mod,
    }.items():
        saved[name] = sys.modules.get(name)
        sys.modules[name] = mod

    spec = importlib.util.spec_from_file_location("cloud_music_mcp_auth_test", AUTH_PATH)
    auth = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(auth)
    return auth, current, pyncm, saved


class AuthSessionPersistenceTests(unittest.TestCase):
    def setUp(self):
        self.auth, self.current, self.pyncm, self._saved = _load_auth_module()
        self.tmpdir = tempfile.TemporaryDirectory()
        self.auth.STORAGE_DIR = self.tmpdir.name
        self.auth.COOKIE_FILE = os.path.join(self.tmpdir.name, "cookies.json")
        if hasattr(self.auth, "SESSION_FILE"):
            self.auth.SESSION_FILE = os.path.join(self.tmpdir.name, "session.bin")

    def tearDown(self):
        self.tmpdir.cleanup()
        for name, mod in self._saved.items():
            if mod is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = mod

    def test_save_and_load_preserves_csrf_token_and_login_info(self):
        """Regression for #5: full session persistence must restore csrf_token and login_info across restarts."""
        self.current["session"] = _FakeSession(
            cookies={"MUSIC_U": "tok", "__csrf": "csrf_abc"},
            csrf_token="csrf_abc",
            login_info={"success": True, "content": {"profile": {"nickname": "Tester"}}},
            eapi_config={"encrypt": True},
        )
        self.assertTrue(self.auth.save_session())
        self.assertTrue(
            hasattr(self.auth, "SESSION_FILE") and os.path.exists(self.auth.SESSION_FILE),
            "save_session should write session.bin",
        )

        # Simulate process restart with a fresh empty session
        self.current["session"] = _FakeSession()
        self.pyncm.apis.login.GetCurrentLoginStatus.return_value = {
            "code": 200,
            "profile": {"nickname": "Tester"},
        }

        ok, nickname = self.auth.load_session()
        self.assertTrue(ok)
        self.assertEqual(nickname, "Tester")
        restored = self.current["session"]
        self.assertEqual(restored.csrf_token, "csrf_abc")
        self.assertEqual(restored.cookies.get("MUSIC_U"), "tok")
        self.assertEqual(restored.login_info["success"], True)
        self.assertEqual(restored.eapi_config, {"encrypt": True})

    def test_legacy_cookies_json_fallback_restores_csrf_and_upgrades(self):
        """Legacy cookies.json should still load, restore __csrf, and auto-upgrade to session.bin."""
        with open(self.auth.COOKIE_FILE, "w", encoding="utf-8") as f:
            json.dump({"MUSIC_U": "legacy_tok", "__csrf": "legacy_csrf"}, f)

        self.pyncm.apis.login.GetCurrentLoginStatus.return_value = {
            "code": 200,
            "profile": {"nickname": "LegacyUser"},
        }

        ok, nickname = self.auth.load_session()
        self.assertTrue(ok)
        self.assertEqual(nickname, "LegacyUser")
        self.assertEqual(self.current["session"].csrf_token, "legacy_csrf")
        self.assertTrue(
            hasattr(self.auth, "SESSION_FILE") and os.path.exists(self.auth.SESSION_FILE),
            "loading legacy cookies.json should auto-upgrade to session.bin",
        )

    def test_corrupted_session_bin_falls_back_to_cookies_json(self):
        if hasattr(self.auth, "SESSION_FILE"):
            with open(self.auth.SESSION_FILE, "w", encoding="utf-8") as f:
                f.write("CORRUPTED_DATA")
        with open(self.auth.COOKIE_FILE, "w", encoding="utf-8") as f:
            json.dump({"MUSIC_U": "fallback_tok", "__csrf": "fb_csrf"}, f)

        self.pyncm.apis.login.GetCurrentLoginStatus.return_value = {
            "code": 200,
            "profile": {"nickname": "FallbackUser"},
        }

        ok, nickname = self.auth.load_session()
        self.assertTrue(ok)
        self.assertEqual(nickname, "FallbackUser")
        self.assertEqual(self.current["session"].csrf_token, "fb_csrf")


if __name__ == "__main__":
    unittest.main()
