"""Optimistic checks for edits from several browsers sharing a local profile."""
from __future__ import annotations


class SettingsConflict(RuntimeError):
    def __init__(self, keys):
        # Field names are enough to guide a review. Never echo sensitive values.
        self.keys = sorted(keys)
        super().__init__("Settings changed on another device. Reopen Settings to review your edits.")


def check_edits(previous, current, changes):
    """Call under the configuration lock, before writing any file."""
    if previous is None:  # Older clients do not include a baseline.
        return
    if not isinstance(previous, dict) or not changes.keys() <= previous.keys():
        raise ValueError("Missing original settings.")
    conflicts = [key for key, value in changes.items()
                 if current.get(key) != previous[key] and current.get(key) != value]
    if conflicts:
        raise SettingsConflict(conflicts)
