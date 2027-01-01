"""Release artifacts require a successful run of the frozen application."""

import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import build_release, oif_desktop_entry


class PackagedSmokeTests(unittest.TestCase):
    def run_with_result(self, result, returncode=0):
        def run(command, **kwargs):
            self.assertEqual(command[1:3], ["--smoke-test", "--smoke-result"])
            self.assertNotEqual(Path(kwargs["cwd"]), build_release.ROOT)
            self.assertNotIn("PYTHONPATH", kwargs["env"])
            self.assertNotIn("PYTHONHOME", kwargs["env"])
            self.assertEqual(kwargs["env"]["QT_QPA_PLATFORM"], "offscreen")
            if result is not None:
                Path(command[3]).write_text(json.dumps(result), encoding="utf-8")
            return subprocess.CompletedProcess(command, returncode)
        return run

    def good_result(self):
        return {"status": "ok", "frozen": True,
                "checks": ["imports", "qt", "catalog", "resources", "reports"]}

    def test_requires_frozen_app_and_all_checks(self):
        for result in (None, {}, {**self.good_result(), "frozen": False},
                       {**self.good_result(), "checks": ["imports", "qt"]}):
            with self.subTest(result=result), patch.object(
                build_release.subprocess, "run", side_effect=self.run_with_result(result),
            ), self.assertRaises(RuntimeError):
                build_release.smoke_test(Path("/fake app/OIF-Foundations.exe"))

    def test_accepts_successful_frozen_app(self):
        with patch.dict("os.environ", {"PYTHONPATH": "source-checkout", "PYTHONHOME": "other-python"}), patch.object(
            build_release.subprocess, "run", side_effect=self.run_with_result(self.good_result()),
        ):
            build_release.smoke_test(Path("/fake app/OIF-Foundations.exe"))

    def test_rejects_nonzero_exit_even_with_success_marker(self):
        with patch.object(build_release.subprocess, "run", side_effect=self.run_with_result(self.good_result(), 1)):
            with self.assertRaises(RuntimeError):
                build_release.smoke_test(Path("/fake app/OIF-Foundations.exe"))

    def test_timeout_aborts_release(self):
        with patch.object(build_release.subprocess, "run", side_effect=subprocess.TimeoutExpired("app", 180)):
            with self.assertRaises(subprocess.TimeoutExpired):
                build_release.smoke_test(Path("/fake app/OIF-Foundations.exe"))

    def test_failed_smoke_does_not_create_archive_or_checksum(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "pyproject.toml").write_text('[project]\nversion = "1.2.3"\n', encoding="utf-8")
            executable = root / "dist" / build_release.APP_NAME / f"{build_release.APP_NAME}.exe"
            executable.parent.mkdir(parents=True)
            executable.touch()
            with patch.object(build_release, "ROOT", root), patch.object(
                build_release.platform, "system", return_value="Windows",
            ), patch.object(build_release.platform, "machine", return_value="AMD64"), patch.object(
                build_release.subprocess, "run",
            ), patch.object(build_release, "smoke_test", side_effect=RuntimeError("broken package")):
                with self.assertRaisesRegex(RuntimeError, "broken package"):
                    build_release.build("windows-x64")
            self.assertEqual(list((root / "release").iterdir()), [])

    def test_platform_mismatch_stops_before_pyinstaller(self):
        with patch.object(build_release.platform, "system", return_value="Darwin"), patch.object(
            build_release.platform, "machine", return_value="arm64",
        ), patch.object(build_release.subprocess, "run") as run:
            with self.assertRaisesRegex(SystemExit, "Expected macos-x64, running on macos-arm64"):
                build_release.build("macos-x64")
            run.assert_not_called()

    def test_windowed_entry_writes_error_json_without_opening_gui(self):
        with tempfile.TemporaryDirectory() as directory:
            result_path = Path(directory) / "smoke.json"
            with patch.object(oif_desktop_entry, "smoke_test", side_effect=ImportError("missing dependency")), patch(
                "sys.stdout", None,
            ):
                status = oif_desktop_entry.main(["--smoke-test", "--smoke-result", str(result_path)])
            self.assertEqual(status, 1)
            result = json.loads(result_path.read_text(encoding="utf-8"))
            self.assertEqual(result["status"], "error")
            self.assertIn("ImportError: missing dependency", result["error"])


if __name__ == "__main__":
    unittest.main()
