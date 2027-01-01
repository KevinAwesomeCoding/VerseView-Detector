# -*- coding: utf-8 -*-
import customtkinter as ctk  # type: ignore
import tkinter.messagebox as mb
import tkinter.filedialog as fd
import threading
import asyncio
import logging
# pyaudio imported lazily inside _populate_mics
# pynput imported lazily inside _record_panic_key
import datetime
import re
import os
import sys
import time
import certifi

# macOS SSL Certificate Fix — ensure all SDK-managed connections (AssemblyAI,
# Sarvam, Google Cloud, etc.) use the bundled certifi CA bundle.
os.environ["SSL_CERT_FILE"] = certifi.where()
os.environ["REQUESTS_CA_BUNDLE"] = certifi.where()

import json
import subprocess
import atexit
import signal
import settings as cfg  # type: ignore
import vv_streaming_master as engine  # type: ignore
import session_state as _session  # type: ignore
from desktop_control import DesktopControl
from desktop_settings import DesktopSettings, GuiSettings
import observer_feed
from live_points_app import LivePointsController  # type: ignore
try:
    import updater as _updater  # type: ignore
except ImportError:
    _updater = None


def _get_python_executable() -> str:
    """
    Return a real Python interpreter path for spawning child scripts.

    When running as a PyInstaller frozen bundle, sys.executable points to the
    app bundle itself (the .app on macOS / the .exe on Windows) — NOT a Python
    interpreter. Spawning [sys.executable, script] from a frozen build therefore
    re-launches the whole app instead of the intended script. This locates a real
    interpreter to spawn instead. From source, sys.executable is already correct.
    """
    if getattr(sys, "frozen", False):
        # NOTE: do NOT use _MEIPASS/python — in a PyInstaller bundle that file is
        # a shared library (Mach-O dylib / .so), not a runnable interpreter; the
        # execute bit is set so os.access(X_OK) passes, but exec'ing it fails with
        # "[Errno 8] Exec format error". Only genuine system interpreters qualify.
        candidates = [
            "/usr/bin/python3",
            "/usr/local/bin/python3",
            "/opt/homebrew/bin/python3",
        ]
        for c in candidates:
            if c and os.path.isfile(c) and os.access(c, os.X_OK):
                return c
        # Last resort: resolve a real interpreter from PATH.
        import shutil
        for name in ("python3", "python"):
            found = shutil.which(name)
            if found:
                return found
        return "python3"
    return sys.executable


APP_VERSION = "1.2.0"

def _read_build_version() -> str:
    """Read the build tag from version.txt bundled by CI, or fall back to APP_VERSION."""
    try:
        import sys, os
        base = sys._MEIPASS if hasattr(sys, "_MEIPASS") else os.path.dirname(os.path.abspath(__file__))
        path = os.path.join(base, "version.txt")
        with open(path, encoding="utf-8") as f:
            v = f.read().strip()
        return v if v and v != "dev" else APP_VERSION
    except Exception:
        return APP_VERSION

BUILD_VERSION = _read_build_version()

ctk.set_appearance_mode("dark")

ctk.set_default_color_theme("blue")


# ── DESIGN SYSTEM ──
# Established in Part 1, now sourced from the shared ui_theme module so the Live
# Points tab (live_points_app.py) uses the EXACT same constants — one system, no
# parallel styles. Star-import keeps every Part-1 reference (COL_*, FS_*, PAD_*)
# working as a plain module global.
from ui_theme import *  # noqa: F401,F403


class GUILogHandler(logging.Handler):
    def __init__(self, callback):
        super().__init__()
        self.callback = callback


    def emit(self, record):
        if getattr(record, "vv_delivery_event", False):
            return  # polled by the bounded diagnostics panel on the Tk thread
        # Decide pane routing from an EXPLICIT, immutable per-stream identifier —
        # never by parsing the visible "[PRI-…]/[SEC-…]" text, and never by an
        # implicit thread/task context:
        #   • record.vv_transcript marks a line as transcript text (only these
        #     are eligible for a transcript pane).
        #   • record.vv_stream_role ("primary"/"secondary") is stamped by the
        #     engine's transcript handler at stream creation and travels WITH the
        #     record, so it is correct regardless of which thread emits the log.
        # Status/startup/reconnect lines are NOT flagged vv_transcript, so they
        # resolve to role=None and stay in the neutral (primary) log area.
        stream_role = None
        if getattr(record, "vv_transcript", False):
            role = getattr(record, "vv_stream_role", None)
            if role in ("primary", "secondary"):
                stream_role = role
            else:
                # Legacy/edge fallback ONLY (a transcript record without an
                # explicit role): try the contextvar, else route to the neutral
                # pane — never guess by content/timing.
                try:
                    cv = engine.STT_STREAM_ROLE.get()
                except Exception:
                    cv = None
                if cv in ("primary", "secondary"):
                    stream_role = cv
                else:
                    stream_role = None   # ambiguous → neutral pane
                    # Defensive debug (stderr, never re-enters logging): a
                    # transcript event with no resolvable role should not happen
                    # once handlers stamp the role — surface it if it ever does.
                    try:
                        import sys as _sys
                        print("[VerseView] transcript log with no stream role — "
                              "routed to neutral pane", file=_sys.stderr)
                    except Exception:
                        pass
        self.callback(self.format(record), stream_role)



