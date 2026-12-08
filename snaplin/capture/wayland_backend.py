"""Wayland capture backend via XDG Desktop Portals (Screenshot & ScreenCast + PipeWire)."""

from __future__ import annotations

import os
import secrets
import threading
from pathlib import Path
from typing import Optional
from urllib.parse import unquote, urlparse

from snaplin.capture.base import MonitorInfo, WindowInfo
from snaplin.models.frame import CaptureFrame, Rect

PORTAL_BUS = "org.freedesktop.portal.Desktop"
PORTAL_PATH = "/org/freedesktop/portal/desktop"
PORTAL_REQUEST_IFACE = "org.freedesktop.portal.Request"
PORTAL_SCREENSHOT_IFACE = "org.freedesktop.portal.Screenshot"
PORTAL_SCREENCAST_IFACE = "org.freedesktop.portal.ScreenCast"
PORTAL_SESSION_IFACE = "org.freedesktop.portal.Session"


class PortalCancelledError(RuntimeError):
    """Portal dialog was cancelled by the user (response == 1)."""


class PortalDeniedError(RuntimeError):
    """Portal permission was denied or ended abnormally (response == 2)."""


class WaylandPortalBackend:
    """XDG Desktop Portal Screenshot + ScreenCast/PipeWire capture adapter."""

    @property
    def name(self) -> str:
        return "wayland-portal"

    def list_monitors(self) -> list[MonitorInfo]:
        # Wayland portals handle monitor selection interactively inside the compositor.
        return []

    def list_windows(self) -> list[WindowInfo]:
        return []

    def _call_portal_request(
        self,
        interface: str,
        method: str,
        params_builder,
        timeout_sec: float = 60.0,
    ) -> tuple[int, dict]:
        import gi

        gi.require_version("Gio", "2.0")
        from gi.repository import Gio, GLib

        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        sender = bus.get_unique_name().lstrip(":").replace(".", "_")
        token = f"snaplin_{secrets.token_hex(8)}"
        expected_path = f"/org/freedesktop/portal/desktop/request/{sender}/{token}"

        result_box: dict = {}
        loop = GLib.MainLoop()

        def on_response(_conn, _sender, _path, _iface, _sig, params):
            code, results = params.unpack()
            result_box["code"] = int(code)
            result_box["results"] = dict(results)
            loop.quit()

        sub_id = bus.signal_subscribe(
            PORTAL_BUS,
            PORTAL_REQUEST_IFACE,
            "Response",
            expected_path,
            None,
            Gio.DBusSignalFlags.NO_MATCH_RULE,
            on_response,
        )

        def on_timeout():
            result_box["timeout"] = True
            loop.quit()
            return False

        timeout_id = GLib.timeout_add(int(timeout_sec * 1000), on_timeout)
        try:
            proxy = Gio.DBusProxy.new_sync(
                bus, Gio.DBusProxyFlags.NONE, None, PORTAL_BUS, PORTAL_PATH, interface, None
            )
            proxy.call_sync(method, params_builder(token), Gio.DBusCallFlags.NONE, -1, None)
            loop.run()
        finally:
            GLib.source_remove(timeout_id)
            bus.signal_unsubscribe(sub_id)

        if result_box.get("timeout"):
            raise TimeoutError(f"Portal request {interface}.{method} timed out.")
        return result_box.get("code", 2), result_box.get("results", {})

    def capture_screenshot_portal(self, *, interactive: bool = True, parent_window: str = "") -> CaptureFrame:
        from gi.repository import GLib

        def build_params(token: str):
            opts = {
                "handle_token": GLib.Variant("s", token),
                "modal": GLib.Variant("b", False),
                "interactive": GLib.Variant("b", interactive),
            }
            return GLib.Variant("(sa{sv})", (parent_window, opts))

        code, results = self._call_portal_request(PORTAL_SCREENSHOT_IFACE, "Screenshot", build_params)
        if code == 1:
            raise PortalCancelledError("Screenshot cancelled by user.")
        if code != 0:
            raise PortalDeniedError(f"Screenshot portal denied (code={code}).")

        uri = results.get("uri")
        if not uri:
            raise RuntimeError("Screenshot portal did not return a URI.")
        parsed = urlparse(uri)
        file_path = Path(unquote(parsed.path))
        # Never delete or move the portal-managed file; decode by content only.
        raw_bytes = file_path.read_bytes()
        return CaptureFrame.from_png_bytes(
            raw_bytes,
            source_kind="wayland-screenshot",
            metadata={"portal_uri": uri},
        )

    def open_screencast_session(
        self,
        *,
        source_types: int = 1 | 2,  # 1=Monitor, 2=Window
        cursor_mode: int = 2,  # 1=Hidden, 2=Embedded
        restore_token: str = "",
        parent_window: str = "",
    ) -> dict:
        """Open a ScreenCast portal session and return {session_handle, node_id, pw_fd, restore_token}."""
        import gi

        gi.require_version("Gio", "2.0")
        from gi.repository import Gio, GLib

        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        session_token = f"snaplin_sess_{secrets.token_hex(6)}"

        # 1. CreateSession
        code, res = self._call_portal_request(
            PORTAL_SCREENCAST_IFACE,
            "CreateSession",
            lambda tok: GLib.Variant(
                "(a{sv})",
                (
                    {
                        "handle_token": GLib.Variant("s", tok),
                        "session_handle_token": GLib.Variant("s", session_token),
                    },
                ),
            ),
        )
        if code == 1:
            raise PortalCancelledError("ScreenCast CreateSession cancelled.")
        if code != 0 or "session_handle" not in res:
            raise PortalDeniedError(f"ScreenCast CreateSession failed (code={code}).")
        session_handle = str(res["session_handle"])

        try:
            # 2. SelectSources
            sel_opts = {
                "types": GLib.Variant("u", source_types),
                "multiple": GLib.Variant("b", False),
                "cursor_mode": GLib.Variant("u", cursor_mode),
                "persist_mode": GLib.Variant("u", 2 if restore_token else 0),
            }
            if restore_token:
                sel_opts["restore_token"] = GLib.Variant("s", restore_token)

            code, _ = self._call_portal_request(
                PORTAL_SCREENCAST_IFACE,
                "SelectSources",
                lambda tok: GLib.Variant(
                    "(oa{sv})",
                    (session_handle, {**sel_opts, "handle_token": GLib.Variant("s", tok)}),
                ),
            )
            if code == 1:
                raise PortalCancelledError("ScreenCast source selection cancelled.")
            if code != 0:
                raise PortalDeniedError(f"ScreenCast SelectSources denied (code={code}).")

            # 3. Start
            code, start_res = self._call_portal_request(
                PORTAL_SCREENCAST_IFACE,
                "Start",
                lambda tok: GLib.Variant(
                    "(osa{sv})",
                    (session_handle, parent_window, {"handle_token": GLib.Variant("s", tok)}),
                ),
            )
            if code == 1:
                raise PortalCancelledError("ScreenCast start cancelled.")
            if code != 0:
                raise PortalDeniedError(f"ScreenCast start denied (code={code}).")

            streams = start_res.get("streams") or []
            if not streams:
                raise RuntimeError("ScreenCast portal returned zero PipeWire streams.")
            node_id = int(streams[0][0])
            new_restore = str(start_res.get("restore_token", ""))

            # 4. OpenPipeWireRemote (returns UNIX FD)
            proxy = Gio.DBusProxy.new_sync(
                bus, Gio.DBusProxyFlags.NONE, None, PORTAL_BUS, PORTAL_PATH, PORTAL_SCREENCAST_IFACE, None
            )
            ret, fd_list = proxy.call_with_unix_fd_list_sync(
                "OpenPipeWireRemote",
                GLib.Variant("(oa{sv})", (session_handle, {})),
                Gio.DBusCallFlags.NONE,
                -1,
                None,
                None,
            )
            fd_index = ret.unpack()[0]
            pw_fd = fd_list.get(fd_index)
            return {
                "session_handle": session_handle,
                "node_id": node_id,
                "pw_fd": pw_fd,
                "restore_token": new_restore,
            }
        except Exception:
            self.close_screencast_session(session_handle)
            raise

    def close_screencast_session(self, session_handle: str, pw_fd: Optional[int] = None) -> None:
        if pw_fd is not None:
            try:
                os.close(pw_fd)
            except OSError:
                pass
        try:
            import gi

            gi.require_version("Gio", "2.0")
            from gi.repository import Gio

            bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
            proxy = Gio.DBusProxy.new_sync(
                bus, Gio.DBusProxyFlags.NONE, None, PORTAL_BUS, session_handle, PORTAL_SESSION_IFACE, None
            )
            proxy.call_sync("Close", None, Gio.DBusCallFlags.NONE, 2000, None)
        except Exception:
            pass

    def grab_pipewire_frame(self, pw_fd: int, node_id: int, timeout_sec: float = 5.0) -> CaptureFrame:
        """Pull a single RGBA frame from an authorized PipeWire stream via GStreamer."""
        import gi

        gi.require_version("Gst", "1.0")
        from gi.repository import Gst

        Gst.init(None)
        pipeline_desc = (
            f"pipewiresrc fd={pw_fd} path={node_id} do-timestamp=true ! "
            "videoconvert ! video/x-raw,format=RGBA ! "
            "appsink name=sink max-buffers=1 drop=true sync=false"
        )
        pipeline = Gst.parse_launch(pipeline_desc)
        sink = pipeline.get_by_name("sink")
        pipeline.set_state(Gst.State.PLAYING)
        try:
            sample = sink.emit("try-pull-sample", int(timeout_sec * Gst.SECOND))
            if sample is None:
                raise TimeoutError("Timed out waiting for first PipeWire frame.")
            caps = sample.get_caps().get_structure(0)
            width = caps.get_value("width")
            height = caps.get_value("height")
            buf = sample.get_buffer()
            ok, map_info = buf.map(Gst.MapFlags.READ)
            if not ok:
                raise RuntimeError("Failed to map PipeWire video buffer.")
            try:
                raw = bytes(map_info.data)
            finally:
                buf.unmap(map_info)
            return CaptureFrame(
                width=width,
                height=height,
                rgba=raw,
                source_kind="wayland-screencast",
                metadata={"pipewire_node_id": node_id},
            )
        finally:
            pipeline.set_state(Gst.State.NULL)

    def capture_fullscreen(self, include_cursor: bool = True) -> CaptureFrame:
        return self.capture_screenshot_portal(interactive=False)

    def capture_region(self, rect: Rect, include_cursor: bool = True) -> CaptureFrame:
        frame = self.capture_screenshot_portal(interactive=True)
        if not rect.is_empty() and (rect.width < frame.width or rect.height < frame.height):
            return frame.crop(rect)
        return frame

    def capture_window(self, window_id: int, include_cursor: bool = True) -> CaptureFrame:
        return self.capture_screenshot_portal(interactive=True)
