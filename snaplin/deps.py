"""Stdlib-only Linux system dependency checker and installer for SnapLin."""

from __future__ import annotations

import argparse
import importlib
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from typing import Callable, Optional


@dataclass(frozen=True)
class DependencyStatus:
    name: str
    installed: bool
    detail: str = ""


DISTRO_PACKAGES: dict[str, list[str]] = {
    "apt": [
        "python3",
        "python3-gi",
        "python3-gi-cairo",
        "python3-pil",
        "gir1.2-gtk-4.0",
        "gir1.2-adw-1",
        "gir1.2-pango-1.0",
        "gir1.2-gstreamer-1.0",
        "gstreamer1.0-tools",
        "gstreamer1.0-plugins-base",
        "gstreamer1.0-plugins-good",
        "gstreamer1.0-plugins-ugly",
        "gstreamer1.0-libav",
        "ffmpeg",
        "xclip",
        "wl-clipboard",
    ],
    "dnf": [
        "python3",
        "python3-gobject",
        "python3-cairo",
        "python3-pillow",
        "gtk4",
        "libadwaita",
        "pango",
        "gstreamer1",
        "gstreamer1-plugins-base",
        "gstreamer1-plugins-good",
        "gstreamer1-plugins-ugly-free",
        "gstreamer1-libav",
        "ffmpeg",
        "xclip",
        "wl-clipboard",
    ],
    "pacman": [
        "python",
        "python-gobject",
        "python-cairo",
        "python-pillow",
        "gtk4",
        "libadwaita",
        "pango",
        "gstreamer",
        "gst-plugins-base",
        "gst-plugins-good",
        "gst-plugins-ugly",
        "gst-libav",
        "ffmpeg",
        "xclip",
        "wl-clipboard",
    ],
    "zypper": [
        "python3",
        "python3-gobject",
        "python3-gobject-cairo",
        "python3-Pillow",
        "typelib-1_0-Gtk-4_0",
        "typelib-1_0-Adw-1",
        "typelib-1_0-Pango-1_0",
        "gstreamer",
        "gstreamer-plugins-base",
        "gstreamer-plugins-good",
        "gstreamer-plugins-ugly",
        "gstreamer-plugins-libav",
        "ffmpeg",
        "xclip",
        "wl-clipboard",
    ],
}


def detect_package_manager(which: Callable[[str], Optional[str]] = shutil.which) -> Optional[str]:
    """Detect supported Linux package manager ('apt', 'dnf', 'pacman', 'zypper')."""
    if which("apt-get"):
        return "apt"
    if which("dnf"):
        return "dnf"
    if which("pacman"):
        return "pacman"
    if which("zypper"):
        return "zypper"
    return None


def build_install_command(
    pkg_mgr: str,
    *,
    use_pkexec: bool = False,
    is_root: bool = False,
) -> list[str]:
    """Build a single-invocation system package installation command for pkg_mgr."""
    if pkg_mgr not in DISTRO_PACKAGES:
        raise ValueError(f"Unsupported package manager: {pkg_mgr!r}")

    pkgs = DISTRO_PACKAGES[pkg_mgr]
    if pkg_mgr == "apt":
        pkg_str = " ".join(pkgs)
        inner = ["sh", "-c", f"apt-get update && apt-get install -y {pkg_str}"]
    elif pkg_mgr == "dnf":
        inner = ["dnf", "install", "-y", *pkgs]
    elif pkg_mgr == "pacman":
        inner = ["pacman", "-S", "--needed", "--noconfirm", *pkgs]
    else:  # zypper
        inner = ["zypper", "--non-interactive", "install", *pkgs]

    if is_root:
        return inner
    if use_pkexec:
        return ["pkexec", *inner]
    return ["sudo", *inner]


def _check_gi_namespace(ns: str, version: str) -> DependencyStatus:
    label = f"{ns} {version}"
    try:
        gi = importlib.import_module("gi")
        gi.require_version(ns, version)
        importlib.import_module(f"gi.repository.{ns}")
        return DependencyStatus(name=label, installed=True, detail="ok")
    except Exception as exc:
        return DependencyStatus(name=label, installed=False, detail=str(exc))


def _check_python_module(mod_name: str, label: str) -> DependencyStatus:
    try:
        importlib.import_module(mod_name)
        return DependencyStatus(name=label, installed=True, detail="ok")
    except Exception as exc:
        return DependencyStatus(name=label, installed=False, detail=str(exc))


