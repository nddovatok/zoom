import tempfile
import unittest
from pathlib import Path
from unittest import mock

import updater_runner


class TransactionalInstallTests(unittest.TestCase):
    def test_install_then_rollback_restores_old_files_and_removes_new_files(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            root, stage, backup = base / "app", base / "stage", base / "backup"
            root.mkdir()
            stage.mkdir()
            backup.mkdir()
            (root / "bot.py").write_text("old bot\n", encoding="utf-8")
            (stage / "bot.py").write_text("new bot\n", encoding="utf-8")
            (stage / "new_module.py").write_text("new module\n", encoding="utf-8")
            journal = []

            updater_runner.install(stage, root, backup, journal)
            self.assertEqual((root / "bot.py").read_text(encoding="utf-8"), "new bot\n")
            self.assertTrue((root / "new_module.py").is_file())

            updater_runner.rollback(root, backup, journal)
            self.assertEqual((root / "bot.py").read_text(encoding="utf-8"), "old bot\n")
            self.assertFalse((root / "new_module.py").exists())

    def test_partial_install_failure_can_be_rolled_back(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            root, stage, backup = base / "app", base / "stage", base / "backup"
            root.mkdir()
            stage.mkdir()
            backup.mkdir()
            for name in ("a.py", "b.py"):
                (root / name).write_text("old " + name, encoding="utf-8")
                (stage / name).write_text("new " + name, encoding="utf-8")

            real_replace = updater_runner.os.replace

            def replace_with_failure(source, destination):
                if Path(destination).name == "b.py":
                    raise OSError("simulated replace failure")
                return real_replace(source, destination)

            journal = []
            with mock.patch.object(updater_runner.os, "replace", side_effect=replace_with_failure):
                with self.assertRaises(OSError):
                    updater_runner.install(stage, root, backup, journal)
            updater_runner.rollback(root, backup, journal)
            self.assertEqual((root / "a.py").read_text(encoding="utf-8"), "old a.py")
            self.assertEqual((root / "b.py").read_text(encoding="utf-8"), "old b.py")

    def test_new_application_must_pass_startup_marker(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "desktop_app.py").write_text("pass\n", encoding="utf-8")
            process = mock.Mock()
            process.poll.return_value = None

            def start(*args, **kwargs):
                Path(kwargs["env"]["ZOOM_UPDATE_HEALTHCHECK"]).write_text("ready", encoding="utf-8")
                return process

            with mock.patch.object(updater_runner.subprocess, "Popen", side_effect=start):
                started = updater_runner._launch_and_check("python", root, root / "ready.marker")
            self.assertIs(started, process)

    def test_main_keeps_new_version_after_successful_startup_check(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            root, stage = base / "app", base / "stage"
            root.mkdir()
            stage.mkdir()
            (root / "desktop_app.py").write_text("old app\\n", encoding="utf-8")
            (root / "bot.py").write_text("old bot\\n", encoding="utf-8")
            (stage / "desktop_app.py").write_text("new app\\n", encoding="utf-8")
            (stage / "bot.py").write_text("new bot\\n", encoding="utf-8")
            marker = stage / "ready.marker"
            args = ["updater_runner.py", str(root), str(stage), "1234", "python", str(marker)]
            with mock.patch.object(updater_runner.sys, "argv", args), \
                 mock.patch.object(updater_runner, "wait_for_parent"), \
                 mock.patch.object(updater_runner, "_launch_and_check", return_value=mock.Mock()):
                self.assertEqual(updater_runner.main(), 0)
            self.assertEqual((root / "desktop_app.py").read_text(encoding="utf-8"), "new app\\n")
            self.assertEqual((root / "bot.py").read_text(encoding="utf-8"), "new bot\\n")

    def test_main_rolls_back_and_restarts_previous_version_when_health_check_fails(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            root, stage = base / "app", base / "stage"
            root.mkdir()
            stage.mkdir()
            (root / "desktop_app.py").write_text("old app\\n", encoding="utf-8")
            (root / "bot.py").write_text("old bot\\n", encoding="utf-8")
            (stage / "desktop_app.py").write_text("new app\\n", encoding="utf-8")
            (stage / "bot.py").write_text("new bot\\n", encoding="utf-8")
            args = ["updater_runner.py", str(root), str(stage), "1234", "python", str(stage / "marker")]
            with mock.patch.object(updater_runner.sys, "argv", args), \
                 mock.patch.object(updater_runner, "wait_for_parent"), \
                 mock.patch.object(updater_runner, "_launch_and_check", side_effect=RuntimeError("health failed")), \
                 mock.patch.object(updater_runner.subprocess, "Popen") as restart:
                self.assertEqual(updater_runner.main(), 1)
            self.assertEqual((root / "desktop_app.py").read_text(encoding="utf-8"), "old app\\n")
            self.assertEqual((root / "bot.py").read_text(encoding="utf-8"), "old bot\\n")
            self.assertTrue((root / "logs" / "update-error.log").is_file())
            restart.assert_called_once()


    def test_failed_rollback_retains_backup_and_does_not_restart_partial_install(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            root, stage, backup = base / "app", base / "stage", base / "rollback-copy"
            root.mkdir()
            stage.mkdir()
            backup.mkdir()
            (root / "desktop_app.py").write_text("old app\n", encoding="utf-8")
            (root / "bot.py").write_text("old bot\n", encoding="utf-8")
            (stage / "desktop_app.py").write_text("new app\n", encoding="utf-8")
            (stage / "bot.py").write_text("new bot\n", encoding="utf-8")
            args = ["updater_runner.py", str(root), str(stage), "1234", "python", str(stage / "marker")]
            with mock.patch.object(updater_runner.sys, "argv", args), \
                 mock.patch.object(updater_runner, "wait_for_parent"), \
                 mock.patch.object(updater_runner.tempfile, "mkdtemp", return_value=str(backup)), \
                 mock.patch.object(updater_runner, "_launch_and_check", side_effect=RuntimeError("health failed")), \
                 mock.patch.object(updater_runner, "rollback", side_effect=OSError("restore failed")), \
                 mock.patch.object(updater_runner.subprocess, "Popen") as restart:
                self.assertEqual(updater_runner.main(), 1)
            self.assertTrue((backup / "desktop_app.py").is_file())
            self.assertTrue((backup / "bot.py").is_file())
            self.assertIn(str(backup), (root / "logs" / "update-error.log").read_text(encoding="utf-8"))
            restart.assert_not_called()
    def test_old_version_restart_failure_is_logged_after_successful_rollback(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            root, stage = base / "app", base / "stage"
            root.mkdir()
            stage.mkdir()
            (root / "desktop_app.py").write_text("old app\n", encoding="utf-8")
            (root / "bot.py").write_text("old bot\n", encoding="utf-8")
            (stage / "desktop_app.py").write_text("new app\n", encoding="utf-8")
            (stage / "bot.py").write_text("new bot\n", encoding="utf-8")
            args = ["updater_runner.py", str(root), str(stage), "1234", "python", str(stage / "marker")]
            with mock.patch.object(updater_runner.sys, "argv", args), \
                 mock.patch.object(updater_runner, "wait_for_parent"), \
                 mock.patch.object(updater_runner, "_launch_and_check", side_effect=RuntimeError("health failed")), \
                 mock.patch.object(updater_runner.subprocess, "Popen", side_effect=OSError("spawn failed")):
                self.assertEqual(updater_runner.main(), 1)
            self.assertEqual((root / "desktop_app.py").read_text(encoding="utf-8"), "old app\n")
            self.assertEqual((root / "bot.py").read_text(encoding="utf-8"), "old bot\n")
            report = (root / "logs" / "update-error.log").read_text(encoding="utf-8")
            self.assertIn("Previous version could not be restarted (OSError)", report)

    def test_rollback_area_creation_failure_restarts_untouched_old_application(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            root, stage = base / "app", base / "stage"
            root.mkdir()
            stage.mkdir()
            app = root / "desktop_app.py"
            app.write_text("old app\n", encoding="utf-8")
            args = ["updater_runner.py", str(root), str(stage), "1234", "python", str(stage / "marker")]
            with mock.patch.object(updater_runner.sys, "argv", args), \
                 mock.patch.object(updater_runner, "wait_for_parent"), \
                 mock.patch.object(updater_runner.tempfile, "mkdtemp", side_effect=OSError("disk full")), \
                 mock.patch.object(updater_runner.subprocess, "Popen") as restart:
                self.assertEqual(updater_runner.main(), 1)
            self.assertEqual(app.read_text(encoding="utf-8"), "old app\n")
            self.assertIn("previous application version was restored",
                          (root / "logs" / "update-error.log").read_text(encoding="utf-8"))
            restart.assert_called_once()

    def test_startup_failure_terminates_new_process(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "desktop_app.py").write_text("pass\n", encoding="utf-8")
            process = mock.Mock()
            process.poll.return_value = None
            with mock.patch.object(updater_runner.subprocess, "Popen", return_value=process), mock.patch.object(
                updater_runner, "STARTUP_TIMEOUT_S", 0
            ):
                with self.assertRaises(TimeoutError):
                    updater_runner._launch_and_check("python", root, root / "missing.marker")
            process.terminate.assert_called_once()


if __name__ == "__main__":
    unittest.main()