class VerseViewApp(ctk.CTk):
    def __init__(self):
        super().__init__()
        self.title(f"VerseView Detector  v{APP_VERSION}  [{BUILD_VERSION}]")
        self.geometry("1060x700")
        self.minsize(800, 500)
        
        try:
            base_path = sys._MEIPASS if hasattr(sys, "_MEIPASS") else os.path.dirname(os.path.abspath(__file__))
            if sys.platform == "win32":
                icon_path = os.path.join(base_path, "app_icon.ico")
                self.iconbitmap(icon_path)
            else:
                import tkinter as tk
                icon_path = os.path.join(base_path, "app_icon.png")
                icon_img = tk.PhotoImage(file=icon_path)
                self.iconphoto(True, icon_img)
        except Exception as e:
            logging.warning(f"Could not load app icon: {e}")

        self._s                   = cfg.load()
        self._running             = False
        self._closing             = False
        self._clean_exit          = False   # set True only on an intentional, clean close
        self._engine_thread       = None
        self._notes_saved         = False   # True once notes have been written to a file
        self._notes_generated     = False   # True once notes have been generated (manually or auto)
        self._worship_mode_active = False
        self.pinned               = False


        self._desktop_control = None
        self._desktop_stopping = False
        self._mic_refreshing = False
        self.mic_device_map = {}
        from desktop_backend import DeviceInventory
        self._mic_test_inventory = DeviceInventory(lambda: [], initial=[])
        self._build_ui()
        self._populate_mics()
        self.after(3000, self._poll_mics)
        self.after(500, self._refresh_mic_activity)
        self.bind('<FocusIn>', lambda _event: self._populate_mics(), add='+')
        self._attach_log_handler()
        self._load_into_ui()
        if os.getenv("VERSEVIEW_DESKTOP_CONTROL") == "1" and observer_feed._publisher.enabled:
            observer_feed.begin({"streams": {}})
            try:
                binding = GuiSettings(self, cfg)
                desktop_settings = DesktopSettings(binding.read, binding.apply)
                self._desktop_control = DesktopControl(
                    observer_feed._publisher, self._desktop_state, self._desktop_start, self._stop,
                    enabled=True, settings=desktop_settings, refresh_devices=self._populate_mics)
                self.after(250, self._desktop_tick)
            except Exception:
                self._append_log("⚠️ Desktop control unavailable; using detector controls.")
        # Shift+Escape panic binding — no pynput, no permissions needed
        self.bind("<Shift-Escape>", lambda e: self._panic_shortcut())
        # Trigger auto-start / smart schedule after window is ready
        self.after(500, self._check_auto_start)
        # Check for a saved session from an emergency quit and offer to restore
        self.after(800, self._check_restore_session)
        self._last_history_len = 0
        self.after(1000, self._update_history_loop)
        self.after(1500, self._update_chapter_browser_loop)
        # Session autosave: periodically persist a restorable session snapshot so
        # the previous session can always be restored on next launch — after a
        # normal close AND after an unexpected crash / freeze / force-close.
        # First tick after one interval — nothing to save before then.
        self.after(self._AUTOSAVE_INTERVAL_MS, self._autosave_session_loop)
        # Silent update check — runs 15s after startup so it never delays launch
        self.after(15000, self._check_for_update_bg)
        # Settings sync — runs 3s after launch so UI is fully ready
        self.after(3000, self._sync_settings_on_launch)
        # Auto-start Discord bot fires via _on_bridge_ready once bridge is live


    # ─────────────────────────────────────────────────
    # DESIGN-SYSTEM HELPERS  (reused across tabs — Part 2 too)
    # ─────────────────────────────────────────────────
    def _f(self, size=FS_BODY, weight="normal"):
        """Font in the app's typographic scale."""
        return ctk.CTkFont(size=size, weight=weight)

    def _section_card(self, parent, title, *, pack=True):
        """A section header label followed by a rounded card container.

        Returns the card frame (column 0 stretches). Widgets grouped inside a
        card read as one intentional block instead of a flat stack of rows."""
        ctk.CTkLabel(
            parent, text=title, anchor="w",
            font=self._f(FS_SECTION, "bold"), text_color=COL_TEXT_MUTED,
        ).pack(fill="x", padx=PAD_S, pady=(PAD_L, PAD_S))
        card = ctk.CTkFrame(
            parent, fg_color=COL_CARD, corner_radius=10,
            border_width=1, border_color=COL_CARD_BORDER,
        )
        if pack:
            card.pack(fill="x", padx=PAD_XS, pady=(0, PAD_S))
        card.grid_columnconfigure(0, weight=1)
        return card

    def _card_field(self, card, r, label, *, show="", width=110,
                    default="", placeholder=""):
        """A label + entry row inside a card (label col 0, entry col 1 stretches).
        Returns the entry so the caller can keep its widget reference/attr."""
        card.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(
            card, text=label, anchor="w",
            font=self._f(FS_LABEL), text_color=COL_TEXT,
        ).grid(row=r, column=0, sticky="w", padx=(PAD_M, PAD_S), pady=PAD_S)
        e = ctk.CTkEntry(card, width=width, show=show, placeholder_text=placeholder)
        if default:
            e.insert(0, default)
        e.grid(row=r, column=1, sticky="ew", padx=(PAD_S, PAD_M), pady=PAD_S)
        return e

    def _neutral_button(self, parent, text, command, **kw):
        """A consistent neutral / secondary button (outlined, muted)."""
        opts = dict(
            fg_color="transparent", border_width=1, border_color=COL_BTN_BORDER,
            text_color=COL_BTN_TEXT, hover_color=COL_BTN_HOVER,
            font=self._f(FS_BODY),
        )
        opts.update(kw)
        return ctk.CTkButton(parent, text=text, command=command, **opts)

    # ─────────────────────────────────────────────────
    # UI BUILD
    # ─────────────────────────────────────────────────
    def _build_ui(self):
        self.tabview = ctk.CTkTabview(self)
        self.tabview.pack(fill="both", expand=True, padx=PAD_M, pady=(0, PAD_M))
        # Tie the tab bar to the design system so the selected tab uses the app
        # accent — one cohesive shell across all three tabs.
        self.tabview.configure(
            segmented_button_selected_color=COL_ACCENT,
            segmented_button_selected_hover_color=COL_ACCENT_HOVER,
        )
        try:
            self.tabview._segmented_button.configure(font=self._f(FS_LABEL, "bold"))
        except Exception:
            pass


        # Add the two tabs
        self.tab_vv   = self.tabview.add("VerseView Detector")
        self.tab_live = self.tabview.add("Live Points")
        self.tab_bot  = self.tabview.add("🤖 Discord Bot")


        self._build_bot_tab()

        self.tab_vv.grid_columnconfigure(0, weight=3)
        self.tab_vv.grid_columnconfigure(1, weight=2)
        self.tab_vv.grid_rowconfigure(0, weight=1)


        # ── LEFT PANEL ──
        left = ctk.CTkFrame(self.tab_vv)
        left.grid(row=0, column=0, padx=(12, 6), pady=12, sticky="nsew")
        left.grid_rowconfigure(1, weight=1)
        left.grid_columnconfigure(0, weight=1)


        # ── TOP TOOLBAR ──────────────────────────────────────────────────────
        # Two visually distinct groups: PRIMARY session controls in a raised card
        # on the left (Start / Stop / status), and secondary UTILITIES on the
        # right, with the destructive Emergency Quit fenced off behind a divider.
        top = ctk.CTkFrame(left, fg_color="transparent")
        top.grid(row=0, column=0, padx=PAD_M, pady=(PAD_M, PAD_S), sticky="ew")

        # ── Primary cluster: Start / Stop / status (carded) ──
        session = ctk.CTkFrame(top, fg_color=COL_CARD, corner_radius=10,
                               border_width=1, border_color=COL_CARD_BORDER)
        session.pack(side="left")

        self.btn_start = ctk.CTkButton(
            session, text="▶  Start", width=104, height=34,
            fg_color=COL_ACCENT, hover_color=COL_ACCENT_HOVER,
            font=self._f(13, "bold"),
            command=self._start
        )
        self.btn_start.pack(side="left", padx=(PAD_M, PAD_S), pady=PAD_M)

        self.btn_stop = ctk.CTkButton(
            session, text="■  Stop", width=104, height=34,
            fg_color=COL_DANGER, hover_color=COL_DANGER_HOVER,
            font=self._f(13, "bold"),
            state="disabled", command=self._stop
        )
        self.btn_stop.pack(side="left", padx=(0, PAD_M), pady=PAD_M)

        self.lbl_status = ctk.CTkLabel(
            session, text="● Stopped",
            text_color=COL_TEXT_MUTED,
            font=self._f(13, "bold")
        )
        self.lbl_status.pack(side="left", padx=(0, PAD_L))

        # ── Utility cluster: Worship / Update / Pin  |  Emergency Quit ──
        utils = ctk.CTkFrame(top, fg_color="transparent")
        utils.pack(side="right")

        # Emergency Quit — guarded: fenced behind a divider, outlined danger so a
        # deliberate click is required (packed first so it sits at the far right).
        self.btn_eq = ctk.CTkButton(
            utils, text="⏻", width=40, height=34,
            fg_color="transparent", border_color=COL_DANGER, border_width=2,
            text_color=COL_DANGER, hover_color=COL_DANGER_TINT,
            font=self._f(16, "bold"),
            command=self._emergency_quit
        )
        self.btn_eq.pack(side="right", padx=(PAD_M, 0))

        ctk.CTkFrame(utils, width=1, height=26, fg_color=COL_DIVIDER).pack(
            side="right", padx=PAD_M, pady=PAD_S)

        # Always-on-top pin
        self.btn_pin = ctk.CTkButton(
            utils, text="📌", width=38, height=34,
            fg_color="transparent", border_color=COL_BTN_BORDER, border_width=1,
            text_color=COL_BTN_TEXT, hover_color=COL_BTN_HOVER,
            font=self._f(14),
            command=self._toggle_pin
        )
        self.btn_pin.pack(side="right", padx=PAD_S)

        # Update / check-for-update — always visible
        self._update_info = None
        self.btn_update = ctk.CTkButton(
            utils, text="⟳ Check for Update", width=156, height=34,
            fg_color="transparent", border_color=COL_BTN_BORDER, border_width=1,
            text_color=COL_BTN_TEXT, hover_color=COL_BTN_HOVER,
            font=self._f(FS_SMALL),
            command=self._manual_check_update
        )
        self.btn_update.pack(side="right", padx=PAD_S)

        self.btn_worship = ctk.CTkButton(
            utils, text="🎵 Worship", width=112, height=34,
            fg_color="transparent", border_color=COL_TOGGLE, border_width=2,
            text_color=COL_TEXT, hover_color=COL_TOGGLE_HOVER,
            font=self._f(FS_BODY, "bold"),
            command=self._toggle_worship_mode
        )
        self.btn_worship.pack(side="right", padx=PAD_S)


        # ── VERTICAL SPLIT: transcript/history (top) ⇕ Suggestions (bottom) ──
        # Dedicated container so the Suggestions panel resizes with the SAME
        # draggable-divider pattern as the primary/secondary transcript split —
        # only vertical. Row weights (in-memory, exactly like the transcript
        # split's _left_weight/_right_weight) hold the ratio for the session.
        self._sugg_top_weight    = 1000   # transcript + history region
        self._sugg_bottom_weight = 300    # Suggestions panel
        mid = ctk.CTkFrame(left, fg_color="transparent")
        mid.grid(row=1, column=0, padx=PAD_M, pady=(0, PAD_M), sticky="nsew")
        mid.grid_columnconfigure(0, weight=1)
        # Keep both history headers and several transcript lines visible when
        # the default window shrinks the weighted rows around diagnostics.
        mid.grid_rowconfigure(0, weight=self._sugg_top_weight, minsize=200)
        mid.grid_rowconfigure(1, weight=0)                           # divider — fixed
        mid.grid_rowconfigure(2, weight=self._sugg_bottom_weight)    # Suggestions — grows
        self._sugg_split_container = mid

        # ── SPLIT FRAME FOR LOGS AND HISTORY ──
        split_frame = ctk.CTkFrame(mid, fg_color="transparent")
        split_frame.grid(row=0, column=0, sticky="nsew")
        split_frame.grid_rowconfigure(1, weight=1)
        split_frame.grid_columnconfigure(0, weight=1)
        split_frame.grid_columnconfigure(1, weight=0) # lock sidebar width

        # Container for the log area — expands horizontally to support split view
        self._log_container = ctk.CTkFrame(split_frame, fg_color="transparent")
        self._log_container.grid(row=1, column=0, padx=(0, PAD_S), sticky="nsew")
        self._log_container.grid_rowconfigure(1, weight=1)
        self._log_container.grid_columnconfigure(0, weight=1)   # primary — always present
        self._log_container.grid_columnconfigure(1, weight=0)   # divider — fixed
        self._log_container.grid_columnconfigure(2, weight=1)   # secondary — shown in dual mode

        # Primary header label (shown only in dual mode)
        self._pri_header = ctk.CTkLabel(
            self._log_container, text="Primary",
            font=self._f(FS_SMALL, "bold"),
            text_color=COL_TEXT_MUTED, anchor="w",
        )
        # NOT gridded yet — _set_dual_log_view() controls visibility

        # Transcript pane styling — a calm sunken panel with a comfortable
        # reading font so it scans cleanly during a live service.
        self.log_box = ctk.CTkTextbox(
            self._log_container, state="disabled",
            font=("Segoe UI", 13), wrap="word",
            fg_color=COL_INSET, corner_radius=8,
            border_width=1, border_color=COL_CARD_BORDER,
        )
        self.log_box.grid(row=1, column=0, sticky="nsew")

        # Secondary header + panel (hidden until dual mode is enabled)
        self._sec_header = ctk.CTkLabel(
            self._log_container, text="Secondary",
            font=self._f(FS_SMALL, "bold"),
            text_color=COL_TEXT_MUTED, anchor="w",
        )
        self._sec_log_box = ctk.CTkTextbox(
            self._log_container, state="disabled",
            font=("Segoe UI", 13), wrap="word",
            fg_color=COL_INSET, corner_radius=8,
            border_width=1, border_color=COL_CARD_BORDER,
        )
        self._left_weight = 1000
        self._right_weight = 1000

        # Divider between the two panels (hidden until dual mode enabled) —
        # a clear, draggable rule so the split reads at a glance.
        self._log_divider = ctk.CTkFrame(
            self._log_container, width=3, fg_color=COL_DIVIDER,
            cursor="sb_h_double_arrow"
        )

        def _on_divider_drag(event):
            c_width = self._log_container.winfo_width()
            if c_width < 100: return
            x_rel = event.x_root - self._log_container.winfo_rootx()
            min_w = 150
            if x_rel < min_w: x_rel = min_w
            elif x_rel > c_width - min_w: x_rel = c_width - min_w
            
            self._left_weight = int((x_rel / c_width) * 1000)
            self._right_weight = 1000 - self._left_weight
            self._log_container.grid_columnconfigure(0, weight=self._left_weight)
            self._log_container.grid_columnconfigure(2, weight=self._right_weight)
            
        self._log_divider.bind("<B1-Motion>", _on_divider_drag)
        self._log_divider.bind("<Button-1>", _on_divider_drag)


        # Read the actual rendered bg color from log_box so scroll frames match exactly
        _log_fg = COL_INSET

        history_right = ctk.CTkFrame(split_frame, fg_color="transparent", width=240)
        history_right.grid(row=1, column=1, padx=(2, 0), sticky="nsew")
        history_right.grid_rowconfigure(1, weight=1)   # verse history — grows
        history_right.grid_rowconfigure(3, weight=1)   # chapter browser — grows equally
        history_right.grid_rowconfigure(2, weight=0)   # divider label — fixed
        history_right.grid_rowconfigure(4, weight=0)   # manual entry — fixed
        history_right.grid_columnconfigure(0, weight=1)
        history_right.grid_propagate(False)

        self.btn_clear_history = ctk.CTkButton(
            history_right, text="Clear", height=20, width=50,
            fg_color="transparent", border_width=1,
            text_color=("gray40", "gray60"),
            font=ctk.CTkFont(size=11),
            command=self._clear_verse_history
        )
        self.btn_clear_history.grid(row=0, column=0, pady=(0, 2), sticky="ew")

        # Rounded wrapper gives visible corners; scroll frame fills it flush
        _hist_wrapper = ctk.CTkFrame(
            history_right, fg_color=_log_fg, corner_radius=10
        )
        _hist_wrapper.grid(row=1, column=0, sticky="nsew")
        _hist_wrapper.grid_rowconfigure(0, weight=1)
        _hist_wrapper.grid_columnconfigure(0, weight=1)

        self.history_scroll_frame = ctk.CTkScrollableFrame(
            _hist_wrapper, width=228, label_text="📜 Verse History",
            label_font=ctk.CTkFont(size=10, weight="bold"),
            fg_color=_log_fg,
            corner_radius=10,
            scrollbar_button_color=("gray70", "gray30"),
            scrollbar_button_hover_color=("gray60", "gray40"),
        )
        self.history_scroll_frame.grid(row=0, column=0, sticky="nsew", padx=0, pady=0)
        self.history_scroll_frame.grid_columnconfigure(0, weight=1)
        self.after(200, lambda: self._sync_scrollframe_bg(
            self.history_scroll_frame, _log_fg))

        # ── thin separator instead of label ──
        _sep = ctk.CTkFrame(history_right, height=1, fg_color=("gray70", "gray35"))
        _sep.grid(row=2, column=0, sticky="ew", padx=4, pady=(3, 3))

        # store reference for the chapter header text update
        # (Header now integrated into ScrollableFrame label)

        _chap_wrapper = ctk.CTkFrame(
            history_right, fg_color=_log_fg, corner_radius=10
        )
        _chap_wrapper.grid(row=3, column=0, sticky="nsew")
        _chap_wrapper.grid_rowconfigure(0, weight=1)
        _chap_wrapper.grid_columnconfigure(0, weight=1)

        self.chapter_browser_frame = ctk.CTkScrollableFrame(
            _chap_wrapper, width=228, label_text="📖 Chapter Verses",
            label_font=ctk.CTkFont(size=10, weight="bold"),
            fg_color=_log_fg,
            corner_radius=10,
            scrollbar_button_color=("gray70", "gray30"),
            scrollbar_button_hover_color=("gray60", "gray40"),
        )
        self.chapter_browser_frame.grid(row=0, column=0, sticky="nsew", padx=0, pady=0)
        self.chapter_browser_frame.grid_columnconfigure(0, weight=1)
        self.after(200, lambda: self._sync_scrollframe_bg(
            self.chapter_browser_frame, _log_fg))

        self._chapter_browser_loaded = ""  # "Genesis 1" — skip reload if same
        self._chapter_browser_loading = False

        # ── MANUAL VERSE ENTRY ──
        self.manual_verse_entry = ctk.CTkEntry(
            history_right,
            placeholder_text="e.g. gen 3 2  or  john 3:16",
            font=ctk.CTkFont(size=10),
            height=26,
        )
        self.manual_verse_entry.grid(row=4, column=0, sticky="ew", pady=(4, 2))
        self.manual_verse_entry.bind("<Return>", lambda e: self._send_manual_verse())


        # ── DRAGGABLE DIVIDER between transcript/history and the Suggestions panel ──
        # Same interaction pattern as the transcript divider (self._log_divider),
        # just horizontal: a thin COL_DIVIDER bar that adjusts grid ROW weights on
        # <B1-Motion>, with min-size clamping so neither region collapses to zero.
        def _on_sugg_divider_drag(event):
            c_height = mid.winfo_height()
            if c_height < 120:
                return
            y_rel = event.y_root - mid.winfo_rooty()
            min_top    = 140   # transcript/history keeps a usable height
            min_bottom = 70    # Suggestions keeps at least its header + status visible
            if y_rel < min_top:
                y_rel = min_top
            elif y_rel > c_height - min_bottom:
                y_rel = c_height - min_bottom
            self._sugg_top_weight    = int((y_rel / c_height) * 1000)
            self._sugg_bottom_weight = 1000 - self._sugg_top_weight
            mid.grid_rowconfigure(0, weight=self._sugg_top_weight)
            mid.grid_rowconfigure(2, weight=self._sugg_bottom_weight)

        self._sugg_divider = ctk.CTkFrame(
            mid, height=3, fg_color=COL_DIVIDER, cursor="sb_v_double_arrow"
        )
        self._sugg_divider.grid(row=1, column=0, sticky="ew", pady=PAD_S)
        self._sugg_divider.bind("<B1-Motion>", _on_sugg_divider_drag)
        self._sugg_divider.bind("<Button-1>", _on_sugg_divider_drag)
        # Keep a reference (harmless) so the drag behaviour is unit-testable.
        self._on_sugg_divider_drag = _on_sugg_divider_drag

        # ── VERSE SUGGESTIONS PANEL (Contextual Watcher) ──
        # Now a RESIZABLE panel: it lives at mid row 2 and grows/shrinks via the
        # divider above. It is entirely separate from the primary/secondary
        # transcript panes in split_frame — it never touches log_box / _sec_log_box.
        self._build_suggestions_panel(mid)

        diagnostics = ctk.CTkFrame(mid, fg_color=COL_INSET)
        diagnostics.grid(row=3, column=0, sticky="ew", pady=(PAD_S, 0))
        ctk.CTkLabel(diagnostics, text="Verse Delivery Diagnostics",
                     font=self._f(FS_SMALL, "bold")).pack(anchor="w", padx=PAD_S)
        self._delivery_diag_box = ctk.CTkTextbox(diagnostics, height=90, state="disabled",
                                                font=ctk.CTkFont(size=10))
        self._delivery_diag_box.pack(fill="x", padx=PAD_S, pady=(0, PAD_S))
        self._delivery_diag_snapshot = []
        self.after(500, self._update_delivery_diagnostics)

        # ── ACTION BUTTONS ROW ──
        action_frame = ctk.CTkFrame(left, fg_color="transparent")
        action_frame.grid(row=2, column=0, padx=PAD_M, pady=(0, PAD_M), sticky="ew")
        action_frame.grid_columnconfigure(1, weight=1)

        self._neutral_button(
            action_frame, "Clear Log", self._clear_log,
            height=32, width=84,
        ).grid(row=0, column=0, padx=(0, PAD_M), sticky="w")

        self.btn_summary = ctk.CTkButton(
            action_frame, text="📝  Generate Sermon Notes", height=34,
            fg_color=COL_WARN, hover_color=COL_WARN_HOVER,
            font=self._f(13, "bold"), text_color="white",
            command=self._generate_summary
        )
        self.btn_summary.grid(row=0, column=1, padx=PAD_M, sticky="ew")

        self.btn_clear_sermon = ctk.CTkButton(
            action_frame, text="🗑  Clear Memory", height=32, width=120,
            fg_color="transparent", border_width=1, border_color=COL_DANGER,
            text_color=COL_DANGER, hover_color=COL_DANGER_TINT,
            font=self._f(FS_BODY),
            command=self._clear_sermon_memory
        )
        self.btn_clear_sermon.grid(row=0, column=2, padx=(PAD_M, 0), sticky="e")


        # ── RIGHT PANEL ──
        right = ctk.CTkScrollableFrame(
            self.tab_vv, label_text="⚙   Settings",
            label_font=self._f(FS_TITLE, "bold")
        )
        right.grid(row=0, column=1, padx=(PAD_S, PAD_L), pady=PAD_L, sticky="nsew")
        right.grid_columnconfigure(0, weight=1)


        row = 0


        def sep_label(text):
            nonlocal row
            lbl = ctk.CTkLabel(
                right, text=text, anchor="w",
                font=self._f(FS_SECTION, "bold"),
                text_color=COL_TEXT_MUTED
            )
            lbl.grid(row=row, column=0, sticky="ew", padx=PAD_L, pady=(PAD_L, PAD_S))
            row += 1  # type: ignore
            return lbl


        def add_entry(placeholder="", show=""):
            nonlocal row
            e = ctk.CTkEntry(right, placeholder_text=placeholder, show=show)
            e.grid(row=row, column=0, sticky="ew", padx=14, pady=(0, 4))
            row += 1  # type: ignore
            return e


        def add_option(values):
            nonlocal row
            var = ctk.StringVar(value=values[0])
            m   = ctk.CTkOptionMenu(right, variable=var, values=values)
            m.grid(row=row, column=0, sticky="ew", padx=14, pady=(0, 4))
            row += 1  # type: ignore
            return var, m


        # Language
        sep_label("Language")
        self.lang_var, self.lang_menu = add_option([
            "English",
            "Malayalam",
            "Hindi",
            "Multi-Language",
        ])

        def _on_ml_raw_toggle():
            engine.show_malayalam_raw = self.ml_raw_var.get()

        self.ml_raw_var = ctk.BooleanVar(value=False)
        self.ml_raw_cb = ctk.CTkCheckBox(
            right, text="Show Malayalam 🇮🇳",
            variable=self.ml_raw_var,
            command=_on_ml_raw_toggle
        )
        self.ml_raw_cb.grid(row=row, column=0, sticky="w", padx=14, pady=(2, 4))
        row += 1

        def _on_lang_changed(val):
            is_ml    = val == "Malayalam"
            is_hi    = val == "Hindi"
            is_multi = val == "Multi-Language"
            self.ml_raw_cb.configure(state="normal" if is_ml else "disabled")
            self.ml_translit_cb.configure(state="normal" if is_ml else "disabled")

            # AssemblyAI streaming only supports EN/ES/DE/FR/IT/PT.
            # Malayalam uses Sarvam only.
            # Hindi can use Deepgram (Nova-3) or Sarvam AI — user picks in STT Engine.
            # Multi-Language can only use the Multilingual model.
            if is_ml:
                new_opts = ["Sarvam AI", "Gladia", "Google Cloud STT", "Local Whisper", "Azure Speech", "AI4Bharat IndicConformer (local)"]
            elif is_hi:
                new_opts = ["Deepgram", "Sarvam AI", "Gladia", "Google Cloud STT", "Local Whisper"]
            elif is_multi:
                new_opts = ["Deepgram", "AssemblyAI (Universal-3 Multilingual)", "Google Cloud STT", "Local Whisper"]
            else:
                new_opts = ["Deepgram", "AssemblyAI (Universal-3 Pro)", "AssemblyAI (Universal-3 Multilingual)", "Gladia", "Google Cloud STT", "Local Whisper", "Azure Speech"]

            self.stt_engine_menu.configure(values=new_opts)
            # Reset to the first (default) option for the new language
            self.stt_engine_var.set(new_opts[0])
            self._update_log_headers()

        self.lang_menu.configure(command=_on_lang_changed)


        # STT Engine
        sep_label("STT Engine")
        self.stt_engine_var, self.stt_engine_menu = add_option([
            "Deepgram",
            "AssemblyAI (Universal-3 Pro)",
            "AssemblyAI (Universal-3 Multilingual)",
            "Gladia",
            "Google Cloud STT",
            "Local Whisper",
            "Azure Speech",
        ])

        sep_label("Gladia audio processing region")
        self.gladia_region_var, self.gladia_region_menu = add_option(["EU · eu1", "US · us1"])
        self.gladia_region_confirmed_var = ctk.BooleanVar(value=False)
        self.gladia_region_confirmed_cb = ctk.CTkCheckBox(
            right, text="Confirm this region before sending audio to Gladia",
            variable=self.gladia_region_confirmed_var)
        self.gladia_region_confirmed_cb.grid(row=row, column=0, sticky="w", padx=14, pady=(2, 4))
        row += 1
        self.gladia_region_menu.configure(
            command=lambda _: self.gladia_region_confirmed_var.set(False))

        # Live-update headers when engine changes
        self.stt_engine_menu.configure(command=lambda _: self._update_log_headers())


        # ── Dual STT toggle ──
        self._dual_stt_open = False
        self.btn_dual_stt = ctk.CTkButton(
            right, text="▶   Dual STT Mode", height=30,
            fg_color="transparent", hover_color=COL_BTN_HOVER,
            text_color=COL_TEXT_MUTED, font=self._f(FS_BODY, "bold"),
            anchor="w",
            command=self._toggle_dual_stt
        )
        self.btn_dual_stt.grid(row=row, column=0, sticky="ew", padx=PAD_M, pady=(PAD_S, PAD_XS))
        self._dual_stt_row = row
        row += 2  # row N+1 is reserved for dual_stt_frame when expanded

        self.dual_stt_frame = ctk.CTkFrame(right, fg_color="transparent")
        self.dual_stt_frame.grid_columnconfigure(0, weight=1)
        self._build_dual_stt()


        # Bible Translation
        sep_label("Bible Translation")
        self.bible_var, self.bible_menu = add_option([
            "KJV", "WEB", "ASV", "NET", "NLT",
            "NIV", "ESV", "NASB", "NKJV", "AMP",
            "CSB", "MSG", "OEB", "WEBBE",
        ])


        # Microphone
        sep_label("Microphone")
        self.mic_var  = ctk.StringVar(value="Loading...")
        self.mic_menu = ctk.CTkOptionMenu(right, variable=self.mic_var, values=["Loading..."])
        self.mic_menu.grid(row=row, column=0, sticky="ew", padx=PAD_L, pady=(0, PAD_S))
        row += 1
        self.mic_status_lbl = ctk.CTkLabel(right, text="Microphone discovery is running…", anchor="w", font=self._f(FS_SMALL))
        self.mic_status_lbl.grid(row=row, column=0, sticky="ew", padx=PAD_L, pady=(0, PAD_XS))
        row += 1
        self._neutral_button(
            right, "↺  Refresh Mics", self._populate_mics, height=30,
        ).grid(row=row, column=0, sticky="ew", padx=PAD_L, pady=(0, PAD_M))
        row += 1
        self.btn_test_mic = self._neutral_button(right, "Test Microphone Briefly", self._test_selected_microphone,
                                                  height=30)
        self.btn_test_mic.grid(row=row, column=0, sticky="ew", padx=PAD_L, pady=(0, PAD_M))
        row += 1


        # VerseView URL
        sep_label("VerseView URL")
        self.url_entry = add_entry("http://localhost:50010/control.html")


        # ── Current Context ──
        sep_label("📌  Current Context")


        ctx_frame = ctk.CTkFrame(right, fg_color="transparent")
        ctx_frame.grid(row=row, column=0, sticky="ew", padx=14, pady=(0, 4))
        ctx_frame.grid_columnconfigure((0, 1, 2), weight=1)
        row += 1


        ctk.CTkLabel(ctx_frame, text="Book",    anchor="center", font=ctk.CTkFont(size=11)).grid(row=0, column=0, padx=2)
        ctk.CTkLabel(ctx_frame, text="Chapter", anchor="center", font=ctk.CTkFont(size=11)).grid(row=0, column=1, padx=2)
        ctk.CTkLabel(ctx_frame, text="Verse",   anchor="center", font=ctk.CTkFont(size=11)).grid(row=0, column=2, padx=2)


        self.ctx_book    = ctk.CTkEntry(ctx_frame, placeholder_text="e.g. John")
        self.ctx_chapter = ctk.CTkEntry(ctx_frame, placeholder_text="e.g. 3")
        self.ctx_verse   = ctk.CTkEntry(ctx_frame, placeholder_text="e.g. 16")


        self.ctx_book.grid(row=1,    column=0, padx=2, pady=2, sticky="ew")
        self.ctx_chapter.grid(row=1, column=1, padx=2, pady=2, sticky="ew")
        self.ctx_verse.grid(row=1,   column=2, padx=2, pady=2, sticky="ew")


        ctk.CTkButton(
            right, text="📌  Set Context", height=32,
            fg_color=COL_TOGGLE, hover_color=COL_TOGGLE_HOVER,
            font=self._f(FS_BODY, "bold"),
            command=self._set_context
        ).grid(row=row, column=0, sticky="ew", padx=PAD_L, pady=(0, PAD_M))
        row += 1


        # ── Options toggle (checkboxes + confidence + panic) ──
        self._opts_open = False
        self.btn_opts = ctk.CTkButton(
            right, text="▶   Options", height=30,
            fg_color="transparent", hover_color=COL_BTN_HOVER,
            text_color=COL_TEXT_MUTED, font=self._f(FS_BODY, "bold"),
            anchor="w",
            command=self._toggle_options
        )
        self.btn_opts.grid(row=row, column=0, sticky="ew", padx=PAD_M, pady=(PAD_L, PAD_XS))
        self._opts_row = row
        row += 2  # row N+1 is reserved for opts_frame when expanded

        self.opts_frame = ctk.CTkFrame(right, fg_color="transparent")
        self.opts_frame.grid_columnconfigure(0, weight=1)
        self._build_options()

        # ── Advanced toggle ──
        self._adv_open = False
        self.btn_adv = ctk.CTkButton(
            right, text="▶   Advanced Settings", height=30,
            fg_color="transparent", hover_color=COL_BTN_HOVER,
            text_color=COL_TEXT_MUTED, font=self._f(FS_BODY, "bold"),
            anchor="w",
            command=self._toggle_advanced
        )
        self.btn_adv.grid(row=row, column=0, sticky="ew", padx=PAD_M, pady=(PAD_S, PAD_XS))
        self._adv_row = row
        row += 2  # row N+1 is reserved for adv_frame when expanded

        self.adv_frame = ctk.CTkFrame(right, fg_color="transparent")
        self.adv_frame.grid_columnconfigure(1, weight=1)
        self._build_advanced()

        ctk.CTkButton(
            right, text="💾  Save Settings", height=36,
            fg_color=COL_ACCENT, hover_color=COL_ACCENT_HOVER,
            font=self._f(13, "bold"),
            command=self._save_settings
        ).grid(row=row + 10, column=0, sticky="ew", padx=PAD_L, pady=(PAD_L, PAD_S))


        self._neutral_button(
            right, "📤  Export Settings", self._export_settings, height=30,
        ).grid(row=row + 11, column=0, sticky="ew", padx=PAD_L, pady=(0, PAD_S))


        self._neutral_button(
            right, "📥  Import Settings", self._import_settings, height=30,
        ).grid(row=row + 12, column=0, sticky="ew", padx=PAD_L, pady=(0, PAD_M))

        # Version badge — 🏷 icon + app version + build tag, bottom-right of settings tab
        ver_frame = ctk.CTkFrame(self.tab_vv, fg_color="transparent")
        ver_frame.grid(row=1, column=0, columnspan=2, pady=(0, 6), sticky="e", padx=14)
        ctk.CTkLabel(
            ver_frame,
            text=f"🏷  v{APP_VERSION}",
            font=ctk.CTkFont(size=10, weight="bold"),
            text_color=("gray45", "gray60")
        ).pack(side="left", padx=(0, 4))
        ctk.CTkLabel(
            ver_frame,
            text=f"build: {BUILD_VERSION}",
            font=ctk.CTkFont(size=10),
            text_color=("gray55", "gray45")
        ).pack(side="left")

        # ── Initialize the Live Points Controller ──
        self.live_app = LivePointsController(self.tab_live)


        self.after(2000, self._refresh_context)


    # ── DISCORD BOT TAB ───────────────────────────────────────────────────────

    _BOT_CONFIG_FILE = "discord_bot_config.json"
    _bot_process: subprocess.Popen | None = None

    def _build_bot_tab(self):
        tab = self.tab_bot
        tab.grid_columnconfigure(0, weight=1)
        tab.grid_rowconfigure(5, weight=1)   # log box grows

        # ── Header ────────────────────────────────────────────────────────────
        ctk.CTkLabel(
            tab, text="🤖  Discord Bot Control",
            font=self._f(FS_TITLE, "bold"), text_color=COL_TEXT,
        ).grid(row=0, column=0, sticky="w", padx=PAD_L, pady=(PAD_L, PAD_S))

        # ── Connection card ───────────────────────────────────────────────────
        ctk.CTkLabel(
            tab, text="Connection", anchor="w",
            font=self._f(FS_SECTION, "bold"), text_color=COL_TEXT_MUTED,
        ).grid(row=1, column=0, sticky="w", padx=PAD_L, pady=(PAD_S, PAD_S))

        fields_frame = ctk.CTkFrame(tab, fg_color=COL_CARD, corner_radius=10,
                                    border_width=1, border_color=COL_CARD_BORDER)
        fields_frame.grid(row=2, column=0, sticky="ew", padx=PAD_L, pady=(0, PAD_M))
        fields_frame.grid_columnconfigure(1, weight=1)

        def field_row(parent, row, label, placeholder, show=None):
            ctk.CTkLabel(parent, text=label, width=118, anchor="w",
                         font=self._f(FS_LABEL), text_color=COL_TEXT).grid(
                row=row, column=0, padx=(PAD_M, PAD_S), pady=PAD_S, sticky="w")
            e = ctk.CTkEntry(parent, placeholder_text=placeholder, show=show or "")
            e.grid(row=row, column=1, sticky="ew", padx=(0, PAD_M), pady=PAD_S)
            return e

        # Token row with show/hide toggle
        ctk.CTkLabel(fields_frame, text="Bot Token", width=118, anchor="w",
                     font=self._f(FS_LABEL), text_color=COL_TEXT).grid(
            row=0, column=0, padx=(PAD_M, PAD_S), pady=PAD_S, sticky="w")
        token_row = ctk.CTkFrame(fields_frame, fg_color="transparent")
        token_row.grid(row=0, column=1, sticky="ew", padx=(0, PAD_M), pady=PAD_S)
        token_row.grid_columnconfigure(0, weight=1)

        self._bot_token_shown = False
        self.bot_token_entry  = ctk.CTkEntry(token_row, placeholder_text="Bot token", show="*")
        self.bot_token_entry.grid(row=0, column=0, sticky="ew")

        def _toggle_token_vis():
            self._bot_token_shown = not self._bot_token_shown
            self.bot_token_entry.configure(show="" if self._bot_token_shown else "*")
            self.bot_token_eye_btn.configure(text="🙈" if self._bot_token_shown else "👁")

        self.bot_token_eye_btn = ctk.CTkButton(
            token_row, text="👁", width=34,
            fg_color="transparent", border_width=1, border_color=COL_BTN_BORDER,
            text_color=COL_BTN_TEXT, hover_color=COL_BTN_HOVER,
            command=_toggle_token_vis
        )
        self.bot_token_eye_btn.grid(row=0, column=1, padx=(PAD_S, 0))

        self.bot_host_entry  = field_row(fields_frame, 1, "VV Host", "127.0.0.1")
        self.bot_port_entry  = field_row(fields_frame, 2, "VV Port", "50011")
        self.bot_guild_entry = field_row(fields_frame, 3, "Guild ID (optional)", "")
        # Bottom breathing room inside the card
        self.bot_guild_entry.grid_configure(pady=(PAD_S, PAD_M))

        # ── Start / Stop buttons ──────────────────────────────────────────────
        btn_row = ctk.CTkFrame(tab, fg_color="transparent")
        btn_row.grid(row=3, column=0, sticky="ew", padx=PAD_L, pady=(0, PAD_M))

        self.bot_start_btn = ctk.CTkButton(
            btn_row, text="▶  Start Bot", width=120, height=34,
            fg_color=COL_ACCENT, hover_color=COL_ACCENT_HOVER,
            font=self._f(13, "bold"),
            command=self._start_bot
        )
        self.bot_start_btn.pack(side="left", padx=(0, PAD_M))

        self.bot_stop_btn = ctk.CTkButton(
            btn_row, text="■  Stop Bot", width=120, height=34,
            fg_color=COL_DANGER, hover_color=COL_DANGER_HOVER,
            font=self._f(13, "bold"),
            state="disabled",
            command=self._stop_bot
        )
        self.bot_stop_btn.pack(side="left", padx=(0, PAD_L))

        self.bot_status_lbl = ctk.CTkLabel(
            btn_row, text="● Stopped",
            text_color=COL_DANGER,
            font=self._f(13, "bold")
        )
        self.bot_status_lbl.pack(side="left")

        # ── Log box ───────────────────────────────────────────────────────────
        ctk.CTkLabel(
            tab, text="Bot Log", anchor="w",
            font=self._f(FS_SECTION, "bold"), text_color=COL_TEXT_MUTED,
        ).grid(row=4, column=0, sticky="w", padx=PAD_L, pady=(PAD_S, PAD_S))

        self.bot_log = ctk.CTkTextbox(
            tab, state="disabled",
            font=("Cascadia Mono", 12), wrap="word",
            fg_color=COL_INSET, corner_radius=8,
            border_width=1, border_color=COL_CARD_BORDER,
        )
        self.bot_log.grid(row=5, column=0, sticky="nsew", padx=PAD_L, pady=(0, PAD_L))

        # Load saved config
        self._load_bot_config()

    def _load_bot_config(self):
        s = self._s
        if s.get("discord_bot_token"):
            self.bot_token_entry.delete(0, "end")
            self.bot_token_entry.insert(0, s["discord_bot_token"])
        self.bot_host_entry.delete(0, "end")
        self.bot_host_entry.insert(0, s.get("vv_host", "127.0.0.1"))
        self.bot_port_entry.delete(0, "end")
        self.bot_port_entry.insert(0, s.get("vv_port", "50011"))
        self.bot_guild_entry.delete(0, "end")
        self.bot_guild_entry.insert(0, s.get("vv_guild_id", ""))

    def _save_bot_config(self):
        self._s = self._collect_settings()
        cfg.save(self._s)

    def _auto_start_bot(self):
        token = self.bot_token_entry.get().strip()
        if token:
            self._start_bot()

    def _on_bridge_ready(self):
        """Called by engine via BRIDGE_READY_CALLBACK once the engine connects.

        The bridge controller reference is now current. If the bot is already
        online (started independently), leave its status alone; otherwise mark it
        ready to start.
        """
        def _update():
            self._bot_log("✅ Engine connected — bridge controller refreshed.")
            # Log detected VerseVIEW version so the operator knows which remote
            # page variant is active (V10 schedule vs V11 events, etc.).
            try:
                ctrl = getattr(engine, "_controller", None)
                _ver = getattr(ctrl, "vv_version", "unknown") if ctrl else "unknown"
                if _ver and _ver != "unknown":
                    self._bot_log(f"📋 VerseVIEW version detected: {_ver}")
                    self._append_log(f"📋 VerseVIEW version: {_ver}")
                else:
                    self._bot_log("⚠️ VerseVIEW version could not be determined.")
            except Exception:
                pass
            bot_online = bool(self._bot_process and self._bot_process.poll() is None)
            if not bot_online:
                self.bot_status_lbl.configure(text="● Ready", text_color=COL_WARN)
                self.bot_start_btn.configure(state="normal")
        self.after(0, _update)       # always schedule onto the tkinter thread

    def _bot_log(self, text: str):
        def _append():
            self.bot_log.configure(state="normal")
            self.bot_log.insert("end", text.rstrip() + "\n")
            self.bot_log.see("end")
            self.bot_log.configure(state="disabled")
        self.after(0, _append)

    def _ensure_bridge(self):
        """Start the Discord↔engine HTTP bridge if it isn't already running.

        The bridge runs independently of the engine so the bot can receive
        commands — including remote /start — while the engine is stopped. Safe to
        call repeatedly: start_bot_bridge() binds the socket only once and just
        refreshes the GUI/controller references on subsequent calls.
        """
        try:
            from vv_bot_bridge import start_bot_bridge
            start_bot_bridge(
                getattr(engine, "_controller", None),
                port=50011,
                gui_app=self,
            )
            self._bot_log("🔌 Bridge ready (runs independently of the engine).")
        except Exception as e:
            self._bot_log(f"⚠️ Could not start bridge: {e}")

    def _start_bot(self):
        token = self.bot_token_entry.get().strip()
        host  = self.bot_host_entry.get().strip() or "127.0.0.1"
        port  = self.bot_port_entry.get().strip() or "50011"

        if not token:
            mb.showerror("Missing Token", "Please enter a Discord Bot Token.")
            return

        if self._bot_process and self._bot_process.poll() is None:
            self._bot_log("ℹ️ Bot is already running.")
            return

        # Bring the bridge up BEFORE the bot connects, independent of the engine,
        # so remote /start works even while the engine is stopped.
        self._ensure_bridge()

        self._save_bot_config()

        env = os.environ.copy()
        env["VV_BOT_TOKEN"] = token
        guild_id = self.bot_guild_entry.get().strip()
        env["VV_HOST"]      = host
        env["VV_PORT"]      = port
        if guild_id:
            env["VV_GUILD_ID"] = guild_id
        env["PYTHONUNBUFFERED"] = "1"   # flush bot log lines to the log box promptly

        # ── Build the launch command ──────────────────────────────────────────
        # Two fundamentally different cases:
        #   • Frozen bundle (.app / .exe): there is NO loose Python interpreter to
        #     run vv_discord_bot.py with — sys.executable IS the bundled app, and
        #     _MEIPASS/python is a shared library (dylib), not an executable, so
        #     exec'ing it fails with "[Errno 8] Exec format error". The bot's
        #     dependency (discord.py) only exists INSIDE this bundle anyway. So we
        #     RE-LAUNCH this same bundled executable in "bot mode" via VV_RUN_BOT=1,
        #     which the entry point (bottom of this file) detects and uses to run
        #     the bot instead of the GUI.
        #   • From source: run the bot script with the current interpreter.
        if getattr(sys, "frozen", False):
            env["VV_RUN_BOT"] = "1"
            cmd = [sys.executable]
        else:
            base = os.path.dirname(os.path.abspath(__file__))
            bot_script = os.path.join(base, "vv_discord_bot.py")
            if not os.path.exists(bot_script):
                mb.showerror("Not Found", f"vv_discord_bot.py not found at:\n{bot_script}")
                return
            cmd = [_get_python_executable(), bot_script]

        try:
            self._bot_process = subprocess.Popen(
                cmd,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
            )
        except Exception as e:
            mb.showerror("Launch Error", str(e))
            return

        self.bot_start_btn.configure(state="disabled")
        self.bot_stop_btn.configure(state="normal")
        self.bot_status_lbl.configure(text="● Running", text_color=COL_OK)
        self._bot_log("▶ Bot started.")

        # Stream stdout to log box
        def _stream():
            for line in self._bot_process.stdout:
                self._bot_log(line)
            self.after(0, self._on_bot_stopped)

        threading.Thread(target=_stream, daemon=True).start()

    def _stop_bot(self):
        if self._bot_process and self._bot_process.poll() is None:
            self._bot_process.terminate()
            self._bot_log("⏹ Stop requested.")
        self.bot_stop_btn.configure(state="disabled")

    def _on_bot_stopped(self):
        self._bot_log("⏹ Bot stopped.")
        # The bot can be started any time now (it no longer needs the engine).
        self.bot_start_btn.configure(state="normal")
        self.bot_stop_btn.configure(state="disabled")
        if self._running:
            self.bot_status_lbl.configure(text="● Ready", text_color=COL_WARN)
        else:
            self.bot_status_lbl.configure(text="● Stopped", text_color=COL_DANGER)
        self._bot_process = None



    # Panic button "resting" fill — reused by _record_panic_key / _on_panic_recorded
    _PANIC_BTN_FG    = ("gray80", "#3a3a44")
    _PANIC_BTN_HOVER = ("gray72", "#4a4a55")

    def _opt_checkbox(self, card, r, text, var, command=None, state="normal"):
        """Add a body-text checkbox to an Options card at row r."""
        cb = ctk.CTkCheckBox(
            card, text=text, variable=var, command=command, state=state,
            font=self._f(FS_BODY), text_color=COL_TEXT,
            checkbox_width=20, checkbox_height=20,
        )
        cb.grid(row=r, column=0, sticky="w", padx=PAD_M, pady=(PAD_S, PAD_S))
        return cb

    def _build_options(self):
        f = self.opts_frame

        # ── Detection Behavior ──
        card = self._section_card(f, "Detection Behavior")
        self.conf_val_label = ctk.CTkLabel(
            card, text="Confidence Threshold: 75%", anchor="w",
            font=self._f(FS_LABEL, "bold"), text_color=COL_TEXT,
        )
        self.conf_val_label.grid(row=0, column=0, sticky="w", padx=PAD_M, pady=(PAD_M, PAD_XS))
        self.conf_var = ctk.DoubleVar(value=0.75)

        def _update_conf(val):
            self.conf_val_label.configure(text=f"Confidence Threshold: {int(float(val)*100)}%")
            engine.CONFIDENCE_THRESHOLD = float(val)

        self.conf_slider = ctk.CTkSlider(
            card, from_=0.5, to=1.0, variable=self.conf_var, command=_update_conf,
            progress_color=COL_ACCENT, button_color=COL_ACCENT,
            button_hover_color=COL_ACCENT_HOVER,
        )
        self.conf_slider.grid(row=1, column=0, sticky="ew", padx=PAD_M, pady=(0, PAD_M))

        self.manual_var = ctk.BooleanVar(value=True)
        self._opt_checkbox(card, 2, "Require Manual Confirmation (Ask Y/N for low-confidence verses)",
                           self.manual_var,
                           lambda: setattr(engine, "REQUIRE_MANUAL_CONFIRM", self.manual_var.get()))
        self.verify_var = ctk.BooleanVar(value=True)
        self._opt_checkbox(card, 3, "Require Verification (Hear verse twice before displaying)",
                           self.verify_var,
                           lambda: setattr(engine, "REQUIRE_VERIFY", self.verify_var.get()))
        self.verse_interrupt_var = ctk.BooleanVar(value=False)
        self._opt_checkbox(card, 4, "Verse Interrupt (wait for speaker to say verse; 60s timeout; new ref cancels)",
                           self.verse_interrupt_var,
                           lambda: setattr(engine, "VERSE_INTERRUPT_ENABLED", self.verse_interrupt_var.get()))
        self.spoken_numeral_var = ctk.BooleanVar(value=False)
        self._opt_checkbox(card, 5, "Spoken Numeral Mode ('John three sixteen' → John 3:16, no 'verse' keyword)",
                           self.spoken_numeral_var,
                           lambda: setattr(engine, "SPOKEN_NUMERAL_MODE", self.spoken_numeral_var.get()))
        self.smart_amen_var = ctk.BooleanVar(value=True)
        _sa = self._opt_checkbox(card, 6, "Smart Amen (auto-clear screen on 'Let us pray')",
                                 self.smart_amen_var,
                                 lambda: setattr(engine, "SMART_AMEN_ENABLED", self.smart_amen_var.get()))
        self.auto_clear_verse_var = ctk.BooleanVar(value=True)
        self._opt_checkbox(card, 7, "Auto-clear displayed verse after inactivity",
                           self.auto_clear_verse_var,
                           lambda: setattr(engine, "AUTO_CLEAR_VERSE_ENABLED", self.auto_clear_verse_var.get()))
        clear_delay = ctk.CTkFrame(card, fg_color="transparent")
        clear_delay.grid(row=8, column=0, sticky="w", padx=PAD_M, pady=(PAD_S, PAD_M))
        ctk.CTkLabel(clear_delay, text="Clear after (seconds):", font=self._f(FS_BODY), text_color=COL_TEXT).pack(side="left")
        self.auto_clear_verse_seconds_entry = ctk.CTkEntry(clear_delay, width=72)
        self.auto_clear_verse_seconds_entry.pack(side="left", padx=(PAD_S, 0))
        self.auto_clear_verse_seconds_entry.insert(0, "60")

        # ── Language & Transliteration ──
        card = self._section_card(f, "Language & Transliteration")
        self.ml_translit_var = ctk.BooleanVar(value=False)
        self.ml_translit_cb = ctk.CTkCheckBox(
            card, text="Malayalam Transliteration — Manglish / Romanized output (Sarvam translit mode)",
            variable=self.ml_translit_var,
            state="disabled",  # enabled only when language is Malayalam
            font=self._f(FS_BODY), text_color=COL_TEXT,
            checkbox_width=20, checkbox_height=20,
            command=lambda: setattr(engine, "MALAYALAM_TRANSLITERATION", self.ml_translit_var.get()),
        )
        self.ml_translit_cb.grid(row=0, column=0, sticky="w", padx=PAD_M, pady=PAD_M)

        # ── Session & Startup ──
        card = self._section_card(f, "Session & Startup")
        self.auto_save_var = ctk.BooleanVar(value=True)
        self._opt_checkbox(card, 0, "Auto-Save Sermon Notes on App Close", self.auto_save_var)
        self.auto_start_var = ctk.BooleanVar(value=False)
        self._opt_checkbox(card, 1, "Auto-Start on Launch (starts engine automatically)", self.auto_start_var)
        self.smart_schedule_var = ctk.BooleanVar(value=False)
        _ss = self._opt_checkbox(card, 2, "Smart Schedule (auto-set language by day & time)", self.smart_schedule_var)
        _ss.grid_configure(pady=(PAD_S, PAD_XS))
        ctk.CTkLabel(
            card, text="Sat → Malayalam    ·    Sun 9:10 → English    ·    10:40 → Malayalam    ·    4:40 PM → Hindi",
            text_color=COL_TEXT_FAINT, font=self._f(FS_SMALL), anchor="w", justify="left",
        ).grid(row=3, column=0, sticky="w", padx=(PAD_XL, PAD_M), pady=(0, PAD_M))

        # ── ATEM Chroma Key Overlay ──
        card = self._section_card(f, "🎬  ATEM Chroma Key Overlay")
        self.atem_var = ctk.BooleanVar(value=False)
        self._opt_checkbox(card, 0, "Enable ATEM Keyer on Verse Display", self.atem_var, self._on_atem_toggle)

        atem_sub = ctk.CTkFrame(card, fg_color="transparent")
        atem_sub.grid(row=1, column=0, sticky="ew", padx=PAD_M, pady=(0, PAD_M))
        atem_sub.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(atem_sub, text="ATEM IP", anchor="w", width=72, font=self._f(FS_LABEL)).grid(
            row=0, column=0, padx=(0, PAD_M), pady=PAD_XS, sticky="w")
        self.atem_ip_entry = ctk.CTkEntry(atem_sub, placeholder_text="Auto (or enter IP)")
        self.atem_ip_entry.grid(row=0, column=1, sticky="ew", pady=PAD_XS)
        self.atem_scan_btn = ctk.CTkButton(
            atem_sub, text="🔍", width=32,
            fg_color="#4a4a4a", hover_color="#666666",
            command=self._scan_atem_ip
        )
        self.atem_scan_btn.grid(row=0, column=2, sticky="w", padx=(PAD_S, 0), pady=PAD_XS)

        ctk.CTkLabel(atem_sub, text="Key On (s)", anchor="w", width=72, font=self._f(FS_LABEL)).grid(
            row=1, column=0, padx=(0, PAD_M), pady=PAD_XS, sticky="w")
        self.atem_dur_entry = ctk.CTkEntry(atem_sub, placeholder_text="5.0")
        self.atem_dur_entry.grid(row=1, column=1, sticky="ew", pady=PAD_XS)

        # ATEM manual test toggle (colors reset by _toggle_atem_keyer_manual)
        self._atem_sw       = None
        self._atem_keyer_on = False
        self.atem_test_btn  = ctk.CTkButton(
            atem_sub,
            text="◼  Keyer: OFF",
            width=140,
            fg_color="#4a4a4a",
            hover_color="#555555",
            command=self._toggle_atem_keyer_manual
        )
        self.atem_test_btn.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(PAD_M, PAD_XS))

        # ── Panic Keybind ──
        card = self._section_card(f, "Panic Keybind")
        self.panic_var = ctk.StringVar(value="esc")
        if sys.platform.startswith("win"):
            self.panic_btn = ctk.CTkButton(
                card, text="Panic Key: esc",
                fg_color=self._PANIC_BTN_FG, hover_color=self._PANIC_BTN_HOVER,
                text_color=COL_TEXT, font=self._f(FS_BODY),
                command=self._record_panic_key
            )
            self.panic_btn.grid(row=0, column=0, sticky="ew", padx=PAD_M, pady=PAD_M)
        else:
            self.panic_btn = None
            ctk.CTkLabel(
                card, text="⌨️  Panic Key: Shift + Escape (fixed on macOS)",
                text_color=COL_TEXT_FAINT, font=self._f(FS_BODY),
            ).grid(row=0, column=0, sticky="w", padx=PAD_M, pady=PAD_M)


    def _on_dual_stt_toggle(self):
        """Enable/disable the secondary language/engine dropdowns and split log view."""
        state = "normal" if self.dual_stt_var.get() else "disabled"
        self.sec_lang_menu.configure(state=state)
        self.sec_engine_menu.configure(state=state)
        self._set_dual_log_view(self.dual_stt_var.get())

    def _toggle_dual_stt(self):
        self._dual_stt_open = not self._dual_stt_open
        if self._dual_stt_open:
            self.dual_stt_frame.grid(
                row=self._dual_stt_row + 1, column=0,
                sticky="ew", padx=14, pady=(0, 10)
            )
            self.btn_dual_stt.configure(text="▼   Dual STT Mode")
        else:
            self.dual_stt_frame.grid_forget()
            self.btn_dual_stt.configure(text="▶   Dual STT Mode")

    def _build_dual_stt(self):
        # A single card so the dual-STT controls read as one grouped block.
        card = ctk.CTkFrame(self.dual_stt_frame, fg_color=COL_CARD, corner_radius=10,
                            border_width=1, border_color=COL_CARD_BORDER)
        card.pack(fill="x", padx=PAD_XS, pady=(0, PAD_S))
        card.grid_columnconfigure(0, weight=1)
        f = card

        self.dual_stt_var = ctk.BooleanVar(value=False)
        ctk.CTkCheckBox(f, text="Enable Dual STT (run a second STT stream in parallel)",
                        variable=self.dual_stt_var,
                        font=self._f(FS_BODY), text_color=COL_TEXT,
                        checkbox_width=20, checkbox_height=20,
                        command=self._on_dual_stt_toggle).grid(
            row=0, column=0, sticky="w", padx=PAD_M, pady=(PAD_M, PAD_S))

        sec_sub = ctk.CTkFrame(f, fg_color="transparent")
        sec_sub.grid(row=1, column=0, sticky="ew", padx=PAD_M, pady=(0, PAD_M))
        sec_sub.grid_columnconfigure(1, weight=1)

        # ── Secondary Language row ──
        ctk.CTkLabel(sec_sub, text="Secondary Language", anchor="w", width=132,
                     font=self._f(FS_LABEL)).grid(
            row=0, column=0, padx=(0, PAD_M), pady=PAD_XS, sticky="w")
        self.sec_lang_var = ctk.StringVar(value="English")
        self.sec_lang_menu = ctk.CTkOptionMenu(
            sec_sub,
            variable=self.sec_lang_var,
            values=["English", "Malayalam", "Hindi"],
            state="disabled",
        )
        self.sec_lang_menu.grid(row=0, column=1, sticky="ew", pady=PAD_XS)

        # ── Secondary STT Engine row ──
        ctk.CTkLabel(sec_sub, text="Secondary Engine", anchor="w", width=132,
                     font=self._f(FS_LABEL)).grid(
            row=1, column=0, padx=(0, PAD_M), pady=PAD_XS, sticky="w")
        self.sec_engine_var = ctk.StringVar(value="Deepgram")
        self.sec_engine_menu = ctk.CTkOptionMenu(
            sec_sub,
            variable=self.sec_engine_var,
            values=["Deepgram", "AssemblyAI (Universal-3 Pro)", "AssemblyAI (Universal-3 Multilingual)", "Google Cloud STT"],
            state="disabled",
        )
        self.sec_engine_menu.grid(row=1, column=1, sticky="ew", pady=PAD_XS)

        def _on_sec_lang_changed(val):
            """Swap secondary engine options when secondary language changes.
            AssemblyAI streaming only supports EN/ES/DE/FR/IT/PT."""
            if "Malayalam" in val:
                new_opts = ["Sarvam AI", "Google Cloud STT"]
            elif val == "Hindi":
                new_opts = ["Deepgram", "Google Cloud STT"]
            elif val == "Multi-Language":
                new_opts = ["Deepgram", "AssemblyAI (Universal-3 Multilingual)", "Google Cloud STT"]
            else:
                new_opts = ["Deepgram", "AssemblyAI (Universal-3 Pro)", "AssemblyAI (Universal-3 Multilingual)", "Google Cloud STT"]
            self.sec_engine_menu.configure(values=new_opts)
            self.sec_engine_var.set(new_opts[0])
            self._update_log_headers()

        self.sec_lang_menu.configure(command=_on_sec_lang_changed)
        self.sec_engine_menu.configure(command=lambda _: self._update_log_headers())

    def _toggle_options(self):
        self._opts_open = not self._opts_open
        if self._opts_open:
            self.opts_frame.grid(
                row=self._opts_row + 1, column=0,
                sticky="ew", padx=14, pady=(0, 10)
            )
            self.btn_opts.configure(text="▼   Options")
        else:
            self.opts_frame.grid_forget()
            self.btn_opts.configure(text="▶   Options")


    def _build_advanced(self):
        f = self.adv_frame

        # ── Audio & Timing ──
        card = self._section_card(f, "Audio & Timing")
        num_fields = [
            ("Sample Rate",           "16000", "rate_entry"),
            ("Chunk Size",            "4096",  "chunk_entry"),
            ("Cooldown (s)",          "3.0",   "cooldown_entry"),
            ("Dedup Window (s)",      "60",    "dedup_entry"),
            ("No Mic Frames Timeout (s)",   "60",    "silence_entry"),
            ("AAI Turn Cutoff (s)",   "5",     "aai_cutoff_entry"),
            ("GCP Interim Flush (s)", "4",     "gcp_flush_entry"),
        ]
        for i, (lbl, default, attr) in enumerate(num_fields):
            setattr(self, attr, self._card_field(card, i, lbl, width=110, default=default))
        # LLM Fallback option
        rr = len(num_fields)
        ctk.CTkLabel(card, text="LLM Fallback", anchor="w", font=self._f(FS_LABEL),
                     text_color=COL_TEXT).grid(row=rr, column=0, sticky="w",
                                               padx=(PAD_M, PAD_S), pady=(PAD_S, PAD_M))
        self.llm_var = ctk.StringVar(value="Enabled")
        ctk.CTkOptionMenu(
            card, variable=self.llm_var, values=["Enabled", "Disabled"], width=110
        ).grid(row=rr, column=1, sticky="ew", padx=(PAD_S, PAD_M), pady=(PAD_S, PAD_M))

        # ── API Keys ──
        card = self._section_card(f, "API Keys")
        key_fields = [
            ("Deepgram Key",              "dg_key_entry"),
            ("Cerebras API Key",          "cb_key_entry"),
            ("Mistral API Key",           "ms_key_entry"),
            ("Groq API Key",              "or_key_entry"),
            ("Gemini API Key",            "gm_key_entry"),
            ("Sarvam Key",                "sv_key_entry"),
            ("Sarvam API Key (Backup / Personal)", "sv_key_backup_entry"),
            ("AssemblyAI Key",            "aai_key_entry"),
            ("Gladia API Key",            "gladia_key_entry"),
            ("Azure Speech Key",          "azure_key_entry"),
            ("Azure Speech Region",       "azure_region_entry"),
            ("AI4Bharat local .nemo Model Path", "ai4bharat_model_entry"),
            ("GCP Credentials Path",      "gcp_path_entry"),
            ("Local Whisper Endpoint",    "whisper_url_entry"),
            ("Discord Webhook URL",       "dc_key_entry"),
            ("Discord Log Webhook URL",   "dc_log_key_entry"),
            ("Discord Notes Webhook URL", "dc_notes_key_entry"),
        ]
        for j, (lbl, attr) in enumerate(key_fields):
            setattr(self, attr, self._card_field(
                card, j, lbl, show="•", width=200, placeholder="Paste key here"))
        self.discord_log_include_transcripts_var = ctk.BooleanVar(value=False)
        ctk.CTkCheckBox(
            card,
            text="Share recognized words in the Discord session log (explicit opt-in)",
            variable=self.discord_log_include_transcripts_var,
        ).grid(row=len(key_fields), column=0, columnspan=2, sticky="w",
               padx=PAD_M, pady=(PAD_S, PAD_M))
        ctk.CTkLabel(
            card,
            text="When enabled, live and final Discord logs include finalized speech from both STT streams. Discord webhook viewers may retain it. Off keeps decision-only logs.",
            wraplength=460, justify="left", anchor="w", font=self._f(FS_SMALL),
            text_color=COL_TEXT_MUTED,
        ).grid(row=len(key_fields) + 1, column=0, columnspan=2, sticky="ew",
               padx=PAD_M, pady=(0, PAD_M))

        # ── Google Cloud Credentials ──
        # The path field above accepts a raw path (backward compatible), but the
        # recommended flow is this button: it copies the chosen service-account
        # JSON into the app's per-user managed store, which survives auto-updates
        # and can travel to other machines via Export Settings.
        card = self._section_card(f, "Google Cloud Credentials")
        self.btn_gcp_import = self._neutral_button(
            card, "📁  Import Service-Account JSON…", self._import_gcp_credentials, height=32,
        )
        self.btn_gcp_import.grid(row=0, column=0, columnspan=2, sticky="ew",
                                 padx=PAD_M, pady=(PAD_M, PAD_XS))
        self.gcp_cred_status_lbl = ctk.CTkLabel(
            card, text="", anchor="w",
            font=self._f(FS_SMALL), text_color=COL_TEXT_MUTED,
        )
        self.gcp_cred_status_lbl.grid(row=1, column=0, columnspan=2, sticky="ew",
                                      padx=PAD_M, pady=(0, PAD_M))

        # ── Settings Sync ──
        card = self._section_card(f, "Settings Sync")
        self.sync_url_entry = self._card_field(
            card, 0, "Sync URL", width=200,
            placeholder="Direct download URL (Google Drive, etc.)")
        self.btn_sync_now = self._neutral_button(
            card, "⬇  Pull Now", self._sync_settings_now, height=32,
        )
        self.btn_sync_now.grid(row=1, column=0, columnspan=2, sticky="ew",
                               padx=PAD_M, pady=(PAD_XS, PAD_M))

        # ── Local LLM (Ollama) ──
        # A locally-hosted model (Ollama, llama.cpp, LM Studio, vLLM …) offered as
        # an ADDITIONAL provider alongside Groq / Cerebras / Mistral. OFF by
        # default: with the master toggle off nothing here is ever contacted and
        # every role keeps using its existing cloud provider.
        card = self._section_card(f, "🖥️  Local LLM (Ollama)")
        self.local_llm_enabled_var = ctk.BooleanVar(value=False)
        ctk.CTkCheckBox(
            card,
            text="Use Local LLM (off by default — cloud providers unchanged)",
            variable=self.local_llm_enabled_var,
            command=self._on_local_llm_toggle,
            font=self._f(FS_BODY), text_color=COL_TEXT,
            checkbox_width=20, checkbox_height=20,
        ).grid(row=0, column=0, columnspan=2, sticky="w", padx=PAD_M, pady=(PAD_M, PAD_S))

        # Everything below lives in a sub-frame so the whole block can be
        # enabled/disabled as one unit by the master toggle.
        sub = ctk.CTkFrame(card, fg_color="transparent")
        sub.grid(row=1, column=0, columnspan=2, sticky="ew", padx=0, pady=0)
        sub.grid_columnconfigure(1, weight=1)
        self._local_llm_sub = sub

        # ── Endpoint + optional remote authentication ──
        # One endpoint shared by every role below. On the computer that actually
        # runs Ollama this stays on loopback and needs no credentials; on another
        # computer it points at that machine's protected HTTPS front door.
        self.local_llm_endpoint_entry = self._card_field(
            sub, 0, "Local Ollama Endpoint", width=180,
            default=cfg.DEFAULT_LOCAL_LLM_ENDPOINT,
            placeholder="http://127.0.0.1:11434")
        ctk.CTkLabel(
            sub,
            text=("Use http://127.0.0.1:11434 on the model host. Use your protected "
                  "HTTPS endpoint on remote VerseView computers."),
            anchor="w", justify="left", wraplength=420,
            font=self._f(FS_SMALL), text_color=COL_TEXT_FAINT,
        ).grid(row=1, column=0, columnspan=2, sticky="w", padx=PAD_M, pady=(0, PAD_XS))

        conn_fields = [
            ("Auth Token (optional)",  "",            "local_llm_auth_token_entry",
             "blank for 127.0.0.1 — sent as Authorization: Bearer", "•"),
            ("Extra Headers (optional)", "",          "local_llm_extra_headers_entry",
             '{"CF-Access-Client-Id": "…", "CF-Access-Client-Secret": "…"}', "•"),
            ("Model Name",             "llama3.1:8b", "local_llm_model_entry",
             "shared fallback — see `ollama list` on the model host", ""),
            ("Timeout (s)",            "45",          "local_llm_timeout_entry",
             "base budget; verse is shorter, summary longer", ""),
        ]
        for i, (lbl, default, attr, ph, show) in enumerate(conn_fields):
            setattr(self, attr, self._card_field(
                sub, 2 + i, lbl, width=180, default=default, placeholder=ph, show=show))

        _r = 2 + len(conn_fields)
        ctk.CTkLabel(
            sub,
            text=("Leave both optional fields blank for a local endpoint. A remote "
                  "endpoint behind Cloudflare Access needs a service token pasted "
                  "into Extra Headers — see docs/LOCAL_LLM_REMOTE_ACCESS.md."),
            anchor="w", justify="left", wraplength=420,
            font=self._f(FS_SMALL), text_color=COL_TEXT_FAINT,
        ).grid(row=_r, column=0, columnspan=2, sticky="w", padx=PAD_M, pady=(0, PAD_XS))

        # Test Connection — verifies endpoint/auth/model without starting a session.
        _r += 1
        self.btn_local_llm_test = self._neutral_button(
            sub, "🔌  Test Connection", self._test_local_llm, height=32,
        )
        self.btn_local_llm_test.grid(row=_r, column=0, columnspan=2, sticky="ew",
                                     padx=PAD_M, pady=(PAD_S, PAD_XS))
        self.local_llm_test_lbl = ctk.CTkLabel(
            sub, text="", anchor="w", justify="left", wraplength=380,
            font=self._f(FS_SMALL), text_color=COL_TEXT_MUTED,
        )
        self.local_llm_test_lbl.grid(row=_r + 1, column=0, columnspan=2, sticky="ew",
                                     padx=PAD_M, pady=(0, PAD_S))

        # Warm Selected Local Model — loads the model into memory (and applies
        # its keep_alive) ahead of a service, without running a full session.
        # Same model/endpoint/header resolution as Test Connection above.
        self.btn_local_llm_warm = self._neutral_button(
            sub, "🔥  Warm Selected Local Model", self._warm_local_llm, height=32,
        )
        self.btn_local_llm_warm.grid(row=_r + 2, column=0, columnspan=2, sticky="ew",
                                     padx=PAD_M, pady=(0, PAD_XS))
        self.local_llm_warm_lbl = ctk.CTkLabel(
            sub, text="", anchor="w", justify="left", wraplength=380,
            font=self._f(FS_SMALL), text_color=COL_TEXT_MUTED,
        )
        self.local_llm_warm_lbl.grid(row=_r + 3, column=0, columnspan=2, sticky="ew",
                                     padx=PAD_M, pady=(0, PAD_S))
        self.local_llm_warm_at_start_var = ctk.BooleanVar(value=False)
        ctk.CTkCheckBox(
            sub,
            text="Warm Local Model at Service Start (off by default)",
            variable=self.local_llm_warm_at_start_var,
            font=self._f(FS_SMALL), text_color=COL_TEXT,
            checkbox_width=18, checkbox_height=18,
        ).grid(row=_r + 4, column=0, columnspan=2, sticky="w", padx=PAD_M, pady=(0, PAD_S))
        _r += 3   # reserve the 3 rows just added above

        # ── Per-role routing + model names ──
        ctk.CTkLabel(
            sub, text="Route to Local LLM (per role — not all-or-nothing)",
            anchor="w", font=self._f(FS_SECTION, "bold"), text_color=COL_TEXT_MUTED,
        ).grid(row=_r + 2, column=0, columnspan=2, sticky="w",
               padx=PAD_M, pady=(PAD_M, PAD_XS))

        # Each role gets three rows: [Label / Dropdown], [Suggested Model], [Custom Override].
        self._LOCAL_ROLE_VALUES = ["Cloud (default)", "Local LLM"]
        self._LOCAL_MODEL_OPTIONS = [
            "gemma3:4b",
            "gemma3:12b",
            "qwen3:8b",
            "qwen3:14b",
            "llama3.1:8b"
        ]
        
        role_rows = [
            ("Verse Detection LLM",  "fast/small", "local_llm_role_verse_var",
             "local_llm_model_verse_dropdown_var", "local_llm_model_verse_dropdown", "local_llm_model_verse_entry", "verse"),
            ("Live Outline LLM",     "balanced/medium", "local_llm_role_outline_var",
             "local_llm_model_outline_dropdown_var", "local_llm_model_outline_dropdown", "local_llm_model_outline_entry", "outline"),
            ("Sermon Summary LLM",   "strongest/final pass", "local_llm_role_summary_var",
             "local_llm_model_summary_dropdown_var", "local_llm_model_summary_dropdown", "local_llm_model_summary_entry", "summary"),
        ]
        for k, (lbl, helper, var_attr, dd_var_attr, dd_attr, entry_attr, role) in enumerate(role_rows):
            r = _r + 3 + k * 3   # three rows per role

            # Row 1: label + cloud/local dropdown
            label_frame = ctk.CTkFrame(sub, fg_color="transparent")
            label_frame.grid(row=r, column=0, sticky="w", padx=(PAD_M, PAD_S), pady=(PAD_S, 0))
            
            ctk.CTkLabel(label_frame, text=lbl, anchor="w", font=self._f(FS_LABEL),
                         text_color=COL_TEXT).pack(side="left", padx=(0, PAD_S))
            ctk.CTkLabel(label_frame, text=f"({helper})", anchor="w", font=self._f(FS_SMALL),
                         text_color=COL_TEXT_MUTED).pack(side="left")

            var = ctk.StringVar(value="Cloud (default)")
            setattr(self, var_attr, var)
            ctk.CTkOptionMenu(
                sub, variable=var, values=self._LOCAL_ROLE_VALUES, width=160,
            ).grid(row=r, column=1, sticky="ew", padx=(PAD_S, PAD_M), pady=(PAD_S, 0))

            # Row 2: Suggested Model dropdown
            ctk.CTkLabel(sub, text="Suggested Model", anchor="e",
                         font=self._f(FS_SMALL), text_color=COL_TEXT_MUTED,
                         ).grid(row=r + 1, column=0, sticky="e",
                                padx=(PAD_M, PAD_S), pady=(2, 0))
                                
            dd_var = ctk.StringVar(value=cfg.get_recommended_local_model(role))
            setattr(self, dd_var_attr, dd_var)
            dd = ctk.CTkOptionMenu(
                sub, variable=dd_var, values=self._LOCAL_MODEL_OPTIONS, width=160,
            )
            dd.grid(row=r + 1, column=1, sticky="ew",
                       padx=(PAD_S, PAD_M), pady=(2, 0))
            setattr(self, dd_attr, dd)

            # Row 3: Custom Override entry
            ctk.CTkLabel(sub, text="Custom Override", anchor="e",
                         font=self._f(FS_SMALL), text_color=COL_TEXT_MUTED,
                         ).grid(row=r + 2, column=0, sticky="e",
                                padx=(PAD_M, PAD_S), pady=(0, PAD_S))
            entry = ctk.CTkEntry(sub, width=160, placeholder_text="e.g. my-custom-model",
                                 font=self._f(FS_SMALL))
            entry.grid(row=r + 2, column=1, sticky="ew",
                       padx=(PAD_S, PAD_M), pady=(0, PAD_S))
            setattr(self, entry_attr, entry)

        ctk.CTkLabel(
            sub,
            text=("Effective model resolution: 1) Custom override 2) Suggested dropdown 3) Default. "
                  "Blank fields fall back to recommended models."),
            anchor="w", justify="left", wraplength=420,
            font=self._f(FS_SMALL), text_color=COL_TEXT_FAINT,
        ).grid(row=_r + 3 + len(role_rows) * 3, column=0, columnspan=2, sticky="w",
               padx=PAD_M, pady=(0, PAD_XS))

        _rf = _r + 3 + len(role_rows) * 3 + 1
        ctk.CTkLabel(
            sub,
            text=("Contextual Watcher \u2192 choose \"Local LLM\" in its own Watcher Provider "
                  "dropdown below.\nStart there: it is a simple classification task, runs "
                  "fully in parallel, and never blocks the live transcript \u2014 the lowest-risk "
                  "place to try a local model."),
            anchor="w", justify="left", wraplength=420,
            font=self._f(FS_SMALL), text_color=COL_TEXT_FAINT,
        ).grid(row=_rf, column=0, columnspan=2, sticky="w", padx=PAD_M, pady=(PAD_XS, PAD_S))

        ctk.CTkLabel(sub, text="If Local LLM fails", anchor="w", font=self._f(FS_LABEL),
                     text_color=COL_TEXT).grid(row=_rf + 1, column=0, sticky="w",
                                               padx=(PAD_M, PAD_S), pady=PAD_S)
        self.local_llm_failure_var = ctk.StringVar(value="Fall back to cloud")
        ctk.CTkOptionMenu(
            sub, variable=self.local_llm_failure_var,
            values=["Fall back to cloud", "Skip (stay local-only)"], width=180,
        ).grid(row=_rf + 1, column=1, sticky="ew", padx=(PAD_S, PAD_M), pady=PAD_S)
        ctk.CTkLabel(
            sub,
            text=("Unreachable / timed out / bad reply \u2192 the error is logged, then either the "
                  "role's cloud provider is used, or that one cycle is skipped. Either way the "
                  "app never blocks, stalls the transcript, or crashes."),
            anchor="w", justify="left", wraplength=420,
            font=self._f(FS_SMALL), text_color=COL_TEXT_FAINT,
        ).grid(row=_rf + 2, column=0, columnspan=2, sticky="w",
               padx=PAD_M, pady=(0, PAD_M))

        # Start greyed out — the master toggle is off by default.
        self._on_local_llm_toggle()

        # ── Contextual Watcher (experimental) ──
        # A parallel LLM watcher that surfaces paraphrased / indirect scripture
        # references into the Suggestions panel. OFF by default (opt-in).
        card = self._section_card(f, "Contextual Watcher (Experimental)")
        self.watcher_enabled_var = ctk.BooleanVar(value=False)
        ctk.CTkCheckBox(
            card,
            text="Enable Contextual Verse Watcher (AI suggestions — off by default)",
            variable=self.watcher_enabled_var,
            font=self._f(FS_BODY), text_color=COL_TEXT,
            checkbox_width=20, checkbox_height=20,
        ).grid(row=0, column=0, columnspan=2, sticky="w", padx=PAD_M, pady=(PAD_M, PAD_S))

        ctk.CTkLabel(card, text="Watcher Provider", anchor="w", font=self._f(FS_LABEL),
                     text_color=COL_TEXT).grid(row=1, column=0, sticky="w",
                                               padx=(PAD_M, PAD_S), pady=PAD_S)
        self.watcher_provider_var = ctk.StringVar(value="Groq")
        ctk.CTkOptionMenu(
            card, variable=self.watcher_provider_var,
            # "Local LLM" is honoured only when the Local LLM master toggle above
            # is on; otherwise the engine logs a warning and uses Groq.
            values=["Groq", "Cerebras", "Mistral", "Local LLM"], width=140
        ).grid(row=1, column=1, sticky="ew", padx=(PAD_S, PAD_M), pady=PAD_S)

        watcher_fields = [
            ("Batch Interval (s)",       "5.0",  "watcher_interval_entry"),
            ("Auto-Suggest Confidence",  "0.85", "watcher_auto_conf_entry"),
            ("Passive Confidence",       "0.60", "watcher_passive_conf_entry"),
            ("Window Size (lines)",      "10",   "watcher_window_lines_entry"),
            ("Window Size (seconds)",    "40",   "watcher_window_seconds_entry"),
            ("Cooldown (s)",             "60",   "watcher_cooldown_entry"),
        ]
        for k, (lbl, default, attr) in enumerate(watcher_fields):
            setattr(self, attr, self._card_field(card, 2 + k, lbl, width=110, default=default))


    # ── Local LLM (Ollama) helpers ────────────────────────────────────────────
    def _set_local_llm_state(self, state: str):
        """Enable/disable every control in the Local LLM sub-block."""
        try:
            for child in self._local_llm_sub.winfo_children():
                try:
                    child.configure(state=state)
                except Exception:
                    pass   # plain CTkLabels have no state option
        except Exception:
            pass

    def _on_local_llm_toggle(self):
        """Grey the whole Local LLM sub-block out when the master toggle is off,
        so it is visually obvious the feature is inert."""
        self._set_local_llm_state(
            "normal" if self.local_llm_enabled_var.get() else "disabled")

    def _local_llm_conn_fields(self):
        """Resolve the endpoint/auth/model/timeout/role Test Connection and
        Warm Selected Local Model both act on — the exact same "currently
        selected model" in both cases, so warming never loads a different
        model than the one you'd actually test or route traffic to.

        `role` is WHICH per-role slot the resolved model actually came from —
        checked in the same priority order as `model` itself. The shared
        "Model Name" override has no role of its own, so it's attributed to
        "verse": the fast/live-path role, whose runtime config (low
        temperature, small token cap, restrained context) is the safest
        generic default for an ad-hoc warmup. Test Connection ignores this —
        it stays a generic probe (see _test_local_llm) — Warm Selected Local
        Model uses it to reproduce that role's real production request shape.

        Returns (endpoint, token, headers, model, timeout, role)."""
        endpoint = engine.normalize_ollama_endpoint(
            self.local_llm_endpoint_entry.get())
        token    = self.local_llm_auth_token_entry.get().strip()
        headers  = self.local_llm_extra_headers_entry.get().strip()
        _shared_model  = self.local_llm_model_entry.get().strip()
        _verse_model   = cfg.get_effective_local_model("verse", getattr(self, "local_llm_model_verse_dropdown_var", ctk.StringVar()).get(), getattr(self, "local_llm_model_verse_entry", ctk.StringVar()).get())
        _outline_model = cfg.get_effective_local_model("outline", getattr(self, "local_llm_model_outline_dropdown_var", ctk.StringVar()).get(), getattr(self, "local_llm_model_outline_entry", ctk.StringVar()).get())
        _summary_model = cfg.get_effective_local_model("summary", getattr(self, "local_llm_model_summary_dropdown_var", ctk.StringVar()).get(), getattr(self, "local_llm_model_summary_entry", ctk.StringVar()).get())
        if _shared_model:
            model, role = _shared_model, "verse"
        elif _verse_model:
            model, role = _verse_model, "verse"
        elif _outline_model:
            model, role = _outline_model, "outline"
        elif _summary_model:
            model, role = _summary_model, "summary"
        else:
            model, role = "", "verse"
        # Clamp to a sane range so a typo or a blank field can't hang either
        # button for an unreasonable time.
        timeout = max(5.0, min(180.0, self._safe_float(self.local_llm_timeout_entry, 45.0)))
        return endpoint, token, headers, model, timeout, role

    def _test_local_llm(self):
        """Generic model/endpoint probe: send one trivial request to the
        configured endpoint/model and report success or the SPECIFIC failure
        (refused / timeout / DNS / not authenticated / model not installed /
        bad reply). NOT role-tuned — it does not reproduce any role's real
        temperature/max_tokens/num_ctx, so a warm result here does not by
        itself guarantee a specific role's first request stays warm too (use
        "Warm Selected Local Model" for that).

        Runs on a daemon thread and marshals the result back with after(), so the
        UI never freezes even when the endpoint hangs for the full timeout. No
        credential VALUE is ever shown or logged — only header names."""
        endpoint, token, headers, model, timeout, _role = self._local_llm_conn_fields()

        self.btn_local_llm_test.configure(state="disabled", text="Testing…")
        self.local_llm_test_lbl.configure(
            text=f"Testing remote Ollama model {model!r} at {endpoint} "
                 f"(timeout {timeout:g}s) — generic connection/model probe …",
            text_color=COL_TEXT_MUTED)

        def _done(ok: bool, msg: str, elapsed: float):
            if getattr(self, "_closing", False):
                return
            self.btn_local_llm_test.configure(state="normal", text="🔌  Test Connection")
            self.local_llm_test_lbl.configure(
                text=("✅  " if ok else "❌  ") + msg,
                text_color=(COL_OK if ok else COL_DANGER),
            )
            self._append_log(
                ("✅ Local LLM test OK — " if ok else "❌ Local LLM test failed — ")
                + msg.replace("\n", " | ")
                + f" [total {elapsed:.1f}s, configured timeout {timeout:g}s]"
            )

        def _task():
            t0 = time.time()
            try:
                ok, msg = engine.test_local_llm_connection(
                    endpoint=endpoint, model=model, timeout=timeout,
                    auth_token=token, extra_headers=headers)
            except Exception as e:
                ok, msg = False, f"{type(e).__name__}: {e}"
            elapsed = time.time() - t0
            self.after(0, lambda: _done(ok, msg, elapsed))

        threading.Thread(target=_task, daemon=True).start()

    def _warm_local_llm(self):
        """Load the currently-selected local model into memory (and start its
        keep_alive clock) without running a session — meant to be clicked
        before a church service so the FIRST real request during the service
        doesn't pay a cold-load cost. Warms ONLY the one model currently
        resolved by _local_llm_conn_fields()'s field logic, never every model
        in every role dropdown, and uses THAT role's real production
        temperature/max_tokens/num_ctx/keep_alive (see
        LOCAL_LLM_ROLE_REQUEST_PARAMS in the engine) so the warmup reproduces
        exactly what the first real request for that role will send — Ollama
        reloads a model whenever num_ctx differs between requests, so warming
        with mismatched options would still leave that first request cold.

        Runs on a daemon thread and marshals the result back with after(), so
        the UI never freezes waiting for a large/cold model to load. The
        model's reply is never shown — only success/failure and elapsed time."""
        endpoint, token, headers, model, timeout, role = self._local_llm_conn_fields()

        self.btn_local_llm_warm.configure(state="disabled", text="Warming…")
        self.local_llm_warm_lbl.configure(
            text=f"Warming {model!r} ({role} role) at {endpoint} (timeout {timeout:g}s) …",
            text_color=COL_TEXT_MUTED)

        def _done(ok: bool, msg: str, elapsed: float):
            if getattr(self, "_closing", False):
                return
            self.btn_local_llm_warm.configure(state="normal", text="🔥  Warm Selected Local Model")
            self.local_llm_warm_lbl.configure(
                text=("✅  " if ok else "❌  ") + msg,
                text_color=(COL_OK if ok else COL_DANGER),
            )
            self._append_log(
                ("🔥 Local LLM warmup OK — " if ok else "❌ Local LLM warmup failed — ")
                + msg.replace("\n", " | ")
                + f" [total {elapsed:.1f}s]"
            )

        def _task():
            t0 = time.time()
            try:
                ok, msg = engine.warm_local_llm_model(
                    endpoint=endpoint, model=model, timeout=timeout,
                    auth_token=token, extra_headers=headers, role=role)
            except Exception as e:
                ok, msg = False, f"{type(e).__name__}: {e}"
            elapsed = time.time() - t0
            self.after(0, lambda: _done(ok, msg, elapsed))

        threading.Thread(target=_task, daemon=True).start()

    def _auto_warm_local_llm(self):
        """Opt-in "Warm Local Model at Service Start": warm every role
        currently routed to the local LLM, using the SAME clients the live
        pipeline uses. Called on its own daemon thread right after Start —
        never on the engine's asyncio loop or the CustomTkinter main thread,
        so a slow/cold model here delays nothing but this one warmup pass."""
        try:
            results = engine.warm_all_local_llm_roles()
        except Exception as e:
            self.after(0, lambda: self._append_log(f"❌ Local LLM auto-warm error: {e}"))
            return
        for role, ok, msg, elapsed in results:
            tag = "🔥 Local LLM auto-warm OK" if ok else "❌ Local LLM auto-warm failed"
            line = f"{tag} [{role}] — {msg} ({elapsed:.1f}s)"
            self.after(0, lambda line=line: self._append_log(line))

    def _toggle_advanced(self):
        self._adv_open = not self._adv_open
        if self._adv_open:
            self.adv_frame.grid(
                row=self._adv_row + 1, column=0,
                sticky="ew", padx=14, pady=(0, 10)
            )
            self.btn_adv.configure(text="▼   Advanced Settings")
        else:
            self.adv_frame.grid_forget()
            self.btn_adv.configure(text="▶   Advanced Settings")


    # ─────────────────────────────────────────────────
    # PANIC RECORDING LOGIC
    # ─────────────────────────────────────────────────
    def _record_panic_key(self):
        if not sys.platform.startswith("win"):
            return  # no-op on macOS
        """ Allows the user to press a key combo to record it safely without typing """
        if self.panic_btn:
            self.panic_btn.configure(text="Listening... Press a key now!", fg_color=COL_WARN,
                                     hover_color=COL_WARN_HOVER, state="disabled")


        def on_press(key):
            try:
                key_name = key.char
            except AttributeError:
                key_name = key.name

            if key_name:
                self.after(0, lambda: self._on_panic_recorded(key_name))

            return False


        def recorder():
            try:
                from pynput import keyboard as pynput_kb  # type: ignore
                with pynput_kb.Listener(on_press=on_press) as listener:
                    listener.join()
            except Exception as e:
                self._append_log(f"⚠️ Key recording error: {e}")
                self.after(0, lambda: self._on_panic_recorded(self.panic_var.get()))


        threading.Thread(target=recorder, daemon=True).start()


    def _panic_shortcut(self):
        """Shift+Escape clears the screen — uses tkinter binding, no pynput."""
        if self._running:
            engine.trigger_panic()
            self._append_log("\U0001f6a8 Panic! Screen cleared via Shift+Escape")


    def _on_panic_recorded(self, combo):
        if combo:
            self.panic_var.set(combo)
            if self.panic_btn:
                self.panic_btn.configure(text=f"Panic Key: {combo}", fg_color=self._PANIC_BTN_FG,
                                         hover_color=self._PANIC_BTN_HOVER, state="normal")
            self._append_log(f"⌨️ Panic key updated to: {combo}")
        else:
            if self.panic_btn:
                self.panic_btn.configure(text=f"Panic Key: {self.panic_var.get()}", fg_color=self._PANIC_BTN_FG,
                                         hover_color=self._PANIC_BTN_HOVER, state="normal")


    # ─────────────────────────────────────────────────
    # SETTINGS PERSISTENCE
    # ─────────────────────────────────────────────────
    def _load_into_ui(self):
        s = self._s
        self.lang_var.set(s.get("language", "English"))
        self.bible_var.set(s.get("bible_translation", "WEB").upper())
        self.live_app.set_screen(s.get("display_screen", "Display 2 (Right/Extended)"))
        self.url_entry.delete(0, "end")
        self.url_entry.insert(0, s.get("remote_url", "http://localhost:50010/control.html"))

        saved_conf = s.get("confidence", 0.75)
        self.conf_var.set(saved_conf)
        self.conf_val_label.configure(text=f"Confidence Threshold: {int(saved_conf * 100)}%")

        # Reset Worship Mode button visually if it was active
        if self._worship_mode_active:
            self.btn_worship.configure(fg_color="transparent", text_color=COL_TEXT,
                                       text="🎵 Worship Mode")
        self._worship_mode_active = False

        self.manual_var.set(s.get("manual_confirm", True))
        self.verify_var.set(s.get("verify", True))
        # verse_text_confirm kept for backward compat when loading old settings
        self.verse_interrupt_var.set(s.get("verse_interrupt", s.get("verse_text_confirm", False)))
        self.spoken_numeral_var.set(s.get("spoken_numeral_mode", False))
        self.smart_amen_var.set(s.get("smart_amen", True))
        self.auto_clear_verse_var.set(s.get("auto_clear_verse", True))
        self.auto_clear_verse_seconds_entry.delete(0, "end")
        self.auto_clear_verse_seconds_entry.insert(0, str(s.get("auto_clear_verse_seconds", 60)))
        self.auto_save_var.set(s.get("auto_save_notes", True))
        self.auto_start_var.set(s.get("auto_start", False))
        self.smart_schedule_var.set(s.get("smart_schedule", False))

        # Dual STT
        saved_dual = s.get("dual_stt_enabled", False)
        self.dual_stt_var.set(saved_dual)
        saved_sec_lang = s.get("secondary_language")
        if saved_sec_lang:
            lang_map = {"en": "English", "ml": "Malayalam", "hi": "Hindi", "multi": "Multi-Language"}
            _sec_label = lang_map.get(saved_sec_lang, "English")
            self.sec_lang_var.set(_sec_label)
            # Sync secondary engine dropdown options — AAI not allowed for ml/hi
            if saved_sec_lang == "ml":
                self.sec_engine_menu.configure(values=["Sarvam AI", "Google Cloud STT"])
            elif saved_sec_lang == "hi":
                self.sec_engine_menu.configure(values=["Deepgram", "Google Cloud STT"])
            elif saved_sec_lang == "multi":
                self.sec_engine_menu.configure(values=["Deepgram", "AssemblyAI (Universal-3 Multilingual)", "Google Cloud STT"])
            else:
                self.sec_engine_menu.configure(values=["Deepgram", "AssemblyAI (Universal-3 Pro)", "AssemblyAI (Universal-3 Multilingual)", "Google Cloud STT"])
        saved_sec_engine = s.get("secondary_stt_engine", "deepgram")
        _sec_engine_label_map = {
            "assemblyai_pro":           "AssemblyAI (Universal-3 Pro)",
            "assemblyai_multilingual":  "AssemblyAI (Universal-3 Multilingual)",
            "assemblyai":               "AssemblyAI (Universal-3 Pro)",  # backward compat
            "sarvam":                   "Sarvam AI",
            "gladia":                   "Gladia",
            "gcp":                      "Google Cloud STT",
            "local_whisper":            "Local Whisper",
            "deepgram":                 "Deepgram",
        }
        if hasattr(self, "sec_engine_var"):
            self.sec_engine_var.set(_sec_engine_label_map.get(saved_sec_engine, "Deepgram"))
        _dual_state = "normal" if saved_dual else "disabled"
        self.sec_lang_menu.configure(state=_dual_state)
        self.sec_engine_menu.configure(state=_dual_state)
        # Restore split-view state to match saved setting
        self._set_dual_log_view(saved_dual)

        # STT Engine — must restore dropdown options first based on saved language
        saved_lang_code = self._lang_code()
        if saved_lang_code == "ml":
            self.stt_engine_menu.configure(values=["Sarvam AI"])
        elif saved_lang_code == "hi":
            self.stt_engine_menu.configure(values=["Deepgram", "Sarvam AI"])
        elif saved_lang_code == "multi":
            self.stt_engine_menu.configure(values=["Deepgram", "AssemblyAI (Universal-3 Multilingual)"])
        else:
            self.stt_engine_menu.configure(values=["Deepgram", "AssemblyAI (Universal-3 Pro)", "AssemblyAI (Universal-3 Multilingual)"])
        saved_engine = s.get("stt_engine", "deepgram")
        # Clamp: if a stale engine code was saved for a language that doesn't support it,
        # silently fall back to the correct default for that language.
        if saved_engine in ("assemblyai", "assemblyai_pro", "assemblyai_multilingual") and saved_lang_code == "ml":
            saved_engine = "sarvam"
        elif saved_engine in ("assemblyai", "assemblyai_pro", "assemblyai_multilingual") and saved_lang_code == "hi":
            saved_engine = "deepgram"
        engine_label = {
            "assemblyai_pro":           "AssemblyAI (Universal-3 Pro)",
            "assemblyai_multilingual":  "AssemblyAI (Universal-3 Multilingual)",
            "assemblyai":               "AssemblyAI (Universal-3 Pro)",  # backward compat
            "sarvam":                   "Sarvam AI",
            "gladia":                   "Gladia",
            "gcp":                      "Google Cloud STT",
            "local_whisper":            "Local Whisper",
            "deepgram":                 "Deepgram",
        }.get(saved_engine, "Deepgram")
        if hasattr(self, "stt_engine_var"):
            self.stt_engine_var.set(engine_label)


        saved_ml_raw = s.get("show_malayalam_raw", False)
        self.ml_raw_var.set(saved_ml_raw)
        engine.show_malayalam_raw = saved_ml_raw
        if "Malayalam" in self.lang_var.get():
            self.ml_raw_cb.configure(state="normal")
            self.ml_translit_cb.configure(state="normal")
        else:
            self.ml_raw_cb.configure(state="disabled")
            self.ml_translit_cb.configure(state="disabled")

        saved_ml_translit = s.get("malayalam_transliteration", False)
        self.ml_translit_var.set(saved_ml_translit)

        saved_panic = s.get("panic_key", "esc")
        self.panic_var.set(saved_panic)
        if self.panic_btn:
            self.panic_btn.configure(text=f"Panic Key: {saved_panic}")


        default_prompt = (
            "You are a real-time sermon outliner. Your ONLY job is to capture what the preacher "
            "has ACTUALLY SAID so far in the transcript. You must NOT invent, infer, complete, "
            "or add anything not explicitly spoken.\n\n"
            "STRICT RULES:\n"
            "1. ONLY use words and ideas that appear in the transcript. Nothing else.\n"
            "2. DO NOT hallucinate points, scriptures, or applications the preacher did not state.\n"
            "3. If the speaker has only just started, output only what they have said — even if it is just a title.\n"
            "4. DO NOT output placeholder text like 'Listening...', 'Point 2: TBD', or anything speculative.\n"
            "5. Bullet points must be short, direct, and taken from the speaker's own words.\n"
            "6. If a Bible verse was cited, include it under the relevant point.\n\n"
            "Output Format:\n"
            "[SERMON TITLE IN CAPS — only if stated]\n"
            "• [Point from the transcript]\n"
            "  — [Verse cited, if any]\n"
            "• [Next point from the transcript]\n"
            "[Stop here — do not add points that haven't been preached yet]"
        )

        self.live_app.set_prompt(s.get("live_points_prompt", default_prompt))
        self.live_app.set_live_llm_enabled(s.get("live_points_llm_enabled", False))


        self.rate_entry.delete(0, "end");     self.rate_entry.insert(0,     str(s.get("rate",            16000)))
        self.chunk_entry.delete(0, "end");    self.chunk_entry.insert(0,    str(s.get("chunk",            4096)))
        self.cooldown_entry.delete(0, "end"); self.cooldown_entry.insert(0, str(s.get("cooldown",         3.0)))
        self.dedup_entry.delete(0, "end");    self.dedup_entry.insert(0,    str(s.get("dedup_window",     60)))
        self.silence_entry.delete(0, "end");  self.silence_entry.insert(0,  str(s.get("silence_timeout",  60)))
        self.aai_cutoff_entry.delete(0, "end"); self.aai_cutoff_entry.insert(0, str(s.get("aai_turn_cutoff", 5)))
        self.gcp_flush_entry.delete(0, "end"); self.gcp_flush_entry.insert(0, str(s.get("gcp_interim_flush", 4)))
        self.llm_var.set("Enabled" if s.get("llm_enabled", True) else "Disabled")

        self.atem_var.set(s.get("atem_enabled", False))
        self.atem_ip_entry.delete(0, "end");  self.atem_ip_entry.insert(0,  s.get("atem_ip", ""))
        self.atem_dur_entry.delete(0, "end"); self.atem_dur_entry.insert(0, str(s.get("atem_key_duration", 5.0)))

        # ── load all webhook and API keys ──
        for attr, key in [
            ("dg_key_entry",       "deepgram_api_key"),
            ("cb_key_entry",       "cerebras_api_key"),
            ("ms_key_entry",       "mistral_api_key"),
            ("or_key_entry",       "groq_api_key"),
            ("gm_key_entry",       "gemini_api_key"),
            ("sv_key_entry",       "sarvam_api_key"),
            ("sv_key_backup_entry", "sarvam_api_key_backup"),
            ("aai_key_entry",      "assemblyai_api_key"),
            ("gladia_key_entry",   "gladia_api_key"),
            ("azure_key_entry",    "azure_speech_key"),
            ("azure_region_entry", "azure_speech_region"),
            ("ai4bharat_model_entry", "ai4bharat_model_path"),
            ("gcp_path_entry",     "gcp_credentials_path"),
            ("whisper_url_entry",  "local_whisper_endpoint"),
            ("dc_key_entry",       "discord_webhook_url"),
            ("dc_log_key_entry",   "discord_log_webhook_url"),
            ("dc_notes_key_entry", "discord_notes_webhook_url"),
        ]:
            e = getattr(self, attr)
            e.delete(0, "end")
            e.insert(0, s.get(key, ""))
        self.discord_log_include_transcripts_var.set(
            s.get("discord_log_include_transcripts", False) is True)
        self.gladia_region_var.set("US · us1" if s.get("gladia_region") == "us1" else "EU · eu1")
        self.gladia_region_confirmed_var.set(s.get("gladia_region_confirmed") is True)

        self.sync_url_entry.delete(0, "end")
        self.sync_url_entry.insert(0, s.get("settings_sync_url", ""))

        # ── Local LLM (Ollama) ──
        # The sub-block starts disabled (toggle defaults off) and a disabled
        # CTkEntry silently ignores insert(), so enable it while populating and
        # re-apply the real toggle state at the end.
        self.local_llm_enabled_var.set(s.get("local_llm_enabled", False))
        self.local_llm_warm_at_start_var.set(s.get("local_llm_warm_at_start", False))
        self._set_local_llm_state("normal")
        # Endpoint: resolve_local_llm_endpoint() migrates a settings file that
        # still carries the older host/port pair, so an upgrade keeps working
        # without the user touching anything.
        self.local_llm_endpoint_entry.delete(0, "end")
        self.local_llm_endpoint_entry.insert(
            0, engine.normalize_ollama_endpoint(cfg.resolve_local_llm_endpoint(s)))
        for attr, key, default in [
            ("local_llm_auth_token_entry",    "local_llm_auth_token",    ""),
            ("local_llm_extra_headers_entry", "local_llm_extra_headers", ""),
            ("local_llm_model_entry",         "local_llm_model",         ""),
            ("local_llm_timeout_entry",       "local_llm_timeout",       45.0),
        ]:
            e = getattr(self, attr)
            e.delete(0, "end")
            e.insert(0, str(s.get(key, default)))
            
        def _setup_role_model(role_name, dd_var, dd_widget, custom_entry, saved_val):
            recommended = cfg.get_recommended_local_model(role_name)
            options = ["gemma3:4b", "gemma3:12b", "qwen3:8b", "qwen3:14b", "llama3.1:8b"]
            
            custom_entry.delete(0, "end")
            saved_val = (saved_val or "").strip()
            
            if saved_val:
                if saved_val in options:
                    dd_var.set(saved_val)
                else:
                    options.append(saved_val)
                    dd_var.set(recommended)
                    custom_entry.insert(0, saved_val)
            else:
                dd_var.set(recommended)
                
            dd_widget.configure(values=options)

        _setup_role_model("verse", self.local_llm_model_verse_dropdown_var, self.local_llm_model_verse_dropdown, self.local_llm_model_verse_entry, s.get("local_llm_model_verse", ""))
        _setup_role_model("outline", self.local_llm_model_outline_dropdown_var, self.local_llm_model_outline_dropdown, self.local_llm_model_outline_entry, s.get("local_llm_model_outline", ""))
        _setup_role_model("summary", self.local_llm_model_summary_dropdown_var, self.local_llm_model_summary_dropdown, self.local_llm_model_summary_entry, s.get("local_llm_model_summary", ""))
        for var_attr, key in [
            ("local_llm_role_verse_var",   "local_llm_role_verse"),
            ("local_llm_role_outline_var", "local_llm_role_outline"),
            ("local_llm_role_summary_var", "local_llm_role_summary"),
        ]:
            is_local = str(s.get(key, "cloud")).lower().strip() == "local"
            getattr(self, var_attr).set("Local LLM" if is_local else "Cloud (default)")
        self.local_llm_failure_var.set(
            "Skip (stay local-only)"
            if str(s.get("local_llm_on_failure", "fallback")).lower().strip() == "skip"
            else "Fall back to cloud"
        )
        self._on_local_llm_toggle()

        # ── Contextual Watcher ──
        self.watcher_enabled_var.set(s.get("watcher_enabled", False))
        _wprov_map = {"groq": "Groq", "cerebras": "Cerebras",
                      "mistral": "Mistral", "local": "Local LLM"}
        self.watcher_provider_var.set(_wprov_map.get(str(s.get("watcher_provider", "groq")).lower(), "Groq"))
        for attr, key, default in [
            ("watcher_interval_entry",        "watcher_batch_interval",     5.0),
            ("watcher_auto_conf_entry",       "watcher_auto_confidence",    0.85),
            ("watcher_passive_conf_entry",    "watcher_passive_confidence", 0.60),
            ("watcher_window_lines_entry",    "watcher_window_lines",       10),
            ("watcher_window_seconds_entry",  "watcher_window_seconds",     40),
            ("watcher_cooldown_entry",        "watcher_cooldown",           60),
        ]:
            e = getattr(self, attr)
            e.delete(0, "end")
            e.insert(0, str(s.get(key, default)))

        self._update_gcp_cred_status()


    def _collect_settings(self) -> dict:
        return {
            # Private cloud profile fields have no editable legacy widgets.
            # Preserve them through ordinary saves instead of dropping them.
            **{key: self._s[key] for key in ('free_cloud_enabled', 'free_cloud_config',
                'cloudflare_api_token', 'cloudflare_account_id') if key in self._s},
            "language":                   self.lang_var.get(),
            "bible_translation":          self.bible_var.get().lower(),
            "mic_device_key":             self.mic_device_map.get(self.mic_var.get(), {}).get("stable_id", ""),
            "display_screen":             self.live_app.get_screen(),
            "remote_url":                 self.url_entry.get(),
            "confidence":                 self.conf_var.get(),
            "manual_confirm":             self.manual_var.get(),
            "verify":                     self.verify_var.get(),
            "verse_interrupt":            self.verse_interrupt_var.get(),
            "spoken_numeral_mode":        self.spoken_numeral_var.get(),
            "smart_amen":                 self.smart_amen_var.get(),
            "auto_clear_verse":           self.auto_clear_verse_var.get(),
            "auto_clear_verse_seconds":   max(5, min(3600, self._safe_int(self.auto_clear_verse_seconds_entry, 60))),
            "auto_save_notes":            self.auto_save_var.get(),
            "auto_start":                 self.auto_start_var.get(),
            "smart_schedule":             self.smart_schedule_var.get(),
            "show_malayalam_raw":         self.ml_raw_var.get(),
            "malayalam_transliteration":  self.ml_translit_var.get(),
            "panic_key":                  self.panic_var.get(),
            "dual_stt_enabled":           self.dual_stt_var.get(),
            "secondary_language":         self._sec_lang_code(),
            "secondary_stt_engine":       self._sec_engine_code(),
            "stt_engine":                 self._stt_engine_code(),
            "assemblyai_api_key":         self.aai_key_entry.get().strip(),
            "live_points_prompt":         self.live_app.get_prompt(),
            "live_points_llm_enabled":    self.live_app.get_live_llm_enabled() if hasattr(self.live_app, "get_live_llm_enabled") else False,
            "rate":                       self._safe_int(self.rate_entry,      16000),
            "chunk":                      self._safe_int(self.chunk_entry,     4096),
            "cooldown":                   self._safe_float(self.cooldown_entry, 3.0),
            "dedup_window":               self._safe_int(self.dedup_entry,     60),
            "silence_timeout":            self._safe_int(self.silence_entry,   60),
            "aai_turn_cutoff":            self._safe_int(self.aai_cutoff_entry, 5),
            "gcp_interim_flush":          self._safe_int(self.gcp_flush_entry, 4),
            "llm_enabled":                self.llm_var.get() == "Enabled",
            "deepgram_api_key":           self.dg_key_entry.get(),
            "groq_api_key":               self.or_key_entry.get(),
            "gemini_api_key":             self.gm_key_entry.get(),
            "cerebras_api_key":           self.cb_key_entry.get(),
            "mistral_api_key":            self.ms_key_entry.get(),
            "sarvam_api_key":             self.sv_key_entry.get(),
            "sarvam_api_key_backup":      self.sv_key_backup_entry.get(),
            "gladia_api_key":             self.gladia_key_entry.get().strip(),
            "azure_speech_key":           self.azure_key_entry.get().strip(),
            "azure_speech_region":        self.azure_region_entry.get().strip(),
            "ai4bharat_model_path":       self.ai4bharat_model_entry.get().strip(),
            "gladia_region":              "us1" if self.gladia_region_var.get().startswith("US") else "eu1",
            "gladia_region_confirmed":    self.gladia_region_confirmed_var.get() is True,
            "gcp_credentials_path":       self.gcp_path_entry.get().strip(),
            "local_whisper_endpoint":     self.whisper_url_entry.get().strip(),
            # ── all 3 Discord webhook URLs ──
            "discord_webhook_url":        self.dc_key_entry.get(),
            "discord_log_webhook_url":    self.dc_log_key_entry.get(),
            "discord_log_include_transcripts": self.discord_log_include_transcripts_var.get(),
            "discord_notes_webhook_url":  self.dc_notes_key_entry.get(),
            "mic_index":                  self._mic_index(),
            "atem_enabled":               self.atem_var.get(),
            "atem_ip":                    self.atem_ip_entry.get().strip(),
            "atem_key_duration":          self._safe_float(self.atem_dur_entry, 5.0),
            "settings_sync_url":          self.sync_url_entry.get().strip(),
            # ── Local LLM (Ollama) ──
            "local_llm_enabled":          self.local_llm_enabled_var.get(),
            # Normalised on save so whitespace / a trailing slash / a missing
            # scheme can never reach a request. Supersedes local_llm_host+port,
            # which are now read-only legacy keys (see settings.DEFAULTS).
            "local_llm_endpoint":         engine.normalize_ollama_endpoint(
                                              self.local_llm_endpoint_entry.get()),
            "local_llm_auth_token":       self.local_llm_auth_token_entry.get().strip(),
            "local_llm_extra_headers":    self.local_llm_extra_headers_entry.get().strip(),
            "local_llm_model":            self.local_llm_model_entry.get().strip(),
            "local_llm_timeout":          self._safe_float(self.local_llm_timeout_entry, 45.0),
            "local_llm_warm_at_start":    self.local_llm_warm_at_start_var.get(),
            "local_llm_on_failure":       ("skip" if self.local_llm_failure_var.get().startswith("Skip")
                                           else "fallback"),
            "local_llm_role_verse":       self._role_code(self.local_llm_role_verse_var),
            "local_llm_role_outline":     self._role_code(self.local_llm_role_outline_var),
            "local_llm_role_summary":     self._role_code(self.local_llm_role_summary_var),
            "local_llm_model_verse":      cfg.get_effective_local_model("verse", self.local_llm_model_verse_dropdown_var.get(), self.local_llm_model_verse_entry.get()),
            "local_llm_model_outline":    cfg.get_effective_local_model("outline", self.local_llm_model_outline_dropdown_var.get(), self.local_llm_model_outline_entry.get()),
            "local_llm_model_summary":    cfg.get_effective_local_model("summary", self.local_llm_model_summary_dropdown_var.get(), self.local_llm_model_summary_entry.get()),
            # ── Contextual Watcher ──
            "watcher_enabled":            self.watcher_enabled_var.get(),
            # "Local LLM" → "local"; the three cloud labels lower-case as before.
            "watcher_provider":           ("local" if self.watcher_provider_var.get() == "Local LLM"
                                           else self.watcher_provider_var.get().lower()),
            "watcher_batch_interval":     self._safe_float(self.watcher_interval_entry,       5.0),
            "watcher_auto_confidence":    self._safe_float(self.watcher_auto_conf_entry,      0.85),
            "watcher_passive_confidence": self._safe_float(self.watcher_passive_conf_entry,   0.60),
            "watcher_window_lines":       self._safe_int(self.watcher_window_lines_entry,     10),
            "watcher_window_seconds":     self._safe_int(self.watcher_window_seconds_entry,   40),
            "watcher_cooldown":           self._safe_int(self.watcher_cooldown_entry,         60),
            # ── Discord Bot ──
            "discord_bot_token":          self.bot_token_entry.get().strip(),
            "vv_host":                    self.bot_host_entry.get().strip(),
            "vv_port":                    self.bot_port_entry.get().strip(),
            "vv_guild_id":                self.bot_guild_entry.get().strip(),
        }


    # ─────────────────────────────────────────────────
    # SETTINGS SYNC
    # ─────────────────────────────────────────────────
    # Keys that sync is allowed to update. Settings (language, mics, etc.)
    # are intentionally excluded — only credentials and webhooks are synced.
    _SYNC_ALLOWED_KEYS = cfg.SYNC_ALLOWED_KEYS

    def _sync_settings_on_launch(self):
        """Silent sync on launch — only runs if a URL is configured."""
        url = self._s.get("settings_sync_url", "").strip()
        if url:
            threading.Thread(
                target=self._do_settings_sync, args=(url, False), daemon=True
            ).start()

    def _sync_settings_now(self):
        """Manual pull triggered by the Pull Now button."""
        url = self.sync_url_entry.get().strip()
        if not url:
            mb.showwarning("No URL", "Paste a direct-download URL in the Sync URL field first.")
            return
        # Save the URL immediately so it persists
        self._s = self._collect_settings()
        cfg.save(self._s)
        self.btn_sync_now.configure(state="disabled", text="Pulling...")
        threading.Thread(
            target=self._do_settings_sync, args=(url, True), daemon=True
        ).start()

    def _do_settings_sync(self, url: str, manual: bool):
        """Download JSON from url, merge allowed keys into local settings."""
        try:
            import requests as _req, certifi as _cert, json as _json
            r = _req.get(url, timeout=10, verify=_cert.where())
            r.raise_for_status()
            remote = _json.loads(r.text)

            if not isinstance(remote, dict):
                raise ValueError("Downloaded file is not a JSON object.")

            # Only merge the allowed keys — never touch settings keys
            merged = dict(self._s)
            updated = []
            for k in self._SYNC_ALLOWED_KEYS:
                if k in remote and remote[k] != merged.get(k, ""):
                    merged[k] = remote[k]
                    updated.append(k)

            # If the synced file carried a portable GCP credential — a base64
            # payload, a credential URL, OR the remote being the raw service-
            # account key JSON itself — materialise it into the managed store and
            # point the path at the local managed copy. The raw secret is handled
            # by settings.py and is never merged into (or persisted in) the local
            # settings dict.
            if (cfg.validate_gcp_service_account_json(remote)
                    or remote.get(cfg.GCP_CREDENTIALS_PAYLOAD_KEY)
                    or remote.get(cfg.GCP_CREDENTIALS_URL_KEY)):
                _managed = cfg.materialize_gcp_from_transport(remote)
                if _managed and merged.get("gcp_credentials_path") != _managed:
                    merged["gcp_credentials_path"] = _managed
                    updated.append("gcp_credentials_path")

            if updated:
                cfg.save(merged)
                self._s = merged
                self.after(0, self._load_into_ui)
                msg = f"✅ Settings synced — {len(updated)} key(s) updated."
            else:
                msg = "✅ Settings sync — already up to date."

            self._append_log(f"🔄 {msg}")
            if manual:
                self.after(0, lambda: mb.showinfo("Sync Complete", msg))

        except Exception as e:
            err = f"Settings sync failed: {e}"
            self._append_log(f"⚠️ {err}")
            if manual:
                self.after(0, lambda: mb.showerror("Sync Failed", err))
        finally:
            if manual:
                self.after(0, lambda: self.btn_sync_now.configure(
                    state="normal", text="⬇  Pull Now"))

    def _save_settings(self):
        values = self._collect_settings()
        previous = dict(self._s)
        if self._running:
            try:
                from desktop_settings import GuiSettings
                binding = GuiSettings(self, cfg)
                changes = {key: value for key, value in values.items()
                           if key in previous and previous.get(key) != value}
                if changes:
                    _, revision = binding.storage()
                    binding.apply(changes, revision)
                self._s = values
                pending = bool(binding.last_apply.get('pending'))
                self._append_log('✅ Settings saved. ' +
                    ('Affected speech streams are reconnecting; listening remains active.' if pending else
                     f"{len(binding.last_apply.get('immediate', []))} apply during this session; "
                     f"{len(binding.last_apply.get('next_start', []))} apply on the next Start."))
            except Exception as exc:
                self._append_log(f"⚠️ Settings could not be applied: {exc}")
            return
        if not cfg.save(values):
            self._append_log("⚠️ Settings could not be saved; previous values were retained.")
            return
        effects = {'immediate': [], 'next_start': list(values)}
        if self._running:
            try:
                from desktop_settings import apply_live_patch
                effects = apply_live_patch(engine, values)
            except Exception:
                restored = cfg.save(previous)
                self._append_log("⚠️ Live settings apply failed." + (" Saved values were restored." if restored else " Saved recovery failed; stop listening and inspect settings."))
                return
            active = dict(getattr(self, '_desktop_active_settings', {}))
            active.update({key: values[key] for key in effects['immediate']})
            self._desktop_active_settings = active
        self._s = values
        self._append_log(f"✅ Settings saved. {len(effects['immediate'])} apply during this session; {len(effects['next_start'])} apply on the next Start.")


    def _export_settings(self):
        data = self._collect_settings()
        include_gcp = False
        if cfg.has_managed_gcp_credentials():
            include_gcp = mb.askyesno(
                "Include GCP Credentials?",
                "Include your Google Cloud service-account credentials in this "
                "export so GCP works on another computer?\n\n"
                "⚠️ If you choose Yes, the exported file will contain a SECRET key "
                "(base64-encoded, NOT encrypted). Share it only through a private "
                "channel and never commit it anywhere public.\n\n"
                "Choose No to export settings without credentials.",
            )
        if cfg.export_settings(data, include_gcp_credentials=include_gcp):
            if include_gcp:
                self._append_log("📤 Settings exported (with portable GCP credentials).")
            else:
                self._append_log("📤 Settings exported successfully.")
        else:
            self._append_log("⚠️ Export cancelled.")


    def _import_settings(self):
        # cfg.import_settings() materialises any portable GCP credential payload
        # into the managed store and strips the secret before returning.
        data = cfg.import_settings()
        if data:
            self._s = data
            cfg.save(data)
            self._load_into_ui()
            if cfg.has_managed_gcp_credentials():
                self._append_log(
                    "📥 Settings imported (GCP credentials materialised into managed store)."
                )
            else:
                self._append_log("📥 Settings imported successfully.")
        else:
            self._append_log("⚠️ Import cancelled.")


    def _import_gcp_credentials(self):
        """Pick a Google service-account JSON and copy it into the managed store."""
        path = fd.askopenfilename(
            title="Select Google Cloud service-account JSON",
            filetypes=[("JSON key file", "*.json"), ("All files", "*.*")],
        )
        if not path:
            return
        try:
            managed = cfg.import_gcp_credentials_file(path)
        except ValueError as exc:
            mb.showerror("Invalid Credential", str(exc))
            self._append_log(f"⚠️ GCP credential import failed: {exc}")
            return
        # Point the path field at the managed copy and persist it.
        self.gcp_path_entry.delete(0, "end")
        self.gcp_path_entry.insert(0, managed)
        self._s = self._collect_settings()
        cfg.save(self._s)
        self._update_gcp_cred_status()
        self._append_log("🔐 GCP service-account credential imported into the managed store.")
        mb.showinfo(
            "Credential Imported",
            "Google Cloud credentials were copied into VerseView's managed store.\n\n"
            "• They survive app updates (stored outside the app).\n"
            "• To use them on another computer, Export Settings and choose "
            "“Include GCP credentials”.",
        )


    def _update_gcp_cred_status(self):
        """Reflect GCP credential state — missing / present (managed) / invalid /
        raw path — in the status label."""
        if not hasattr(self, "gcp_cred_status_lbl"):
            return
        managed = cfg.get_managed_gcp_credentials_path()
        if os.path.isfile(managed):
            if cfg.validate_service_account_file(managed):
                self.gcp_cred_status_lbl.configure(
                    text="✅ Present via managed store (survives updates; portable via export).",
                    text_color=("#1f7a1f", "#5fbf5f"),
                )
            else:
                self.gcp_cred_status_lbl.configure(
                    text="❌ Managed credential is invalid — re-import a service-account JSON.",
                    text_color=("#b53b3b", "#e05a5a"),
                )
            return
        raw = self.gcp_path_entry.get().strip() if hasattr(self, "gcp_path_entry") else ""
        if raw and os.path.isfile(raw):
            if cfg.validate_service_account_file(raw):
                self.gcp_cred_status_lbl.configure(
                    text="ℹ️ Using a raw credential path (not managed — won’t travel with settings).",
                    text_color=("gray35", "gray65"),
                )
            else:
                self.gcp_cred_status_lbl.configure(
                    text="❌ Credential file at the given path is invalid.",
                    text_color=("#b53b3b", "#e05a5a"),
                )
        else:
            self.gcp_cred_status_lbl.configure(
                text="⚠️ Missing — no Google Cloud credential configured.",
                text_color=("#9a6a00", "#d0a000"),
            )


    # ─────────────────────────────────────────────────
    # CONTEXT & LOGGING
    # ─────────────────────────────────────────────────
    def _set_context(self):
        typed_book    = self.ctx_book.get().strip()
        typed_chapter = self.ctx_chapter.get().strip()
        typed_verse   = self.ctx_verse.get().strip()


        final_book    = typed_book    if typed_book    else engine.current_book
        final_chapter = typed_chapter if typed_chapter else engine.current_chapter
        final_verse   = typed_verse   if typed_verse   else engine.current_verse


        final_book    = final_book    or ""
        final_chapter = final_chapter or ""
        final_verse   = final_verse   or ""


        engine.set_context(final_book, final_chapter, final_verse)


        self.ctx_book.delete(0, "end")
        self.ctx_chapter.delete(0, "end")
        self.ctx_verse.delete(0, "end")


        self._append_log(f"📌 Context updated: {final_book} {final_chapter}:{final_verse}")


    def _refresh_context(self):
        focused = self.focus_get()


        def is_inside(widget):
            try:
                f = str(focused)
                return str(widget) in f or f.startswith(str(widget))
            except:
                return False


        if not (is_inside(self.ctx_book) or is_inside(self.ctx_chapter) or is_inside(self.ctx_verse)):
            self.ctx_book.configure(placeholder_text=engine.current_book or "e.g. John")
            self.ctx_chapter.configure(placeholder_text=engine.current_chapter or "e.g. 3")
            self.ctx_verse.configure(placeholder_text=engine.current_verse or "e.g. 16")


        self.after(2000, self._refresh_context)


    def _populate_mics(self):
        if getattr(self, '_mic_refreshing', False): return
        self._mic_refreshing = True
        if hasattr(self, 'mic_status_lbl'): self.mic_status_lbl.configure(text='Checking connected input devices…')
        def scan():
            try:
                from desktop_backend import enumerate_input_devices
                rows, message = enumerate_input_devices(), ''
            except Exception:
                rows, message = None, 'Microphone discovery failed; the previous list is retained.'
            try: self.after(0, lambda: self._apply_mic_inventory(rows, message))
            except Exception: self._mic_refreshing = False
        threading.Thread(target=scan, name='VerseViewLegacyMicScan', daemon=True).start()


    def _apply_mic_inventory(self, rows, message=''):
        self._mic_refreshing = False
        if rows is None:
            if hasattr(self, 'mic_status_lbl'): self.mic_status_lbl.configure(text=message)
            return
        saved_idx = self._s.get('mic_index', 0)
        saved_key = self._s.get('mic_device_key', '')
        current = self.mic_device_map.get(self.mic_var.get(), {})
        selected_key = 'system-default' if saved_key == 'system-default' or current.get('stable_id') == 'system-default' else (current.get('stable_id') or saved_key)
        if not selected_key:
            legacy = next((row for row in rows if row['id'] == saved_idx), None)
            if legacy:
                selected_key = legacy['stable_id']
                self._s['mic_device_key'] = selected_key
        options = {row['label']: row for row in rows}
        default_row = next((row for row in rows if row.get('is_default')), None)
        if default_row:
            options[f"Follow system default ({default_row['label']})"] = {**default_row, 'stable_id': 'system-default'}
        selected = default_row if selected_key == 'system-default' else next((row for row in rows if row['stable_id'] == selected_key), None)
        if selected is None and selected_key:
            label = f'Unavailable microphone (saved selection · index {saved_idx})'
            options[label] = {'id': -1, 'stable_id': selected_key, 'available': False}
            selected_label = label
        elif selected is not None:
            selected_label = next((label for label, row in options.items() if row.get('stable_id') == selected_key), selected['label'])
        else:
            selected_label = f'Unavailable microphone (saved index {saved_idx})'
            options[selected_label] = {'id': -1, 'stable_id': '', 'available': False}
        self.mic_device_map = options
        self.mic_map = {label: row['id'] for label, row in options.items()}
        with self._mic_test_inventory.lock:
            self._mic_test_inventory.devices = self._mic_test_inventory._checked(rows)
        self.mic_menu.configure(values=list(options))
        self.mic_var.set(selected_label)
        if hasattr(self, 'mic_status_lbl'):
            status = ('Microphones refreshed.' if rows and any(row.get('is_default') for row in rows) else
                      'No system-default microphone is available. Pinned inputs remain selectable.' if rows else
                      'No microphone inputs found. Check connection and permission.')
            self.mic_status_lbl.configure(text=status)
        active = getattr(self, '_desktop_active_settings', {}) if self._running else {}
        if saved_key == 'system-default' and default_row and default_row['id'] != active.get('mic_index'):
            try:
                from desktop_settings import GuiSettings
                binding = GuiSettings(self, cfg)
                _, storage_revision = binding.storage()
                binding.apply({'mic_index': default_row['id']}, storage_revision)
                if hasattr(self, 'mic_status_lbl'):
                    self.mic_status_lbl.configure(text='System-default microphone changed; reconnecting the active stream.')
            except Exception:
                if hasattr(self, 'mic_status_lbl'):
                    self.mic_status_lbl.configure(text='System-default microphone changed; reconnect is waiting for current settings work.')

    def _refresh_mic_activity(self):
        if self._closing: return
        if self._running:
            levels = engine.get_input_levels()
            parts = []
            for role in ('primary', 'secondary'):
                sample = levels.get(role)
                if sample is None: continue
                level = sample.get('level_dbfs')
                parts.append(f"{role.title()}: no audio frames" if not sample.get('has_frames') else
                             f"{role.title()}: quiet input ({level} dBFS)" if level <= -55 else
                             f"{role.title()}: input signal ({level} dBFS)")
            if hasattr(self, 'mic_status_lbl'):
                self.mic_status_lbl.configure(text=' · '.join(parts) if parts else 'Listening for microphone audio frames…')
        elif self._mic_test_inventory.test.get('status') != 'idle':
            if hasattr(self, 'mic_status_lbl'): self.mic_status_lbl.configure(text=self._mic_test_inventory.test['message'])
        self.after(500, self._refresh_mic_activity)

    def _test_selected_microphone(self):
        if self._running:
            return  # live level uses only the active provider capture
        selected = self.mic_device_map.get(self.mic_var.get(), {})
        if type(selected.get('id')) is not int or selected['id'] < 0 or not selected.get('stable_id'):
            self.mic_status_lbl.configure(text='Choose an available microphone before testing it.')
            return
        try:
            self._mic_test_inventory.test_microphone(selected['id'], selected['stable_id'],
                self._s.get('rate', 16000), self._s.get('chunk', 4096))
            self.mic_status_lbl.configure(text='Checking selected input locally; test audio is discarded.')
        except Exception as exc:
            self.mic_status_lbl.configure(text=str(exc))


    def _poll_mics(self):
        if self._closing: return
        self._populate_mics()
        self.after(3000, self._poll_mics)


    def _attach_log_handler(self):
        handler = GUILogHandler(self._append_log)
        handler.setFormatter(logging.Formatter('%(asctime)s  %(message)s', datefmt='%H:%M'))
        logging.getLogger().addHandler(handler)


    def _set_dual_log_view(self, enabled: bool):
        """Show/hide the secondary log panel and update both header labels.
        In dual mode the log area splits into two side-by-side panes.
        """
    def _update_log_headers(self):
        """Update the log header text dynamically when dropdowns change."""
        if hasattr(self, "_pri_header") and hasattr(self, "dual_stt_var") and self.dual_stt_var.get():
            pri_engine = self.stt_engine_var.get() if hasattr(self, "stt_engine_var") else "Primary"
            sec_engine = self.sec_engine_var.get()  if hasattr(self, "sec_engine_var")  else "Secondary"
            pri_lang   = self.lang_var.get()         if hasattr(self, "lang_var")         else ""
            sec_lang   = self.sec_lang_var.get()     if hasattr(self, "sec_lang_var")     else ""
            self._pri_header.configure(text=f"🎙 Primary — {pri_engine}  ({pri_lang})")
            self._sec_header.configure(text=f"🎙 Secondary — {sec_engine}  ({sec_lang})")

    def _set_dual_log_view(self, enabled: bool):
        """Show/hide the secondary log panel and update both header labels.
        In dual mode the log area splits into two side-by-side panes.
        """
        if enabled:
            self._log_container.grid_columnconfigure(0, weight=getattr(self, "_left_weight", 1000))
            self._log_container.grid_columnconfigure(2, weight=getattr(self, "_right_weight", 1000))
            self._update_log_headers()
            # Show headers in row 0, log boxes in row 1, divider spans both rows
            self._pri_header.grid(row=0, column=0, sticky="ew", padx=(0, 4), pady=(0, 2))
            self._sec_header.grid(row=0, column=2, sticky="ew", padx=(4, 0), pady=(0, 2))
            self._log_divider.grid(row=0, column=1, rowspan=2, sticky="ns", padx=2)
            self._sec_log_box.grid(row=1, column=2, sticky="nsew")
        else:
            self._log_container.grid_columnconfigure(0, weight=1)
            self._log_container.grid_columnconfigure(2, weight=0)
            self._pri_header.grid_remove()
            self._sec_header.grid_remove()
            self._log_divider.grid_remove()
            self._sec_log_box.grid_remove()

    def _append_log(self, msg: str, stream_role: str = None):
        # ── Route lines to the correct pane using EXPLICIT stream metadata ──
        # `stream_role` is supplied by GUILogHandler and is only ever
        # "secondary"/"primary" for actual transcript text; status, startup and
        # reconnect lines arrive as None and stay in the neutral (primary) area:
        #   "secondary" → secondary transcript pane (only when split view is up)
        #   else        → primary / neutral pane
        # The visible "[PRI-…]/[SEC-…]" debug tags are preserved in the text for
        # readability but are NOT used to decide routing.
        def _do():
            sec_visible = (
                stream_role == "secondary"
                and hasattr(self, "_sec_log_box")
                and self._sec_log_box.winfo_ismapped()
            )
            target = self._sec_log_box if sec_visible else self.log_box

            at_bottom = target.yview()[1] >= 0.99
            target.configure(state="normal")
            target.insert("end", msg + "\n")
            if at_bottom:
                target.see("end")
            target.configure(state="disabled")
        self.after(0, _do)


    def _clear_log(self):
        self.log_box.configure(state="normal")
        self.log_box.delete("1.0", "end")
        self.log_box.configure(state="disabled")
        if hasattr(self, "_sec_log_box"):
            self._sec_log_box.configure(state="normal")
            self._sec_log_box.delete("1.0", "end")
            self._sec_log_box.configure(state="disabled")

    def _update_delivery_diagnostics(self):
        events = engine.get_delivery_events()[-80:]
        if events != self._delivery_diag_snapshot:
            self._delivery_diag_snapshot = events
            box = self._delivery_diag_box
            at_bottom = box.yview()[1] >= 0.99
            box.configure(state="normal")
            box.delete("1.0", "end")
            for event in events:
                box.insert("end", f"{event['candidate_id']} {event['reference'] or '—'} "
                           f"[{event['source']}/{event['stream']}] "
                           f"{event['stage']} {event['outcome']}: {event['reason']}\n")
            if at_bottom:
                box.see("end")
            box.configure(state="disabled")
        self.after(500, self._update_delivery_diagnostics)


    def _lang_code(self) -> str:
        return {
            "English":          "en",
            "Malayalam":        "ml",
            "Hindi":            "hi",
            # backward-compat: old saves stored "Hindi Nova-3" / "Hindi Sarvam AI"
            "Hindi Nova-3":     "hi",
            "Hindi Sarvam AI":  "hi",
            "Multi-Language":   "multi",
        }.get(self.lang_var.get(), "en")

    def _sec_lang_code(self) -> str | None:
        """Return the secondary language code, or None if Dual STT is disabled."""
        if not self.dual_stt_var.get():
            return None
        return {
            "English":   "en",
            "Malayalam": "ml",
            "Hindi":     "hi",
        }.get(self.sec_lang_var.get(), "en")

    def _stt_engine_code(self) -> str:
        """Return the internal engine identifier from the dropdown label."""
        label = self.stt_engine_var.get() if hasattr(self, "stt_engine_var") else "Deepgram"
        if "assemblyai" in label.lower():
            return "assemblyai_multilingual" if "multilingual" in label.lower() else "assemblyai_pro"
        if "sarvam" in label.lower():
            return "sarvam"
        if "gladia" in label.lower():
            return "gladia"
        if "google cloud" in label.lower() or "gcp" in label.lower():
            return "gcp"
        if "whisper" in label.lower():
            return "local_whisper"
        if "azure" in label.lower():
            return "azure"
        if "ai4bharat" in label.lower():
            return "ai4bharat"
        return "deepgram"

    def _sec_engine_code(self) -> str:
        """Return the internal engine identifier for the secondary STT stream."""
        label = self.sec_engine_var.get() if hasattr(self, "sec_engine_var") else "Deepgram"
        if "assemblyai" in label.lower():
            return "assemblyai_multilingual" if "multilingual" in label.lower() else "assemblyai_pro"
        if "sarvam" in label.lower():
            return "sarvam"
        if "gladia" in label.lower():
            return "gladia"
        if "google cloud" in label.lower() or "gcp" in label.lower():
            return "gcp"
        if "whisper" in label.lower():
            return "local_whisper"
        if "azure" in label.lower():
            return "azure"
        if "ai4bharat" in label.lower():
            return "ai4bharat"
        return "deepgram"


    def _mic_index(self) -> int:
        device = self.mic_device_map.get(self.mic_var.get())
        return device.get('id', -1) if device and device.get('available', True) else -1


    def _safe_int(self, e, d):
        try:    return int(e.get())
        except: return d


    def _safe_float(self, e, d):
        try:    return float(e.get())
        except: return d


    @staticmethod
    def _role_code(var) -> str:
        """Per-role provider dropdown label → persisted value."""
        return "local" if var.get() == "Local LLM" else "cloud"


    # ─────────────────────────────────────────────────
    # ENGINE CONTROL & CALLBACKS
    # ─────────────────────────────────────────────────
    def _desktop_state(self):
        if self._closing:
            return "closed"
        if not self._running:
            return "stopped"
        if self._desktop_stopping:
            return "stopping"
        loop = engine.engine_loop
        observed = observer_feed._publisher.snapshot() or {}
        if (observed.get("engine_state") == "running" and loop and loop.is_running()
                and engine.stop_event and not engine.stop_event.is_set()):
            return "running"
        return "starting"

    def _desktop_start(self):
        self._start()
        return self._running

    def _desktop_tick(self):
        if self._desktop_control and not self._closing:
            try:
                self._desktop_control.tick()
            except Exception:
                self._append_log("⚠️ Desktop control unavailable; use detector controls.")
                self._desktop_control.close()
                self._desktop_control = None
                engine.CONFIRM_REQUEST_CALLBACK = None
                return
            self.after(250, self._desktop_tick)

    def _desktop_confirm(self, ref, confidence, candidate_id, source, stream):
        return self._desktop_control.confirm(
            ref, confidence, candidate_id, source, stream,
            cancelled=lambda: engine._shutdown_flag.is_set() or self._closing or self._desktop_stopping)

    def _user_confirm_callback(self, ref: str, confidence: float) -> bool:
        """ Thread-safe popup to ask the user if they want to send a low-confidence verse. """
        result = [False]
        ev = threading.Event()

        def _ask():
            ans = mb.askyesno(
                title="Low Confidence Verse",
                message=f"The AI is only {int(confidence * 100)}% sure.\n\nDetected: {ref}\n\nDo you want to send this to VerseView?"
            )
            result[0] = ans
            ev.set()


        self.after(0, _ask)
        ev.wait()
        return result[0]


    # ──────────────────────────────────────────────────────────
    # SMART SCHEDULE + AUTO-START
    # ──────────────────────────────────────────────────────────
    def _get_scheduled_language(self):
        """Return the language string that matches the current day/time, or None."""
        from service_schedule import scheduled_language
        return scheduled_language(datetime.datetime.now())


    def _apply_schedule_dual_stt(self, lang: str):
        """Configure Dual STT UI state based on the scheduled language.

        Rules:
          • English  → disable Dual STT (single-stream, no secondary needed)
          • Malayalam → enable Dual STT; primary=Malayalam, secondary=English
          • Hindi     → enable Dual STT; primary=Hindi,     secondary=English

        The primary STT engine is left as whatever the user saved as their
        default (stt_engine_var is not touched here).  The secondary engine
        defaults to Deepgram, which supports English on all plans.
        """
        if lang == "English":
            # Disable Dual STT
            self.dual_stt_var.set(False)
            self.sec_lang_menu.configure(state="disabled")
            self.sec_engine_menu.configure(state="disabled")
            self._set_dual_log_view(False)
            self._append_log("📅 Smart Schedule: Dual STT disabled (English service)")

        elif lang in ("Malayalam", "Hindi"):
            # Enable Dual STT with English as the secondary stream
            self.dual_stt_var.set(True)

            # Secondary language → English
            self.sec_lang_var.set("English")
            self.sec_engine_menu.configure(
                values=["Deepgram", "AssemblyAI (Universal-3 Pro)", "AssemblyAI (Universal-3 Multilingual)"]
            )
            # Preserve the user's saved secondary engine if it is valid for English,
            # otherwise fall back to Deepgram.
            s = self._collect_settings()
            saved_sec_engine = s.get("secondary_stt_engine", "deepgram")
            _label_map = {
                "assemblyai_pro":          "AssemblyAI (Universal-3 Pro)",
                "assemblyai_multilingual": "AssemblyAI (Universal-3 Multilingual)",
                "assemblyai":              "AssemblyAI (Universal-3 Pro)",
                "deepgram":                "Deepgram",
            }
            # sarvam is not valid for English secondary; fall back to deepgram
            sec_label = _label_map.get(saved_sec_engine, "Deepgram")
            self.sec_engine_var.set(sec_label)

            # Enable dropdowns and expand the Dual STT panel if not already open
            self.sec_lang_menu.configure(state="normal")
            self.sec_engine_menu.configure(state="normal")
            if not self._dual_stt_open:
                self._toggle_dual_stt()
            self._set_dual_log_view(True)
            self._update_log_headers()
            self._append_log(
                f"📅 Smart Schedule: Dual STT enabled "
                f"(primary={lang}, secondary=English [{sec_label}])"
            )

    def _check_restore_session(self):
        """On launch, if a saved emergency-quit session exists, offer to restore it."""
        data = _session.load_session()
        if not data:
            return
        # Need at least some transcript or verse history to be worth restoring
        if not data.get("transcript") and not data.get("verse_history"):
            _session.clear_session()
            return

        verse_count   = len(data.get("verse_history", []))
        anchor        = data.get("sermon_anchor", {})
        anchor_str    = ""
        if anchor.get("book") and anchor.get("chapter"):
            anchor_str = f"\nLast passage: {anchor['book']} {anchor['chapter']}"
            if anchor.get("verse"):
                anchor_str += f":{anchor['verse']}"

        # Tell the user whether a log was also captured
        has_log = bool(data.get("gui_log", "").strip())
        log_note = "\nActivity log from before will be restored." if has_log else ""

        # Word the prompt for how the session ended: a manual Emergency Quit vs an
        # abnormal exit (crash / freeze / force-close) recovered from autosave.
        reason   = data.get("reason", "")
        saved_at = data.get("saved_at", "")
        when_note = f"\nSaved: {saved_at}" if saved_at else ""
        if reason == "emergency":
            lead = "A session was saved from an Emergency Quit."
        elif reason == "clean":
            lead = "Your previous session is still available."
        else:
            lead = ("VerseView didn't shut down normally last time "
                    "(it may have crashed, frozen, or been force-closed).\n"
                    "Your latest session was auto-saved.")

        msg = (
            f"{lead}\n"
            f"{verse_count} verse(s) detected.{anchor_str}{when_note}{log_note}\n\n"
            f"Restore this session?"
        )
        if mb.askyesno("Restore Last Session", msg):
            try:
                engine.restore_session_snapshot(data)
                # If settings were saved, re-apply language/context silently
                saved_settings = data.get("settings", {})
                if saved_settings:
                    lang = saved_settings.get("language")
                    if lang and hasattr(self, "lang_var"):
                        self.lang_var.set(lang)

                # ── Replay the saved GUI log into the log box ──────────────────────
                saved_gui_log = data.get("gui_log", "").strip()
                if saved_gui_log:
                    try:
                        self.log_box.configure(state="normal")
                        # Insert the old log with a clear visual divider
                        self.log_box.insert("1.0",
                            saved_gui_log
                            + "\n\n"
                            + "─" * 60
                            + "  RESTORED FROM EMERGENCY QUIT  "
                            + "─" * 60
                            + "\n\n"
                        )
                        self.log_box.configure(state="disabled")
                        # Scroll to the bottom so the most-recent (new) lines are visible
                        self.log_box.see("end")
                    except Exception as _le:
                        logger.warning(f"⚠️ Could not replay GUI log: {_le}")

                # ── Resume Discord live log on the same message ──────────────────
                # If a Discord message ID was saved, resume() will re-attach
                # the flush loop to the same embed rather than creating a new one.
                saved_msg_id = data.get("discord_msg_id")
                try:
                    engine._discord_live_log.resume(saved_msg_id)
                except Exception as _de:
                    logger.warning(f"⚠️ Could not resume Discord live log: {_de}")

                self._append_log(
                    f"📂 Session restored — {verse_count} verse(s), "
                    f"anchor: {anchor.get('book', '—')} {anchor.get('chapter', '')}. "
                    f"Log replayed. Press Start to resume detection."
                )
            except Exception as e:
                self._append_log(f"⚠️ Session restore failed: {e}")
        else:
            self._append_log("🗑️ Last session discarded.")

        # Always clear the session file after the user has decided
        _session.clear_session()

    def _check_auto_start(self):
        """Called once after the window opens. Applies smart schedule then auto-starts if enabled."""
        if self.smart_schedule_var.get():
            lang = self._get_scheduled_language()
            if lang:
                self.lang_var.set(lang)
                self._apply_schedule_dual_stt(lang)
                self._append_log(f"📅 Smart Schedule: language set to {lang}")
            else:
                self._append_log("📅 Smart Schedule: no service detected for current day/time")


        if self.auto_start_var.get():
            self._append_log("⚡ Auto-Start: starting engine in 3 seconds...")
            self.after(3000, self._start)

        # Auto-start the Discord bot whenever a token is saved, so remote control
        # is available immediately after launch — including remote /start before
        # the engine is ever started locally. The bridge comes up with it.
        if self.bot_token_entry.get().strip():
            self._append_log("🤖 Auto-starting Discord bot for remote control…")
            self.after(1500, self._start_bot)


    def _start(self):
        try:
            if self._running:
                return

            if self._mic_test_inventory.test_busy:
                if not self._mic_test_inventory.cancel_microphone_test():
                    self._append_log('⚠️ Microphone check is still closing; wait before Start.')
                    return


            s = self._collect_settings()
            if self._mic_index() < 0:
                self._append_log("⚠️ The selected microphone is unavailable. Refresh microphones and choose an available input before starting.")
                return
            cfg.save(s)


            missing = []
            _engine    = s.get("stt_engine", "deepgram")
            _lang_code = self._lang_code()
            _sec_engine = s.get("secondary_stt_engine", "deepgram")
            _sec_lang   = s.get("secondary_language")

            # Primary stream key validation
            if _engine == "deepgram" and _lang_code != "ml":
                if not s["deepgram_api_key"]:
                    missing.append("Deepgram API Key")
            if _engine == "sarvam":
                if not s["sarvam_api_key"]:
                    missing.append("Sarvam API Key")
            if _engine == "gladia":
                if not s.get("gladia_api_key"):
                    missing.append("Gladia API Key")
                if s.get("gladia_region_confirmed") is not True:
                    missing.append("Confirm the Gladia EU or US audio processing region")
            if _engine in ("assemblyai", "assemblyai_pro", "assemblyai_multilingual"):
                if not s.get("assemblyai_api_key"):
                    missing.append("AssemblyAI API Key")
            if _engine == "azure" and (not s.get("azure_speech_key") or not s.get("azure_speech_region")):
                missing.append("Azure Speech key and resource region")
            if _engine == "ai4bharat" and not os.path.isfile(s.get("ai4bharat_model_path", "")):
                missing.append("An installed local AI4Bharat .nemo model file")
            if _engine == "gcp":
                # No hard block: GCP now supports BOTH a service-account key file
                # AND keyless Application Default Credentials (gcloud ADC /
                # impersonation), which the GUI can't detect here. If neither is
                # set up, the provider logs a clear, actionable error and bails.
                if not cfg.resolve_gcp_credentials_path(s):
                    self._append_log(
                        "ℹ️ No GCP key file configured — will use Application "
                        "Default Credentials (gcloud ADC) if available."
                    )
            if _engine == "local_whisper":
                if not s.get("local_whisper_endpoint"):
                    missing.append("Local Whisper Endpoint URL")

            # Secondary stream key validation
            if s.get("dual_stt_enabled") and _sec_lang:
                if _sec_engine == "deepgram" and not s["deepgram_api_key"]:
                    missing.append("Deepgram API Key (required for secondary stream)")
                if _sec_engine == "sarvam" and not s["sarvam_api_key"]:
                    missing.append("Sarvam API Key (required for secondary Malayalam stream)")
                if _sec_engine == "gladia" and not s.get("gladia_api_key"):
                    missing.append("Gladia API Key (required for secondary stream)")
                if _sec_engine == "gladia" and s.get("gladia_region_confirmed") is not True:
                    missing.append("Confirm the Gladia EU or US audio processing region")
                if _sec_engine in ("assemblyai", "assemblyai_pro", "assemblyai_multilingual") and not s.get("assemblyai_api_key"):
                    missing.append("AssemblyAI API Key (required for secondary stream)")
                if _sec_engine == "azure" and (not s.get("azure_speech_key") or not s.get("azure_speech_region")):
                    missing.append("Azure Speech key and resource region (required for secondary stream)")
                if _sec_engine == "ai4bharat" and not os.path.isfile(s.get("ai4bharat_model_path", "")):
                    missing.append("An installed local AI4Bharat .nemo model file (required for secondary stream)")
                if _sec_engine == "gcp":
                    # As above: no hard block — key file OR ADC both work; the
                    # provider surfaces a clear error if neither is available.
                    if not cfg.resolve_gcp_credentials_path(s):
                        self._append_log(
                            "ℹ️ No GCP key file for secondary stream — will use "
                            "Application Default Credentials (gcloud ADC) if available."
                        )
                if _sec_engine == "local_whisper" and not s.get("local_whisper_endpoint"):
                    missing.append("Local Whisper Endpoint URL (required for secondary stream)")

            if missing:
                mb.showwarning("Missing Keys", f"Please enter in Advanced Settings:\n\n{chr(10).join(missing)}")
                self._append_log(f"⚠️ Missing keys: {', '.join(missing)}")
                return


            # ── pass all 3 Discord webhook URLs to the engine ──
            engine.configure(
                language                  = self._lang_code(),
                mic_index                 = self._mic_index(),
                rate                      = s["rate"],
                chunk                     = s["chunk"],
                remote_url                = s["remote_url"],
                dedup_window              = s["dedup_window"],
                cooldown                  = s["cooldown"],
                llm_enabled               = s["llm_enabled"],
                bible_translation         = s["bible_translation"],
                deepgram_api_key          = s["deepgram_api_key"],
                groq_api_key              = s["groq_api_key"],
                gemini_api_key            = s["gemini_api_key"],
                cerebras_api_key          = s["cerebras_api_key"],
                mistral_api_key           = s["mistral_api_key"],
                sarvam_api_key            = s["sarvam_api_key"],
                sarvam_api_key_backup     = s.get("sarvam_api_key_backup", ""),
                gladia_api_key            = s.get("gladia_api_key", ""),
                gladia_region             = s.get("gladia_region", "eu1"),
                azure_speech_key          = s.get("azure_speech_key", ""),
                azure_speech_region       = s.get("azure_speech_region", ""),
                gcp_credentials_path      = cfg.resolve_gcp_credentials_path(s),
                local_whisper_endpoint    = s.get("local_whisper_endpoint", ""),
                discord_webhook_url       = s["discord_webhook_url"],
                discord_log_webhook_url   = s["discord_log_webhook_url"],
                discord_log_include_transcripts = s.get("discord_log_include_transcripts", False),
                discord_notes_webhook_url = s["discord_notes_webhook_url"],
                confidence                = s["confidence"],
                manual_confirm            = s["manual_confirm"],
                confirm_callback          = self._user_confirm_callback,
                confirm_request_callback  = self._desktop_confirm if self._desktop_control else None,
                verify                    = s["verify"],
                verse_interrupt           = s["verse_interrupt"],
                spoken_numeral_mode       = s.get("spoken_numeral_mode", False),
                smart_amen                = s["smart_amen"],
                auto_clear_verse          = s.get("auto_clear_verse", True),
                auto_clear_verse_seconds  = s.get("auto_clear_verse_seconds", 60),
                panic_key                 = s["panic_key"],
                live_points_prompt         = s["live_points_prompt"],
                live_points_callback       = self.live_app.update_live_points,
                live_points_get_current_cb = self.live_app.get_current_display,
                live_points_enabled        = self.live_app.is_live_llm_enabled(),
                silence_timeout            = s.get("silence_timeout", 60),
                atem_enabled               = s.get("atem_enabled", False),
                atem_ip                    = s.get("atem_ip", ""),
                atem_key_duration          = s.get("atem_key_duration", 5.0),
                gui_app                    = self,
                bridge_ready_callback      = self._on_bridge_ready,
                dual_stt_enabled           = s.get("dual_stt_enabled", False),
                secondary_language         = _sec_lang,
                secondary_stt_engine       = _sec_engine,
                stt_engine                 = _engine,
                assemblyai_api_key         = s.get("assemblyai_api_key", ""),
                aai_turn_cutoff            = s.get("aai_turn_cutoff", 5),
                gcp_interim_flush          = s.get("gcp_interim_flush", 4),
                malayalam_transliteration  = s.get("malayalam_transliteration", False),
                watcher_suggestion_callback = self._on_watcher_suggestion,
                watcher_enabled            = s.get("watcher_enabled", False),
                watcher_provider           = s.get("watcher_provider", "groq"),
                watcher_batch_interval     = s.get("watcher_batch_interval", 5.0),
                watcher_auto_confidence    = s.get("watcher_auto_confidence", 0.85),
                watcher_passive_confidence = s.get("watcher_passive_confidence", 0.60),
                watcher_window_lines       = s.get("watcher_window_lines", 10),
                watcher_window_seconds     = s.get("watcher_window_seconds", 40),
                watcher_cooldown           = s.get("watcher_cooldown", 60),
                # ── Local LLM (Ollama) — inert unless local_llm_enabled is True ──
                local_llm_enabled          = s.get("local_llm_enabled", False),
                # One endpoint for every role; falls back to the legacy host/port
                # pair for a settings file written before the field existed.
                local_llm_endpoint         = cfg.resolve_local_llm_endpoint(s),
                local_llm_auth_token       = s.get("local_llm_auth_token", ""),
                local_llm_extra_headers    = s.get("local_llm_extra_headers", ""),
                local_llm_model            = s.get("local_llm_model", ""),
                local_llm_timeout          = s.get("local_llm_timeout", 45.0),
                local_llm_on_failure       = s.get("local_llm_on_failure", "fallback"),
                local_llm_role_verse       = s.get("local_llm_role_verse", "cloud"),
                local_llm_role_outline     = s.get("local_llm_role_outline", "cloud"),
                local_llm_role_summary     = s.get("local_llm_role_summary", "cloud"),
                local_llm_model_verse      = s.get("local_llm_model_verse", ""),
                local_llm_model_outline    = s.get("local_llm_model_outline", ""),
                local_llm_model_summary    = s.get("local_llm_model_summary", ""),
                local_llm_keep_alive_verse   = s.get("local_llm_keep_alive_verse", ""),
                local_llm_keep_alive_outline = s.get("local_llm_keep_alive_outline", ""),
                local_llm_keep_alive_summary = s.get("local_llm_keep_alive_summary", ""),
                free_cloud_enabled        = s.get('free_cloud_enabled', False),
                free_cloud_config         = s.get('free_cloud_config', {}),
                cloudflare_api_token      = s.get('cloudflare_api_token', ''),
                cloudflare_account_id     = s.get('cloudflare_account_id', ''),
            )

            # Fresh session → start with an empty Suggestions panel.
            self._clear_suggestions()


            self._running = True
            self._desktop_active_settings = dict(s)
            self._notes_saved     = False   # reset note state for new session
            self._notes_generated = False
            self.btn_stop.configure(state="normal")
            self.btn_test_mic.configure(state="disabled")
            self.lbl_status.configure(text="● Running", text_color=COL_OK)
            # Language and microphone changes are applied through targeted live
            # stream replacement; Stop stays independently available.
            self.lang_menu.configure(state="normal")
            self.mic_menu.configure(state="normal")


            self._engine_thread = threading.Thread(target=self._run_engine, daemon=True)  # type: ignore
            self._engine_thread.start()
            self.after(2000, self._refresh_context)

            # Opt-in warmup: engine.configure() above already built local_llm_clients
            # (if any roles are routed to Local LLM), so this can run on its own
            # daemon thread right now without waiting on or blocking the engine
            # thread, live transcription, or this Start call.
            if s.get("local_llm_warm_at_start", False):
                threading.Thread(target=self._auto_warm_local_llm, daemon=True).start()

        except Exception as e:
            mb.showerror("Start Error", f"Failed to start:\n\n{e}")
            self._append_log(f"❌ Start failed: {e}")


    def _run_engine(self):
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(engine.main())
        except Exception as e:
            self._append_log(f"ENGINE ERROR: {e}")
            err_msg = str(e)
            self.after(0, lambda msg=err_msg: mb.showerror("Engine Error", msg))
        finally:
            loop.close()
            self.after(0, self._on_stopped)


    def _stop(self):
        self._desktop_stopping = True
        self.btn_stop.configure(state="disabled")
        self.btn_test_mic.configure(state="normal")
        self.lbl_status.configure(text="● Stopping...", text_color=COL_WARN)
        engine.request_stop()


    def _on_stopped(self):
        self._desktop_stopping = False
        self._running = False
        # Keep the Discord bot ALIVE after the engine stops. The bridge now runs
        # independently, so the bot can still receive /start and power the engine
        # back on remotely — no app restart needed. (Only a window-close tears
        # the bot down; see _finish_close.)
        bot_online = bool(self._bot_process and self._bot_process.poll() is None)
        if bot_online:
            self.bot_start_btn.configure(state="disabled")
            self.bot_stop_btn.configure(state="normal")
            self.bot_status_lbl.configure(text="● Online (engine stopped)", text_color=COL_WARN)
            self._bot_log("ℹ️ Engine stopped — bot still online. Use /start in Discord to power it back on.")
        else:
            self.bot_start_btn.configure(state="normal")
            self.bot_stop_btn.configure(state="disabled")
            self.bot_status_lbl.configure(text="● Stopped", text_color=COL_DANGER)
        self.btn_stop.configure(state="disabled")
        self.lbl_status.configure(text="● Stopped", text_color=COL_TEXT_MUTED)
        self.lang_menu.configure(state="normal")
        self.mic_menu.configure(state="normal")
        if getattr(self, "_closing", False):
            # Window X was clicked while engine was running — finish the close now
            self.after(200, self._finish_close)
            return
        self.btn_start.configure(state="normal")


    # ── FOLDER MANAGER ──
    def _get_sermon_notes_dir(self):
        if getattr(sys, 'frozen', False):
            app_dir = os.path.dirname(sys.executable)
        else:
            app_dir = os.path.dirname(os.path.abspath(__file__))

        parent_dir = os.path.dirname(app_dir)

        notes_dir = os.path.join(parent_dir, "Sermon Notes")
        os.makedirs(notes_dir, exist_ok=True)

        return notes_dir


    # ── SERMON CLIFF NOTES ──
    def _generate_summary(self):
        def _task():
            self._append_log("⏳ Asking AI to summarize the sermon... (Please wait)")
            summary = engine.generate_sermon_summary()
            self.after(0, lambda: self._show_summary_window(summary))

        threading.Thread(target=_task, daemon=True).start()


    def _show_summary_window(self, content):
        self._notes_generated = True   # notes have been generated for this session
        win = ctk.CTkToplevel(self)
        win.title("Sermon Cliff Notes")
        win.geometry("600x700")

        win.attributes("-topmost", True)
        self.after(100, lambda: win.attributes("-topmost", False))

        textbox = ctk.CTkTextbox(win, font=("Segoe UI", 14), wrap="word")
        textbox.pack(fill="both", expand=True, padx=15, pady=15)
        textbox.insert("1.0", content)
        textbox.configure(state="disabled")

        def _save():
            default_title = "Sermon_Notes"
            first_line = content.split('\n')[0]
            if first_line.startswith("TITLE:"):
                raw_title = first_line.replace("TITLE:", "").strip()
                default_title = re.sub(r'[\\/*?:"<>|]', "", raw_title)

            date_str = datetime.date.today().strftime("%B %d %Y")
            suggested_filename = f"{default_title} {date_str}.txt"

            notes_folder = self._get_sermon_notes_dir()

            import tkinter.filedialog as fd
            path = fd.asksaveasfilename(
                initialdir=notes_folder,
                defaultextension=".txt",
                filetypes=[("Text Files", "*.txt")],
                initialfile=suggested_filename
            )
            if path:
                with open(path, "w", encoding="utf-8") as f:
                    f.write(content)
                self._append_log(f"💾 Saved Sermon Notes to {path}")
                self._notes_saved = True
                self._notes_generated = True
                win.destroy()

        btn_save = ctk.CTkButton(
            win, text="💾 Save to File",
            font=ctk.CTkFont(size=14, weight="bold"),
            command=_save
        )
        btn_save.pack(pady=(0, 15))


    def _clear_sermon_memory(self):
        if mb.askyesno("Clear Memory", "Are you sure you want to delete the current recorded sermon?\n\nThis cannot be undone!"):
            engine.clear_sermon_buffer()   # clears transcript, verses_cited, and _verse_history
            self._notes_saved = False
            self._notes_generated = False
            # Wipe the history panel to match the now-empty engine state
            self._last_history_len = 0
            for w in self.history_scroll_frame.winfo_children():
                w.destroy()
            self._append_log("🗑️ Sermon memory wiped clean for the next service.")


    # ── AUTO-UPDATE ───────────────────────────────────────────────────────────

    def _check_for_update_bg(self):
        """Silent background update check 15s after startup."""
        if _updater is None:
            return
        def _run():
            info = _updater.check_for_update()
            if info:
                self._update_info = info
                self.after(0, self._show_update_badge)
        threading.Thread(target=_run, daemon=True).start()

    def _manual_check_update(self):
        """Triggered by the always-visible check button."""
        if self._update_info:
            # Already found an update — go straight to dialog
            self._show_update_dialog()
            return
        if _updater is None:
            mb.showinfo("Updater", "Updater module not available in this build.")
            return
        self.btn_update.configure(text="⟳ Checking...", state="disabled")
        def _run():
            info = _updater.check_for_update()
            if info:
                self._update_info = info
                self.after(0, self._show_update_badge)
                self.after(0, self._show_update_dialog)
            else:
                self.after(0, lambda: self.btn_update.configure(
                    text="✅ Up to date", state="normal"))
                # Reset label after 4s
                self.after(4000, lambda: self.btn_update.configure(
                    text="⟳ Check for Update"))
        threading.Thread(target=_run, daemon=True).start()

    def _show_update_badge(self):
        """Highlight the update button to show an update is available."""
        self.btn_update.configure(
            text="🔄 Update Available",
            fg_color=COL_WARN, hover_color=COL_WARN_HOVER,
            border_width=0,
            text_color="white",
            state="normal",
            command=self._show_update_dialog
        )

    def _show_update_dialog(self):
        """Show update details and let the user apply or skip."""
        info = self._update_info
        if not info:
            return

        # Determine if we have real release notes to show
        notes_raw = info.get("release_notes", "").strip()
        # Strip markdown headers/dividers to keep it clean in the compact textbox
        import re as _re
        notes_clean = _re.sub(r'^#{1,6}\s*', '', notes_raw, flags=_re.MULTILINE)  # remove ## headers
        notes_clean = _re.sub(r'^---+\s*$', '', notes_clean, flags=_re.MULTILINE)  # remove --- dividers
        notes_clean = notes_clean.strip()

        has_notes = bool(notes_clean)
        win_h = 420 if has_notes else 280

        win = ctk.CTkToplevel(self)
        win.title("Update Available")
        win.geometry(f"440x{win_h}")
        win.resizable(False, False)
        win.attributes("-topmost", True)
        self.after(200, lambda: win.attributes("-topmost", False))

        # ── Header ────────────────────────────────────────────────────────────
        ctk.CTkLabel(
            win, text="🔄  VerseView Update Available",
            font=ctk.CTkFont(size=15, weight="bold")
        ).pack(pady=(18, 4))

        # ── Version badge ──────────────────────────────────────────────────────
        badge_frame = ctk.CTkFrame(
            win, fg_color="#7a5a00", corner_radius=8
        )
        badge_frame.pack(pady=(0, 8))
        ctk.CTkLabel(
            badge_frame,
            text=f"  🏷  {info['tag_name']}  ",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color="white"
        ).pack(padx=8, pady=4)

        # ── Platform description ───────────────────────────────────────────────
        if info.get("is_windows"):
            desc = "Your browser will open the GitHub releases page."
        elif info.get("is_mac_intel"):
            desc = "Full update: executable + all _internal/ files replaced. Restart required."
        else:
            desc = "Python files updated automatically. Restart required."
        ctk.CTkLabel(
            win, text=desc,
            font=ctk.CTkFont(size=11),
            text_color=("gray40", "gray70"),
            wraplength=400
        ).pack(pady=(0, 8), padx=16)

        # ── Release notes (commit message) ─────────────────────────────────────
        if has_notes:
            notes_frame = ctk.CTkFrame(win, fg_color=("gray90", "gray17"), corner_radius=8)
            notes_frame.pack(fill="x", padx=16, pady=(0, 8))
            ctk.CTkLabel(
                notes_frame,
                text="📝 What's Changed",
                font=ctk.CTkFont(size=11, weight="bold"),
                text_color=("gray30", "gray80")
            ).pack(anchor="w", padx=10, pady=(6, 2))
            notes_box = ctk.CTkTextbox(
                notes_frame,
                height=100,
                font=ctk.CTkFont(size=11),
                wrap="word",
                activate_scrollbars=True
            )
            notes_box.pack(fill="x", padx=8, pady=(0, 8))
            notes_box.insert("1.0", notes_clean)
            notes_box.configure(state="disabled")

        # ── Progress bar + status ──────────────────────────────────────────────
        self._upd_progress = ctk.CTkProgressBar(win, width=360)
        self._upd_progress.pack(pady=(0, 4))
        self._upd_progress.set(0)

        self._upd_status = ctk.CTkLabel(win, text="", font=ctk.CTkFont(size=11))
        self._upd_status.pack()

        # ── Buttons ────────────────────────────────────────────────────────────
        btn_frame = ctk.CTkFrame(win, fg_color="transparent")
        btn_frame.pack(pady=10)

        apply_btn = ctk.CTkButton(
            btn_frame, text="Install Update",
            fg_color="#7a5a00", hover_color="#5c4400",
            command=lambda: self._apply_update(win, apply_btn, info)
        )
        apply_btn.pack(side="left", padx=8)

        ctk.CTkButton(
            btn_frame, text="Later",
            fg_color="#4a4a4a", hover_color="#333333",
            command=win.destroy
        ).pack(side="left", padx=8)

    def _apply_update(self, win, apply_btn, info):
        if _updater is None or not info.get("download_url"):
            import webbrowser
            webbrowser.open(info.get("release_url", ""))
            win.destroy()
            return

        apply_btn.configure(state="disabled", text="Downloading...")

        def on_progress(pct):
            self.after(0, lambda: self._upd_progress.set(pct / 100))
            self.after(0, lambda: self._upd_status.configure(text=f"Downloading... {pct}%"))

        def on_done():
            self.after(0, lambda: self._upd_status.configure(text="✅ Done — restarting..."))
            self.after(0, lambda: self._upd_progress.set(1.0))
            self.after(1500, _updater.restart_app)

        def on_error(msg):
            self.after(0, lambda: self._upd_status.configure(
                text=f"❌ {msg[:80]}", text_color="#cc4444"))
            self.after(0, lambda: apply_btn.configure(state="normal", text="Retry"))

        _updater.download_and_apply(
            info["download_url"],
            on_progress=on_progress,
            on_done=on_done,
            on_error=on_error,
        )

    def _on_atem_toggle(self):
        """Real-time toggle of the ATEM keyer enable flag.
        Turning it OFF immediately prevents any further keyer triggers.
        Turning it ON re-reads the current IP/duration fields so the next
        verse display picks them up without needing a Stop/Start cycle.
        """
        enabled = self.atem_var.get()
        engine.ATEM_ENABLED = enabled
        if enabled:
            # Re-apply IP and duration from the live fields
            engine.ATEM_IP = self.atem_ip_entry.get().strip()
            try:
                engine.ATEM_KEY_DURATION = float(self.atem_dur_entry.get().strip() or "5.0")
            except ValueError:
                pass
            self._append_log("🎬 ATEM Keyer enabled — will trigger on next verse display.")
        else:
            self._append_log("🎬 ATEM Keyer disabled — keyer will not trigger until re-enabled.")

    def _scan_atem_ip(self):
        """Run ATEM auto-discovery in the background and fill the IP field if found."""
        self.atem_scan_btn.configure(text="⏳", state="disabled")
        self._append_log("🔍 Scanning for ATEM on network (port 9910)...")
        engine._atem_resolved_ip = None  # flush cache

        def _run():
            ip = engine._discover_atem_ip()
            if ip:
                self.after(0, lambda: self.atem_ip_entry.delete(0, "end"))
                self.after(0, lambda: self.atem_ip_entry.insert(0, ip))
                self._append_log(f"✅ ATEM found: {ip} — IP filled in automatically")
            else:
                self._append_log("⚠️ ATEM not found — make sure the switcher is on and on the same network")
            self.after(0, lambda: self.atem_scan_btn.configure(text="🔍", state="normal"))

        import threading
        threading.Thread(target=_run, daemon=True).start()

    def _toggle_atem_keyer_manual(self):
        """Manual ON/OFF toggle for the ATEM upstream keyer — for testing without a verse."""
        # Always read the entry field live and flush the discovery cache so we never
        # reuse a stale IP from a previous session or a saved-but-wrong static value.
        ip_field = self.atem_ip_entry.get().strip()
        engine.ATEM_IP = ip_field
        engine._atem_resolved_ip = None  # force fresh discovery on every toggle

        if not self._atem_keyer_on:
            # Turn ON
            def _connect_and_fire():
                try:
                    import PyATEMMax  # type: ignore
                    ip = engine._resolve_atem_ip()
                    if not ip:
                        self.after(0, lambda: self.atem_test_btn.configure(
                            text="◼  Keyer: OFF", fg_color="#4a4a4a"))
                        self._append_log("⚠️ ATEM: could not find switcher — leave IP blank for auto-discovery or enter it manually")
                        return
                    sw = PyATEMMax.ATEMMax()
                    sw.connect(ip)
                    import time as _t
                    _t.sleep(2)
                    sw.setKeyerOnAirEnabled(0, 0, True)
                    self._atem_sw = sw
                    self._atem_keyer_on = True
                    self.after(0, lambda: self.atem_test_btn.configure(
                        text="🟢  Keyer: ON", fg_color="#2a7a2a", hover_color="#226622"))
                    self._append_log(f"🎬 ATEM manual: keyer ON ({ip})")
                except ImportError:
                    self.after(0, lambda: self.atem_test_btn.configure(
                        text="◼  Keyer: OFF", fg_color="#4a4a4a"))
                    self._append_log("⚠️ PyATEMMax not installed — pip install PyATEMMax")
                except Exception as e:
                    self._atem_keyer_on = False
                    self.after(0, lambda: self.atem_test_btn.configure(
                        text="◼  Keyer: OFF", fg_color="#4a4a4a"))
                    self._append_log(f"⚠️ ATEM error: {e}")
            import threading
            threading.Thread(target=_connect_and_fire, daemon=True).start()
        else:
            # Turn OFF — try the stored connection first; if dead, re-discover and reconnect to turn off
            def _turn_off():
                import time as _t
                turned_off = False
                # Attempt 1: use the stored open connection
                if self._atem_sw:
                    try:
                        self._atem_sw.setKeyerOnAirEnabled(0, 0, False)
                        _t.sleep(0.3)
                        self._atem_sw.disconnect()
                        turned_off = True
                    except Exception:
                        pass
                # Attempt 2: re-discover and reconnect if the stored connection is dead
                if not turned_off:
                    try:
                        import PyATEMMax  # type: ignore
                        engine._atem_resolved_ip = None
                        ip = engine._resolve_atem_ip()
                        if ip:
                            sw2 = PyATEMMax.ATEMMax()
                            sw2.connect(ip)
                            _t.sleep(2)
                            sw2.setKeyerOnAirEnabled(0, 0, False)
                            _t.sleep(0.3)
                            sw2.disconnect()
                            turned_off = True
                    except Exception as e:
                        self._append_log(f"⚠️ ATEM OFF error: {e}")
                self._atem_sw = None
                self._atem_keyer_on = False
                self.after(0, lambda: self.atem_test_btn.configure(
                    text="◼  Keyer: OFF", fg_color="#4a4a4a", hover_color="#555555"))
                self._append_log("🎬 ATEM manual: keyer OFF" if turned_off else "⚠️ ATEM manual: keyer OFF (could not confirm — switcher unreachable)")
            import threading
            threading.Thread(target=_turn_off, daemon=True).start()

    def _toggle_pin(self):
        self.pinned = not self.pinned
        self.wm_attributes("-topmost", self.pinned)
        if self.pinned:
            self.btn_pin.configure(fg_color=COL_TOGGLE, text_color="white", border_width=0)
        else:
            self.btn_pin.configure(fg_color="transparent", text_color=COL_BTN_TEXT,
                                   border_color=COL_BTN_BORDER, border_width=1)

    def _toggle_worship_mode(self):
        self._worship_mode_active = not self._worship_mode_active
        engine.set_delivery_mode(worship=self._worship_mode_active, hold=engine.DELIVERY_HOLD)
        self._refresh_worship_button()
        if self._worship_mode_active:
            self._append_log("🎵 Worship Mode ON — verse detection suspended")
        else:
            self._append_log("🎵 Worship Mode OFF — verse detection resumed")

    def _refresh_worship_button(self):
        count = engine.WORSHIP_SUPPRESSED_COUNT
        self.btn_worship.configure(
            fg_color=COL_TOGGLE if self._worship_mode_active else "transparent",
            text_color="white" if self._worship_mode_active else COL_TEXT,
            text=f"🎵 Worship {'ON' if self._worship_mode_active else 'OFF'} · {count} suppressed",
        )


    def _sync_scrollframe_bg(self, frame, color_pair):
        """Patch the inner tkinter Canvas of a CTkScrollableFrame to match log_box exactly."""
        try:
            # Read the real rendered bg color straight from log_box's tkinter Text widget
            actual_bg = self.log_box._textbox.cget("background")
            # Walk every child of the scrollable frame looking for Canvas widgets
            def _patch(widget):
                try:
                    if widget.winfo_class() == "Canvas":
                        widget.configure(bg=actual_bg)
                except Exception:
                    pass
                for child in widget.winfo_children():
                    _patch(child)
            _patch(frame)
            # Also patch via the CTk internal attribute if it exists
            canvas = getattr(frame, "_parent_canvas", None)
            if canvas:
                try:
                    canvas.configure(bg=actual_bg)
                except Exception:
                    pass
        except Exception:
            pass

    def _clear_verse_history(self):
        engine.clear_verse_history()
        self._last_history_len = 0
        for w in self.history_scroll_frame.winfo_children():
            w.destroy()

    # ── FUZZY BOOK RESOLVER ──────────────────────────────────────────────────
    # Canonical list of all 66 Bible books (lowercase, with numbered variants)
    _ALL_BOOKS = [
        "genesis", "exodus", "leviticus", "numbers", "deuteronomy",
        "joshua", "judges", "ruth",
        "1 samuel", "2 samuel", "1 kings", "2 kings",
        "1 chronicles", "2 chronicles",
        "ezra", "nehemiah", "esther", "job", "psalms", "proverbs",
        "ecclesiastes", "song of solomon",
        "isaiah", "jeremiah", "lamentations", "ezekiel", "daniel",
        "hosea", "joel", "amos", "obadiah", "jonah", "micah",
        "nahum", "habakkuk", "zephaniah", "haggai", "zechariah", "malachi",
        "matthew", "mark", "luke", "john", "acts", "romans",
        "1 corinthians", "2 corinthians", "galatians", "ephesians",
        "philippians", "colossians",
        "1 thessalonians", "2 thessalonians",
        "1 timothy", "2 timothy", "titus", "philemon", "hebrews",
        "james", "1 peter", "2 peter",
        "1 john", "2 john", "3 john",
        "jude", "revelation",
    ]

    @classmethod
    def _resolve_book(cls, token: str) -> str | None:
        """Return the canonical book name for a prefix token, or None if ambiguous/unknown.

        Rules:
        - Numbered books: token "1pe" matches "1 peter" — strip the space for prefix matching.
        - A prefix matches if exactly ONE canonical book starts with it (case-insensitive).
        - Exact match always wins even if it is also a prefix of something longer.
        """
        t = token.lower().replace(" ", "")
        matches = []
        for book in cls._ALL_BOOKS:
            b = book.replace(" ", "")
            if b == t:
                # Exact match — return immediately
                return book
            if b.startswith(t):
                matches.append(book)
        if len(matches) == 1:
            return matches[0]
        return None  # 0 = unknown, 2+ = ambiguous

    def _send_manual_verse(self):
        """Parse the typed string (e.g. 'gen 3 2', 'josh 5:3', '1pe 3 8'),
        resolve the book via unique-prefix matching, update engine context,
        then send via Selenium."""
        raw = self.manual_verse_entry.get().strip()
        if not raw:
            return

        # ── 1. Normalise separators: colon → space, commas → space ──
        text = re.sub(r'[:\-,]', ' ', raw).lower()
        tokens = text.split()
        if not tokens:
            return

        # ── 2. Extract book token (may be "1 peter" style — consume leading digit) ──
        book_token = tokens[0]
        rest       = tokens[1:]
        if book_token.isdigit() and rest:
            # e.g. "1 pe 3 8" → book_token = "1pe", rest = ["3", "8"]
            book_token = book_token + rest[0]
            rest       = rest[1:]

        book = self._resolve_book(book_token)
        if not book:
            mb.showerror(
                "Unknown Book",
                f'"{book_token}" is ambiguous or not recognised.\n'
                f'Try a longer prefix, e.g. "jos" for Joshua, "joh" for John.'
            )
            return

        # Title-case the canonical name for display / Selenium
        book_display = book.title()

        # ── 3. Parse chapter and optional verse from remaining tokens ──
        nums = [t for t in rest if t.isdigit()]
        if not nums:
            mb.showerror("Missing Chapter", f"Please include a chapter number.\nExample: {book_display} 3")
            return

        chapter = nums[0]
        verse   = nums[1] if len(nums) >= 2 else None

        ref = f"{book_display} {chapter}" + (f":{verse}" if verse else "")

        # ── 4. Update engine context ──
        try:
            engine.set_context(book_display, chapter, verse or "")
        except Exception:
            pass

        # ── 5. Force chapter browser to reload ──
        self._chapter_browser_loaded = ""

        # ── 6. Send via Selenium ──
        ctrl = getattr(engine, "_controller", None)
        if not ctrl or not ctrl.driver:
            mb.showerror("Not Connected", "VerseView is not connected.\nStart the engine first.")
            return
        if not ctrl.box or not ctrl.btn:
            mb.showerror("Not Connected",
                         "Could not find the VerseView input or PRESENT button.\n"
                         "Check your VerseView URL.")
            return
        try:
            with ctrl._send_lock:
                ctrl.driver.execute_script("arguments[0].value = arguments[1];", ctrl.box, ref)
                ctrl.driver.execute_script("arguments[0].click();", ctrl.btn)
                ctrl.note_presented_verse()
            self._append_log(f"✏️ Manual verse sent: {ref}")
            self.manual_verse_entry.delete(0, "end")
            # Add to verse history so it appears in the history panel and session notes
            try:
                engine.add_to_verse_history(ref, source="MANUAL-ENTRY")
            except Exception:
                pass
        except Exception as e:
            mb.showerror("Send Error", f"Failed to send verse:\n{e}")

    def _update_chapter_browser_loop(self):
        """Poll engine context every 2s. When book+chapter changes, reload the panel."""
        try:
            book    = engine.current_book
            chapter = engine.current_chapter
            if book and chapter:
                key = f"{book} {chapter}"
                if key != self._chapter_browser_loaded:
                    self._chapter_browser_loaded = key
                    self.chapter_browser_frame.configure(
                        label_text=f"📖 {book} {chapter} Verses"
                    )
                    # Clear old buttons
                    for w in self.chapter_browser_frame.winfo_children():
                        w.destroy()
                    # Loading placeholder
                    ctk.CTkLabel(
                        self.chapter_browser_frame,
                        text="Loading...",
                        text_color=("gray50", "gray50"),
                        font=ctk.CTkFont(size=10),
                    ).pack(padx=4, pady=4)
                    # Fetch in background thread
                    def _load(b=book, c=chapter):
                        verses = engine.fetch_chapter_verses(b, c)
                        self.after(0, lambda: self._populate_chapter_browser(b, c, verses))
                    threading.Thread(target=_load, daemon=True).start()
        except Exception:
            pass
        finally:
            self.after(2000, self._update_chapter_browser_loop)

    def _populate_chapter_browser(self, book: str, chapter: str, verses: list):
        """Fill the chapter browser panel with one clickable ref per verse."""
        # Clear loading placeholder
        for w in self.chapter_browser_frame.winfo_children():
            w.destroy()
        if not verses:
            ctk.CTkLabel(
                self.chapter_browser_frame,
                text="No verses loaded.\nCheck translation.",
                text_color=("gray50", "gray50"),
                font=ctk.CTkFont(size=10),
            ).pack(padx=4, pady=4)
            return
        for v in verses:
            ref = f"{book} {chapter}:{v['num']}"
            btn = ctk.CTkButton(
                self.chapter_browser_frame,
                text=ref,
                anchor="w",
                fg_color="transparent",
                hover_color=("gray80", "gray25"),
                text_color=("gray10", "gray90"),
                font=ctk.CTkFont(size=10),
                height=22,
                command=lambda r=ref: self._send_chapter_verse(r),
            )
            btn.pack(fill="x", padx=2, pady=1)

    def _send_chapter_verse(self, ref: str):
        ctrl = getattr(engine, "_controller", None)
        if not ctrl or not ctrl.driver or not ctrl.box or not ctrl.btn:
            mb.showerror("Not Connected", "VerseView is not connected.")
            return
        try:
            ctrl.driver.execute_script("arguments[0].value = arguments[1];", ctrl.box, ref)
            ctrl.driver.execute_script("arguments[0].click();", ctrl.btn)
            self._append_log(f"📖 Chapter browser sent: {ref}")
            # Update engine context so the rest of detection stays in sync
            parts = ref.split()
            if len(parts) >= 2 and ":" in parts[-1]:
                book_ctx    = " ".join(parts[:-1])
                chap_ctx, v = parts[-1].split(":")
                try:
                    engine.set_context(book_ctx, chap_ctx, v)
                except Exception:
                    pass
            # Add to verse history so it appears in the history panel and session notes
            try:
                engine.add_to_verse_history(ref, source="CHAPTER-BROWSER")
            except Exception:
                pass
        except Exception as e:
            mb.showerror("Send Error", f"Failed to send verse:\n{e}")

    def _open_verse_popup(self, ref: str):
        """Open a large popup showing the verse text for a history entry."""
        win = ctk.CTkToplevel(self)
        win.title(ref)
        win.geometry("520x340")
        win.resizable(True, True)
        win.attributes("-topmost", True)
        self.after(150, lambda: win.attributes("-topmost", False))

        textbox = ctk.CTkTextbox(win, font=("Segoe UI", 18), wrap="word")
        textbox.pack(fill="both", expand=True, padx=14, pady=(14, 6))
        textbox.insert("1.0", f"📖  {ref}\n\n(Loading verse text...)")
        textbox.configure(state="disabled")

        def _load_verse():
            text = engine.fetch_verse_text(ref)
            def _update():
                textbox.configure(state="normal")
                textbox.delete("1.0", "end")
                if text:
                    textbox.insert("1.0", f"📖  {ref}\n\n{text}")
                else:
                    textbox.insert("1.0", f"📖  {ref}\n\n(Verse text unavailable — check Bible translation setting)")
                textbox.configure(state="disabled")
            self.after(0, _update)

        threading.Thread(target=_load_verse, daemon=True).start()

        def _resend():
            ctrl = getattr(engine, "_controller", None)
            if ctrl:
                engine.deliver_verse(ref, ctrl, bypass_cooldown=True)
                self._append_log(f"🔁 Re-sent from history: {ref}")
            else:
                self._append_log(f"⚠️ Engine not running — cannot re-send {ref}")

        ctk.CTkButton(
            win, text="🔁 Send Again",
            font=ctk.CTkFont(size=13, weight="bold"),
            fg_color="#2a7a2a", hover_color="#1f5c1f",
            command=_resend
        ).pack(pady=(0, 12))

    # ══════════════════════════════════════════════════════════════════════════
    #  CONTEXTUAL VERSE WATCHER — Suggestions panel (Part 2)
    # ══════════════════════════════════════════════════════════════════════════
    #
    #  Data flow:  engine watcher thread → engine._handle_watcher_suggestion →
    #  WATCHER_SUGGESTION_CALLBACK (== self._on_watcher_suggestion, still on the
    #  ENGINE thread) → self.after(0, …) hop onto the Tk main thread →
    #  self._render_suggestion (the ONLY method that touches widgets).
    #
    #  Nothing here blocks: _on_watcher_suggestion only extracts primitives and
    #  schedules; all widget work runs in short after() callbacks on the GUI
    #  thread, exactly like _on_bridge_ready / _bot_log elsewhere in this file.

    # Panel tunables (Part 3 will lift these into settings alongside the watcher's).
    _SUGG_MAX_ROWS   = 6      # hard cap so a long service can't grow the panel
    _SUGG_EXPIRE_SEC = 90     # auto-remove a row this many seconds after it appears

    def _build_suggestions_panel(self, parent):
        """Build the RESIZABLE Suggestions panel (parent = the vertical-split
        container `mid`, row 2). Its scroll area fills the cell so the drag
        divider above can grow/shrink it; the header + status stay pinned so the
        panel is still legible when collapsed small.

        Deliberately self-contained: it creates its own frames and never touches
        the transcript panes (log_box / _sec_log_box) or their container.
        """
        self._suggestion_rows = []          # list of dicts: {frame, ref, status, ts}

        container = ctk.CTkFrame(parent, fg_color="transparent")
        container.grid(row=2, column=0, sticky="nsew", pady=(0, 0))
        container.grid_columnconfigure(0, weight=1)
        container.grid_rowconfigure(2, weight=1)   # scroll area (row 2) takes the extra space

        header = ctk.CTkFrame(container, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew")
        header.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            header, text="💡 Verse Suggestions  ·  AI Watcher",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=("gray35", "gray65"), anchor="w",
        ).grid(row=0, column=0, sticky="w")
        self.btn_clear_suggestions = ctk.CTkButton(
            header, text="Clear", height=20, width=50,
            fg_color="transparent", border_width=1,
            text_color=("gray40", "gray60"),
            font=ctk.CTkFont(size=11),
            command=self._clear_suggestions,
        )
        self.btn_clear_suggestions.grid(row=0, column=1, sticky="e")

        # Live status line — a heartbeat so you can SEE whether the watcher is
        # actually running/reading, instead of guessing from an empty list.
        self._watcher_status_lbl = ctk.CTkLabel(
            container, text="⚪ Watcher: checking…", anchor="w",
            font=ctk.CTkFont(size=10), text_color=("gray45", "gray55"),
        )
        self._watcher_status_lbl.grid(row=1, column=0, sticky="ew", pady=(2, 0))

        # height is a small MINIMUM request; the grid weight above lets the drag
        # divider expand it up or collapse it down (sticky nsew fills the cell).
        self.suggestions_frame = ctk.CTkScrollableFrame(
            container, height=60,
            fg_color=("gray86", "gray17"), corner_radius=8,
            scrollbar_button_color=("gray70", "gray30"),
            scrollbar_button_hover_color=("gray60", "gray40"),
        )
        self.suggestions_frame.grid(row=2, column=0, sticky="nsew", pady=(3, 0))
        self.suggestions_frame.grid_columnconfigure(0, weight=1)

        # NOTE: everything inside suggestions_frame uses pack() (rows are added /
        # removed dynamically) — the placeholder must too, never grid(), or Tk
        # would deadlock on mixed geometry managers in one container.
        self._sugg_placeholder = ctk.CTkLabel(
            self.suggestions_frame,
            text="No suggestions yet — the AI watcher will surface likely "
                 "references here while a session is running.",
            text_color=("gray50", "gray50"),
            font=ctk.CTkFont(size=10), wraplength=360, justify="left", anchor="w",
        )
        self._sugg_placeholder.pack(padx=6, pady=6, anchor="w", fill="x")

        # Periodic expiry sweep (also handles the cooldown-window requirement).
        self.after(5000, self._expire_suggestions_loop)
        # Live watcher heartbeat — refresh the status line every 2s.
        self.after(2000, self._refresh_watcher_status)

    def _refresh_watcher_status(self):
        """Poll the engine for watcher activity and update the status line so the
        operator can see it's alive (or why it's silent). Runs on the Tk thread;
        cheap dict read, reschedules every 2s."""
        try:
            st = engine.get_watcher_status()
            if not st.get("active"):
                # Not built this session → the toggle is off.
                text  = "⚪ Watcher OFF — enable it in Advanced Settings"
                color = ("gray45", "gray55")
            elif not st.get("has_clients"):
                _p = (st.get("provider", "") or "").lower()
                if _p == "local":
                    text = ("🟠 Watcher ON with Local LLM, but no local client — "
                            "enable \"Use Local LLM\" and check the endpoint in "
                            "Advanced Settings")
                else:
                    prov = (st.get("provider", "") or "provider").title()
                    text = f"🟠 Watcher ON, but no {prov} API key — add one in Advanced Settings"
                color = ("#a06a20", "#d0a050")
            else:
                cycles  = st.get("cycles", 0)
                last_ts = st.get("last_cycle_ts", 0) or 0
                if last_ts:
                    last = datetime.datetime.fromtimestamp(last_ts).strftime("%H:%M:%S")
                    laststat = st.get("last_status", "")
                    text = f"🟢 Watching · {cycles} checks · last {last}"
                    if laststat:
                        text += f"  ({laststat})"
                else:
                    text = "🟢 Watching · warming up (waiting for enough speech)…"
                color = ("#2a7a2a", "#5fd05f")
            self._watcher_status_lbl.configure(text=text, text_color=color)
        except Exception:
            pass
        finally:
            if not getattr(self, "_closing", False):
                self.after(2000, self._refresh_watcher_status)

    # ── Engine-thread entry point (do NOT touch Tk widgets here) ───────────────
    def _on_watcher_suggestion(self, sug):
        """Called by the engine on ITS thread for every actionable suggestion.
        Extract primitives, then hop to the Tk thread. Never blocks the engine."""
        if getattr(self, "_closing", False):
            return
        try:
            ref        = getattr(sug, "suggested_reference", None)
            confidence = float(getattr(sug, "confidence", 0.0) or 0.0)
            status_val = getattr(getattr(sug, "status", None), "value", "") or ""
            stream     = getattr(sug, "stream", "")
            reasoning  = getattr(sug, "reasoning", "") or ""
        except Exception:
            return
        if not ref:
            return
        # Marshal onto the GUI thread — this is the only safe place to touch Tk.
        self.after(0, lambda: self._render_suggestion(
            ref, confidence, status_val, stream, reasoning))

    # ── GUI-thread rendering ───────────────────────────────────────────────────
    def _render_suggestion(self, ref, confidence, status_val, stream, reasoning):
        """Add or update one suggestion row. Runs on the Tk main thread only."""
        if getattr(self, "_closing", False):
            return
        if not hasattr(self, "suggestions_frame"):
            return
        try:
            is_auto = (status_val == "auto_suggest")
            now     = datetime.datetime.now().timestamp()

            # De-dupe within the panel: if this ref is already shown, refresh it
            # in place (bump confidence/status/timestamp) instead of stacking.
            for entry in self._suggestion_rows:
                if entry["ref"] == ref:
                    entry["ts"]     = now
                    entry["status"] = status_val
                    self._style_suggestion_row(entry, ref, confidence,
                                               status_val, stream, is_auto)
                    return

            self._hide_sugg_placeholder()

            row = ctk.CTkFrame(
                self.suggestions_frame,
                fg_color=("gray80", "gray22"), corner_radius=6,
            )
            row.grid_columnconfigure(0, weight=1)
            row.pack(fill="x", padx=2, pady=2)

            lbl = ctk.CTkLabel(row, anchor="w", justify="left",
                               font=ctk.CTkFont(size=11))
            lbl.grid(row=0, column=0, sticky="w", padx=(8, 4), pady=(4, 4))

            btn = ctk.CTkButton(
                row, width=118, height=24,
                font=ctk.CTkFont(size=11, weight="bold"),
                command=lambda r=ref: self._send_suggestion(r),
            )
            btn.grid(row=0, column=1, padx=(4, 6), pady=(4, 4))

            entry = {"frame": row, "label": lbl, "button": btn,
                     "ref": ref, "status": status_val, "ts": now}
            self._suggestion_rows.append(entry)
            self._style_suggestion_row(entry, ref, confidence,
                                       status_val, stream, is_auto)

            # Enforce the max-rows cap — evict the oldest rows.
            while len(self._suggestion_rows) > self._SUGG_MAX_ROWS:
                oldest = self._suggestion_rows.pop(0)
                self._destroy_sugg_row(oldest)
            if not self._suggestion_rows:
                self._show_sugg_placeholder()
        except Exception as e:
            # A render hiccup must never break the GUI loop.
            self._append_log(f"⚠️ Suggestion render error: {e}")

    def _style_suggestion_row(self, entry, ref, confidence, status_val, stream, is_auto):
        """Set the label text + button appearance for a row (create or refresh)."""
        pct       = int(round(max(0.0, min(1.0, confidence)) * 100))
        lang_tag  = f" · {stream}" if stream else ""
        if is_auto:
            badge = "✓ auto-sent"
            entry["label"].configure(
                text=f"{ref}    {pct}%   {badge}{lang_tag}",
                text_color=("#1f6f1f", "#5fd05f"),
            )
            entry["button"].configure(
                text="Re-send",
                fg_color="transparent", border_width=1,
                hover_color=("gray75", "gray30"),
                text_color=("gray25", "gray80"),
            )
        else:
            badge = "○ suggestion"
            entry["label"].configure(
                text=f"{ref}    {pct}%   {badge}{lang_tag}",
                text_color=("gray15", "gray90"),
            )
            entry["button"].configure(
                text="Send to VerseView",
                fg_color="#2a7a2a", hover_color="#1f5c1f",
                border_width=0, text_color="white",
            )

    def _send_suggestion(self, ref: str):
        """Operator clicked Send on a suggestion → present via the EXISTING
        present pathway used by manual/history sends (engine.deliver_verse with
        bypass_cooldown, the same call behind the history 'Send Again' button).
        No new presentation pathway is introduced."""
        ctrl = getattr(engine, "_controller", None)
        if not ctrl or not getattr(ctrl, "driver", None):
            mb.showerror("Not Connected",
                         "VerseView is not connected.\nStart the engine first.")
            return
        try:
            accepted = engine.deliver_verse(ref, ctrl, bypass_cooldown=True,
                                           confidence=1.0, source="WATCHER-MANUAL")
            if not accepted:
                self._append_log(f"💡 Suggestion pending or blocked: {ref} — see Verse Delivery Diagnostics")
                return
            self._append_log(f"💡 Suggestion command accepted: {ref}")
            # Keep engine context + history in sync, mirroring _send_chapter_verse.
            try:
                parts = ref.split()
                if len(parts) >= 2 and ":" in parts[-1]:
                    book_ctx     = " ".join(parts[:-1])
                    chap_ctx, v  = parts[-1].split(":")
                    engine.set_context(book_ctx, chap_ctx, v)
                elif len(parts) >= 2:
                    engine.set_context(" ".join(parts[:-1]), parts[-1], "")
            except Exception:
                pass
            try:
                engine.add_to_verse_history(ref, source="WATCHER-SUGGESTION")
            except Exception:
                pass
            # Remove the row now that it has been actioned.
            self._remove_suggestion_by_ref(ref)
        except Exception as e:
            mb.showerror("Send Error", f"Failed to send verse:\n{e}")

    # ── Row/panel housekeeping ─────────────────────────────────────────────────
    def _remove_suggestion_by_ref(self, ref: str):
        for entry in list(self._suggestion_rows):
            if entry["ref"] == ref:
                self._suggestion_rows.remove(entry)
                self._destroy_sugg_row(entry)
        if not self._suggestion_rows:
            self._show_sugg_placeholder()

    def _destroy_sugg_row(self, entry):
        try:
            entry["frame"].destroy()
        except Exception:
            pass

    def _expire_suggestions_loop(self):
        """Remove rows older than _SUGG_EXPIRE_SEC so the panel self-cleans during
        long services. Reschedules itself every 5s."""
        try:
            if hasattr(self, "_suggestion_rows"):
                now = datetime.datetime.now().timestamp()
                for entry in list(self._suggestion_rows):
                    if (now - entry["ts"]) > self._SUGG_EXPIRE_SEC:
                        self._suggestion_rows.remove(entry)
                        self._destroy_sugg_row(entry)
                if not self._suggestion_rows:
                    self._show_sugg_placeholder()
        except Exception:
            pass
        finally:
            if not getattr(self, "_closing", False):
                self.after(5000, self._expire_suggestions_loop)

    def _clear_suggestions(self):
        if not hasattr(self, "_suggestion_rows"):
            return
        for entry in list(self._suggestion_rows):
            self._destroy_sugg_row(entry)
        self._suggestion_rows = []
        self._show_sugg_placeholder()

    def _hide_sugg_placeholder(self):
        try:
            if getattr(self, "_sugg_placeholder", None) is not None:
                self._sugg_placeholder.pack_forget()
        except Exception:
            pass

    def _show_sugg_placeholder(self):
        try:
            if getattr(self, "_sugg_placeholder", None) is not None:
                self._sugg_placeholder.pack(padx=6, pady=6, anchor="w", fill="x")
        except Exception:
            pass

    # ── CRASH-RECOVERY AUTOSAVE ───────────────────────────────────────────────
    _AUTOSAVE_INTERVAL_MS = 15000   # persist a restorable snapshot every 15s

    def _build_session_snapshot(self, reason: str) -> dict:
        """Assemble the restorable session snapshot (engine state + settings +
        GUI log). Shared by the periodic autosave and the Emergency-Quit button
        so a crash-recovered session restores identically to an emergency-saved
        one. Fully defensive — any missing piece degrades to a safe default."""
        try:
            snapshot = engine.get_session_snapshot()
        except Exception:
            snapshot = {}
        try:
            snapshot["settings"] = self._collect_settings()
        except Exception:
            snapshot["settings"] = {}
        try:
            snapshot["gui_log"] = self.log_box.get("1.0", "end").strip()
        except Exception:
            snapshot["gui_log"] = ""
        snapshot["reason"]   = reason
        try:
            snapshot["saved_at"] = datetime.datetime.now().strftime("%b %d, %Y  %I:%M %p")
        except Exception:
            snapshot["saved_at"] = ""
        return snapshot

    def _autosave_session_loop(self):
        """Periodically write a restorable session snapshot so the previous
        session can be restored on next launch — whether the app was closed
        normally or ended abnormally (crash / freeze / force-close).

        Only writes when there is meaningful sermon data, so a fresh idle app
        never leaves a stale file. A clean close writes a final 'clean' snapshot
        in _finish_close; the restore prompt is offered on the next launch and
        clears the file once the user decides."""
        try:
            if not self._closing:
                transcript = (engine.full_sermon_transcript or "").strip()
                has_data = len(transcript) >= 50 or bool(engine.get_verse_history())
                if has_data:
                    _session.save_session(self._build_session_snapshot("autosave"))
        except Exception as ex:
            print(f"[VerseView] Session autosave error: {ex}")
        finally:
            # Reschedule unless the app is closing.
            if not self._closing:
                self.after(self._AUTOSAVE_INTERVAL_MS, self._autosave_session_loop)

    def _emergency_quit(self):
        """Force-quit: save session, kill STT immediately, skip summariser, exit.

        This is a hard pause of the whole system.  On next launch VerseView will
        detect the saved session and ask whether to restore it.
        """
        if not mb.askyesno(
            "Emergency Quit",
            "Force-quit VerseView?\n\n"
            "• The current session will be saved so you can restore it next launch.\n"
            "• The AI summariser will NOT run.\n"
            "• STT engines will be stopped immediately.\n\n"
            "Continue?",
        ):
            return

        # ── 1. Save session snapshot ─────────────────────────────────────────────
        try:
            cfg.save(self._collect_settings())
            _session.save_session(self._build_session_snapshot("emergency"))
            print(f"[VerseView] Emergency session saved → {_session.get_session_path()}")
        except Exception as e:
            print(f"[VerseView] Session save error: {e}")

        # ── 2. Pause Discord live log ────────────────────────────────────────────
        # pause() stops the flush loop but does NOT delete the Discord embed
        # message and does NOT upload the log file.  The live message stays
        # visible in Discord with a ⏸️ notice; it will be resumed on next launch.
        try:
            engine._discord_live_log.pause()
        except Exception as e:
            print(f"[VerseView] Discord pause error: {e}")

        # ── 3. Force-stop STT engine (no clean drain, no summariser) ──────────
        try:
            engine.force_stop()
        except Exception as e:
            print(f"[VerseView] Force-stop error: {e}")

        # ── 4. Kill the Discord bot subprocess if running ─────────────────────
        try:
            if self._bot_process and self._bot_process.poll() is None:
                self._bot_process.kill()
        except Exception:
            pass

        # ── 5. Hard exit — bypass atexit/summariser ─────────────────────────────
        os._exit(0)


    # Language code → 2-letter tag for the compact history badge.
    _HISTORY_BADGE_LANGS = {
        "English": "EN", "Malayalam": "ML", "Hindi": "HI", "Multi-Language": "MU",
    }

    def _history_badge(self, stream_desc: str):
        """Turn a stored source description like
        'Secondary STT · AssemblyAI · English' into a compact badge
        (text, color) for the verse-history row, e.g. ('SEC·EN', '#a06a20').
        Returns ('', '') when there's no source (single-STT / manual sends),
        so no badge is drawn."""
        desc = (stream_desc or "").strip()
        if not desc:
            return "", ""
        low = desc.lower()
        if low.startswith("primary"):
            pos, color = "PRI", "#2a6f9e"      # blue — first / primary stream
        elif low.startswith("secondary"):
            pos, color = "SEC", "#a06a20"      # amber — second / secondary stream
        else:
            return "", ""
        # Append the language code (the most human-meaningful differentiator)
        # when the description carries it: "… · English" → "EN".
        parts = [p.strip() for p in desc.split("·")]
        lang  = self._HISTORY_BADGE_LANGS.get(parts[-1], "") if len(parts) >= 3 else ""
        return (f"{pos}·{lang}" if lang else pos), color

    def _update_history_loop(self):
        try:
            self._refresh_worship_button()
            hist = engine.get_verse_history()
            if len(hist) != self._last_history_len:
                if len(hist) == 0:
                    for w in self.history_scroll_frame.winfo_children():
                        w.destroy()
                    self._last_history_len = 0
                else:
                    new_items = hist[self._last_history_len:]
                    for item in new_items:
                        ref  = item["ref"]
                        lbl  = f"[{item['time']}] {ref}"
                        badge_text, badge_color = self._history_badge(item.get("stream", ""))

                        # Row wrapper so the verse button and its source badge sit
                        # side by side. When there's no source (single-STT or a
                        # manual send) the badge is omitted and the button fills
                        # the row exactly as before.
                        row = ctk.CTkFrame(self.history_scroll_frame, fg_color="transparent")
                        row.pack(fill="x", padx=2, pady=1)
                        row.grid_columnconfigure(0, weight=1)

                        btn  = ctk.CTkButton(
                            row,
                            text=lbl,
                            anchor="w",
                            fg_color="transparent",
                            hover_color=("gray80", "gray25"),
                            text_color=("gray20", "gray85"),
                            font=ctk.CTkFont(size=10),
                            height=22,
                            command=lambda r=ref: self._open_verse_popup(r),
                        )
                        btn.grid(row=0, column=0, sticky="ew")

                        if badge_text:
                            badge = ctk.CTkLabel(
                                row, text=badge_text,
                                font=ctk.CTkFont(size=9, weight="bold"),
                                fg_color=badge_color, text_color="white",
                                corner_radius=6, width=44, height=16,
                            )
                            badge.grid(row=0, column=1, padx=(3, 0))
                    self._last_history_len = len(hist)
        except Exception:
            pass
        finally:
            self.after(1000, self._update_history_loop)

    # ── EMERGENCY SAVE (abrupt quit / signal / crash) ────────────────────────
    def _emergency_save(self):
        """
        Synchronous, AI-free save triggered on abrupt exit.
        Writes raw transcript + verse history + log dump to a timestamped file.
        Safe to call from atexit or a signal handler — no tkinter calls.
        """
        try:
            transcript = (engine.full_sermon_transcript or "").strip()
            if len(transcript) < 50:
                return  # Nothing worth saving

            # Crash safety net: persist a RESTORABLE session snapshot so an
            # abrupt exit (SIGTERM, OS shutdown, uncaught error) can still be
            # recovered on next launch. Skipped on a clean, intentional close,
            # which already wrote its own 'clean' snapshot in _finish_close — so
            # we don't overwrite that with an "autosave"/crash label.
            try:
                if not getattr(self, "_clean_exit", False):
                    _session.save_session(self._build_session_snapshot("autosave"))
                    print("[VerseView] Crash-recovery session snapshot written")
            except Exception as _se:
                print(f"[VerseView] Crash snapshot failed: {_se}")

            notes_folder = self._get_sermon_notes_dir()
            os.makedirs(notes_folder, exist_ok=True)

            date_str  = datetime.datetime.now().strftime("%B %d %Y %H-%M-%S")
            filename  = f"Emergency Save {date_str}.txt"
            filepath  = os.path.join(notes_folder, filename)

            history = engine.get_verse_history()
            verse_lines = "\n".join(
                f"  [{v.get('time', '')}] {v.get('ref', '')}" for v in history
            ) if history else "  (none)"

            # Pull raw text from log_box if still accessible
            try:
                log_text = self.log_box.get("1.0", "end").strip()
            except Exception:
                log_text = "(log unavailable)"

            output = (
                f"=== VerseView Emergency Save ===\n"
                f"Saved: {date_str}\n"
                f"\n--- Verses Detected ---\n{verse_lines}\n"
                f"\n--- Raw Transcript ---\n{transcript}\n"
                f"\n--- Session Log ---\n{log_text}\n"
            )

            with open(filepath, "w", encoding="utf-8") as f:
                f.write(output)
            print(f"[VerseView] Emergency save written: {filepath}")
        except Exception as e:
            print(f"[VerseView] Emergency save failed: {e}")


    def on_closing(self):
        cfg.save(self._collect_settings())
        if self._desktop_control:
            self._desktop_control.close()

        if self._running:
            # Engine is still live — stop it first, then finish closing once it settles
            engine._discord_live_log.set_close_message(
                "⚠️ App closed without Stop — auto-generated summary and log attached"
            )
            self._append_log("⚠️ App closed without Stop — stopping engine before closing...")
            self.lbl_status.configure(text="● Stopping...", text_color=COL_WARN)
            self.btn_stop.configure(state="disabled")
            self.btn_start.configure(state="disabled")
            self._closing = True   # flag so _on_stopped knows to finish the close
            engine.request_stop()
            # _on_stopped() will call _finish_close() once the engine thread ends
        else:
            self._finish_close()

    def _finish_close(self):
        """Called after the engine has fully stopped (or was already stopped)."""
        if self._mic_test_inventory.test_busy:
            self._mic_test_inventory.cancel_microphone_test()
        # Intentional, clean shutdown. Set _closing FIRST so the autosave loop
        # can't fire while the summary block below pumps the event loop via
        # self.update(); mark _clean_exit so the atexit safety net doesn't
        # overwrite the snapshot we save right here.
        self._closing    = True
        self._clean_exit = True

        # Keep the session available for restore even on a NORMAL close: save a
        # final "clean" snapshot (when there's meaningful data) rather than
        # clearing it, so next launch can still offer to restore the previous
        # session. Saved before the summary block so a slow/failed summary can't
        # lose it.
        try:
            transcript = (engine.full_sermon_transcript or "").strip()
            if len(transcript) >= 50 or engine.get_verse_history():
                _session.save_session(self._build_session_snapshot("clean"))
        except Exception:
            pass

        # Auto-save summary if needed
        if self.auto_save_var.get() and not self._notes_saved and not self._notes_generated and engine.full_sermon_transcript and len(engine.full_sermon_transcript.strip()) > 100:
            self.lbl_status.configure(text="● Auto-Saving Notes...", text_color=COL_WARN)
            self.update()
            try:
                self._append_log("⚠️ Auto-generating summary before close...")
                content = engine.generate_sermon_summary()

                default_title = "Unsaved_Sermon"
                first_line = content.split("\n")[0]
                if first_line.startswith("TITLE:"):
                    raw_title = first_line.replace("TITLE:", "").strip()
                    default_title = re.sub(r'[\\/*?:"<>|]', "", raw_title)

                date_str = datetime.date.today().strftime("%B %d %Y")
                filename = f"{default_title} {date_str}.txt"
                notes_folder = self._get_sermon_notes_dir()
                filepath = os.path.join(notes_folder, filename)
                with open(filepath, "w", encoding="utf-8") as f:
                    f.write(content)
                print(f"Emergency Auto-Save triggered: {filepath}")
            except Exception as e:
                print(f"Emergency Auto-Save Failed: {e}")

        # Tear down the Discord bot subprocess on app close. The bot is no longer
        # stopped when the engine stops (it outlives engine stop/start cycles), so
        # the window close is the one place that must clean it up.
        try:
            if self._bot_process and self._bot_process.poll() is None:
                self._bot_process.terminate()
        except Exception:
            pass

        self.destroy()


