"""Native GTK4 + Libadwaita window for the lightweight BioModStack launcher."""
from __future__ import annotations

from pathlib import Path
from typing import Callable

from .controller import LauncherController
from .desktop_entries import APP_ID
from .state import LauncherSnapshot, LogEntry, filter_log_lines

TAB_SPECS: tuple[tuple[str, str, str], ...] = (
    ("overview", "Overview", "view-grid-symbolic"),
    ("logs", "Logs", "utilities-terminal-symbolic"),
    ("maintenance", "Maintenance", "emblem-system-symbolic"),
)

FULL_DEFAULT_SIZE = (580, 760)
COMPACT_DEFAULT_SIZE = (420, 275)

DEFAULT_DESKTOP_TOOLTIP = "Launch native Tauri desktop app (build with ./start_ui.sh desktop-build if missing)"
STALE_DESKTOP_TOOLTIP = (
    "Desktop app source is newer than the built binary — rebuild recommended "
    "(Maintenance → Rebuild or ./start_ui.sh desktop-build)"
)
MISSING_DESKTOP_TOOLTIP = (
    "Desktop app is not built yet — build via Maintenance → Rebuild or ./start_ui.sh desktop-build"
)


def format_desktop_app_ui(info: dict[str, object] | None) -> tuple[str, str, str]:
    """Return (maintenance_subtitle, button_label, button_tooltip) for desktop_app_info()."""
    if not isinstance(info, dict) or not info.get("available"):
        return ("Not built yet", "Desktop App", MISSING_DESKTOP_TOOLTIP)
    if info.get("stale"):
        return (
            "Rebuild recommended (source newer than binary)",
            "Desktop App •",
            STALE_DESKTOP_TOOLTIP,
        )
    return ("Ready", "Desktop App", DEFAULT_DESKTOP_TOOLTIP)

MIDNIGHT_CSS = """
window, .background { background-color: #0b1020; color: #eef4ff; }
headerbar { background-color: #101729; border-bottom: 1px solid #1d2a44; }
.bms-tabbar {
  background-color: #101729; border-bottom: 1px solid #293a59;
  padding: 4px 12px 6px 12px;
}
.bms-brand-title { font-weight: 700; font-size: 14px; color: #eef4ff; }
.bms-card {
  background-color: #151e33; border: 1px solid #293a59;
  border-radius: 12px; padding: 10px 12px;
}
.bms-companion-card {
  background-color: #151e33; border: 1px solid #293a59;
  border-radius: 10px; padding: 7px 10px;
}
.bms-companion-card:hover { background-color: #1b2742; border-color: #3a527a; }
.bms-core-list row { min-height: 44px; }
.bms-banner-err {
  background-color: rgba(255, 107, 120, 0.14); border: 1px solid rgba(255, 107, 120, 0.45);
  border-radius: 10px; padding: 9px 11px;
}
.bms-banner-warn {
  background-color: rgba(255, 184, 74, 0.14); border: 1px solid rgba(255, 184, 74, 0.45);
  border-radius: 10px; padding: 9px 11px;
}
.bms-pill { border-radius: 999px; padding: 2px 9px; font-weight: 700; font-size: 11px; }
.bms-pill-ok { background-color: rgba(84, 216, 162, 0.16); color: #54d8a2; }
.bms-pill-warn { background-color: rgba(255, 184, 74, 0.18); color: #ffb84a; }
.bms-pill-err { background-color: rgba(255, 107, 120, 0.18); color: #ff6b78; }
.bms-pill-off { background-color: rgba(147, 159, 182, 0.16); color: #a6b3ca; }
.bms-dot-ok { color: #54d8a2; font-size: 11px; }
.bms-dot-warn { color: #ffb84a; font-size: 11px; }
.bms-dot-err { color: #ff6b78; font-size: 11px; }
.bms-dot-off { color: #7c8aa5; font-size: 11px; }
.bms-mono { font-family: monospace; font-size: 11px; color: #a6b3ca; }
.bms-logview { background-color: #060913; color: #c8d6f0; font-family: monospace; font-size: 11px; }
.bms-footer {
  background-color: #0d1426; border-top: 1px solid #293a59;
  padding: 6px 12px; font-family: monospace; font-size: 10px; color: #7c8aa5;
}
"""


