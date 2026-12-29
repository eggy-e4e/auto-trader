import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

from autotrader.__main__ import main
from autotrader import keychain
from autotrader.envfile import load_env


class FakeNativeStore:
    def __init__(self, legacy_owned=()):
        self.store = {}
        self.legacy_owned = set(legacy_owned)
        self.native_calls = []
        self.cli_calls = []

    def native_add(self, service, key, value):
        self.native_calls.append(("add", service, key))
        if key in self.store:
            return keychain._ERR_SEC_DUPLICATE_ITEM
        self.store[key] = value
        return 0

    def native_get(self, service, key):
        self.native_calls.append(("get", service, key))
        if key not in self.store:
            return keychain._ERR_SEC_ITEM_NOT_FOUND, None
        return 0, self.store[key]

    def native_delete(self, service, key):
        self.native_calls.append(("delete", service, key))
        if key in self.legacy_owned:
            return -25244  # errSecInvalidOwnerEdit from non-owner
        if key not in self.store:
            return keychain._ERR_SEC_ITEM_NOT_FOUND
        del self.store[key]
        return 0

    def cli_run(self, cmd, **kwargs):
        self.cli_calls.append((cmd, kwargs))
        key = cmd[cmd.index("-a") + 1]
        self.store.pop(key, None)
        self.legacy_owned.discard(key)
        return mock.Mock(returncode=0, stdout="", stderr="")


