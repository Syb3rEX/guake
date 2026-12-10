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

The main window on Wayland, as a layer surface (wlr-layer-shell, through
gtk-layer-shell): a Wayland client can neither place its windows nor know
where the pointer is, but a layer surface is anchored to an edge of a
monitor, above the other windows, and the compositor puts it on the monitor
the user is on when it isn't given one.
"""

import ctypes
import logging

import gi

gi.require_version("Gdk", "3.0")
gi.require_version("Gtk", "3.0")
from gi.repository import Gdk  # noqa: E402

try:
    gi.require_version("GtkLayerShell", "0.1")
    from gi.repository import GtkLayerShell  # noqa: E402
except (ValueError, ImportError):
    GtkLayerShell = None

from guake.globals import ALIGN_BOTTOM  # noqa: E402
from guake.globals import ALIGN_CENTER  # noqa: E402
from guake.globals import ALIGN_LEFT  # noqa: E402
from guake.globals import ALIGN_RIGHT  # noqa: E402

log = logging.getLogger(__name__)


def layer_shell_supported():
    """True if the window can be a layer surface: gtk-layer-shell, and a
    Wayland compositor offering the protocol (false on X11)"""
    return GtkLayerShell is not None and GtkLayerShell.is_supported()


def setup(window):
    """Makes the not yet realized main window a layer surface"""
    GtkLayerShell.init_for_window(window)
    GtkLayerShell.set_namespace(window, "guake")
    # Top: above the other windows, below the desktop's own panels. A
    # compositor that covers the top layer with fullscreen windows covers
    # Guake too; Muffin keeps a surface that takes the keyboard above them,
    # as the X11 window kept above was.
    GtkLayerShell.set_layer(window, GtkLayerShell.Layer.TOP)
    # Typing goes to the terminal while it is shown, and it can be left by
    # clicking another window
    GtkLayerShell.set_keyboard_mode(window, GtkLayerShell.KeyboardMode.ON_DEMAND)
    GtkLayerShell.set_exclusive_zone(window, 0)


def is_layer_window(window):
    return GtkLayerShell is not None and GtkLayerShell.is_layer_window(window)


def _set_monitor(window, monitor):
    """gtk_layer_set_monitor(), which takes NULL to let the compositor choose
    (its default); its introspection data lacks (nullable), so None can't be
    passed from Python, only to the C function"""
    if monitor is not None:
        GtkLayerShell.set_monitor(window, monitor)
        window.guake_layer_monitor_set = True
        return
    if not getattr(window, "guake_layer_monitor_set", False):
        return  # still the default
    try:
        lib = ctypes.CDLL("libgtk-layer-shell.so.0")
        ctypes.pythonapi.PyCapsule_GetPointer.restype = ctypes.c_void_p
        ctypes.pythonapi.PyCapsule_GetPointer.argtypes = [ctypes.py_object, ctypes.c_char_p]
        pointer = ctypes.pythonapi.PyCapsule_GetPointer(window.__gpointer__, None)
        lib.gtk_layer_set_monitor.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        lib.gtk_layer_set_monitor(pointer, None)
        window.guake_layer_monitor_set = False
    except (OSError, AttributeError, ValueError) as e:
        log.warning("Could not let the compositor choose the monitor: %s", e)


def get_window_monitor(settings, window):
    """The monitor of the window: the chosen one, or with "follow the
    mouse" the one the compositor put it on (where the user is), once known"""
    display = window.get_display()

    if not settings.general.get_boolean("mouse-display"):
        monitor = display.get_monitor(settings.general.get_int("display-n"))
        # GDK has no primary monitor on Wayland: the first one then
        return monitor or display.get_primary_monitor() or display.get_monitor(0)

    gdk_window = window.get_window()
    if gdk_window is not None and window.get_mapped():
        monitor = display.get_monitor_at_window(gdk_window)
        if monitor is not None:
            return monitor
    return display.get_primary_monitor() or display.get_monitor(0)


def set_final_window_rect(settings, window, fullscreen=False):
    """Lays out the main window from the window settings, as anchors and
    margins of its layer surface; returns its rectangle on the monitor"""
    height_percents = settings.general.get_int("window-height")
    width_percents = settings.general.get_int("window-width")
    halignment = settings.general.get_int("window-halignment")
    valignment = settings.general.get_int("window-valignment")
    vdisplacement = settings.general.get_int("window-vertical-displacement")
    hdisplacement = settings.general.get_int("window-horizontal-displacement")

    Edge = GtkLayerShell.Edge

    # A chosen monitor is set; with "follow the mouse" the compositor picks
    # the one the user is on when the window is shown
    if settings.general.get_boolean("mouse-display"):
        _set_monitor(window, None)
    else:
        _set_monitor(window, get_window_monitor(settings, window))

    monitor = get_window_monitor(settings, window)
    if monitor is None:
        # No monitor connected (yet): nothing to lay out on
        log.debug("No monitor for the layer surface")
        return Gdk.Rectangle()
    workarea = monitor.get_workarea()

    if fullscreen or (width_percents == 100 and height_percents == 100):
        for edge in (Edge.TOP, Edge.BOTTOM, Edge.LEFT, Edge.RIGHT):
            GtkLayerShell.set_anchor(window, edge, True)
            GtkLayerShell.set_margin(window, edge, 0)
        # Over the panels too when fullscreen
        GtkLayerShell.set_exclusive_zone(window, -1 if fullscreen else 0)
        window.set_size_request(-1, -1)
        return workarea

    GtkLayerShell.set_exclusive_zone(window, 0)

    width = int(
        (workarea.width - (0 if halignment == ALIGN_CENTER else hdisplacement))
        * width_percents
        / 100.0
    )
    height = int(workarea.height * height_percents / 100.0)

    bottom = valignment == ALIGN_BOTTOM
    GtkLayerShell.set_anchor(window, Edge.TOP, not bottom)
    GtkLayerShell.set_anchor(window, Edge.BOTTOM, bottom)
    GtkLayerShell.set_margin(window, Edge.TOP, 0 if bottom else vdisplacement)
    GtkLayerShell.set_margin(window, Edge.BOTTOM, vdisplacement if bottom else 0)

    if width_percents == 100:
        # The whole width, whichever monitor it ends up on
        GtkLayerShell.set_anchor(window, Edge.LEFT, True)
        GtkLayerShell.set_anchor(window, Edge.RIGHT, True)
        GtkLayerShell.set_margin(window, Edge.LEFT, 0)
        GtkLayerShell.set_margin(window, Edge.RIGHT, 0)
        width = -1
    else:
        # Not anchored left or right: centered by the compositor
        GtkLayerShell.set_anchor(window, Edge.LEFT, halignment == ALIGN_LEFT)
        GtkLayerShell.set_anchor(window, Edge.RIGHT, halignment == ALIGN_RIGHT)
        GtkLayerShell.set_margin(
            window, Edge.LEFT, hdisplacement if halignment == ALIGN_LEFT else 0
        )
        GtkLayerShell.set_margin(
            window, Edge.RIGHT, hdisplacement if halignment == ALIGN_RIGHT else 0
        )

    log.debug("layer surface size %sx%s on %s", width, height, monitor.get_model())
    window.set_size_request(width, height)
    if width > 0:
        window.resize(width, height)

    rect = Gdk.Rectangle()
    rect.x, rect.y = workarea.x, workarea.y
    rect.width = workarea.width if width < 0 else width
    rect.height = height
    return rect
