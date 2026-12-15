"""QuotaBar macOS flyout: a native NSPopover with the same layout as the Windows flyout.

Tabs (provider marks), account row, a big percentage with a rounded progress bar and pace marker,
secondary rows, and a footer with refresh and a gear menu. Colours are macOS semantic colours, so it
follows light/dark mode and the user's accent colour. Needs PyObjC (installed with rumps); macOS only.
The content is described by quotabar_mac.flyout_model (pure data, unit-tested on any OS).
"""
import io

import objc
from AppKit import (NSAppearance, NSApp, NSBezelStyleInline, NSButton, NSColor, NSFont, NSImage,
                    NSImageLeft, NSImageOnly, NSMakeRect, NSMakeSize, NSMenu, NSMinYEdge, NSObject,
                    NSPopover, NSPopoverBehaviorTransient, NSTextField, NSTextAlignmentRight,
                    NSView, NSViewController, NSWindow, NSBackingStoreBuffered, NSBitmapImageRep,
                    NSPNGFileType)
from Foundation import NSData

import quotabar as core

W = 340          # popover width, like the Windows flyout
PAD = 20


class FlippedView(NSView):
    """Top-left origin, so the layout code reads like the Windows canvas code."""

    def isFlipped(self):
        return True


def _sem(name):
    return {"secondary": NSColor.secondaryLabelColor, "green": NSColor.systemGreenColor,
            "yellow": NSColor.systemYellowColor, "red": NSColor.systemRedColor,
            "orange": NSColor.systemOrangeColor, "muted": NSColor.tertiaryLabelColor,
            "label": NSColor.labelColor}[name]()


def _font(size, weight=0.0):
    return NSFont.systemFontOfSize_weight_(size, weight)  # 0 regular, 0.23 medium, 0.4 semibold, -0.4 light


def _label(parent, text, x, y, size=11, color="secondary", weight=0.0, right=False, width=None):
    f = NSTextField.labelWithString_(text)
    f.setFont_(_font(size, weight))
    f.setTextColor_(_sem(color))
    f.setLineBreakMode_(4)  # truncate tail
    f.sizeToFit()
    fr = f.frame()
    w = min(fr.size.width, width) if width else fr.size.width
    fx = (W - PAD - w) if right else x
    f.setFrame_(NSMakeRect(fx, y, w, fr.size.height))
    parent.addSubview_(f)
    return f, fr.size.height, w


def _rounded(parent, x, y, w, h, color):
    v = FlippedView.alloc().initWithFrame_(NSMakeRect(x, y, w, h))
    v.setWantsLayer_(True)
    v.layer().setCornerRadius_(h / 2.0)
    v.layer().setBackgroundColor_(color.CGColor())
    parent.addSubview_(v)
    return v


def _logo(key, size, tint=None):
    """Provider mark as a template image (alpha only), so macOS tints it for light and dark mode."""
    pil = core.provider_logo(key, size * 2)
    buf = io.BytesIO()
    pil.save(buf, "PNG")
    data = buf.getvalue()
    img = NSImage.alloc().initWithData_(NSData.dataWithBytes_length_(data, len(data)))
    img.setSize_(NSMakeSize(size, size))
    img.setTemplate_(True)
    return img


def _symbol(name, fallback):
    img = None
    try:
        img = NSImage.imageWithSystemSymbolName_accessibilityDescription_(name, None)
    except Exception:
        pass
    return img, fallback


class Handler(NSObject):
    """Target for every control in the flyout."""

    def initWithController_(self, controller):
        self = objc.super(Handler, self).init()
        self.c = controller
        return self

    @objc.python_method
    def _noop(self):
        pass

    def tab_(self, sender):
        self.c.select(self.c.keys[sender.tag()])

    def refresh_(self, sender):
        self.c.on_refresh()

    def gear_(self, sender):
        self.c.on_menu(sender)