class TestKeychain(unittest.TestCase):
    def setUp(self):
        keychain.get_secret.cache_clear()

    def tearDown(self):
        keychain.get_secret.cache_clear()

    def _patch_native(self, store):
        return (
            mock.patch.object(keychain, "is_available", return_value=True),
            mock.patch.object(keychain, "_native_get", side_effect=store.native_get),
            mock.patch.object(keychain, "_native_add", side_effect=store.native_add),
            mock.patch.object(keychain, "_native_delete", side_effect=store.native_delete),
            mock.patch.object(keychain.subprocess, "run", side_effect=store.cli_run),
        )

    def test_rejects_unknown_or_malformed_key_names(self):
        with self.assertRaises(ValueError):
            keychain.get_secret("SOME_RANDOM_ENV")
        with self.assertRaises(ValueError):
            keychain.set_secret("PM_SESSION_PRIVATE_KEY; rm -rf /", "abc")

    def test_set_get_delete_roundtrip_via_native_security_framework(self):
        store = FakeNativeStore()
        patches = self._patch_native(store)
        with patches[0], patches[1], patches[2], patches[3], patches[4]:
            self.assertIsNone(keychain.get_secret("ASTER_API_KEY"))
            keychain.set_secret("ASTER_API_KEY", "my-secret-api-key-123")
            self.assertEqual(keychain.get_secret("ASTER_API_KEY"), "my-secret-api-key-123")
            keychain.set_secret("ASTER_API_KEY", "my-rotated-secret-456")
            self.assertEqual(keychain.get_secret("ASTER_API_KEY"), "my-rotated-secret-456")
            self.assertTrue(keychain.delete_secret("ASTER_API_KEY"))
            keychain.get_secret.cache_clear()
            self.assertIsNone(keychain.get_secret("ASTER_API_KEY"))
        # Native path never invokes `security add-generic-password` or `-w`.
        self.assertEqual(store.cli_calls, [])

    def test_legacy_security_owned_item_migrated_without_trusting_security_cli(self):
        store = FakeNativeStore(legacy_owned=["ASTER_API_KEY"])
        store.store["ASTER_API_KEY"] = "legacy-value"
        patches = self._patch_native(store)
        with patches[0], patches[1], patches[2], patches[3], patches[4]:
            keychain.set_secret("ASTER_API_KEY", "fresh-value")
            self.assertEqual(keychain.get_secret("ASTER_API_KEY"), "fresh-value")
            self.assertNotIn("ASTER_API_KEY", store.legacy_owned)
        self.assertEqual(len(store.cli_calls), 1)
        cmd, kwargs = store.cli_calls[0]
        self.assertEqual(cmd[1], "delete-generic-password")
        self.assertNotIn("-w", cmd)
        self.assertNotIn("add-generic-password", cmd)
        self.assertNotIn("fresh-value", " ".join(cmd))
        self.assertNotIn("input", kwargs)

    def test_set_secret_never_passes_secret_in_cli_argv(self):
        store = FakeNativeStore(legacy_owned=["ASTER_API_KEY"])
        secret = "0xdeadbeefcafefeed1234567890abcdef"
        patches = self._patch_native(store)
        with patches[0], patches[1], patches[2], patches[3], patches[4]:
            keychain.set_secret("ASTER_API_KEY", secret)
        for cmd, _ in store.cli_calls:
            for arg in cmd:
                self.assertNotIn(secret, str(arg))

    def test_set_secret_rejects_newlines(self):
        with self.assertRaises(ValueError):
            keychain.set_secret("ASTER_API_KEY", "line1\nline2")
        with self.assertRaises(ValueError):
            keychain.set_secret("ASTER_API_KEY", "line1\rline2")

    def test_key_set_and_delete_cli_read_secret_only_from_stdin(self):
        secret = "stdin-only-secret-987"
        buf = io.StringIO()
        with mock.patch.object(keychain, "set_secret") as m_set:
            with mock.patch("sys.stdin", io.StringIO(secret + "\n")), redirect_stdout(buf):
                rc = main(["key-set", "ASTER_API_KEY"])
            self.assertEqual(rc, 0)
            m_set.assert_called_once_with("ASTER_API_KEY", secret + "\n")
            self.assertEqual(json.loads(buf.getvalue()), {"ok": True})

        buf2 = io.StringIO()
        with mock.patch.object(keychain, "delete_secret", return_value=True) as m_del:
            with redirect_stdout(buf2):
                rc = main(["key-delete", "ASTER_API_KEY"])
            self.assertEqual(rc, 0)
            m_del.assert_called_once_with("ASTER_API_KEY")
            self.assertEqual(json.loads(buf2.getvalue()), {"ok": True, "removed": True})

    def test_key_set_cli_reports_validation_errors_as_json(self):
        buf = io.StringIO()
        with mock.patch.object(keychain, "set_secret", side_effect=ValueError("Value must be non-empty single-line text")):
            with mock.patch("sys.stdin", io.StringIO("bad\nvalue\n")), redirect_stdout(buf):
                rc = main(["key-set", "ASTER_API_KEY"])
        self.assertEqual(rc, 0)
        payload = json.loads(buf.getvalue())
        self.assertFalse(payload["ok"])
        self.assertIn("error", payload)
        self.assertNotIn("bad", json.dumps(payload["error"]))

    def test_envfile_keychain_overrides_dotenv_only_when_not_explicit_env(self):
        with tempfile.TemporaryDirectory() as td:
            env_path = os.path.join(td, ".env")
            with open(env_path, "w") as f:
                f.write("PM_SESSION_PRIVATE_KEY=dotenv_key\nPM_DEPOSIT_WALLET_ADDRESS=0xdot\n")
            with mock.patch("autotrader.envfile.sys_platform_darwin", return_value=True), \
                    mock.patch.object(keychain, "get_secret", side_effect=lambda k: "kc_key" if k == "PM_SESSION_PRIVATE_KEY" else None):
                clean = dict(os.environ)
                clean.pop("PM_SESSION_PRIVATE_KEY", None)
                with mock.patch.dict(os.environ, clean, clear=True):
                    vals = load_env(path=env_path)
                    self.assertEqual(vals["PM_SESSION_PRIVATE_KEY"], "kc_key")
                    self.assertEqual(os.environ["PM_SESSION_PRIVATE_KEY"], "kc_key")
                with mock.patch.dict(os.environ, {**clean, "PM_SESSION_PRIVATE_KEY": "explicit_env_key"}, clear=True):
                    load_env(path=env_path)
                    self.assertEqual(os.environ["PM_SESSION_PRIVATE_KEY"], "explicit_env_key")


if __name__ == "__main__":
    unittest.main()
