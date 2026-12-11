"""What AI assistants made through the MCP server, with Remove (docs/mcp-server-plan.md).

Four sections: the user's overlay sets (version 2), the tutorials an assistant
saved (version 3), the macros an assistant wrote, with the text they type and
the keys that play them, and the undo log with Forget. This dialog lets the user
see and remove them without the assistant. The macro text is shown here only: the MCP server never reads it. Every core call goes through ``run_async(fn, done)``
(``host._core_click``), so it works in client mode without blocking the GUI thread.
"""
import html
import os
import time

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import (QDialog, QHBoxLayout, QLabel, QPushButton, QScrollArea,
                             QVBoxLayout, QWidget)

from polyhost.gui.ui_kit import CARD_STYLE, WrapLabel, card, muted
from polyhost.i18n import _, _f, current_language
from polyhost.services.tutorials.loader import pick_text

ALL_APPS = "*"


def set_title(app):
    return _("Every app") if app == ALL_APPS else app


def tutorial_title(t):
    title = t.get("title")
    if isinstance(title, dict):
        title = pick_text(title, current_language())
    return str(title or t.get("id"))


def key_label(k, table):
    """A key as the MCP tools name it (L:X.Y), with its layer when that is not 0."""
    name = table.name_at(k["row"], k["col"]) if table is not None else None
    name = name or _f("row {row} column {col}", row=k["row"], col=k["col"])
    return name if not k["layer"] else _f("layer {n}: {key}", n=k["layer"], key=name)


def macro_rows(core):
    """(macros, error): the macros an assistant wrote, each with "keys_text". A
    keyboard that cannot be read leaves the other sections usable."""
    ok, found = core.assistant_macro_review()
    if not ok or not isinstance(found, dict):
        return [], str(found)
    try:
        from polyhost.services.key_names import load_table
        table = load_table()
    except (KeyError, OSError, ValueError):
        table = None
    macros = []
    for m in found.get("macros") or []:
        keys = [key_label(k, table) for k in m.get("keys") or []]
        macros.append({**m, "keys_text": ", ".join(keys)})
    return macros, None


def remove_macro(core, macro_id, text):
    """Off the GUI thread: empty the macro only while it still types the text the
    dialog showed, so a macro changed since the list was read stays."""
    ok, found = core.assistant_macro_review()
    if not ok:
        return False, found
    if not any(m.get("id") == macro_id and m.get("text") == text
               for m in (found or {}).get("macros") or []):
        return False, _("the macro changed since the list was read; it was not emptied")
    return core.macro_clear(macro_id)


def change_groups(changes):
    """The undo log as groups, newest first: [{"group", "time", "counts"}], where
    counts maps a kind to its number of entries."""
    groups = {}
    for c in changes or []:
        g = groups.setdefault(c.get("group"), {"group": c.get("group"),
                                               "time": c.get("time") or 0, "counts": {}})
        kind = str(c.get("kind"))
        g["counts"][kind] = g["counts"].get(kind, 0) + 1
    return [groups[k] for k in sorted(groups, key=lambda k: int(k or 0), reverse=True)]


def group_detail(counts):
    parts = []
    for kind, n in counts.items():
        if kind == "key":
            parts.append(_f("Keys: {n}", n=n))
        elif kind == "macro":
            parts.append(_f("Macros: {n}", n=n))
        elif kind == "combo":
            parts.append(_f("Combos: {n}", n=n))
        elif kind == "user_lang":
            parts.append(_f("Languages: {n}", n=n))
        else:
            parts.append(_f("Tap dances: {n}", n=n))
    return ", ".join(parts)


