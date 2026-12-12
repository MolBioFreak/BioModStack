"""Unit tests for scripts/check_portability_paths.sh."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
CHECK_SCRIPT = REPO_ROOT / "scripts" / "check_portability_paths.sh"


class PortabilityPathCheckTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tempdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tempdir.name)
        self._git("init", "-q")
        self._git("config", "user.name", "Test")
        self._git("config", "user.email", "test@example.invalid")
        target = self.root / "scripts" / "check_portability_paths.sh"
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(CHECK_SCRIPT, target)
        self._git("add", "scripts/check_portability_paths.sh")

    def tearDown(self) -> None:
        self.tempdir.cleanup()

    def _git(self, *args: str) -> str:
        result = subprocess.run(
            ["git", *args],
            cwd=self.root,
            capture_output=True,
            text=True,
            check=True,
        )
        return result.stdout

    def _put(self, rel: str, text: str) -> None:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        self._git("add", rel)

    def _run_check(self, extra_env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        env = {k: v for k, v in os.environ.items() if k != "BMS_PORTABILITY_SITE_NAMES"}
        if extra_env:
            env.update(extra_env)
        return subprocess.run(
            ["bash", str(self.root / "scripts" / "check_portability_paths.sh")],
            cwd=self.root,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_accepts_neutral_placeholders_and_urls(self) -> None:
        self._put(
            "platform/api/tests/test_sample.py",
            ("""
            HOME_EXAMPLE = '/home/example/work'
            MNT_PRIVATE = '/mnt/private/ro'
            DATA_ROOT = '/data/bms/weights'
            TAILNET = 'https://node.example.ts.net'
            TAIL_IP = '100.64.0.10'
            DOC_URL = 'https://example.org/home/licensing'
            """),
        )
        res = self._run_check()
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)

    def test_rejects_real_home_directory_with_or_without_slash(self) -> None:
        real_home = '/' + 'home/' + 'alice'
        self._put("platform/api/tests/test_leak.py", f"JAR = Path('{real_home}/.nextflow/framework/25.10.1/nf.jar')\n")
        res = self._run_check()
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("Home directory of a real account", res.stdout)

        self._put("platform/api/tests/test_leak.py", f"HOME = Path('{real_home}')\n")
        res2 = self._run_check()
        self.assertNotEqual(res2.returncode, 0)
        self.assertIn("Home directory of a real account", res2.stdout)

    def test_rejects_macos_home_directory(self) -> None:
        mac_home = '/' + 'Users/' + 'alice'
        self._put("platform/api/tests/test_mac.py", f"DATA = Path('{mac_home}/projects/bms')\n")
        res = self._run_check()
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("macOS home directory", res.stdout)

    def test_rejects_site_mount_point_and_real_tailnet(self) -> None:
        site_mnt = '/' + 'mnt/' + 'MyLab'
        self._put("platform/api/tests/test_mount.py", f"SIF = Path('{site_mnt}/apptainer/model.sif')\n")
        res = self._run_check()
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("Site mount point", res.stdout)

        tailnet_host = 'labbox.' + 'tail9999.' + 'ts.net'
        self._put("platform/api/tests/test_mount.py", f"HOST = '{tailnet_host}'\n")
        res2 = self._run_check()
        self.assertNotEqual(res2.returncode, 0)
        self.assertIn("Real tailnet name", res2.stdout)

    def test_rejects_operator_site_names_when_configured(self) -> None:
        self._put("platform/api/tests/test_site.py", "LABEL = 'MyPrivateBox'\n")
        res = self._run_check({"BMS_PORTABILITY_SITE_NAMES": "myprivatebox"})
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("Operator-listed site name", res.stdout)

    def test_rejects_leaks_inside_gzipped_fixtures_and_agent_scratch(self) -> None:
        import gzip

        real_home = "/" + "home/" + "alice"
        gz_path = self.root / "platform/api/tests/fixtures/leak.json.gz"
        gz_path.parent.mkdir(parents=True, exist_ok=True)
        gz_path.write_bytes(gzip.compress(f'{{"root": "{real_home}/work"}}\n'.encode("utf-8"), mtime=0))
        self._git("add", "platform/api/tests/fixtures/leak.json.gz")
        res = self._run_check()
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("Home directory of a real account (compressed)", res.stdout)

        self._git("rm", "-f", "platform/api/tests/fixtures/leak.json.gz")
        self._put("platform/api/tests/fixtures/cgroup.json", '{"cgroup": "hermes-gateway.service"}\n')
        res2 = self._run_check()
        self.assertNotEqual(res2.returncode, 0)
        self.assertIn("Local agent scratch or gateway reference", res2.stdout)


if __name__ == "__main__":
    unittest.main()
