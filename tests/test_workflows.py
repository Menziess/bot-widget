"""macOS runs only at release time: ci must not ask for a Mac runner, and the release must gate on it."""

import os
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _read(name):
    with open(os.path.join(ROOT, ".github", "workflows", name)) as fh:
        return fh.read()


class Workflows(unittest.TestCase):
    def test_ci_runs_no_macos_checks(self):
        ci = _read("ci.yml")
        self.assertNotIn("macos-latest", ci)
        self.assertNotIn("install-script-macos", ci)
        self.assertIn("ubuntu-latest", ci)
        self.assertIn("windows-latest", ci)

    def test_macos_workflow_holds_the_moved_checks(self):
        macos = _read("macos.yml")
        self.assertIn("workflow_call:", macos)
        self.assertIn("workflow_dispatch:", macos)
        self.assertIn("runs-on: macos-latest", macos)
        self.assertIn("install-script-macos:", macos)
        self.assertIn("python -m pip install .", macos)
        self.assertIn("python -m unittest -v $modules", macos)

    def test_release_calls_macos_and_the_build_waits_for_it(self):
        release = _read("release.yml")
        self.assertIn("uses: ./.github/workflows/macos.yml", release)
        self.assertIn("needs: [check, test, macos]", release)
        self.assertIn("needs.macos.result == 'success'", release)
        # A passed ci run still only proves Linux and Windows, so the macOS job must not be conditional on it.
        self.assertIn("macos:\n    needs: check\n    uses:", release)