def build(model, controller=None, min_height=0, shot=False):
    """Create the content view for one model; returns (view, height). controller=None for screenshots."""
    handler = Handler.alloc().initWithController_(controller) if controller else None
    root = FlippedView.alloc().initWithFrame_(NSMakeRect(0, 0, W, 600))
    if shot:
        root.setWantsLayer_(True)
        root.layer().setBackgroundColor_(NSColor.windowBackgroundColor().CGColor())
    inner = W - 2 * PAD
    accent = NSColor.controlAccentColor()
    track = NSColor.labelColor().colorWithAlphaComponent_(0.13)

    # --- tabs
    y = 16
    x = PAD
    compact = len(model["tabs"]) > 2
    row_h = 24
    for i, tab in enumerate(model["tabs"]):
        title = tab["name"] if (tab["selected"] or not compact) else ""
        b = NSButton.alloc().initWithFrame_(NSMakeRect(0, 0, 10, row_h))
        b.setBordered_(False)
        b.setImage_(_logo(tab["key"], 18))
        b.setImagePosition_(NSImageLeft if title else NSImageOnly)
        b.setContentTintColor_(_sem("label") if tab["selected"] else _sem("secondary"))
        if title:
            b.setTitle_(" " + title)
            b.setFont_(_font(12, 0.4 if tab["selected"] else 0.0))
        b.setTag_(i)
        if handler:
            b.setTarget_(handler)
            b.setAction_(b"tab:")
        b.sizeToFit()
        bw = b.frame().size.width
        if x > PAD and x + bw > PAD + inner:  # wrap: many providers
            x = PAD
            y += row_h + 8
        b.setFrame_(NSMakeRect(x, y, bw, row_h))
        root.addSubview_(b)
        if tab["selected"]:
            _rounded(root, x + 2, y + row_h - 1, max(16, bw - 4), 3, accent)
        x += bw + (10 if compact else 16)
    y += row_h + 12

    # --- account row
    _lbl, ah, _w = _label(root, model["account"] + "  \u25be", PAD, y, 11, "secondary", width=inner - 70)
    if model["plan"]:
        _label(root, model["plan"], PAD, y, 11, "muted", right=True, width=120)
    y += ah

    # --- usage rows
    for r in model["rows"]:
        primary = r["primary"]
        if r["kind"] == "value":
            y += 22 if primary else 12
            size = 22 if primary else 13
            vf, vh, _vw = _label(root, r["value"], PAD, y, size, "label", -0.2 if primary else 0.0, right=True)
            _label(root, r["label"], PAD, y + (vh - 13) / 2.0, 11, "secondary")
            y += vh
            if r["detail"]:
                y += 2
                _l, dh, _w = _label(root, r["detail"], PAD, y, 11, "muted")
                y += dh
            continue
        y += 22 if primary else 14
        _l, lh, _w = _label(root, r["label"], PAD, y, 11, "secondary")
        if primary:
            right_x = []
            if r["resets"]:
                _label(root, r["resets"], PAD, y, 11, "muted", right=True)
            y += lh + 2
            big, bh, bw_ = _label(root, "%.0f%%" % r["used"], PAD, y, 30, "label", -0.4)
            if r["left_txt"]:
                _label(root, r["left_txt"], PAD, y + 12, 12, r["left_sem"], right=True)
            y += bh + 6
            bar_h = 8
        else:
            _label(root, "%.0f%%" % r["used"], PAD, y, 12, "label", 0.23, right=True)
            if r["value"]:
                pass
            y += lh + 6
            bar_h = 4
        _rounded(root, PAD, y + 4, inner, bar_h, track)
        if r["used"] > 0:
            _rounded(root, PAD, y + 4, max(bar_h, inner * r["frac"]), bar_h, NSColor.systemRedColor() if r["bad"] else accent)
        if r["expected"] is not None:
            mx = PAD + min(max(inner * r["expected"] / 100.0, 1), inner - 1)
            m = FlippedView.alloc().initWithFrame_(NSMakeRect(mx - 1, y + 4 - 4, 2, bar_h + 8))
            m.setWantsLayer_(True)
            m.layer().setBackgroundColor_(NSColor.labelColor().CGColor())
            root.addSubview_(m)
        y += bar_h + 8 + 4
        if primary:
            if r["right_txt"]:
                _label(root, r["right_txt"], PAD, y, 11, "muted")
            if r["expected"] is not None:
                _label(root, r["expected_txt"], PAD, y, 11, "muted", right=True)
            y += 14
        else:
            if r["left_txt"]:
                _label(root, r["left_txt"], PAD, y, 11, r["left_sem"])
            if r["when"]:
                _label(root, r["when"], PAD, y, 11, "muted", right=True)
            y += 14
    if not model["rows"] and not model["error"]:
        y += 20
        _l, nh, _w = _label(root, model["nodata"], PAD, y, 11, "muted")
        y += nh
    if model["error"]:
        y += 14
        f = NSTextField.wrappingLabelWithString_(model["error"])
        f.setFont_(_font(11))
        f.setTextColor_(_sem("orange"))
        f.setFrame_(NSMakeRect(PAD, y, inner, 44))
        f.sizeToFit()
        fr = f.frame()
        f.setFrame_(NSMakeRect(PAD, y, inner, fr.size.height))
        root.addSubview_(f)
        y += fr.size.height
    y += 18

    # --- footer, pinned to the bottom when a fixed height is given
    foot_h = 1 + 12 + 20 + 10
    if min_height:
        y = max(y, min_height - foot_h)
    sep = FlippedView.alloc().initWithFrame_(NSMakeRect(0, y, W, 1))
    sep.setWantsLayer_(True)
    sep.layer().setBackgroundColor_(NSColor.separatorColor().CGColor())
    root.addSubview_(sep)
    y += 1 + 12
    _label(root, model["updated"], PAD, y + 2, 11, "muted")
    gx = W - PAD
    for tag, sym, fallback, action in (("gear", "gearshape", "\u2699", b"gear:"),
                                       ("refresh", "arrow.clockwise", "\u21bb", b"refresh:")):
        img, fb = _symbol(sym, fallback)
        b = NSButton.alloc().initWithFrame_(NSMakeRect(gx - 22, y - 1, 22, 22))
        b.setBordered_(False)
        if img is not None:
            b.setImage_(img)
            b.setImagePosition_(NSImageOnly)
        else:
            b.setTitle_(fb)
        b.setContentTintColor_(_sem("secondary"))
        if handler:
            b.setTarget_(handler)
            b.setAction_(action)
        root.addSubview_(b)
        gx -= 28
    y += 20 + 10
    root.setFrame_(NSMakeRect(0, 0, W, y))
    root._handler = handler  # keep the target alive as long as the view
    return root, y


