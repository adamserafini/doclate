"""Tests for doclate.config."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from doclate.config import load_custom_glossary, parse_page_spec


def test_parse_page_spec_none_returns_all() -> None:
    assert parse_page_spec(None, 4) == [1, 2, 3, 4]
    assert parse_page_spec("", 3) == [1, 2, 3]


def test_parse_page_spec_ranges_and_singles() -> None:
    assert parse_page_spec("1-3", 10) == [1, 2, 3]
    assert parse_page_spec("1,3,10-12", 15) == [1, 3, 10, 11, 12]
    assert parse_page_spec("5, 2-4, 3", 10) == [2, 3, 4, 5]


@pytest.mark.parametrize(
    "spec",
    ["0", "11", "1-11", "5-3", "abc", "1-", "-3", "1,,2"],
)
def test_parse_page_spec_invalid(spec: str) -> None:
    with pytest.raises(ValueError):
        parse_page_spec(spec, 10)


def test_load_custom_glossary_json(tmp_path: Path) -> None:
    glossary_file = tmp_path / "terms.json"
    glossary_file.write_text(
        json.dumps({"Vertrag": "Agreement", "Kläger": "Plaintiff"}),
        encoding="utf-8",
    )
    assert load_custom_glossary(glossary_file) == {
        "Vertrag": "Agreement",
        "Kläger": "Plaintiff",
    }


def test_load_custom_glossary_text_formats(tmp_path: Path) -> None:
    glossary_file = tmp_path / "terms.txt"
    glossary_file.write_text(
        "# Comment line\n\nVertrag = Agreement\nKläger\tPlaintiff\n",
        encoding="utf-8",
    )
    assert load_custom_glossary(glossary_file) == {
        "Vertrag": "Agreement",
        "Kläger": "Plaintiff",
    }
