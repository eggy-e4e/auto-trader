import os
import tempfile
import unittest
from unittest import mock

from autotrader import keychain
from autotrader.envfile import load_env


class TestKeychain(unittest.TestCase):
    def setUp(self):
        keychain.get_secret.cache_clear()

    def tearDown(self):
        keychain.get_secret.cache_clear()

    def test_rejects_unknown_or_malformed_key_names(self):
        with self.assertRaises(ValueError):
            keychain.get_secret("SOME_RANDOM_ENV")
        with self.assertRaises(ValueError):
            keychain.set_secret("PM_SESSION_PRIVATE_KEY; rm -rf /", "abc")

    def test_set_get_delete_roundtrip_via_security_cli(self):
        store = {}

        def fake_run(cmd, **kwargs):
            if cmd[1] == "add-generic-password":
                self.assertNotIn("-A", cmd)
                self.assertNotIn("-U", cmd)
                self.assertEqual(cmd[-1], "-w")
                self.assertIn("-T", cmd)
                secret = kwargs.get("input", "").splitlines()[0]
                self.assertTrue(secret)
                for arg in cmd:
                    self.assertNotIn(secret, str(arg))
                key = cmd[cmd.index("-a") + 1]
                store[key] = secret
                return mock.Mock(returncode=0, stdout="", stderr="")
            if cmd[1] == "find-generic-password":
                key = cmd[cmd.index("-a") + 1]
                val = store.get(key)
                return mock.Mock(returncode=0 if val is not None else 44, stdout=(val or "") + "\n", stderr="")
            if cmd[1] == "delete-generic-password":
                key = cmd[cmd.index("-a") + 1]
                existed = store.pop(key, None) is not None
                return mock.Mock(returncode=0 if existed else 44, stdout="", stderr="")
            return mock.Mock(returncode=1, stdout="", stderr="err")

        with mock.patch.object(keychain, "is_available", return_value=True), \
                mock.patch.object(keychain.subprocess, "run", side_effect=fake_run):
            self.assertIsNone(keychain.get_secret("ASTER_API_KEY"))
            keychain.set_secret("ASTER_API_KEY", "my-secret-api-key-123")
            self.assertEqual(keychain.get_secret("ASTER_API_KEY"), "my-secret-api-key-123")
            keychain.set_secret("ASTER_API_KEY", "my-rotated-secret-456")
            self.assertEqual(keychain.get_secret("ASTER_API_KEY"), "my-rotated-secret-456")
            self.assertTrue(keychain.delete_secret("ASTER_API_KEY"))
            keychain.get_secret.cache_clear()
            self.assertIsNone(keychain.get_secret("ASTER_API_KEY"))

    def test_set_secret_rejects_newlines(self):
        with self.assertRaises(ValueError):
            keychain.set_secret("ASTER_API_KEY", "line1\nline2")
        with self.assertRaises(ValueError):
            keychain.set_secret("ASTER_API_KEY", "line1\rline2")

    def test_envfile_keychain_overrides_dotenv_only_when_not_explicit_env(self):
        with tempfile.TemporaryDirectory() as td:
            env_path = os.path.join(td, ".env")
            with open(env_path, "w") as f:
                f.write("PM_SESSION_PRIVATE_KEY=dotenv_key\nPM_DEPOSIT_WALLET_ADDRESS=0xdot\n")
            with mock.patch.object(keychain, "get_secret", side_effect=lambda k: "kc_key" if k == "PM_SESSION_PRIVATE_KEY" else None):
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
