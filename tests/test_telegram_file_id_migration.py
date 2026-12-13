import json
import os
import stat

import pytest

from scripts.migrate_telegram_video_file_ids import load_state, save_state


def test_migration_journal_round_trips_and_is_private(tmp_path):
    journal = tmp_path / "private" / "file_ids.json"
    mapping = {
        "old-file-id-1": "new-file-id-1",
        "old-file-id-2": "new-file-id-2",
    }

    save_state(journal, mapping)

    assert load_state(journal) == mapping
    assert stat.S_IMODE(journal.stat().st_mode) == 0o600
    assert not list(journal.parent.glob(journal.name + ".*"))


def test_migration_journal_rejects_non_object_json(tmp_path):
    journal = tmp_path / "file_ids.json"
    journal.write_text(json.dumps(["not", "an", "object"]), encoding="utf-8")

    with pytest.raises(ValueError, match="JSON object"):
        load_state(journal)


def test_migration_journal_ignores_empty_or_non_string_pairs(tmp_path):
    journal = tmp_path / "file_ids.json"
    journal.write_text(
        json.dumps({
            "valid-old": "valid-new",
            "empty-old": "",
            "": "empty-new",
            "numeric-old": 42,
            "numeric-new": 43,
        }),
        encoding="utf-8",
    )

    assert load_state(journal) == {"valid-old": "valid-new"}


def test_missing_migration_journal_is_an_empty_mapping(tmp_path):
    assert load_state(tmp_path / "not-created.json") == {}
