from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "assets"
LOADER = ASSETS / "field_visibility.js"
LOGCAT_JS = ASSETS / "devhub_logcat.js"
LOGCAT_CSS = ASSETS / "devhub_logcat.css"
DEVHUB_API = ROOT / "backend" / "vr_hotspotd" / "devtools" / "devhub_api.py"


def test_logcat_assets_load_after_the_workspace():
    loader = LOADER.read_text(encoding="utf-8")

    for asset in ("/assets/devhub_logcat.css", "/assets/devhub_logcat.js"):
        assert f"'{asset}'" in loader
    assert loader.index("'/assets/devhub_workspace.js'") < loader.index("'/assets/devhub_logcat.js'")


def test_logcat_assets_are_served_by_developer_hub_handler():
    source = DEVHUB_API.read_text(encoding="utf-8")

    assert '"/assets/devhub_logcat.css": "text/css; charset=utf-8"' in source
    assert '"/assets/devhub_logcat.js": "application/javascript; charset=utf-8"' in source
    assert LOGCAT_CSS.is_file()


def test_logcat_ui_contributes_to_diagnostics_view_without_editing_workspace():
    source = LOGCAT_JS.read_text(encoding="utf-8")

    assert '.devhub-workspace-panel[data-view="diagnostics"] .devhub-workspace-grid' in source
    assert "devhub:workspace-ready" in source
    assert "innerHTML" not in source
    assert "localStorage" not in source and "sessionStorage" not in source
    assert "window.confirm(" in source
    assert "new Blob(" in source
