"""Block 5a: Vault tests — fake backend, set, delete and use in commands.

No real keychain is ever touched. The fake backend stores values in a
thread-safe dict keyed by (service, username).
"""

import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")



class FakeBackendTests(unittest.TestCase):
    """The FakeKeyring stores values in a dict, not on the OS keychain."""

    def setUp(self):
        from botwidget.vault import _fake
        _fake.clear()

    def test_set_and_get(self):
        from botwidget.vault import _fake
        _fake.set_password("botwidget.vault", "my-key", "secret-value")
        self.assertEqual(_fake.get_password("botwidget.vault", "my-key"), "secret-value")

    def test_get_missing_returns_None(self):
        from botwidget.vault import _fake
        self.assertIsNone(_fake.get_password("botwidget.vault", "no-such-key"))

    def test_delete(self):
        from botwidget.vault import _fake
        _fake.set_password("botwidget.vault", "del-me", "data")
        _fake.delete_password("botwidget.vault", "del-me")
        self.assertIsNone(_fake.get_password("botwidget.vault", "del-me"))

    def test_different_usernames_are_separate(self):
        from botwidget.vault import _fake
        _fake.set_password("botwidget.vault", "user-a", "val-a")
        _fake.set_password("botwidget.vault", "user-b", "val-b")
        self.assertEqual(_fake.get_password("botwidget.vault", "user-a"), "val-a")
        self.assertEqual(_fake.get_password("botwidget.vault", "user-b"), "val-b")

    def test_different_services_are_separate(self):
        from botwidget.vault import _fake
        _fake.set_password("botwidget.vault", "key1", "s1")
        _fake.set_password("other.service", "key1", "s2")
        self.assertEqual(_fake.get_password("botwidget.vault", "key1"), "s1")
        self.assertEqual(_fake.get_password("other.service", "key1"), "s2")


class VaultModuleTests(unittest.TestCase):
    """botwidget.vault.set_secret / delete_secret with the fake backend active."""

    def setUp(self):
        # Activate the fake backend before importing vault module-level state.
        from botwidget import vault
        vault._activate_fake()

    # ── set_secret ──────────────────────────────────────────────

    def test_set_secret_stores_the_value(self):
        from botwidget.vault import set_secret
        set_secret("my-key", "my-value")
        from botwidget.vault import _fake
        self.assertEqual(_fake.get_password("botwidget.vault", "my-key"), "my-value")

    def test_set_secret_overwrites(self):
        from botwidget.vault import set_secret
        set_secret("my-key", "first")
        set_secret("my-key", "second")
        from botwidget.vault import _fake
        self.assertEqual(_fake.get_password("botwidget.vault", "my-key"), "second")

    def test_delete_secret_removes_the_value_and_the_id(self):
        from botwidget.vault import _fake, delete_secret, list_secret_ids, set_secret
        set_secret("my-key", "my-value")
        delete_secret("my-key")
        self.assertIsNone(_fake.get_password("botwidget.vault", "my-key"))
        self.assertNotIn("my-key", list_secret_ids())

    # ── list_secret_ids ─────────────────────────────────────────

    def test_list_secret_ids_returns_only_ids(self):
        from botwidget.vault import _ids_lock
        with _ids_lock:
            from botwidget.vault import _save_ids
            _save_ids(set())
        from botwidget.vault import list_secret_ids, set_secret
        set_secret("a", "v-a")
        set_secret("b", "v-b")
        set_secret("c", "v-c")
        ids = list_secret_ids()
        self.assertEqual(sorted(ids), ["a", "b", "c"])

    def test_list_secret_ids_does_not_leak_values(self):
        from botwidget.vault import _ids_lock
        with _ids_lock:
            from botwidget.vault import _save_ids
            _save_ids(set())
        from botwidget.vault import list_secret_ids, set_secret
        set_secret("secret-key", "top-secret-value")
        ids = list_secret_ids()
        self.assertIn("secret-key", ids)
        self.assertNotIn("top-secret-value", json.dumps(ids))


class UseInCommands(unittest.TestCase):
    def setUp(self):
        from botwidget import vault
        vault._activate_fake()
        self.addCleanup(vault._fake.clear)
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        ids = mock.patch.object(vault, "_SECRET_IDS_PATH", os.path.join(folder, "ids.json"))
        ids.start()
        self.addCleanup(ids.stop)
        vault.set_secret("github-token", "ghp_abc")

    def test_the_variable_is_the_id_in_capitals(self):
        from botwidget.vault import env_name
        self.assertEqual(env_name("github-token"), "VAULT_GITHUB_TOKEN")

    def test_only_a_stored_secret_named_as_a_whole_word_counts(self):
        from botwidget.vault import refs_in
        self.assertEqual(refs_in("curl -H $VAULT_GITHUB_TOKEN x"), ["github-token"])
        self.assertEqual(refs_in("echo $VAULT_GITHUB_TOKEN_2 $VAULT_OTHER"), [])

    def test_env_and_redact_round_trip_and_a_deleted_secret_is_left_out(self):
        from botwidget import vault
        env = vault.env_for(["github-token", "gone"])
        self.assertEqual(env, {"VAULT_GITHUB_TOKEN": "ghp_abc"})
        self.assertEqual(vault.redact("token ghp_abc!", env), "token $VAULT_GITHUB_TOKEN!")


if __name__ == "__main__":
    unittest.main()


class VaultIdsPath(unittest.TestCase):
    def test_the_id_index_lives_in_the_app_folder_and_never_in_the_working_directory(self):
        from botwidget import vault
        from botwidget.config import APP_DIR
        self.assertTrue(os.path.isabs(vault._SECRET_IDS_PATH), vault._SECRET_IDS_PATH)
        if not os.environ.get("BOT_WIDGET_APP_DIR"):
            self.assertEqual(os.path.dirname(vault._SECRET_IDS_PATH), APP_DIR)
