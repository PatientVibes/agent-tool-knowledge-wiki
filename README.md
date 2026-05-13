# agent-tool-knowledge-wiki

Karpathy-style per-entity learning wiki for agents: YAML frontmatter rules +
append-only observation log + human-correction promotion, on the filesystem.

Extracted from
[`agent-harness-card-extractor`](https://github.com/PatientVibes/agent-harness-card-extractor)'s
`CardKnowledgeWiki` and genericized — drop in any entity domain (issuers,
vendors, repos, papers, users) and any consumer-supplied Pydantic schema.

## Install

```bash
uv add agent-tool-knowledge-wiki
# or, editable from a sibling checkout:
uv pip install -e D:/agent-tool-knowledge-wiki
```

## What you get

Each entity becomes one markdown file under `<root>/entities/<slug>.md`:

```markdown
---
entity_key: UnitedHealthcare
sub_kind: INSURANCE
patterns:
  member_id: '^\d{9}$'
required_fields:
  - subscriber_name
  - member_id
version: 3
last_human_correction: '2026-05-12T18:24:01+00:00'
---

# UnitedHealthcare

## Sub-Kinds
- INSURANCE

## Layout Observations
...

## Observation Log

### 2026-05-12 18:23 | doc-acme-001.pdf | confidence=0.92
- member_id is always 9 digits, no spaces

### 2026-05-12 18:24 HUMAN CORRECTION
- Frontmatter keys updated: patterns, required_fields
```

The frontmatter is the machine-readable source of truth. The body is
free-form markdown for human reading and LLM context injection — agents
read the whole page, but only the frontmatter is parsed.

## Quickstart

```python
from pathlib import Path
from pydantic import BaseModel
from knowledge_wiki import KnowledgeWiki


class MyRules(BaseModel):
    patterns: dict[str, str] = {}
    required_fields: list[str] = []


wiki = KnowledgeWiki(
    root_dir=Path("./wiki"),
    entity_dir_name="entities",   # default; override e.g. "issuers", "vendors"
    rules_model=MyRules,          # optional; enables get_typed_rules()
)

# --- in the agent loop ---
await wiki.write_observation(
    entity_key="acme",
    sub_kind="invoice",
    observation="- invoice numbers are 8 digits prefixed with INV-",
    source_ref="invoice-2026-001.pdf",
    confidence=0.88,
)

# --- in the next agent loop, pull rules into the prompt ---
rules = wiki.get_typed_rules("acme")     # -> MyRules | None
page  = wiki.lookup("acme")              # full page text for the prompt

# --- when a human reviews and corrects ---
wiki.promote_human_correction(
    entity_key="acme",
    sub_kind="invoice",
    frontmatter_patch={
        "patterns": {"invoice_no": r"^INV-\d{8}$"},
        "required_fields": ["invoice_no", "vendor_id"],
    },
)
```

## API

```python
class KnowledgeWiki:
    def __init__(
        self,
        root_dir: Path,
        entity_dir_name: str = "entities",
        rules_model: type[BaseModel] | None = None,
    ) -> None: ...

    # Reads
    def lookup(self, entity_key: str, sub_kind: str | None = None) -> str: ...
    def get_rules(self, entity_key: str, sub_kind: str | None = None) -> dict: ...
    def get_typed_rules(self, entity_key: str, sub_kind: str | None = None) -> BaseModel | None: ...
    def get_index(self) -> dict[str, list[str]]: ...

    # Writes
    async def write_observation(
        self, entity_key: str, sub_kind: str | None,
        observation: str, source_ref: str = "", confidence: float = 0.0,
    ) -> Path: ...
    async def update_index(self, entity_key: str, sub_kind: str | None = None) -> None: ...
    def promote_human_correction(
        self, entity_key: str, sub_kind: str | None, frontmatter_patch: dict,
    ) -> Path: ...
```

### Concurrent-write safety

`write_observation` and `update_index` are async and share an internal
`asyncio.Lock`, so an agent can `gather(...)` multiple writes without
clobbering frontmatter or the log. `promote_human_correction` is
synchronous on purpose: human corrections are control-plane, not
in-loop, and they don't share the agent's event loop.

### Validation

`promote_human_correction` does NOT validate the patch against any
schema — it shallow-merges, bumps `version`, and stamps
`last_human_correction`. If you want strict typing, pass a `rules_model`
and check `get_typed_rules(...)` after writing; if it returns `None`,
the frontmatter is no longer parsable against your schema and you need
to roll back or repair.

## File layout

```
<root_dir>/
  entities/                     # or whatever entity_dir_name you pass
    <slug>.md                   # one page per entity (slugified key)
    _template.md                # optional — body template with {{entity_key}}, {{sub_kind}}
  index.md                      # auto-maintained table of all entities + sub-kinds
  log.md                        # append-only global event log
```

## License

MIT. See `LICENSE`.
