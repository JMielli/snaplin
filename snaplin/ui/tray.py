"""Native Linux System Tray icon via StatusNotifierItem (org.kde.StatusNotifierItem) + DBusMenu."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

import gi

gi.require_version("Gio", "2.0")
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import GdkPixbuf, Gio, GLib

from snaplin import APP_ID, APP_NAME
from snaplin.branding import APP_ICON_SVG, ICON_THEME_DIR
from snaplin.config import AppConfig
from snaplin.i18n import tr

SNI_OBJECT_PATH = "/StatusNotifierItem"
DBUSMENU_OBJECT_PATH = "/MenuBar"
SNI_IFACE = "org.kde.StatusNotifierItem"
DBUSMENU_IFACE = "com.canonical.dbusmenu"
WATCHER_BUS = "org.kde.StatusNotifierWatcher"
WATCHER_PATH = "/StatusNotifierWatcher"
WATCHER_IFACE = "org.kde.StatusNotifierWatcher"

_SNI_XML = """
<node>
  <interface name="org.kde.StatusNotifierItem">
    <property name="Category" type="s" access="read"/>
    <property name="Id" type="s" access="read"/>
    <property name="Title" type="s" access="read"/>
    <property name="Status" type="s" access="read"/>
    <property name="IconName" type="s" access="read"/>
    <property name="IconThemePath" type="s" access="read"/>
    <property name="IconPixmap" type="a(iiay)" access="read"/>
    <property name="ToolTip" type="(sa(iiay)ss)" access="read"/>
    <property name="ItemIsMenu" type="b" access="read"/>
    <property name="Menu" type="o" access="read"/>
    <method name="ContextMenu">
      <arg name="x" type="i" direction="in"/>
      <arg name="y" type="i" direction="in"/>
    </method>
    <method name="Activate">
      <arg name="x" type="i" direction="in"/>
      <arg name="y" type="i" direction="in"/>
    </method>
    <method name="SecondaryActivate">
      <arg name="x" type="i" direction="in"/>
      <arg name="y" type="i" direction="in"/>
    </method>
    <method name="Scroll">
      <arg name="delta" type="i" direction="in"/>
      <arg name="orientation" type="s" direction="in"/>
    </method>
    <signal name="NewTitle"/>
    <signal name="NewIcon"/>
    <signal name="NewToolTip"/>
    <signal name="NewStatus">
      <arg name="status" type="s"/>
    </signal>
  </interface>
</node>
"""

_DBUSMENU_XML = """
<node>
  <interface name="com.canonical.dbusmenu">
    <property name="Version" type="u" access="read"/>
    <property name="Status" type="s" access="read"/>
    <property name="TextDirection" type="s" access="read"/>
    <property name="IconThemePath" type="as" access="read"/>
    <method name="GetLayout">
      <arg name="parentId" type="i" direction="in"/>
      <arg name="recursionDepth" type="i" direction="in"/>
      <arg name="propertyNames" type="as" direction="in"/>
      <arg name="revision" type="u" direction="out"/>
      <arg name="layout" type="(ia{sv}av)" direction="out"/>
    </method>
    <method name="GetGroupProperties">
      <arg name="ids" type="ai" direction="in"/>
      <arg name="propertyNames" type="as" direction="in"/>
      <arg name="properties" type="a(ia{sv})" direction="out"/>
    </method>
    <method name="GetProperty">
      <arg name="id" type="i" direction="in"/>
      <arg name="name" type="s" direction="in"/>
      <arg name="value" type="v" direction="out"/>
    </method>
    <method name="Event">
      <arg name="id" type="i" direction="in"/>
      <arg name="eventId" type="s" direction="in"/>
      <arg name="data" type="v" direction="in"/>
      <arg name="timestamp" type="u" direction="in"/>
    </method>
    <method name="EventGroup">
      <arg name="events" type="a(isvu)" direction="in"/>
      <arg name="idErrors" type="ai" direction="out"/>
    </method>
    <method name="AboutToShow">
      <arg name="id" type="i" direction="in"/>
      <arg name="needUpdate" type="b" direction="out"/>
    </method>
    <method name="AboutToShowGroup">
      <arg name="ids" type="ai" direction="in"/>
      <arg name="updatesNeeded" type="ai" direction="out"/>
      <arg name="idErrors" type="ai" direction="out"/>
    </method>
    <signal name="ItemsPropertiesUpdated">
      <arg name="updatedProps" type="a(ia{sv})"/>
      <arg name="removedProps" type="a(ias)"/>
    </signal>
    <signal name="LayoutUpdated">
      <arg name="revision" type="u"/>
      <arg name="parent" type="i"/>
    </signal>
    <signal name="ItemActivationRequested">
      <arg name="id" type="i"/>
      <arg name="timestamp" type="u"/>
    </signal>
  </interface>
