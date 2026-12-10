"""Persistent settings stored as JSON in the program directory."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Optional

SETTINGS_PATH = Path(__file__).parent.parent / "settings.json"

DEFAULT_SETTINGS: dict[str, Any] = {
    "image_root": "",
    "image_sources": [],
    "last_image_path": None,
    "categories": {
        "R": "Rostgaardsvej",
        "W": "Work",
        "H": "Hobby",
        "T": "Temporary",
    },
    "show_overlay": True,
    "grid_zoom": 0,
    "grid_offset": 0,
    "pending_deletes": [],
    "filter_categories": [],
    "filter_pattern": None,
    "filter_exclude_pattern": None,
    "filter_exclude_categories": [],
    "private_exclude_patterns": "",
    "known_stem_extensions": [],
}


class SettingsManager:
    def __init__(self) -> None:
        self._data: dict[str, Any] = _deep_copy(DEFAULT_SETTINGS)
        self.show_private_only: bool = False  # session-only, never persisted
        self.read_only: bool = False          # True: save() does nothing
        self.load()

    # ── persistence ──────────────────────────────────────────────────────────

    def load(self) -> None:
        if SETTINGS_PATH.exists():
            try:
                with SETTINGS_PATH.open("r", encoding="utf-8") as fh:
                    stored = json.load(fh)
                # Whole values replace the defaults: merging the category dict
                # would bring back categories the user has deleted.
                self._data.update(stored)
            except (json.JSONDecodeError, OSError):
                pass  # silently use defaults

    def save(self) -> None:
        if self.read_only:
            return
        try:
            with SETTINGS_PATH.open("w", encoding="utf-8") as fh:
                json.dump(self._data, fh, indent=2, ensure_ascii=False)
        except OSError:
            pass

    # ── typed accessors ───────────────────────────────────────────────────────

    @property
    def image_root(self) -> str:
        return self._data.get("image_root", "")

    @image_root.setter
    def image_root(self, value: str) -> None:
        self._data["image_root"] = value

    @property
    def image_sources(self) -> list[str]:
        """Additional source directories scanned alongside image_root."""
        v = self._data.get("image_sources", [])
        return v if isinstance(v, list) else []

    @image_sources.setter
    def image_sources(self, value: list[str]) -> None:
        self._data["image_sources"] = value

    @property
    def last_image_path(self) -> Optional[str]:
        return self._data.get("last_image_path")

    @last_image_path.setter
    def last_image_path(self, value: Optional[str]) -> None:
        self._data["last_image_path"] = value

    @property
    def categories(self) -> dict[str, str]:
        return self._data.get("categories", {})

    @categories.setter
    def categories(self, value: dict[str, str]) -> None:
        self._data["categories"] = value

    @property
    def grid_zoom(self) -> int:
        """0 = single view, otherwise the grid zoom level."""
        return int(self._data.get("grid_zoom", 0))

    @grid_zoom.setter
    def grid_zoom(self, value: int) -> None:
        self._data["grid_zoom"] = value

    @property
    def grid_offset(self) -> int:
        """Display index of the first grid cell."""
        return int(self._data.get("grid_offset", 0))

    @grid_offset.setter
    def grid_offset(self, value: int) -> None:
        self._data["grid_offset"] = value

    @property
    def pending_deletes(self) -> list[str]:
        """Deleted in the viewer but not yet from disk."""
        return list(self._data.get("pending_deletes", []))

    @pending_deletes.setter
    def pending_deletes(self, value: list[str]) -> None:
        self._data["pending_deletes"] = value

    @property
    def show_overlay(self) -> bool:
        return bool(self._data.get("show_overlay", True))

    @show_overlay.setter
    def show_overlay(self, value: bool) -> None:
        self._data["show_overlay"] = value

    @property
    def filter_categories(self) -> list:
        v = self._data.get("filter_categories", [])
        # Migrate legacy single-string value saved by older versions.
        if isinstance(v, str):
            return [v] if v else []
        return v or []

    @filter_categories.setter
    def filter_categories(self, value: list) -> None:
        self._data["filter_categories"] = value

    @property
    def filter_pattern(self) -> Optional[str]:
        return self._data.get("filter_pattern")

    @filter_pattern.setter
    def filter_pattern(self, value: Optional[str]) -> None:
        self._data["filter_pattern"] = value

    @property
    def filter_exclude_pattern(self) -> Optional[str]:
        return self._data.get("filter_exclude_pattern")

    @filter_exclude_pattern.setter
    def filter_exclude_pattern(self, value: Optional[str]) -> None:
        self._data["filter_exclude_pattern"] = value

    @property
    def filter_exclude_categories(self) -> list:
        v = self._data.get("filter_exclude_categories", [])
        if isinstance(v, str):
            return [v] if v else []
        return v or []

    @filter_exclude_categories.setter
    def filter_exclude_categories(self, value: list) -> None:
        self._data["filter_exclude_categories"] = value

    @property
    def private_exclude_patterns(self) -> str:
        return self._data.get("private_exclude_patterns", "")

    @private_exclude_patterns.setter
    def private_exclude_patterns(self, value: str) -> None:
        self._data["private_exclude_patterns"] = value

    @property
    def known_stem_extensions(self) -> list[str]:
        """Stems saved from previous scans that had >100 duplicates.

        These are combined with the hardcoded camera-brand list so that
        timestamp-unique files are not grouped as false duplicates.
        """
        v = self._data.get("known_stem_extensions", [])
        return v if isinstance(v, list) else []

    @known_stem_extensions.setter
    def known_stem_extensions(self, value: list[str]) -> None:
        self._data["known_stem_extensions"] = value


# ── helpers ───────────────────────────────────────────────────────────────────

def _deep_copy(d: dict) -> dict:
    return json.loads(json.dumps(d))

