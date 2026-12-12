from __future__ import annotations

import importlib.util
import io
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]


def load_module():
    script_path = REPO_ROOT / "scripts" / "launch_biomodstack_ui.py"
    spec = importlib.util.spec_from_file_location("launch_biomodstack_ui", script_path)
    module = importlib.util.module_from_spec(spec)
    assert spec is not None and spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_explicit_surface_overrides_preferences() -> None:
    module = load_module()
    prefs = {"default_surface": "browser", "auto_open_hosted_web_on_start": False}

    assert module.resolve_surface_choice("panel", prefs) == "panel"
    assert module.resolve_surface_choice("desktop", prefs) == "desktop"
    assert module.resolve_surface_choice("tauri", prefs) == "desktop"
    assert module.resolve_surface_choice(None, {"default_surface": "tauri"}) == "desktop"
    assert module.resolve_surface_choice(None, prefs) == "browser"
    assert module.resolve_surface_choice("electron", prefs) == "browser"


def test_none_surface_does_not_open_browser_and_applies_host_selectors(monkeypatch) -> None:
    module = load_module()
    opened: list[str] = []
    order: list[str] = []
    monkeypatch.setattr(module, "apply_host_selectors", lambda: order.append("selectors"))
    monkeypatch.setattr(module, "start_all", lambda project_root=None, runtime_mode=None: order.append(f"start:{runtime_mode}"))
    monkeypatch.setattr(
        module,
        "runtime_descriptor",
        lambda project_root=None, runtime_mode=None: {
            "browser_url": "http://127.0.0.1:18080/bms/",
            "launch_preferences": {"default_surface": "browser", "auto_open_hosted_web_on_start": True},
        },
    )
    monkeypatch.setattr(module.webbrowser, "open_new_tab", lambda url: opened.append(url))

    module.launch_ui(runtime_mode="container", surface="none")

    assert order == ["selectors", "start:container"]
    assert opened == []


def test_panel_surface_launches_gtk_panel_without_starting_browser(monkeypatch) -> None:
    module = load_module()
    started: list[str] = []
    opened: list[str] = []
    panel_calls: list[tuple[str | None, bool]] = []
    monkeypatch.setattr(module, "apply_host_selectors", lambda: None)
    monkeypatch.setattr(module, "start_all", lambda project_root=None, runtime_mode=None: started.append(str(runtime_mode)))
    monkeypatch.setattr(
        module,
        "launch_panel_ui",
        lambda runtime_mode=None, *, compact=False: panel_calls.append((runtime_mode, compact)) or True,
    )
    monkeypatch.setattr(module.webbrowser, "open_new_tab", lambda url: opened.append(url))

    result = module.launch_ui(runtime_mode="dev", surface="panel", compact=True)

    assert result == {"surface": "panel", "runtime_mode": "dev"}
    assert panel_calls == [("dev", True)]
    assert started == []
    assert opened == []


def test_panel_surface_falls_back_to_browser_when_gtk_unavailable(monkeypatch) -> None:
    module = load_module()
    started: list[str] = []
    opened: list[str] = []
    monkeypatch.setattr(module, "apply_host_selectors", lambda: None)
    monkeypatch.setattr(module, "launch_panel_ui", lambda runtime_mode=None, *, compact=False: False)
    monkeypatch.setattr(module, "start_all", lambda project_root=None, runtime_mode=None: started.append(runtime_mode or "dev"))
    monkeypatch.setattr(
        module,
        "runtime_descriptor",
        lambda project_root=None, runtime_mode=None: {
            "browser_url": "http://127.0.0.1:18082/",
            "launch_preferences": {"default_surface": "panel", "auto_open_hosted_web_on_start": True},
        },
    )
    monkeypatch.setattr(module.webbrowser, "open_new_tab", lambda url: opened.append(url))

    module.launch_ui(runtime_mode="dev", surface="panel")

    assert started == ["dev"]
    assert opened == ["http://127.0.0.1:18082/"]


def test_main_panel_and_compact_flags(monkeypatch) -> None:
    module = load_module()
    seen: list[tuple[str | None, str | None, bool]] = []
    monkeypatch.setattr(
        module,
        "launch_ui",
        lambda runtime_mode=None, surface=None, *, compact=False: seen.append((runtime_mode, surface, compact)) or {},
    )

    assert module.main(["--panel", "--compact", "--runtime", "dev"]) == 0
    assert seen == [("dev", "panel", True)]


def test_main_reports_missing_dependency_as_error(monkeypatch) -> None:
    module = load_module()
    stderr = io.StringIO()
    monkeypatch.setattr(module.sys, "stderr", stderr)
    monkeypatch.setattr(
        module,
        "launch_ui",
        lambda runtime_mode=None, surface=None, *, compact=False: (_ for _ in ()).throw(FileNotFoundError("systemctl")),
    )

    assert module.main(["--runtime", "dev", "--surface", "none"]) == 1
    assert "ERROR: systemctl" in stderr.getvalue()


