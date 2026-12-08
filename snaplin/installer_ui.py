"""Visual GTK4/Adwaita + CLI progress installer for SnapLin."""

from __future__ import annotations

import argparse
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Callable, Optional

# Ensure repository root is importable when executed directly by install.sh
_REPO_DEFAULT = Path(__file__).resolve().parent.parent
if str(_REPO_DEFAULT) not in sys.path:
    sys.path.insert(0, str(_REPO_DEFAULT))

from snaplin import APP_ID  # noqa: E402
from snaplin.i18n import set_language, tr  # noqa: E402
from snaplin.system import escape_desktop_exec_arg  # noqa: E402

INSTALL_STEP_KEYS: tuple[str, ...] = (
    "inst_step_dirs",
    "inst_step_bin",
    "inst_step_icon",
    "inst_step_desktop",
    "inst_step_cache",
)


def _make_executable(path: Path) -> None:
    if path.exists():
        mode = path.stat().st_mode
        path.chmod(mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def stop_running_snaplin(timeout_sec: float = 1.5) -> bool:
    """Stop any running single-instance SnapLin process over session D-Bus so updates take effect."""
    try:
        import gi

        gi.require_version("Gio", "2.0")
        from gi.repository import Gio, GLib

        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        res = bus.call_sync(
            "org.freedesktop.DBus",
            "/org/freedesktop/DBus",
            "org.freedesktop.DBus",
            "NameHasOwner",
            GLib.Variant("(s)", (APP_ID,)),
            GLib.VariantType.new("(b)"),
            Gio.DBusCallFlags.NONE,
            300,
            None,
        )
        if not bool(res.unpack()[0]):
            return False

        obj_path = "/" + APP_ID.replace(".", "/")
        bus.call_sync(
            APP_ID,
            obj_path,
            "org.gtk.Actions",
            "Activate",
            GLib.Variant("(sava{sv})", ("quit", [], {})),
            None,
            Gio.DBusCallFlags.NONE,
            500,
            None,
        )

        deadline = time.monotonic() + max(0.2, float(timeout_sec))
        while time.monotonic() < deadline:
            chk = bus.call_sync(
                "org.freedesktop.DBus",
                "/org/freedesktop/DBus",
                "org.freedesktop.DBus",
                "NameHasOwner",
                GLib.Variant("(s)", (APP_ID,)),
                GLib.VariantType.new("(b)"),
                Gio.DBusCallFlags.NONE,
                200,
                None,
            )
            if not bool(chk.unpack()[0]):
                return True
            time.sleep(0.08)
        return True
    except Exception:
        return False


def perform_install_step(
    step_index: int,
    repo_root: Path,
    *,
    home_dir: Optional[Path] = None,
    state: Optional[dict[str, Path]] = None,
) -> dict[str, Path]:
    """Execute one discrete installation step (0..4) and return accumulated installed paths."""
    home = (home_dir or Path.home()).resolve()
    repo = repo_root.resolve()
    paths = state if state is not None else {}

    bin_dir = home / ".local" / "bin"
    apps_dir = home / ".local" / "share" / "applications"
    icon_dir = home / ".local" / "share" / "icons" / "hicolor" / "scalable" / "apps"
    captures_dir = home / "Pictures" / "snapLin"

    if step_index == 0:
        for d in (bin_dir, apps_dir, icon_dir, captures_dir):
            d.mkdir(parents=True, exist_ok=True)
        paths["bin_dir"] = bin_dir
        paths["apps_dir"] = apps_dir
        paths["icon_dir"] = icon_dir
        paths["captures_dir"] = captures_dir
    elif step_index == 1:
        bin_dir.mkdir(parents=True, exist_ok=True)
        src_snaplin = repo / "bin" / "snaplin"
        _make_executable(src_snaplin)
        dst_bin = bin_dir / "snaplin"
        if dst_bin.exists() or dst_bin.is_symlink():
            dst_bin.unlink()
        dst_bin.symlink_to(src_snaplin)
        paths["bin_exec"] = dst_bin
    elif step_index == 2:
        icon_dir.mkdir(parents=True, exist_ok=True)
        src_icon = repo / "snaplin" / "assets" / "icons" / "hicolor" / "scalable" / "apps" / f"{APP_ID}.svg"
        dst_icon = icon_dir / f"{APP_ID}.svg"
        shutil.copy2(src_icon, dst_icon)
        paths["icon_file"] = dst_icon
    elif step_index == 3:
        apps_dir.mkdir(parents=True, exist_ok=True)
        tpl = (repo / "data" / f"{APP_ID}.desktop.in").read_text(encoding="utf-8")
        exec_token = escape_desktop_exec_arg(str(bin_dir / "snaplin"))
        rendered = tpl.replace("@EXEC@", exec_token)
        dst_desktop = apps_dir / f"{APP_ID}.desktop"
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=apps_dir,
            prefix=f".{APP_ID}.",
            suffix=".tmp",
            delete=False,
        ) as tf:
            tmp = Path(tf.name)
            try:
                tf.write(rendered)
                tf.flush()
                os.fsync(tf.fileno())
            except Exception:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass
                raise
        try:
            os.chmod(tmp, 0o644)
            os.replace(tmp, dst_desktop)
        except Exception:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            raise
        paths["desktop_file"] = dst_desktop
    elif step_index == 4:
        hicolor_dir = home / ".local" / "share" / "icons" / "hicolor"
        if shutil.which("gtk-update-icon-cache"):
            subprocess.run(
                ["gtk-update-icon-cache", "-f", "-t", str(hicolor_dir)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
        if shutil.which("update-desktop-database"):
            subprocess.run(
                ["update-desktop-database", str(apps_dir)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
        if home_dir is None:
            stop_running_snaplin()
    else:
        raise IndexError(f"Unknown install step: {step_index}")

    return paths


def run_full_install(
    repo_root: Path,
    *,
    home_dir: Optional[Path] = None,
    on_step: Optional[Callable[[int, int, str], None]] = None,
    step_delay_sec: float = 0.0,
) -> dict[str, Path]:
    """Run all 5 installation steps synchronously, calling on_step(idx, total, msg) before each."""
    state: dict[str, Path] = {}
    total = len(INSTALL_STEP_KEYS)
    for idx, key in enumerate(INSTALL_STEP_KEYS):
        if on_step is not None:
            on_step(idx, total, tr(key))
        perform_install_step(idx, repo_root, home_dir=home_dir, state=state)
        if step_delay_sec > 0:
            time.sleep(step_delay_sec)
    return state


def _run_headless_install(repo_root: Path) -> int:
    def render_progress(idx: int, total: int, msg: str) -> None:
        pct = int(round(((idx + 1) / total) * 100))
        filled = int(round((pct / 100) * 20))
        bar = "█" * filled + "░" * (20 - filled)
        print(f"  [{bar}] {pct:3d}%  {msg}", flush=True)

    print(f"=== {tr('inst_title')} ===", flush=True)
    paths = run_full_install(repo_root, on_step=render_progress)
    print(f"\n{tr('inst_done', dir=str(paths['captures_dir']))}")
    print(f"- Executável / Launcher: {paths['bin_exec']}")
    print(f"- Atalho / Desktop file: {paths['desktop_file']}")
    return 0


def _run_gui_install(repo_root: Path) -> int:
    import gi

    gi.require_version("Gtk", "4.0")
    gi.require_version("Gdk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Adw, Gdk, GLib, Gtk

    from snaplin.branding import create_brand_icon_widget

    class InstallerApp(Adw.Application):
        def __init__(self) -> None:
            super().__init__(application_id="io.github.snaplin.Installer")
            self._win: Optional[Gtk.ApplicationWindow] = None
            self._installed_paths: dict[str, Path] = {}

        def do_startup(self) -> None:
            Adw.Application.do_startup(self)
            sm = Adw.StyleManager.get_default()
            sm.set_color_scheme(Adw.ColorScheme.FORCE_DARK)
            display = Gdk.Display.get_default()
            if display is not None:
                css_path = repo_root / "snaplin" / "ui" / "style.css"
                if css_path.exists():
                    prov = Gtk.CssProvider()
                    prov.load_from_path(str(css_path))
                    Gtk.StyleContext.add_provider_for_display(
                        display, prov, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
                    )

        def do_activate(self) -> None:
            if self._win is not None:
                self._win.present()
                return

            win = Gtk.ApplicationWindow(application=self, title=tr("inst_title"))
            win.set_decorated(True)
            win.set_resizable(False)
            win.set_default_size(500, 320)
            self._win = win

            card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
            card.add_css_class("snaplin-splash-card")
            card.set_margin_top(12)
            card.set_margin_bottom(12)
            card.set_margin_start(12)
            card.set_margin_end(12)

            logo = create_brand_icon_widget(80)
            logo.set_halign(Gtk.Align.CENTER)
            card.append(logo)

            title = Gtk.Label(label=tr("app_name"))
            title.add_css_class("snaplin-splash-title")
            card.append(title)

            sub = Gtk.Label(label=tr("inst_subtitle"), wrap=True)
            sub.add_css_class("snaplin-splash-tagline")
            sub.set_justify(Gtk.Justification.CENTER)
            card.append(sub)

            pbar = Gtk.ProgressBar()
            pbar.add_css_class("snaplin-progress")
            pbar.set_fraction(0.05)
            card.append(pbar)

            status_lbl = Gtk.Label(label=tr("inst_step_dirs"), wrap=True)
            status_lbl.add_css_class("snaplin-splash-status")
            status_lbl.set_justify(Gtk.Justification.CENTER)
            card.append(status_lbl)

            btn_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            btn_box.set_halign(Gtk.Align.CENTER)
            btn_box.set_margin_top(6)
            btn_box.set_visible(False)

            btn_launch = Gtk.Button(label=tr("inst_btn_launch"))
            btn_launch.add_css_class("capture-primary-btn")

            def _resolved_exe() -> str:
                return str(self._installed_paths.get("bin_exec") or (repo_root / "bin" / "snaplin"))

            def launch_app(_b) -> None:
                try:
                    subprocess.Popen([_resolved_exe()], start_new_session=True)
                except Exception:
                    pass
                win.close()

            btn_launch.connect("clicked", launch_app)

            btn_settings = Gtk.Button(label=tr("inst_btn_settings"))
            btn_settings.add_css_class("capture-editor-btn")

            def open_settings_app(_b) -> None:
                try:
                    subprocess.Popen([_resolved_exe(), "--settings"], start_new_session=True)
                except Exception:
                    pass
                win.close()

            btn_settings.connect("clicked", open_settings_app)

            btn_close = Gtk.Button(label=tr("inst_btn_close"))
            btn_close.connect("clicked", lambda _b: win.close())

            btn_box.append(btn_launch)
            btn_box.append(btn_settings)
            btn_box.append(btn_close)
            card.append(btn_box)

            win.set_child(card)
            win.present()

            def on_step(idx: int, total: int, msg: str) -> None:
                frac = (idx + 0.65) / total
                GLib.idle_add(self._update_progress, pbar, status_lbl, frac, msg)

            def worker() -> None:
                try:
                    paths = run_full_install(repo_root, on_step=on_step, step_delay_sec=0.22)
                    self._installed_paths = paths
                    done_msg = tr("inst_done", dir=str(paths["captures_dir"]))
                    GLib.idle_add(
                        self._on_finished, pbar, status_lbl, btn_box, done_msg, True, btn_launch, btn_settings
                    )
                except Exception as exc:
                    err_msg = tr("inst_error", error=exc)
                    GLib.idle_add(
                        self._on_finished, pbar, status_lbl, btn_box, err_msg, False, btn_launch, btn_settings
                    )

            threading.Thread(target=worker, daemon=True).start()

        @staticmethod
        def _update_progress(pbar: Gtk.ProgressBar, lbl: Gtk.Label, frac: float, msg: str) -> bool:
            pbar.set_fraction(max(0.0, min(1.0, frac)))
            lbl.set_text(msg)
            return False

        @staticmethod
        def _on_finished(
            pbar: Gtk.ProgressBar,
            lbl: Gtk.Label,
            btn_box: Gtk.Box,
            msg: str,
            ok: bool,
            btn_launch: Gtk.Button,
            btn_settings: Gtk.Button,
        ) -> bool:
            pbar.set_fraction(1.0 if ok else 0.0)
            lbl.set_text(msg)
            btn_launch.set_visible(ok)
            btn_settings.set_visible(ok)
            btn_box.set_visible(True)
            return False

    app = InstallerApp()
    return app.run([sys.argv[0]])


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="snaplin-installer", description="SnapLin Installer")
    parser.add_argument("repo_root", nargs="?", default=str(_REPO_DEFAULT))
    parser.add_argument("--headless", action="store_true", help="Run installation without GUI")
    parser.add_argument("--skip-deps", action="store_true", help="Skip system dependency check")
    args = parser.parse_args(argv)

    lang_env = (os.environ.get("LANG") or os.environ.get("LC_ALL") or "").lower()
    set_language("en_US" if lang_env.startswith("en") else "pt_BR")

    repo_root = Path(args.repo_root).resolve()
    has_display = bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
    if args.headless or not has_display:
        return _run_headless_install(repo_root)
    try:
        return _run_gui_install(repo_root)
    except Exception:
        return _run_headless_install(repo_root)


if __name__ == "__main__":
    raise SystemExit(main())