def _check_binary(bin_name: str, which: Callable[[str], Optional[str]] = shutil.which) -> DependencyStatus:
    found = which(bin_name)
    return DependencyStatus(name=bin_name, installed=bool(found), detail=found or "not found")


def check_dependencies(which: Callable[[str], Optional[str]] = shutil.which) -> list[DependencyStatus]:
    """Check all required Python, GTK4/Libadwaita, GStreamer, and CLI dependencies."""
    statuses: list[DependencyStatus] = []

    gi_status = _check_python_module("gi", "PyGObject (gi)")
    statuses.append(gi_status)
    if gi_status.installed:
        for ns, ver in (
            ("Gtk", "4.0"),
            ("Adw", "1"),
            ("Pango", "1.0"),
            ("PangoCairo", "1.0"),
            ("Gst", "1.0"),
        ):
            statuses.append(_check_gi_namespace(ns, ver))
    else:
        for ns, ver in (
            ("Gtk", "4.0"),
            ("Adw", "1"),
            ("Pango", "1.0"),
            ("PangoCairo", "1.0"),
            ("Gst", "1.0"),
        ):
            statuses.append(DependencyStatus(name=f"{ns} {ver}", installed=False, detail="gi missing"))

    statuses.append(_check_python_module("cairo", "PyCairo (cairo)"))
    statuses.append(_check_python_module("PIL", "Pillow (PIL)"))

    for tool in ("ffmpeg", "ffprobe", "gst-inspect-1.0"):
        statuses.append(_check_binary(tool, which=which))

    clip_found = which("xclip") or which("wl-copy")
    statuses.append(
        DependencyStatus(
            name="xclip / wl-clipboard",
            installed=bool(clip_found),
            detail=clip_found or "not found",
        )
    )
    return statuses


def missing_dependencies(statuses: Optional[list[DependencyStatus]] = None) -> list[DependencyStatus]:
    items = statuses if statuses is not None else check_dependencies()
    return [s for s in items if not s.installed]


def ensure_dependencies(*, auto_install: bool = True, quiet: bool = False) -> int:
    """Verify SnapLin system dependencies and optionally install missing ones via distro package manager."""
    missing = missing_dependencies()
    if not missing:
        if not quiet:
            print("Todas as dependências do sistema já estão instaladas.")
        return 0

    if not quiet:
        print("Dependências pendentes detectadas:")
        for item in missing:
            print(f"  - {item.name}")

    if not auto_install:
        return 1

    pkg_mgr = detect_package_manager()
    if pkg_mgr is None:
        print(
            "Erro: gerenciador de pacotes não identificado (apt, dnf, pacman, zypper). "
            "Instale as dependências manualmente conforme o README.md.",
            file=sys.stderr,
        )
        return 1

    is_root = hasattr(os, "geteuid") and os.geteuid() == 0
    has_tty = sys.stdin.isatty()
    has_display = bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
    use_pkexec = (not is_root) and (not has_tty) and has_display and bool(shutil.which("pkexec"))

    cmd = build_install_command(pkg_mgr, use_pkexec=use_pkexec, is_root=is_root)
    if not quiet:
        print(f"Instalando dependências via {pkg_mgr}: {' '.join(cmd)}")

    proc = subprocess.run(cmd, check=False)
    if proc.returncode != 0:
        print(f"Falha ao instalar dependências (código {proc.returncode}).", file=sys.stderr)
        return proc.returncode

    still_missing = missing_dependencies()
    if still_missing:
        print("Algumas dependências ainda estão ausentes após a instalação:", file=sys.stderr)
        for item in still_missing:
            print(f"  - {item.name}: {item.detail}", file=sys.stderr)
        return 1

    if not quiet:
        print("Dependências instaladas com sucesso!")
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="snaplin-deps", description="SnapLin dependency checker/installer")
    parser.add_argument("--check", action="store_true", help="Only check dependencies without installing")
    parser.add_argument("--install", action="store_true", help="Check and install missing system dependencies")
    parser.add_argument("--print-cmd", action="store_true", help="Print detected package install command and exit")
    args = parser.parse_args(argv)

    if args.print_cmd:
        mgr = detect_package_manager()
        if not mgr:
            return 1
        print(" ".join(build_install_command(mgr)))
        return 0

    if args.check or not args.install:
        return ensure_dependencies(auto_install=False)
    return ensure_dependencies(auto_install=True)


if __name__ == "__main__":
    raise SystemExit(main())
