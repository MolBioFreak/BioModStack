from __future__ import annotations

import importlib.util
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


def test_main_reports_missing_dependency_as_error(monkeypatch, capsys) -> None:
    module = load_module()
    monkeypatch.setattr(
        module,
        "launch_ui",
        lambda runtime_mode=None, surface=None, *, compact=False: (_ for _ in ()).throw(FileNotFoundError("systemctl")),
    )

    assert module.main(["--runtime", "dev", "--surface", "none"]) == 1
    assert "ERROR: systemctl" in capsys.readouterr().err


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
