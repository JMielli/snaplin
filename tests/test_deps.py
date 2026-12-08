"""Tests for stdlib-only SnapLin system dependency checker & package manager builder."""

import subprocess
import sys
import unittest
from pathlib import Path

from snaplin.deps import (
    DISTRO_PACKAGES,
    DependencyStatus,
    build_install_command,
    check_dependencies,
    detect_package_manager,
    missing_dependencies,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


class TestSystemDependencies(unittest.TestCase):
    def test_detect_package_manager(self):
        self.assertEqual(detect_package_manager(lambda cmd: "/usr/bin/apt-get" if cmd == "apt-get" else None), "apt")
        self.assertEqual(detect_package_manager(lambda cmd: "/usr/bin/dnf" if cmd == "dnf" else None), "dnf")
        self.assertEqual(detect_package_manager(lambda cmd: "/usr/bin/pacman" if cmd == "pacman" else None), "pacman")
        self.assertEqual(detect_package_manager(lambda cmd: "/usr/bin/zypper" if cmd == "zypper" else None), "zypper")
        self.assertIsNone(detect_package_manager(lambda _cmd: None))

    def test_build_install_command_per_distro_and_elevation(self):
        for mgr in ("apt", "dnf", "pacman", "zypper"):
            self.assertIn("ffmpeg", DISTRO_PACKAGES[mgr])
            cmd_sudo = build_install_command(mgr)
            self.assertEqual(cmd_sudo[0], "sudo")
            cmd_pkexec = build_install_command(mgr, use_pkexec=True)
            self.assertEqual(cmd_pkexec[0], "pkexec")
            cmd_root = build_install_command(mgr, is_root=True)
            self.assertNotIn(cmd_root[0], ("sudo", "pkexec"))

        apt_root = build_install_command("apt", is_root=True)
        self.assertEqual(apt_root[:2], ["sh", "-c"])
        self.assertIn("apt-get update && apt-get install -y", apt_root[2])
        self.assertIn("gir1.2-gtk-4.0", apt_root[2])

        with self.assertRaises(ValueError):
            build_install_command("unknown-pkg")

    def test_check_dependencies_and_missing_filter(self):
        statuses = check_dependencies()
        names = {s.name for s in statuses}
        for expected in ("PyGObject (gi)", "Gtk 4.0", "Adw 1", "PyCairo (cairo)", "Pillow (PIL)", "ffmpeg"):
            self.assertIn(expected, names)
        for s in statuses:
            self.assertIsInstance(s, DependencyStatus)

        fake = [
            DependencyStatus("ok_pkg", True, "ok"),
            DependencyStatus("missing_pkg", False, "not found"),
        ]
        self.assertEqual([m.name for m in missing_dependencies(fake)], ["missing_pkg"])

    def test_deps_cli_check_runs_standalone(self):
        proc = subprocess.run(
            [sys.executable, str(REPO_ROOT / "snaplin" / "deps.py"), "--check"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        # In this environment all deps are installed (0) or missing are reported cleanly (1)
        self.assertIn(proc.returncode, (0, 1))
        self.assertTrue(proc.stdout.strip())


if __name__ == "__main__":
    unittest.main()
