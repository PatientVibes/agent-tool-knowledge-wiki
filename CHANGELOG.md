# Changelog

All notable changes to `agent-tool-knowledge-wiki` are documented here.
This project follows [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.1.0] — 2026-05-12

Initial release. Extracted from
[`agent-harness-card-extractor`](https://github.com/PatientVibes/agent-harness-card-extractor)'s
`card_extractor/wiki.py` (the `CardKnowledgeWiki` class) and genericized so any
agent can stand up a per-entity learning wiki without inheriting the
card-extractor's domain schema.

### Genericized during extraction

| card-extractor (source) | knowledge-wiki (here) |
|---|---|
| `CardKnowledgeWiki` class | `KnowledgeWiki` |
| `issuer` / `issuer_hint` parameter, variable, frontmatter key | `entity_key` |
| `card_type` parameter | `sub_kind` |
| `issuers/` sub-directory (hardcoded) | configurable via `entity_dir_name="entities"` kwarg |
| `wiki_dir` constructor arg | `root_dir` |
| Hardcoded `IssuerRules` Pydantic model | optional consumer-supplied `rules_model: type[BaseModel] \| None` kwarg |
| `get_extraction_hints(issuer_hint, card_type) -> dict` | `get_rules(entity_key, sub_kind) -> dict` (raw frontmatter) |
| `compile_correction(...)` with positional `patterns` / `required_fields` kwargs and regex validation | `promote_human_correction(entity_key, sub_kind, frontmatter_patch: dict)` — schema-agnostic shallow merge; validation is consumer's job via `rules_model` |
| `lookup(...)` returned `Optional[str]` (`None` when missing) | `lookup(...)` returns `""` when missing (still falsy) |
| `source_pdf` parameter on `write_observation` | `source_ref` (any string reference, not just a PDF path) |

### New surface (no card-extractor equivalent)

- `get_typed_rules(entity_key, sub_kind=None) -> BaseModel | None` — parses
  frontmatter through the consumer-supplied `rules_model`, or returns `None`
  if no model was configured / parsing fails.

### Preserved behaviors

- Asyncio lock around `write_observation` / `update_index` keeps concurrent
  agent writes safe (only one mutator at a time).
- `_slugify`, `_parse_frontmatter`, `_serialize_page` helpers carried over
  unchanged.
- Append-only `log.md` at the wiki root captures every observation and
  correction with a UTC timestamp.
- Auto-maintained `index.md` table tracks every entity and its sub-kinds.
- Optional `_template.md` body template supports `{{entity_key}}` and
  `{{sub_kind}}` placeholders (formerly `{{issuer}}` / `{{card_type}}`).
