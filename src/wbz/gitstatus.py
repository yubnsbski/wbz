from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class GitStatusEntry:
    code: str
    path: str
    original_path: str | None = None

    @property
    def untracked(self) -> bool:
        return self.code == "??"


def parse_porcelain_v1_z(output: str) -> list[GitStatusEntry]:
    """Parse ``git status --porcelain=v1 -z`` without losing path boundaries."""

    tokens = output.split("\0")
    entries: list[GitStatusEntry] = []
    index = 0
    while index < len(tokens):
        record = tokens[index]
        index += 1
        if not record:
            continue
        if len(record) < 4 or record[2] != " ":
            raise ValueError("invalid git porcelain v1 -z record")

        code = record[:2]
        path = record[3:]
        original_path: str | None = None
        if "R" in code or "C" in code:
            if index >= len(tokens) or not tokens[index]:
                raise ValueError("rename/copy record is missing its original path")
            original_path = tokens[index]
            index += 1

        entries.append(
            GitStatusEntry(code=code, path=path, original_path=original_path)
        )
    return entries