</node>
"""

_SNI_NODE = Gio.DBusNodeInfo.new_for_xml(_SNI_XML)
_DBUSMENU_NODE = Gio.DBusNodeInfo.new_for_xml(_DBUSMENU_XML)


@dataclass(frozen=True)
class TrayMenuItem:
    id: int
    action: str  # "screenshot" | "video" | "open_app" | "settings" | "quit" | "separator"
    label: str = ""
    icon_name: str = ""
    is_separator: bool = False


def rgba_to_argb_bytes(rgba: bytes) -> bytes:
    """Convert straight RGBA8 bytes into ARGB32 big-endian bytes required by StatusNotifierItem."""
    n = len(rgba) - (len(rgba) % 4)
    out = bytearray(n)
    for i in range(0, n, 4):
        out[i] = rgba[i + 3]      # A
        out[i + 1] = rgba[i]      # R
        out[i + 2] = rgba[i + 1]  # G
        out[i + 3] = rgba[i + 2]  # B
    return bytes(out)


def build_icon_pixmaps(
    svg_path: Path = APP_ICON_SVG,
    sizes: tuple[int, ...] = (22, 32, 48),
) -> list[tuple[int, int, bytes]]:
    """Render the SnapLin SVG icon into ARGB32 pixmaps for StatusNotifierItem.IconPixmap."""
    pixmaps: list[tuple[int, int, bytes]] = []
    if not svg_path.exists():
        return pixmaps
    for sz in sizes:
        try:
            pb = GdkPixbuf.Pixbuf.new_from_file_at_scale(str(svg_path), sz, sz, True)
            if not pb.get_has_alpha():
                pb = pb.add_alpha(False, 0, 0, 0)
            w = pb.get_width()
            h = pb.get_height()
            stride = pb.get_rowstride()
            raw = pb.get_pixels()
            if stride == w * 4:
                rgba = raw[: w * h * 4]
            else:
                buf = bytearray()
                for row in range(h):
                    start = row * stride
                    buf.extend(raw[start : start + w * 4])
                rgba = bytes(buf)
            pixmaps.append((w, h, rgba_to_argb_bytes(rgba)))
        except Exception:
            continue
    return pixmaps


def build_tray_menu_items(config: AppConfig) -> list[TrayMenuItem]:
    """Build the localized tray menu items showing configured ScreenShot & Video shortcuts."""
    ss_hk = (
        config.shortcuts.get("image_region")
        or config.shortcuts.get("all_in_one")
        or config.global_hotkey
        or ""
    ).strip()
    vid_hk = (
        config.shortcuts.get("video_region")
        or config.shortcuts.get("video_fullscreen")
        or ""
    ).strip()

    ss_label = tr("tray_screenshot", shortcut=ss_hk) if ss_hk else tr("tray_screenshot_no_hk")
    vid_label = tr("tray_video", shortcut=vid_hk) if vid_hk else tr("tray_video_no_hk")

    return [
        TrayMenuItem(id=1, action="screenshot", label=ss_label, icon_name="camera-photo-symbolic"),
        TrayMenuItem(id=2, action="video", label=vid_label, icon_name="camera-video-symbolic"),
        TrayMenuItem(id=3, action="separator", is_separator=True),
        TrayMenuItem(id=4, action="open_app", label=tr("tray_open_app"), icon_name=APP_ID),
        TrayMenuItem(id=5, action="settings", label=tr("tray_settings"), icon_name="emblem-system-symbolic"),
        TrayMenuItem(id=6, action="separator", is_separator=True),
        TrayMenuItem(id=7, action="quit", label=tr("tray_quit"), icon_name="application-exit-symbolic"),
    ]


def _item_props_dict(item: TrayMenuItem) -> dict[str, GLib.Variant]:
    if item.is_separator:
        return {
            "type": GLib.Variant("s", "separator"),
            "visible": GLib.Variant("b", True),
        }
    props: dict[str, GLib.Variant] = {
        "label": GLib.Variant("s", item.label),
        "enabled": GLib.Variant("b", True),
        "visible": GLib.Variant("b", True),
    }
    if item.icon_name:
        props["icon-name"] = GLib.Variant("s", item.icon_name)
    return props


def build_dbusmenu_layout_variant(
    items: list[TrayMenuItem],
    revision: int,
    parent_id: int = 0,
    recursion_depth: int = -1,
) -> GLib.Variant:
    """Serialize the tray menu tree into com.canonical.dbusmenu GetLayout (u(ia{sv}av))."""
    if parent_id == 0:
        if recursion_depth == 0:
            children: list[GLib.Variant] = []
        else:
            children = [
                GLib.Variant("(ia{sv}av)", (it.id, _item_props_dict(it), []))
                for it in items
            ]
        root = (0, {"children-display": GLib.Variant("s", "submenu")}, children)
        return GLib.Variant("(u(ia{sv}av))", (revision, root))

    for it in items:
        if it.id == parent_id:
            node = (it.id, _item_props_dict(it), [])
            return GLib.Variant("(u(ia{sv}av))", (revision, node))

    return GLib.Variant("(u(ia{sv}av))", (revision, (parent_id, {}, [])))


class SnapLinTrayIcon:
    """Exports StatusNotifierItem + DBusMenu on session D-Bus and keeps menu synced."""

    def __init__(
        self,
        *,
        config: AppConfig,
        on_screenshot: Callable[[], None],
        on_video: Callable[[], None],
        on_settings: Callable[[], None],
        on_open_app: Callable[[], None],
        on_quit: Callable[[], None],
    ) -> None:
        self._config = config
        self._callbacks: dict[str, Callable[[], None]] = {
            "screenshot": on_screenshot,
            "video": on_video,
            "settings": on_settings,
            "open_app": on_open_app,
            "quit": on_quit,
        }
        self._bus: Optional[Gio.DBusConnection] = None
        self._bus_name: str = f"org.kde.StatusNotifierItem-{os.getpid()}-1"
        self._own_id: int = 0
        self._watch_id: int = 0
        self._sni_reg_id: int = 0
        self._menu_reg_id: int = 0
        self._revision: int = 1
        self._items: list[TrayMenuItem] = build_tray_menu_items(config)
        self._pixmaps: list[tuple[int, int, bytes]] = build_icon_pixmaps()
        self.is_registered: bool = False

    def start(self) -> bool:
        try:
            self._bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        except Exception:
            return False

        try:
            self._sni_reg_id = self._bus.register_object(
                SNI_OBJECT_PATH,
                _SNI_NODE.interfaces[0],
                self._on_sni_method,
                self._on_sni_get_prop,
                None,
            )
            self._menu_reg_id = self._bus.register_object(
                DBUSMENU_OBJECT_PATH,
                _DBUSMENU_NODE.interfaces[0],
                self._on_menu_method,
                self._on_menu_get_prop,
                None,
            )
        except Exception:
            return False

        self._own_id = Gio.bus_own_name_on_connection(
            self._bus,
            self._bus_name,
            Gio.BusNameOwnerFlags.NONE,
            None,
            None,
        )
        self._watch_id = Gio.bus_watch_name_on_connection(
            self._bus,
            WATCHER_BUS,
            Gio.BusNameWatcherFlags.NONE,
            self._on_watcher_appeared,
            self._on_watcher_vanished,
        )
        # Attempt immediate synchronous registration check so startup knows if a tray host exists
        self._register_with_watcher_sync()
        return True

    def _register_with_watcher_sync(self) -> None:
        if self._bus is None:
            return
        try:
            res = self._bus.call_sync(
                WATCHER_BUS,
                WATCHER_PATH,
                "org.freedesktop.DBus.Properties",
                "Get",
                GLib.Variant("(ss)", (WATCHER_IFACE, "IsStatusNotifierHostRegistered")),
                GLib.VariantType.new("(v)"),
                Gio.DBusCallFlags.NONE,
                500,
                None,
            )
            host_ok = bool(res.unpack()[0])
            self._bus.call_sync(
                WATCHER_BUS,
                WATCHER_PATH,
                WATCHER_IFACE,
                "RegisterStatusNotifierItem",
                GLib.Variant("(s)", (self._bus_name,)),
                None,
                Gio.DBusCallFlags.NONE,
                500,
                None,
            )
            self.is_registered = host_ok
        except Exception:
            self.is_registered = False

    def _on_watcher_appeared(self, _conn, _name: str, _owner: str) -> None:
        self._register_with_watcher_sync()

    def _on_watcher_vanished(self, _conn, _name: str) -> None:
        self.is_registered = False

    def refresh(self) -> None:
        """Rebuild tray menu items (shortcuts/language) and notify panel via DBus signals."""
        self._items = build_tray_menu_items(self._config)
        self._revision += 1
        if self._bus is None:
            return
        try:
            self._bus.emit_signal(
                None,
                DBUSMENU_OBJECT_PATH,
                DBUSMENU_IFACE,
                "LayoutUpdated",
                GLib.Variant("(ui)", (self._revision, 0)),
            )
            self._bus.emit_signal(
                None,
                SNI_OBJECT_PATH,
                SNI_IFACE,
                "NewToolTip",
                None,
            )
        except Exception:
            pass

    def dispatch_action(self, item_id: int) -> bool:
        """Schedule the action matching item_id on the GLib main loop."""
        for it in self._items:
            if it.id == item_id and not it.is_separator:
                cb = self._callbacks.get(it.action)
                if cb is not None:
                    GLib.idle_add(self._invoke_cb, cb)
                    return True
        return False

    @staticmethod
    def _invoke_cb(cb: Callable[[], None]) -> bool:
        cb()
        return False

    def _on_sni_get_prop(self, _conn, _sender, _path, _iface, prop_name: str) -> Optional[GLib.Variant]:
        if prop_name == "Category":
            return GLib.Variant("s", "ApplicationStatus")
        if prop_name == "Id":
            return GLib.Variant("s", "snaplin")
        if prop_name == "Title":
            return GLib.Variant("s", APP_NAME)
        if prop_name == "Status":
            return GLib.Variant("s", "Active")
        if prop_name == "IconName":
            return GLib.Variant("s", APP_ID)
        if prop_name == "IconThemePath":
            return GLib.Variant("s", str(ICON_THEME_DIR))
        if prop_name == "IconPixmap":
            return GLib.Variant("a(iiay)", self._pixmaps)
        if prop_name == "ToolTip":
            return GLib.Variant("(sa(iiay)ss)", (APP_ID, [], APP_NAME, tr("tray_tooltip")))
        if prop_name == "ItemIsMenu":
            return GLib.Variant("b", True)
        if prop_name == "Menu":
            return GLib.Variant("o", DBUSMENU_OBJECT_PATH)
        return None

    def _on_sni_method(self, _conn, _sender, _path, _iface, method_name: str, _params, invocation) -> None:
        if method_name == "Activate":
            cb = self._callbacks.get("open_app")
            if cb is not None:
                GLib.idle_add(self._invoke_cb, cb)
        elif method_name == "SecondaryActivate":
            cb = self._callbacks.get("screenshot")
            if cb is not None:
                GLib.idle_add(self._invoke_cb, cb)
        invocation.return_value(None)

    def _on_menu_get_prop(self, _conn, _sender, _path, _iface, prop_name: str) -> Optional[GLib.Variant]:
        if prop_name == "Version":
            return GLib.Variant("u", 3)
        if prop_name == "Status":
            return GLib.Variant("s", "normal")
        if prop_name == "TextDirection":
            return GLib.Variant("s", "ltr")
        if prop_name == "IconThemePath":
            return GLib.Variant("as", [str(ICON_THEME_DIR)])
        return None

    def _on_menu_method(self, _conn, _sender, _path, _iface, method_name: str, params, invocation) -> None:
        if method_name == "GetLayout":
            parent_id, recursion_depth, _prop_names = params.unpack()
            invocation.return_value(
                build_dbusmenu_layout_variant(
                    self._items,
                    self._revision,
                    int(parent_id),
                    int(recursion_depth),
                )
            )
            return

        if method_name == "GetGroupProperties":
            ids, _prop_names = params.unpack()
            id_set = set(ids)
            out = [
                (it.id, _item_props_dict(it))
                for it in self._items
                if not id_set or it.id in id_set
            ]
            invocation.return_value(GLib.Variant("(a(ia{sv}))", (out,)))
            return

        if method_name == "GetProperty":
            item_id, name = params.unpack()
            val: Optional[GLib.Variant] = None
            for it in self._items:
                if it.id == item_id:
                    val = _item_props_dict(it).get(name)
                    break
            invocation.return_value(GLib.Variant("(v)", (val or GLib.Variant("s", ""),)))
            return

        if method_name == "Event":
            item_id, event_id, _data, _ts = params.unpack()
            if event_id == "clicked":
                self.dispatch_action(int(item_id))
            invocation.return_value(None)
            return

        if method_name == "EventGroup":
            events = params.unpack()[0]
            for item_id, event_id, _data, _ts in events:
                if event_id == "clicked":
                    self.dispatch_action(int(item_id))
            invocation.return_value(GLib.Variant("(ai)", ([],)))
            return

        if method_name == "AboutToShow":
            invocation.return_value(GLib.Variant("(b)", (False,)))
            return

        if method_name == "AboutToShowGroup":
            invocation.return_value(GLib.Variant("(aiai)", ([], [])))
            return

        invocation.return_value(None)

    def stop(self) -> None:
        self.is_registered = False
        if self._watch_id:
            Gio.bus_unwatch_name(self._watch_id)
            self._watch_id = 0
        if self._own_id:
            Gio.bus_unown_name(self._own_id)
            self._own_id = 0
        if self._bus is not None:
            if self._sni_reg_id:
                self._bus.unregister_object(self._sni_reg_id)
                self._sni_reg_id = 0
            if self._menu_reg_id:
                self._bus.unregister_object(self._menu_reg_id)
                self._menu_reg_id = 0
            self._bus = None