class FlyoutController(object):
    """Owns the NSPopover for the status item button."""

    def __init__(self, model_fn, on_refresh, on_menu):
        self.model_fn = model_fn          # view_key -> model dict
        self.on_refresh, self.on_menu_cb = on_refresh, on_menu
        self.view_key = None
        self.keys = []
        self.pop = None
        self.button = None
        self.height = 0

    def on_menu(self, sender):
        self.on_menu_cb(sender)

    def _content(self):
        model = self.model_fn(self.view_key)
        self.view_key = model["view"]
        self.keys = [t["key"] for t in model["tabs"]]
        # stable height across tabs, like the Windows flyout
        tallest = 0
        for k in self.keys:
            _v, h = build(self.model_fn(k), None)
            tallest = max(tallest, h)
        return build(model, self, min_height=tallest)

    def select(self, key):
        self.view_key = key
        self.redraw()

    def redraw(self):
        if self.pop is None or not self.pop.isShown():
            return
        view, h = self._content()
        self.pop.contentViewController().setView_(view)
        self.pop.setContentSize_(NSMakeSize(W, h))

    def toggle(self, button):
        if self.pop is not None and self.pop.isShown():
            self.pop.performClose_(None)
            return
        self.button = button
        view, h = self._content()
        vc = NSViewController.alloc().init()
        vc.setView_(view)
        self.pop = NSPopover.alloc().init()
        self.pop.setBehavior_(NSPopoverBehaviorTransient)
        self.pop.setAnimates_(True)
        self.pop.setContentViewController_(vc)
        self.pop.setContentSize_(NSMakeSize(W, h))
        NSApp.activateIgnoringOtherApps_(True)
        self.pop.showRelativeToRect_ofView_preferredEdge_(button.bounds(), button, NSMinYEdge)


def render_png(model, path, dark=False):
    """Render the flyout to a PNG without showing it (CI screenshot and visual checks)."""
    NSApp.setAppearance_(NSAppearance.appearanceNamed_("NSAppearanceNameDarkAqua" if dark
                                                       else "NSAppearanceNameAqua"))
    view, h = build(model, None, shot=True)
    win = NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
        NSMakeRect(0, 0, W, h), 0, NSBackingStoreBuffered, False)
    win.setContentView_(view)
    view.layoutSubtreeIfNeeded()
    rep = view.bitmapImageRepForCachingDisplayInRect_(view.bounds())
    view.cacheDisplayInRect_toBitmapImageRep_(view.bounds(), rep)
    data = rep.representationUsingType_properties_(NSPNGFileType, None)
    data.writeToFile_atomically_(path, True)
    return path