def _run_bot_mode() -> int:
    """Frozen "bot mode" entry.

    In a PyInstaller build there is no separate Python interpreter to launch the
    Discord bot with (sys.executable IS this bundled app, and _MEIPASS/python is
    a dylib that can't be exec'd). So _start_bot re-launches THIS bundled
    executable with VV_RUN_BOT=1; we detect that here and run vv_discord_bot
    inside this same interpreter — which has discord.py bundled — instead of
    building the GUI. Runs the bot's own async loop and returns its exit code.
    """
    try:
        import asyncio as _asyncio
        import vv_discord_bot as _bot
        _asyncio.run(_bot._run_forever())
        return 0
    except KeyboardInterrupt:
        return 0
    except Exception as _exc:
        print(f"[VerseView] Bot mode crashed: {_exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    # Bot mode dispatch MUST come first — before any GUI is created — so the
    # re-launched bundle runs the bot, not a second GUI window.
    if os.environ.get("VV_RUN_BOT") == "1":
        sys.exit(_run_bot_mode())

    app = VerseViewApp()
    app.protocol("WM_DELETE_WINDOW", app.on_closing)

    # ── Abrupt-exit safety net ────────────────────────────────────────────────
    # atexit fires on Cmd+Q, sys.exit(), and clean interpreter shutdown.
    # Signal handlers catch SIGTERM (kill) and SIGINT (Ctrl+C).
    atexit.register(app._emergency_save)

    def _signal_handler(sig, frame):
        app._emergency_save()
        raise SystemExit(0)

    try:
        signal.signal(signal.SIGTERM, _signal_handler)
        signal.signal(signal.SIGINT,  _signal_handler)
    except (OSError, ValueError):
        pass  # Can't set signals in non-main thread — skip silently

    app.mainloop()