def test_main_omits_runtime_to_allow_environment_default(monkeypatch) -> None:
    module = load_module()
    seen: list[str | None] = []
    monkeypatch.setattr(
        module,
        "launch_ui",
        lambda runtime_mode=None, surface=None, *, compact=False: seen.append(runtime_mode) or {},
    )

    assert module.main(["--headless"]) == 0
    assert seen == [None]


def test_desktop_surface_starts_services_and_launches_tauri_without_browser(monkeypatch) -> None:
    module = load_module()
    order: list[str] = []
    opened: list[str] = []
    desktop_calls: list[tuple[Path, str | None, str | None]] = []

    monkeypatch.setattr(module, "apply_host_selectors", lambda: order.append("selectors"))
    monkeypatch.setattr(module, "start_all", lambda project_root=None, runtime_mode=None: order.append(f"start:{runtime_mode}"))
    monkeypatch.setattr(
        module,
        "runtime_descriptor",
        lambda project_root=None, runtime_mode=None: {
            "runtime_mode": runtime_mode or "dev",
            "browser_url": "http://127.0.0.1:18082/",
            "launch_preferences": {"default_surface": "browser", "auto_open_hosted_web_on_start": True},
        },
    )
    monkeypatch.setattr(
        module,
        "launch_desktop_app",
        lambda root, *, runtime_mode=None, url=None: desktop_calls.append((root, runtime_mode, url))
        or {"launched": True, "pid": 9001, "binary_path": "/fake/biomodstack-desktop", "runtime_mode": runtime_mode, "shell": "tauri-v2"},
    )
    monkeypatch.setattr(module.webbrowser, "open_new_tab", lambda url: opened.append(url))

    result = module.launch_ui(runtime_mode="dev", surface="tauri")

    assert order == ["selectors", "start:dev"]
    assert desktop_calls == [(module.REPO_ROOT, "dev", "http://127.0.0.1:18082/")]
    assert opened == []
    assert result["surface"] == "desktop"
    assert result["desktop_app"]["pid"] == 9001


def test_desktop_surface_falls_back_to_browser_only_when_not_explicitly_forced(monkeypatch) -> None:
    module = load_module()
    opened: list[str] = []

    monkeypatch.setattr(module, "apply_host_selectors", lambda: None)
    monkeypatch.setattr(
        module,
        "load_launch_preferences",
        lambda: {"default_surface": "desktop", "auto_open_hosted_web_on_start": True},
    )
    monkeypatch.setattr(module, "start_all", lambda project_root=None, runtime_mode=None: None)
    monkeypatch.setattr(
        module,
        "runtime_descriptor",
        lambda project_root=None, runtime_mode=None: {
            "runtime_mode": "dev",
            "browser_url": "http://127.0.0.1:18082/",
            "launch_preferences": {"default_surface": "desktop", "auto_open_hosted_web_on_start": True},
        },
    )
    monkeypatch.setattr(
        module,
        "launch_desktop_app",
        lambda *args, **kwargs: (_ for _ in ()).throw(FileNotFoundError("build with ./start_ui.sh desktop-build")),
    )
    monkeypatch.setattr(module.webbrowser, "open_new_tab", lambda url: opened.append(url))

    module.launch_ui(runtime_mode="dev", surface=None)
    assert opened == ["http://127.0.0.1:18082/"]


def test_main_explicit_desktop_flag_fails_with_build_hint_when_binary_missing(monkeypatch) -> None:
    module = load_module()
    opened: list[str] = []
    stderr = io.StringIO()
    monkeypatch.setattr(module.sys, "stderr", stderr)

    monkeypatch.setattr(module, "apply_host_selectors", lambda: None)
    monkeypatch.setattr(module, "start_all", lambda project_root=None, runtime_mode=None: None)
    monkeypatch.setattr(
        module,
        "runtime_descriptor",
        lambda project_root=None, runtime_mode=None: {
            "runtime_mode": "dev",
            "browser_url": "http://127.0.0.1:18082/",
            "launch_preferences": {"default_surface": "browser", "auto_open_hosted_web_on_start": True},
        },
    )
    monkeypatch.setattr(
        module,
        "launch_desktop_app",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            FileNotFoundError("BioModStack desktop app binary is not built yet. Build it with: ./start_ui.sh desktop-build")
        ),
    )
    monkeypatch.setattr(module.webbrowser, "open_new_tab", lambda url: opened.append(url))

    assert module.main(["--desktop", "--runtime", "dev"]) == 1
    assert "./start_ui.sh desktop-build" in stderr.getvalue()
    assert opened == []


def test_main_desktop_and_tauri_surface_flags(monkeypatch) -> None:
    module = load_module()
    seen: list[tuple[str | None, str | None, bool]] = []
    monkeypatch.setattr(
        module,
        "launch_ui",
        lambda runtime_mode=None, surface=None, *, compact=False: seen.append((runtime_mode, surface, compact)) or {},
    )

    assert module.main(["--desktop", "--runtime", "dev"]) == 0
    assert module.main(["--surface", "tauri", "--runtime", "container"]) == 0
    assert module.main(["--surface", "desktop"]) == 0
    assert seen == [
        ("dev", "desktop", False),
        ("container", "desktop", False),
        (None, "desktop", False),
    ]
