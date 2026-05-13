"""Tests for knowledge_wiki."""
import asyncio
from pathlib import Path

import pytest
from pydantic import BaseModel

from knowledge_wiki import KnowledgeWiki


class SampleRules(BaseModel):
    """Sample consumer-defined rules schema."""
    patterns: dict[str, str] = {}
    required_fields: list[str] = []


def test_empty_wiki_lookup_returns_empty(tmp_path: Path):
    w = KnowledgeWiki(tmp_path)
    assert w.lookup("unknown-entity") == ""


def test_get_rules_missing_returns_empty(tmp_path: Path):
    w = KnowledgeWiki(tmp_path)
    assert w.get_rules("unknown") == {}


async def test_write_observation_creates_page(tmp_path: Path):
    w = KnowledgeWiki(tmp_path)
    await w.write_observation(
        entity_key="acme",
        sub_kind="invoice",
        observation="- field_x format: XXX-NNN",
        source_ref="doc1.pdf",
        confidence=0.9,
    )
    body = w.lookup("acme")
    assert "doc1.pdf" in body or "acme" in body.lower()
    assert "XXX-NNN" in body


async def test_concurrent_writes_safe(tmp_path: Path):
    w = KnowledgeWiki(tmp_path)

    async def write_one(i: int):
        await w.write_observation(
            entity_key="acme",
            sub_kind="invoice",
            observation=f"- obs {i}",
            source_ref=f"doc{i}.pdf",
            confidence=0.9,
        )

    await asyncio.gather(*[write_one(i) for i in range(10)])
    body = w.lookup("acme")
    for i in range(10):
        assert f"obs {i}" in body


def test_promote_human_correction_writes_frontmatter(tmp_path: Path):
    w = KnowledgeWiki(tmp_path)
    w.promote_human_correction(
        entity_key="acme",
        sub_kind="invoice",
        frontmatter_patch={"patterns": {"field_x": r"^[A-Z]{3}-\d{3}$"}},
    )
    rules = w.get_rules("acme")
    assert rules["patterns"]["field_x"] == r"^[A-Z]{3}-\d{3}$"


def test_get_typed_rules_with_pydantic_model(tmp_path: Path):
    w = KnowledgeWiki(tmp_path, rules_model=SampleRules)
    w.promote_human_correction(
        entity_key="acme",
        sub_kind=None,
        frontmatter_patch={"patterns": {"x": "y"}, "required_fields": ["a"]},
    )
    typed = w.get_typed_rules("acme")
    assert isinstance(typed, SampleRules)
    assert typed.patterns == {"x": "y"}
    assert typed.required_fields == ["a"]


def test_get_typed_rules_no_model_returns_none(tmp_path: Path):
    w = KnowledgeWiki(tmp_path)
    assert w.get_typed_rules("anything") is None
