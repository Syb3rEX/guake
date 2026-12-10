# -*- coding: utf-8; -*-
"""
Copyright (C) 2026 Andrew Hexen

This program is free software; you can redistribute it and/or
modify it under the terms of the GNU General Public License as
published by the Free Software Foundation; either version 2 of the
License, or (at your option) any later version.

This program is distributed in the hope that it will be useful,
but WITHOUT ANY WARRANTY; without even the implied warranty of
MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the GNU
General Public License for more details.

You should have received a copy of the GNU General Public License
along with this program; if not, write to the
Free Software Foundation, Inc., 51 Franklin Street, Fifth Floor,
Boston, MA 02110-1301 USA

Global shortcuts through the desktop portal
(org.freedesktop.portal.GlobalShortcuts), for Wayland, where an application
can't grab keys itself (libkeybinder only works on X11).

Guake binds its shortcuts with its configured keys as the preferred
triggers; the desktop may ask the user to confirm them, and keeps the keys
chosen; a key changed in the preferences is asked for again.
"""

import logging
import os

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import Gio  # noqa: E402
from gi.repository import GLib  # noqa: E402
from gi.repository import Gtk  # noqa: E402

log = logging.getLogger(__name__)

PORTAL_BUS = "org.freedesktop.portal.Desktop"
PORTAL_PATH = "/org/freedesktop/portal/desktop"
SHORTCUTS_IFACE = "org.freedesktop.portal.GlobalShortcuts"
REQUEST_IFACE = "org.freedesktop.portal.Request"
SESSION_IFACE = "org.freedesktop.portal.Session"
APP_ID = "guake"

# GTK accelerator modifiers -> the XDG shortcuts specification's
_MODIFIERS = [
    (Gtk.accelerator_parse("<Control>a")[1], "CTRL"),
    (Gtk.accelerator_parse("<Alt>a")[1], "ALT"),
    (Gtk.accelerator_parse("<Shift>a")[1], "SHIFT"),
    (Gtk.accelerator_parse("<Super>a")[1], "LOGO"),
]


def accelerator_to_trigger(accelerator):
    """ "<Control>F12" -> "CTRL+F12", None if it can't be parsed"""
    keyval, mods = Gtk.accelerator_parse(accelerator or "")
    if not keyval:
        return None
    from gi.repository import Gdk  # pylint: disable=import-outside-toplevel

    parts = [name for mask, name in _MODIFIERS if mods & mask]
    parts.append(Gdk.keyval_name(keyval))
    return "+".join(parts)


def _is_cinnamon():
    """Whether the portal backend is Cinnamon's (the desktop's own)"""
    desktops = os.environ.get("XDG_CURRENT_DESKTOP", "").split(":")
    return "X-Cinnamon" in desktops or "Cinnamon" in desktops