def load_everything(core):
    """Off the GUI thread: (ok, {"sets", "tutorials", "macros", "macro_error"}) or
    (False, the error).

    An assistant file the loader skipped (a broken script, or an id a shipped or
    user tutorial has) is listed too, with its reason, so it can be removed here."""
    ok, sets = core.user_overlay_list()
    if not ok:
        return False, sets
    info = core.tutorials_list() or {}
    tutorials = [t for t in info.get("tutorials") or [] if t.get("source") == "assistant"]
    for e in info.get("errors") or []:
        if e.get("source") == "assistant":
            tid = os.path.splitext(os.path.basename(str(e.get("path", ""))))[0]
            tutorials.append({"id": tid, "title": tid, "error": str(e.get("error"))})
    macros, macro_error = macro_rows(core)
    ok, log = core.assistant_changes()
    changes, change_error = ((log or {}).get("changes") or [], None) if ok else ([], str(log))
    return True, {"sets": sets, "tutorials": tutorials, "macros": macros,
                  "macro_error": macro_error, "groups": change_groups(changes),
                  "change_error": change_error}


class UserOverlaysDialog(QDialog):

    def __init__(self, core, run_async, parent=None):
        super().__init__(parent)
        self.core = core
        self.run_async = run_async
        self.setWindowTitle(_("Made by AI assistants"))
        self.setStyleSheet(CARD_STYLE)
        self.resize(520, 480)
        main = QVBoxLayout(self)
        intro = WrapLabel(_(
            "Key drawings, overlay sets, tutorials and macros that an AI assistant made "
            "through the MCP server. A set for an app is drawn over that app's own icons; the "
            "set for every app fills the keys an app leaves empty."))
        main.addWidget(intro)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        main.addWidget(self.scroll, 1)
        self.status = WrapLabel("")
        muted(self.status)
        main.addWidget(self.status)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        close = QPushButton(_("Close"))
        close.clicked.connect(self.reject)
        buttons.addWidget(close)
        main.addLayout(buttons)

    def load(self):
        """Read the lists off the GUI thread; called after show()."""
        self.status.setText(_("Reading the overlay sets..."))
        self.run_async(lambda: load_everything(self.core), self._loaded)

    def _loaded(self, ok, found):
        if not ok or not isinstance(found, dict):
            self.status.setText(_f("Cannot read the overlay sets: {error}", error=found))
            return
        self.status.setText("")
        page = QWidget()
        rows = QVBoxLayout(page)
        sets = found.get("sets") or []
        heading = QLabel(_("Overlay sets"))
        heading.setStyleSheet("font-weight: 600;")
        rows.addWidget(heading)
        if not sets:
            empty = WrapLabel(_("There are no overlay sets. Ask an AI assistant that has "
                                "the PolyKybd MCP server to draw on a key."))
            muted(empty)
            rows.addWidget(empty)
        for s in sets:
            app = str(s.get("app"))
            self._row(rows, set_title(app), _f("Keys: {n}", n=int(s.get("keys", 0))),
                      _f("Remove the overlay set for {app}.", app=set_title(app)),
                      lambda a=app: self.core.user_overlay_clear(a))
        tutorials = found.get("tutorials") or []
        heading = QLabel(_("Tutorials"))
        heading.setStyleSheet("font-weight: 600;")
        rows.addWidget(heading)
        if not tutorials:
            empty = WrapLabel(_("There are no tutorials from an AI assistant. They show in "
                                "Help & About → Tutorials too."))
            muted(empty)
            rows.addWidget(empty)
        for t in tutorials:
            tid = str(t.get("id"))
            title = tutorial_title(t)
            detail = (_f("Not loaded: {reason}", reason=t["error"]) if t.get("error")
                      else _f("Steps: {n}", n=int(t.get("steps", 0))))
            self._row(rows, title, detail,
                      _f("Remove the tutorial {title}.", title=title),
                      lambda i=tid: self.core.tutorial_delete(i))
        heading = QLabel(_("Macros"))
        heading.setStyleSheet("font-weight: 600;")
        rows.addWidget(heading)
        macros = found.get("macros") or []
        if found.get("macro_error"):
            empty = WrapLabel(_f("Cannot read the macros: {error}",
                                 error=found["macro_error"]))
            muted(empty)
            rows.addWidget(empty)
        elif not macros:
            empty = WrapLabel(_("There are no macros from an AI assistant. A macro you "
                                "changed after the assistant is not listed."))
            muted(empty)
            rows.addWidget(empty)
        for m in macros:
            mid = int(m["id"])
            title = m.get("label") or _f("Macro {n}", n=mid)
            text = m.get("text")
            detail = (_f("Types: {text}", text=text) if text is not None
                      else _("Types keys and waits."))
            detail += "\n" + (_f("On keys: {keys}", keys=m["keys_text"]) if m.get("keys_text")
                              else _("Not on a key."))
            self._row(rows, title, detail, _f("Empty the macro {name}.", name=title),
                      lambda i=mid, t=text: remove_macro(self.core, i, t))
        self._changes(rows, found)
        rows.addStretch(1)
        self.scroll.setWidget(page)

    def _changes(self, rows, found):
        heading = QLabel(_("Logged changes"))
        heading.setStyleSheet("font-weight: 600;")
        rows.addWidget(heading)
        about = WrapLabel(_("Undo in the AI assistant puts back the newest group. Forget "
                            "removes a group from the log; the keyboard does not change."))
        muted(about)
        rows.addWidget(about)
        groups = found.get("groups") or []
        if found.get("change_error"):
            empty = WrapLabel(_f("Cannot read the logged changes: {error}",
                                 error=found["change_error"]))
            muted(empty)
            rows.addWidget(empty)
        elif not groups:
            empty = WrapLabel(_("There are no logged changes."))
            muted(empty)
            rows.addWidget(empty)
        for g in groups:
            when = time.strftime("%Y-%m-%d %H:%M", time.localtime(g["time"]))
            self._row(rows, when, group_detail(g["counts"]),
                      _("Forget this group. The keyboard does not change."),
                      lambda n=g["group"]: self.core.assistant_forget(n), _("Forget"))
        if groups:
            line = QHBoxLayout()
            line.addStretch(1)
            forget_all = QPushButton(_("Forget all"))
            forget_all.clicked.connect(
                lambda _checked=False, b=forget_all:
                self._remove(lambda: self.core.assistant_forget(None), b))
            line.addWidget(forget_all)
            rows.addLayout(line)

    def _row(self, rows, title_text, detail, tooltip, remove_fn, button_text=None):
        box, inner = card()
        line = QHBoxLayout()
        text = QVBoxLayout()
        # Plain text: an assistant wrote the titles, macro text and labels, and errors
        # quote them.
        title = QLabel(title_text)
        title.setTextFormat(Qt.PlainText)
        title.setStyleSheet("font-weight: 600;")
        text.addWidget(title)
        count = WrapLabel(detail)
        count.setTextFormat(Qt.PlainText)
        muted(count)
        text.addWidget(count)
        line.addLayout(text, 1)
        remove = QPushButton(button_text or _("Remove"))
        # An assistant wrote the name in the tooltip: escaped inside <qt>, Qt shows it
        # as the characters it is, never as markup.
        remove.setToolTip("<qt>" + html.escape(tooltip) + "</qt>")  # i18n: skip
        remove.clicked.connect(lambda _checked=False, f=remove_fn, b=remove: self._remove(f, b))
        line.addWidget(remove)
        inner.addLayout(line)
        rows.addWidget(box)

    def _remove(self, remove_fn, button):
        button.setEnabled(False)
        self.run_async(remove_fn, self._removed)

    def _removed(self, ok, result):
        if not ok:
            # Keep the error visible: a refresh would overwrite it. The buttons are
            # enabled again here; the list reloads only after a success.
            self.status.setText(_f("Cannot remove it: {error}", error=result))
            for button in self.scroll.widget().findChildren(QPushButton):
                button.setEnabled(True)
            return
        self.load()