def gtk_available() -> bool:
    try:
        import gi

        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        from gi.repository import Adw, Gtk  # noqa: F401

        return True
    except Exception:
        return False


def launch_panel(
    project_root: Path,
    *,
    runtime_mode: str | None = None,
    compact: bool = False,
) -> int:
    import gi

    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Adw, Gdk, Gio, GLib, Gtk

    class BioModStackLauncherApp(Adw.Application):
        def __init__(self) -> None:
            super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.FLAGS_NONE)
            self.controller = LauncherController(project_root)
            prefs = self.controller.load_prefs()
            self.lane = runtime_mode if runtime_mode in {"dev", "container"} else str(prefs.get("default_lane") or "dev")
            self.compact = compact
            self.snapshot: LauncherSnapshot | None = None
            self.log_entries: list[LogEntry] = []
            self.log_filter = "all"
            self.raw_log_text = ""
            self.busy = False
            self.window: Adw.ApplicationWindow | None = None
            self._poll_source_id: int | None = None
            self._log_source_id: int | None = None
            self._syncing_switches = False

        def do_shutdown(self) -> None:
            if self._poll_source_id:
                GLib.source_remove(self._poll_source_id)
                self._poll_source_id = None
            if self._log_source_id:
                GLib.source_remove(self._log_source_id)
                self._log_source_id = None
            self.controller.shutdown()
            Adw.Application.do_shutdown(self)

        def do_activate(self) -> None:
            if self.window is not None:
                self.window.present()
                return
            self._load_css()
            self._build_window()
            self._schedule_refresh()
            self._refresh_maintenance()
            self._poll_source_id = GLib.timeout_add_seconds(8, self._on_poll_tick)
            self._log_source_id = GLib.timeout_add_seconds(2, self._on_log_tick)
            self.window.present()

        def _load_css(self) -> None:
            Adw.StyleManager.get_default().set_color_scheme(Adw.ColorScheme.FORCE_DARK)
            provider = Gtk.CssProvider()
            provider.load_from_data(MIDNIGHT_CSS.encode("utf-8"))
            display = Gdk.Display.get_default()
            if display is not None:
                Gtk.StyleContext.add_provider_for_display(display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

        def _build_window(self) -> None:
            Gtk.Window.set_default_icon_name(APP_ID)
            self.window = Adw.ApplicationWindow(application=self)
            self.window.set_title("BioModStack")
            self.window.set_icon_name(APP_ID)
            w, h = COMPACT_DEFAULT_SIZE if self.compact else FULL_DEFAULT_SIZE
            self.window.set_default_size(w, h)
            self.window.connect("notify::is-active", self._on_active_changed)

            root_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
            self.window.set_content(root_box)

            self.stack = Adw.ViewStack()
            header = Adw.HeaderBar()
            brand_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8, halign=Gtk.Align.CENTER)
            icon_path = project_root / "platform" / "assets" / "icons" / "biomodstack_256.png"
            if icon_path.is_file():
                brand_icon = Gtk.Image.new_from_file(str(icon_path))
                brand_icon.set_pixel_size(20)
                brand_box.append(brand_icon)
            brand_label = Gtk.Label(label="BioModStack")
            brand_label.add_css_class("bms-brand-title")
            brand_box.append(brand_label)
            header.set_title_widget(brand_box)

            btn_compact = Gtk.Button(label="Compact" if not self.compact else "Expand")
            btn_compact.connect("clicked", self._on_toggle_compact)
            header.pack_start(btn_compact)
            self.btn_compact = btn_compact

            btn_refresh = Gtk.Button(icon_name="view-refresh-symbolic", tooltip_text="Refresh status")
            btn_refresh.connect("clicked", lambda *_: (self._schedule_refresh(), self._refresh_maintenance()))
            header.pack_end(btn_refresh)
            root_box.append(header)

            self.switcher = Adw.ViewSwitcher(stack=self.stack, policy=Adw.ViewSwitcherPolicy.WIDE)
            self.switcher.set_halign(Gtk.Align.CENTER)
            self.tab_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, halign=Gtk.Align.FILL)
            self.tab_bar.add_css_class("bms-tabbar")
            self.switcher.set_hexpand(True)
            self.tab_bar.append(self.switcher)
            root_box.append(self.tab_bar)

            tab_builders = {
                "overview": self._build_overview_tab,
                "logs": self._build_logs_tab,
                "maintenance": self._build_maintenance_tab,
            }
            for tab_id, tab_title, tab_icon in TAB_SPECS:
                self.stack.add_titled_with_icon(tab_builders[tab_id](), tab_id, tab_title, tab_icon)
            self.stack.connect("notify::visible-child-name", self._on_tab_changed)
            root_box.append(self.stack)

            footer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            footer.add_css_class("bms-footer")
            self.footer_label = Gtk.Label(label="Loading runtime status…", xalign=0, hexpand=True)
            footer.append(self.footer_label)
            footer.append(Gtk.Label(label="GTK4/Adw · Wayland"))
            root_box.append(footer)
            self._apply_compact_mode()

        def _build_overview_tab(self) -> Gtk.Widget:
            scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, vexpand=True)
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, margin_top=12, margin_bottom=12, margin_start=12, margin_end=12)
            scroll.set_child(box)

            lane_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            lane_card.add_css_class("bms-card")
            lane_top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            lane_group = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
            lane_group.add_css_class("linked")
            self.btn_dev = Gtk.ToggleButton(label="Development", active=(self.lane == "dev"))
            self.btn_prod = Gtk.ToggleButton(label="Production", group=self.btn_dev, active=(self.lane == "container"))
            self.btn_dev.connect("toggled", self._on_lane_toggled)
            lane_group.append(self.btn_dev)
            lane_group.append(self.btn_prod)
            lane_top.append(lane_group)
            lane_top.append(Gtk.Box(hexpand=True))
            self.overall_pill = Gtk.Label(label="Checking…")
            self.overall_pill.add_css_class("bms-pill")
            self.overall_pill.add_css_class("bms-pill-off")
            lane_top.append(self.overall_pill)
            lane_card.append(lane_top)

            meta_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            self.endpoint_label = Gtk.Label(label="Resolving endpoints…", xalign=0, hexpand=True)
            self.endpoint_label.add_css_class("bms-mono")
            self.tailnet_label = Gtk.Label(label="Tailnet → Local")
            self.tailnet_label.add_css_class("bms-pill")
            self.tailnet_label.add_css_class("bms-pill-off")
            meta_row.append(self.endpoint_label)
            meta_row.append(self.tailnet_label)
            lane_card.append(meta_row)

            actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6, homogeneous=False)
            self.btn_open = Gtk.Button(label="Open Web UI", hexpand=True)
            self.btn_open.add_css_class("suggested-action")
            self.btn_open.connect("clicked", lambda *_: self._run_open_ui())
            self.btn_open_desktop = Gtk.Button(label="Desktop App")
            self.btn_open_desktop.set_tooltip_text(DEFAULT_DESKTOP_TOOLTIP)
            self.btn_open_desktop.connect("clicked", lambda *_: self._run_open_desktop())
            self.btn_start = Gtk.Button(label="Start")
            self.btn_start.connect("clicked", lambda *_: self._run_lifecycle("start"))
            self.btn_restart = Gtk.Button(label="Restart")
            self.btn_restart.connect("clicked", lambda *_: self._run_lifecycle("restart"))
            self.btn_stop = Gtk.Button(label="Stop")
            self.btn_stop.add_css_class("destructive-action")
            self.btn_stop.connect("clicked", lambda *_: self._run_lifecycle("stop"))
            for btn in (self.btn_open, self.btn_open_desktop, self.btn_start, self.btn_restart, self.btn_stop):
                actions.append(btn)
            lane_card.append(actions)
            box.append(lane_card)

            self.banner_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, visible=False)
            banner_head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            self.banner_title = Gtk.Label(xalign=0, hexpand=True)
            self.banner_btn = Gtk.Button(label="Inspect Log")
            self.banner_btn.connect("clicked", self._on_banner_action)
            banner_head.append(self.banner_title)
            banner_head.append(self.banner_btn)
            self.banner_body = Gtk.Label(xalign=0, wrap=True)
            self.banner_code = Gtk.Label(xalign=0, wrap=True, selectable=True)
            self.banner_code.add_css_class("bms-mono")
            for w in (banner_head, self.banner_body, self.banner_code):
                self.banner_box.append(w)
            box.append(self.banner_box)

            self.details_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
            core_head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            core_head.append(Gtk.Label(label="CORE RUNTIME SERVICES", xalign=0, hexpand=True, css_classes=["bms-mono"]))
            btn_restart_api = Gtk.Button(label="Restart API")
            btn_restart_api.connect("clicked", lambda *_: self._run_lifecycle("restart-api"))
            core_head.append(btn_restart_api)
            self.details_box.append(core_head)

            self.core_list = Gtk.ListBox(
                selection_mode=Gtk.SelectionMode.NONE,
                css_classes=["boxed-list", "bms-core-list"],
            )
            self.details_box.append(self.core_list)

            self.details_box.append(Gtk.Label(label="COMPANION SERVICES (OPTIONAL)", xalign=0, css_classes=["bms-mono"]))
            self.companion_grid = Gtk.Grid(column_spacing=8, row_spacing=8, column_homogeneous=True)
            self.details_box.append(self.companion_grid)

            quick = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            quick.add_css_class("bms-card")
            btn_results = Gtk.Button(label="Results")
            btn_results.connect("clicked", lambda *_: self.snapshot and self.controller.open_path(self.snapshot.results_dir))
            btn_stats = Gtk.Button(label="Stats UI")
            btn_stats.connect("clicked", lambda *_: self.snapshot and self.controller.open_url(self.snapshot.stats_url))
            btn_data = Gtk.Button(label="Data Dir")
            btn_data.connect("clicked", lambda *_: self.snapshot and self.controller.open_path(self.snapshot.data_root))
            for btn in (btn_results, btn_stats, btn_data):
                quick.append(btn)
            quick.append(Gtk.Box(hexpand=True))
            quick.append(Gtk.Label(label="Dev auto-deploy"))
            self.dev_sync_switch = Gtk.Switch(valign=Gtk.Align.CENTER)
            self.dev_sync_switch.connect("state-set", self._on_dev_sync_toggled)
            quick.append(self.dev_sync_switch)
            self.details_box.append(quick)

            box.append(self.details_box)
            return scroll

        def _build_logs_tab(self) -> Gtk.Widget:
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin_top=12, margin_bottom=12, margin_start=12, margin_end=12, vexpand=True)
            top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            self.log_dropdown = Gtk.DropDown.new_from_strings(["Loading logs…"])
            self.log_dropdown.set_hexpand(True)
            self.log_dropdown.connect("notify::selected", lambda *_: self._refresh_log_tail())
            top.append(self.log_dropdown)
            filter_group = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
            filter_group.add_css_class("linked")
            first_btn: Gtk.ToggleButton | None = None
            for code, title in (("all", "ALL"), ("warn", "WARN"), ("err", "ERR")):
                btn = Gtk.ToggleButton(label=title, active=(code == "all"))
                if first_btn is None:
                    first_btn = btn
                else:
                    btn.set_group(first_btn)
                btn.connect("toggled", self._on_log_filter_toggled, code)
                filter_group.append(btn)
            top.append(filter_group)
            box.append(top)

            scroller = Gtk.ScrolledWindow(vexpand=True)
            self.log_view = Gtk.TextView(
                editable=False,
                monospace=True,
                wrap_mode=Gtk.WrapMode.WORD_CHAR,
                left_margin=10,
                right_margin=10,
                top_margin=8,
                bottom_margin=8,
            )
            self.log_view.add_css_class("bms-logview")
            scroller.set_child(self.log_view)
            box.append(scroller)

            bottom = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            self.follow_switch = Gtk.Switch(active=True, valign=Gtk.Align.CENTER)
            bottom.append(self.follow_switch)
            bottom.append(Gtk.Label(label="Auto-follow (2s)", xalign=0, hexpand=True))
            btn_copy = Gtk.Button(label="Copy Tail")
            btn_copy.connect("clicked", self._on_copy_log)
            btn_full = Gtk.Button(label="Open Full Log")
            btn_full.connect("clicked", self._on_open_full_log)
            bottom.append(btn_copy)
            bottom.append(btn_full)
            box.append(bottom)
            return box

        def _build_maintenance_tab(self) -> Gtk.Widget:
            scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, vexpand=True)
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_top=12, margin_bottom=12, margin_start=12, margin_end=12)
            scroll.set_child(box)

            grp_backup = Adw.PreferencesGroup(title=GLib.markup_escape_text("Backups (scripts/bms_backup.py)"))
            row_backup = Adw.ActionRow(title="Database & State Snapshot", subtitle="Verified backup via bms_backup.py", use_markup=False)
            b_now = Gtk.Button(label="Backup Now", valign=Gtk.Align.CENTER)
            b_now.connect("clicked", lambda *_: self._run_backup("backup"))
            b_ver = Gtk.Button(label="Verify", valign=Gtk.Align.CENTER)
            b_ver.connect("clicked", lambda *_: self._run_backup("verify"))
            row_backup.add_suffix(b_now)
            row_backup.add_suffix(b_ver)
            grp_backup.add(row_backup)
            box.append(grp_backup)

            grp_tools = Adw.PreferencesGroup(title=GLib.markup_escape_text("Tools & Containers (biomodstack_tools.py)"))
            self.tools_row = Adw.ActionRow(title="Scientific Tool Recipes", subtitle="Checking tools-v1/…", use_markup=False)
            b_tools_ui = Gtk.Button(label="Open /tools", valign=Gtk.Align.CENTER)
            b_tools_ui.connect("clicked", lambda *_: self._open_subpath("tools"))
            b_tools_cli = Gtk.Button(label="CLI", valign=Gtk.Align.CENTER)
            b_tools_cli.connect("clicked", lambda *_: self._run_async(self.controller.open_tools_terminal, "Tools CLI"))
            self.tools_row.add_suffix(b_tools_ui)
            self.tools_row.add_suffix(b_tools_cli)
            grp_tools.add(self.tools_row)
            box.append(grp_tools)

            grp_desktop = Adw.PreferencesGroup(title=GLib.markup_escape_text("Desktop App (./start_ui.sh desktop-build)"))
            self.desktop_app_row = Adw.ActionRow(
                title="Desktop App (Tauri v2)",
                subtitle="Checking desktop binary…",
                use_markup=False,
            )
            b_rebuild_desktop = Gtk.Button(label="Rebuild", valign=Gtk.Align.CENTER)
            b_rebuild_desktop.set_tooltip_text("Run ./start_ui.sh desktop-build")
            b_rebuild_desktop.connect("clicked", lambda *_: self._run_rebuild_desktop())
            self.btn_rebuild_desktop = b_rebuild_desktop
            self.desktop_app_row.add_suffix(b_rebuild_desktop)
            grp_desktop.add(self.desktop_app_row)
            box.append(grp_desktop)

            grp_start = Adw.PreferencesGroup(title=GLib.markup_escape_text("Startup & Desktop Shortcuts"))
            self.autostart_row = Adw.SwitchRow(title="Start Development stack at login", subtitle="biomodstack-dev.target", use_markup=False)
            self.autostart_row.connect("notify::active", self._on_autostart_toggled)
            grp_start.add(self.autostart_row)

            self.notify_row = Adw.SwitchRow(
                title="Desktop notifications",
                subtitle="Notify on start, stop, or backup completion",
                active=bool(self.controller.load_prefs().get("notifications", True)),
                use_markup=False,
            )
            self.notify_row.connect("notify::active", self._on_notify_toggled)
            grp_start.add(self.notify_row)

            self.shortcuts_row = Adw.ActionRow(title="Desktop & App Menu shortcuts", subtitle="Checking shortcuts…", use_markup=False)
            b_repair = Gtk.Button(label="Repair Shortcuts", valign=Gtk.Align.CENTER)
            b_repair.connect("clicked", lambda *_: self._run_async(self.controller.repair_shortcuts, "Repair Shortcuts", refresh_maint=True))
            self.shortcuts_row.add_suffix(b_repair)
            grp_start.add(self.shortcuts_row)
            box.append(grp_start)

            grp_env = Adw.PreferencesGroup(title=GLib.markup_escape_text("Resolved Environment (Read-Only)"))
            self.env_row = Adw.ActionRow(title="Checkout & Data Root", subtitle=str(project_root), use_markup=False)
            b_web_cfg = Gtk.Button(label="Web Settings", valign=Gtk.Align.CENTER)
            b_web_cfg.connect("clicked", lambda *_: self._open_subpath("settings"))
            self.env_row.add_suffix(b_web_cfg)
            grp_env.add(self.env_row)
            box.append(grp_env)
            return scroll

        def _apply_compact_mode(self) -> None:
            self.details_box.set_visible(not self.compact)
            self.tab_bar.set_visible(not self.compact)
            self.btn_compact.set_label("Expand" if self.compact else "Compact")
            if self.compact:
                self.stack.set_visible_child_name("overview")
            if self.window is not None:
                w, h = COMPACT_DEFAULT_SIZE if self.compact else FULL_DEFAULT_SIZE
                self.window.set_default_size(w, h)

        def _on_toggle_compact(self, *_) -> None:
            self.compact = not self.compact
            self._apply_compact_mode()

        def _on_active_changed(self, *_) -> None:
            if self.window and self.window.is_active():
                self._schedule_refresh()

        def _on_poll_tick(self) -> bool:
            if self.window and self.window.is_active() and not self.busy:
                self._schedule_refresh()
            return True

        def _on_log_tick(self) -> bool:
            if (
                self.window
                and self.window.is_active()
                and self.stack.get_visible_child_name() == "logs"
                and self.follow_switch.get_active()
            ):
                self._refresh_log_tail()
            return True

        def _on_tab_changed(self, *_) -> None:
            name = self.stack.get_visible_child_name()
            if name == "logs":
                self._refresh_log_tail()
            elif name == "maintenance":
                self._refresh_maintenance()

        def _on_lane_toggled(self, btn: Gtk.ToggleButton) -> None:
            next_lane = "dev" if btn.get_active() else "container"
            if next_lane == self.lane:
                return
            self.lane = next_lane
            self.controller.save_prefs({"default_lane": self.lane})
            self._schedule_refresh()

        def _set_busy(self, busy: bool, status_text: str) -> None:
            self.busy = busy
            for btn in (
                self.btn_open,
                self.btn_open_desktop,
                self.btn_start,
                self.btn_restart,
                self.btn_stop,
                self.btn_rebuild_desktop,
            ):
                btn.set_sensitive(not busy)
            self.footer_label.set_text(status_text)

        def _schedule_refresh(self) -> None:
            target_lane = self.lane
            self.controller.submit(
                lambda: self.controller.fetch_status(target_lane),
                lambda snap, err: GLib.idle_add(self._apply_snapshot, snap, err),
            )

        def _apply_snapshot(self, snap: LauncherSnapshot | None, err: Exception | None) -> bool:
            if err is not None or snap is None:
                self.footer_label.set_text(f"Status error: {err}")
                return False
            self.snapshot = snap
            if snap.banner is not None and self.compact:
                self.compact = False
                self._apply_compact_mode()

            for cls in ("bms-pill-ok", "bms-pill-warn", "bms-pill-err", "bms-pill-off"):
                self.overall_pill.remove_css_class(cls)
            self.overall_pill.add_css_class(f"bms-pill-{snap.overall_state}")
            self.overall_pill.set_text(snap.overall_label)
            self.endpoint_label.set_text(snap.endpoint_summary)
            self.tailnet_label.set_text(snap.tailnet_label)
            self.env_row.set_subtitle(f"{snap.project_root} · {snap.data_root}")

            self._syncing_switches = True
            self.dev_sync_switch.set_active(snap.dev_auto_deploy_active)
            self._syncing_switches = False

            if snap.banner is not None:
                self.banner_box.set_visible(True)
                self.banner_box.remove_css_class("bms-banner-err")
                self.banner_box.remove_css_class("bms-banner-warn")
                self.banner_box.add_css_class(f"bms-banner-{snap.banner.kind}")
                self.banner_title.set_text(snap.banner.title)
                self.banner_body.set_text(snap.banner.body)
                self.banner_code.set_text(snap.banner.code)
                self.banner_btn.set_label(snap.banner.action_label)
            else:
                self.banner_box.set_visible(False)

            while (child := self.core_list.get_first_child()) is not None:
                self.core_list.remove(child)
            for svc in snap.core_services:
                row = Adw.ActionRow(title=svc.name, subtitle=svc.subtitle, use_markup=False)
                dot = Gtk.Label(label="●", css_classes=[f"bms-dot-{svc.state}"])
                row.add_prefix(dot)
                row.add_suffix(Gtk.Label(label=svc.port, css_classes=["bms-mono"]))
                if svc.log_id:
                    btn = Gtk.Button(label="Log", valign=Gtk.Align.CENTER)
                    btn.connect("clicked", lambda *_, lid=svc.log_id: self._jump_to_log(lid))
                    row.add_suffix(btn)
                self.core_list.append(row)

            while (child := self.companion_grid.get_first_child()) is not None:
                self.companion_grid.remove(child)
            for idx, comp in enumerate(snap.companions):
                card = Gtk.Button()
                card.add_css_class("bms-companion-card")
                inner = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
                inner.append(Gtk.Label(label="●", css_classes=[f"bms-dot-{comp.state}"]))
                labels = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1, hexpand=True)
                labels.append(Gtk.Label(label=comp.name, xalign=0))
                labels.append(Gtk.Label(label=comp.port, xalign=0, css_classes=["bms-mono"]))
                inner.append(labels)
                card.set_child(inner)
                if comp.log_id:
                    card.connect("clicked", lambda *_, lid=comp.log_id: self._jump_to_log(lid))
                elif comp.url:
                    card.connect("clicked", lambda *_, u=comp.url: self.controller.open_url(u))
                self.companion_grid.attach(card, idx % 2, idx // 2, 1, 1)

            if [e.id for e in self.log_entries] != [e.id for e in snap.logs]:
                self.log_entries = list(snap.logs)
                self.log_dropdown.set_model(Gtk.StringList.new([e.label for e in self.log_entries] or ["No logs"]))

            if not self.busy:
                self.footer_label.set_text(f"Lane: {snap.runtime_mode} · {snap.overall_label} (auto-pauses unfocused)")
            return False

        def _jump_to_log(self, log_id: str) -> None:
            for idx, entry in enumerate(self.log_entries):
                if entry.id == log_id:
                    self.log_dropdown.set_selected(idx)
                    break
            self.stack.set_visible_child_name("logs")
            self._refresh_log_tail()

        def _on_banner_action(self, *_) -> None:
            if self.snapshot and self.snapshot.banner and self.snapshot.banner.log_id:
                self._jump_to_log(self.snapshot.banner.log_id)

        def _selected_log(self) -> LogEntry | None:
            idx = self.log_dropdown.get_selected()
            if 0 <= idx < len(self.log_entries):
                return self.log_entries[idx]
            return None

        def _refresh_log_tail(self) -> None:
            entry = self._selected_log()
            if entry is None:
                return
            self.controller.submit(
                lambda: self.controller.read_log_tail(entry),
                lambda text, err: GLib.idle_add(self._render_log_text, text if err is None else str(err)),
            )

        def _render_log_text(self, text: str) -> bool:
            self.raw_log_text = text or ""
            filtered = filter_log_lines(self.raw_log_text, level=self.log_filter)
            buf = self.log_view.get_buffer()
            buf.set_text(filtered or "(no matching lines)")
            if self.follow_switch.get_active():
                end_iter = buf.get_end_iter()
                self.log_view.scroll_to_iter(end_iter, 0.0, False, 0.0, 1.0)
            return False

        def _on_log_filter_toggled(self, btn: Gtk.ToggleButton, code: str) -> None:
            if btn.get_active():
                self.log_filter = code
                self._render_log_text(self.raw_log_text)

        def _on_copy_log(self, *_) -> None:
            display = Gdk.Display.get_default()
            if display is not None:
                display.get_clipboard().set(filter_log_lines(self.raw_log_text, level=self.log_filter))
                self.footer_label.set_text("Copied log tail to clipboard")

        def _on_open_full_log(self, *_) -> None:
            entry = self._selected_log()
            if entry is not None:
                path = entry.fallback_path if entry.path.startswith("docker:") else entry.path
                if path:
                    self.controller.open_path(path)

        def _run_lifecycle(self, action: str) -> None:
            if self.busy:
                return
            lane = self.lane
            self._set_busy(True, f"Running {action} ({lane})…")
            self.controller.submit(
                lambda: self.controller.run_service_action(action, lane),
                lambda res, err: GLib.idle_add(self._finish_action, f"{action} ({lane})", res, err),
            )

        def _run_open_ui(self) -> None:
            if self.busy:
                return
            lane = self.lane
            snap = self.snapshot
            self._set_busy(True, f"Opening Web UI ({lane})…")
            self.controller.submit(
                lambda: self.controller.open_web_ui(lane, snap),
                lambda res, err: GLib.idle_add(self._finish_action, "Open Web UI", res, err),
            )

        def _run_open_desktop(self) -> None:
            if self.busy:
                return
            lane = self.lane
            snap = self.snapshot
            self._set_busy(True, f"Opening Desktop App ({lane})…")
            self.controller.submit(
                lambda: self.controller.open_desktop_app(lane, snap),
                lambda res, err: GLib.idle_add(self._finish_action, "Desktop App", res, err),
            )

        def _run_rebuild_desktop(self) -> None:
            if self.busy:
                return
            self._set_busy(True, "Rebuilding Desktop App…")
            self.controller.submit(
                self.controller.rebuild_desktop_app,
                lambda res, err: GLib.idle_add(self._finish_action, "Rebuild Desktop App", res, err, True),
            )

        def _run_backup(self, action: str) -> None:
            self._run_async(lambda: self.controller.run_backup(action), f"Backup {action}")

        def _run_async(self, fn: Callable[[], tuple[bool, str]], label: str, *, refresh_maint: bool = False) -> None:
            self.footer_label.set_text(f"{label}…")
            self.controller.submit(
                fn,
                lambda res, err: GLib.idle_add(self._finish_action, label, res, err, refresh_maint),
            )

        def _finish_action(
            self,
            label: str,
            res: tuple[bool, str] | None,
            err: Exception | None,
            refresh_maint: bool = False,
        ) -> bool:
            ok, msg = (False, str(err)) if err is not None or res is None else res
            self._set_busy(False, f"{label}: {msg}")
            self.controller.notify(label, msg)
            self._schedule_refresh()
            if refresh_maint:
                self._refresh_maintenance()
            return False

        def _on_dev_sync_toggled(self, switch: Gtk.Switch, state: bool) -> bool:
            if self._syncing_switches:
                return False
            self._run_async(
                lambda: self.controller.set_dev_auto_deploy(state),
                "Dev auto-deploy",
            )
            return False

        def _on_autostart_toggled(self, row: Adw.SwitchRow, *_) -> None:
            if self._syncing_switches:
                return
            state = row.get_active()
            self._run_async(
                lambda: self.controller.toggle_user_unit("biomodstack-dev.target", state),
                "Login autostart",
            )

        def _on_notify_toggled(self, row: Adw.SwitchRow, *_) -> None:
            self.controller.save_prefs({"notifications": bool(row.get_active())})

        def _open_subpath(self, suffix: str) -> None:
            base = (self.snapshot.browser_url if self.snapshot else "http://127.0.0.1:18082/").rstrip("/")
            self.controller.open_url(f"{base}/{suffix.lstrip('/')}")

        def _refresh_maintenance(self) -> None:
            def _load() -> tuple[str, bool, dict[str, object], dict[str, object]]:
                return (
                    self.controller.fetch_tools_summary(),
                    self.controller.is_user_unit_enabled("biomodstack-dev.target"),
                    self.controller.shortcuts_status(),
                    self.controller.desktop_app_info(),
                )

            def _apply(
                res: tuple[str, bool, dict[str, object], dict[str, object]] | None,
                err: Exception | None,
            ) -> bool:
                if err is not None or res is None:
                    return False
                tools_summary, autostart_on, sc, desktop_info = res
                self.tools_row.set_subtitle(tools_summary)
                self._syncing_switches = True
                self.autostart_row.set_active(autostart_on)
                self._syncing_switches = False
                entries = sc.get("entries") if isinstance(sc, dict) else []
                count = len(entries) if isinstance(entries, list) else 0
                self.shortcuts_row.set_subtitle(
                    f"{count} shortcut(s) synced" if sc.get("ok") else "Drift detected — click Repair Shortcuts"
                )
                desktop_subtitle, desktop_label, desktop_tooltip = format_desktop_app_ui(desktop_info)
                self.desktop_app_row.set_subtitle(desktop_subtitle)
                self.btn_open_desktop.set_label(desktop_label)
                self.btn_open_desktop.set_tooltip_text(desktop_tooltip)
                if isinstance(desktop_info, dict) and desktop_info.get("stale"):
                    self.btn_rebuild_desktop.add_css_class("suggested-action")
                else:
                    self.btn_rebuild_desktop.remove_css_class("suggested-action")
                return False

            self.controller.submit(_load, lambda res, err: GLib.idle_add(_apply, res, err))

    app = BioModStackLauncherApp()
    return int(app.run([]))