class PortalShortcuts:
    """A GlobalShortcuts portal session binding Guake's shortcuts: a dict of
    id -> (description, GTK accelerator, callback). on_not_bound, if given,
    is called with the id of each shortcut the desktop didn't give a key."""

    def __init__(self, on_not_bound=None):
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        self.session = None
        self.shortcuts = {}
        self.on_not_bound = on_not_bound
        self._token = 0
        self._serial = 0
        self._registered = False
        self._activated_id = None

    @classmethod
    def available(cls):
        """Whether the desktop offers the portal"""
        try:
            bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
            reply = bus.call_sync(
                PORTAL_BUS,
                PORTAL_PATH,
                "org.freedesktop.DBus.Properties",
                "Get",
                GLib.Variant("(ss)", (SHORTCUTS_IFACE, "version")),
                GLib.VariantType("(v)"),
                Gio.DBusCallFlags.NONE,
                2000,
                None,
            )
            return reply.unpack()[0] >= 1
        except GLib.Error as e:
            log.debug("No GlobalShortcuts portal: %s", e.message)
            return False

    def _new_token(self):
        self._token += 1
        return f"guake{self._token}"

    def _request_path(self, token):
        sender = self.bus.get_unique_name()[1:].replace(".", "_")
        return f"/org/freedesktop/portal/desktop/request/{sender}/{token}"

    def _call(self, method, params, on_response):
        """Calls a portal method returning a Request; on_response gets the
        response code and results"""
        token = params[-1]["handle_token"].unpack()
        path = self._request_path(token)
        sub = None

        def response(_bus, _sender, _path, _iface, _signal, args):
            self.bus.signal_unsubscribe(sub)
            code, results = args.unpack()
            on_response(code, results)

        # Subscribe before calling, so the response can't be missed
        sub = self.bus.signal_subscribe(
            PORTAL_BUS,
            REQUEST_IFACE,
            "Response",
            path,
            None,
            Gio.DBusSignalFlags.NO_MATCH_RULE,
            response,
        )
        try:
            self.bus.call_sync(
                PORTAL_BUS,
                PORTAL_PATH,
                SHORTCUTS_IFACE,
                method,
                self._variant(method, params),
                None,
                Gio.DBusCallFlags.NONE,
                -1,
                None,
            )
        except GLib.Error as e:
            self.bus.signal_unsubscribe(sub)
            log.warning("GlobalShortcuts %s failed: %s", method, e.message)

    @staticmethod
    def _variant(method, params):
        signature = {
            "CreateSession": "(a{sv})",
            "BindShortcuts": "(oa(sa{sv})sa{sv})",
        }[method]
        return GLib.Variant(signature, params)

    def register_app(self):
        """Tells the portal who we are: a host application isn't identified
        by its sandbox, and the keys chosen are kept per application"""
        try:
            self.bus.call_sync(
                PORTAL_BUS,
                PORTAL_PATH,
                "org.freedesktop.host.portal.Registry",
                "Register",
                GLib.Variant("(sa{sv})", (APP_ID, {})),
                None,
                Gio.DBusCallFlags.NONE,
                2000,
                None,
            )
        except GLib.Error as e:
            log.debug("Could not register with the portal: %s", e.message)

    def bind(self, shortcuts):
        """(Re)binds the shortcuts, in a new session"""
        self.shortcuts = dict(shortcuts)
        self.close()
        if not self._registered:
            self.register_app()
            self._registered = True

        # Only the session of the latest bind is kept: one asked for before
        # (keys changed again quickly) is closed when it comes, so it can't
        # hold the keys or toggle Guake a second time
        self._serial += 1
        serial = self._serial
        options = {
            "handle_token": GLib.Variant("s", self._new_token()),
            "session_handle_token": GLib.Variant("s", self._new_token()),
        }
        self._call(
            "CreateSession",
            (options,),
            lambda code, results: self._on_session(serial, code, results),
        )

    def _on_session(self, serial, code, results):
        if code != 0:
            log.warning("GlobalShortcuts session refused (%s)", code)
            return
        if serial != self._serial:
            self._close_session(results.get("session_handle"))
            return
        self.session = results["session_handle"]
        self._activated_id = self.bus.signal_subscribe(
            PORTAL_BUS,
            SHORTCUTS_IFACE,
            "Activated",
            PORTAL_PATH,
            None,
            Gio.DBusSignalFlags.NONE,
            self._on_activated,
        )

        shortcuts = []
        for shortcut_id, (description, accelerator, _) in self.shortcuts.items():
            props = {"description": GLib.Variant("s", description)}
            trigger = accelerator_to_trigger(accelerator)
            if trigger:
                props["preferred_trigger"] = GLib.Variant("s", trigger)
            shortcuts.append((shortcut_id, props))

        session = self.session
        options = {"handle_token": GLib.Variant("s", self._new_token())}
        self._call(
            "BindShortcuts",
            (session, shortcuts, "", options),
            lambda code, results: self._on_bound(session, code, results),
        )

    def _on_bound(self, session, code, results):
        if session != self.session:
            return  # bound anew meanwhile
        if code != 0:
            log.warning("GlobalShortcuts not bound (%s)", code)
            return
        # Cinnamon's portal returns a shortcut whose key it couldn't grab
        # (taken by another one) without a trigger description, or not at
        # all. Other portals may leave the description empty for keys that
        # work (bound in the compositor's own settings): there it means
        # nothing.
        empty_means_unbound = _is_cinnamon()
        bound = set()
        for shortcut_id, props in results.get("shortcuts", []):
            description = props.get("trigger_description", "")
            if description or not empty_means_unbound:
                bound.add(shortcut_id)
            log.info("Global shortcut %s: %s", shortcut_id, description or "(no description)")
        for shortcut_id in self.shortcuts:
            if shortcut_id in bound:
                continue
            if not empty_means_unbound:
                log.debug("Global shortcut %s not in the portal's answer", shortcut_id)
                continue
            log.warning("Global shortcut %s has no key", shortcut_id)
            if self.on_not_bound:
                self.on_not_bound(shortcut_id)

    def _on_activated(self, _bus, _sender, _path, _iface, _signal, args):
        # Activated only: the desktop also sends Deactivated when the key is
        # released, which must not toggle Guake again
        session, shortcut_id, _timestamp, _options = args.unpack()
        if session != self.session or shortcut_id not in self.shortcuts:
            return
        self.shortcuts[shortcut_id][2]()

    def _close_session(self, session):
        if not session:
            return
        try:
            self.bus.call_sync(
                PORTAL_BUS,
                session,
                SESSION_IFACE,
                "Close",
                None,
                None,
                Gio.DBusCallFlags.NONE,
                2000,
                None,
            )
        except GLib.Error:
            pass

    def close(self):
        if self._activated_id is not None:
            self.bus.signal_unsubscribe(self._activated_id)
            self._activated_id = None
        self._close_session(self.session)
        self.session = None
