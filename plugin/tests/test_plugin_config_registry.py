"""The plugin manifest's userConfig asks for the tracker settings whatever trackers are registered."""
import json
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1]


def test_manifest_asks_for_tracker_settings_any_registry():
    manifest = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text())
    fields = manifest["userConfig"]
    assert {"tracker", "tracker_access", "tracker_url", "tracker_email", "tracker_token", "project_key",
            "project_name", "browser_driver", "environments", "database_url"} <= set(fields)
    assert fields["tracker"]["options"][:2] == ["youtrack", "jira"]
    assert "azure" in fields["tracker"]["options"]
    assert fields["tracker_access"]["options"] == ["api", "mcp"]
    assert fields["browser_driver"]["options"] == ["mcp", "cli"]
    assert fields["tracker_token"]["sensitive"] and fields["database_url"]["sensitive"]
    assert all(f["title"] and f["description"] for f in fields.values())
