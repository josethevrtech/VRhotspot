from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "assets"
LOADER = ASSETS / "field_visibility.js"
PERF_JS = ASSETS / "devhub_performance.js"
PERF_CSS = ASSETS / "devhub_performance.css"
DEVHUB_API = ROOT / "backend" / "vr_hotspotd" / "devtools" / "devhub_api.py"


def test_performance_assets_load_after_the_workspace():
    loader = LOADER.read_text(encoding="utf-8")

    for asset in ("/assets/devhub_performance.css", "/assets/devhub_performance.js"):
        assert f"'{asset}'" in loader
    assert loader.index("'/assets/devhub_workspace.js'") < loader.index("'/assets/devhub_performance.js'")


def test_performance_assets_are_served_by_developer_hub_handler():
    source = DEVHUB_API.read_text(encoding="utf-8")

    assert '"/assets/devhub_performance.css": "text/css; charset=utf-8"' in source
    assert '"/assets/devhub_performance.js": "application/javascript; charset=utf-8"' in source
    assert PERF_CSS.is_file()


def test_performance_ui_is_bounded_indicative_and_client_side_exported():
    source = PERF_JS.read_text(encoding="utf-8")

    assert '.devhub-workspace-panel[data-view="diagnostics"] .devhub-workspace-grid' in source
    assert "MAX_RECORD_MINUTES = 10" in source
    assert "not an authoritative VRC" in source
    assert "'Unavailable'" in source
    assert "new Blob(" in source
    assert "innerHTML" not in source
