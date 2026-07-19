import pytest

from wbz.gitstatus import parse_porcelain_v1_z


def test_parse_porcelain_z_preserves_paths_and_rename_source() -> None:
    entries = parse_porcelain_v1_z(
        "R  renamed file.txt\0original file.txt\0?? loose file.txt\0"
    )

    assert entries[0].code == "R "
    assert entries[0].path == "renamed file.txt"
    assert entries[0].original_path == "original file.txt"
    assert entries[1].untracked is True
    assert entries[1].path == "loose file.txt"


def test_parse_porcelain_z_rejects_incomplete_rename() -> None:
    with pytest.raises(ValueError, match="missing its original path"):
        parse_porcelain_v1_z("R  renamed.txt\0")
