"""Tests verifying Blueprint sources, compiled UI XML, and widget ID references."""

from __future__ import annotations

import ast
import xml.etree.ElementTree as ET
from pathlib import Path

from rdp_launcher_ui_gtk import COMPILED_UI_DIR

UI_DIR = COMPILED_UI_DIR.parent
BLUEPRINTS_DIR = UI_DIR / "blueprints"


def _xml_ids(ui_file: Path) -> set[str]:
    root = ET.parse(ui_file).getroot()
    return {elem.attrib["id"] for elem in root.iter() if "id" in elem.attrib}


def test_every_blueprint_has_valid_compiled_ui():
    blp_files = sorted(BLUEPRINTS_DIR.glob("*.blp"))
    assert len(blp_files) == 5
    for blp in blp_files:
        ui = COMPILED_UI_DIR / f"{blp.stem}.ui"
        assert ui.is_file(), f"Missing compiled UI for {blp.name}"
        ET.parse(ui)


def test_template_child_and_builder_ids_match_compiled_ui():
    template_map = {
        "RdpLauncherWindow": ("window.py", "window.ui"),
        "AddAccountDialog": ("dialogs.py", "add_account_dialog.ui"),
        "PreferencesDialog": ("dialogs.py", "preferences_dialog.ui"),
        "ConnectionSettingsDialog": ("dialogs.py", "connection_settings_dialog.ui"),
    }

    for cls_name, (py_name, ui_name) in template_map.items():
        tree = ast.parse((UI_DIR / py_name).read_text(encoding="utf-8"))
        cls_node = next(
            n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == cls_name
        )
        children = {
            stmt.target.id
            for stmt in cls_node.body
            if isinstance(stmt, ast.AnnAssign)
            and isinstance(stmt.target, ast.Name)
            and isinstance(stmt.value, ast.Call)
            and getattr(stmt.value.func, "attr", None) == "Child"
        }
        assert children, f"Expected Gtk.Template.Child() fields on {cls_name}"
        missing = children - _xml_ids(COMPILED_UI_DIR / ui_name)
        assert not missing, f"{cls_name} references missing IDs in {ui_name}: {missing}"

    # Verify Gtk.Builder.get_object(...) calls in _SessionSettingsEditor.
    dialogs_tree = ast.parse((UI_DIR / "dialogs.py").read_text(encoding="utf-8"))
    editor_cls = next(
        n
        for n in dialogs_tree.body
        if isinstance(n, ast.ClassDef) and n.name == "_SessionSettingsEditor"
    )
    builder_ids = {
        node.args[0].value
        for node in ast.walk(editor_cls)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "get"
        and node.args
        and isinstance(node.args[0], ast.Constant)
        and isinstance(node.args[0].value, str)
    }
    assert builder_ids
    missing_builder = builder_ids - _xml_ids(
        COMPILED_UI_DIR / "session_settings_pages.ui"
    )
    assert not missing_builder, (
        f"Missing IDs in session_settings_pages.ui: {missing_builder}"
    )
