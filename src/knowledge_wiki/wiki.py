"""KnowledgeWiki — Karpathy-style markdown knowledge base for any entity.

Three layers:
- Raw sources: immutable inputs (never modified)
- Wiki: per-entity markdown pages maintained by an agent loop
- Schema: optional consumer-supplied Pydantic ``rules_model`` for typed frontmatter

Wiki page format
----------------
Each entity page is markdown with a YAML frontmatter block delimited by ``---``
at the top. The frontmatter is the machine-readable source of truth for
validation rules and is parsed deterministically via ``yaml.safe_load``. The
markdown body below is for human reading and LLM context injection and is
NEVER parsed as a rules engine.

Example:

    ---
    entity_key: UnitedHealthcare
    sub_kind: INSURANCE
    patterns:
      member_id: '^\\d{9}$'
    required_fields:
      - subscriber_name
      - member_id
    version: 1
    last_human_correction: ''
    ---

    # UnitedHealthcare

    ## Sub-Kinds
    - INSURANCE
    ...
"""

from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import yaml
from pydantic import BaseModel


logger = logging.getLogger(__name__)


def _slugify(text: str) -> str:
    """Convert an entity key to a filesystem-safe slug."""
    slug = text.lower().strip()
    slug = re.sub(r"[^a-z0-9]+", "_", slug)
    slug = slug.strip("_")
    return slug or "unknown"


def _parse_frontmatter(content: str) -> tuple[dict, str]:
    """Split a page into (frontmatter_dict, body_str).

    If the file does not begin with a ``---`` fence, returns ``({}, content)``.
    If the YAML is malformed, logs a warning and returns ``({}, body)`` —
    callers should treat missing frontmatter as "no rules" rather than crashing.

    If the opening ``---`` fence is present but the closing fence is missing
    (e.g., from a partial-write crash), the returned body **excludes** the
    orphan opening fence. This prevents ``_serialize_page`` from producing a
    page with two consecutive ``---`` fences on the next write.
    """
    if not content.startswith("---"):
        return {}, content

    # Find the closing fence. Walk line-by-line so we're robust to CRLF.
    lines = content.splitlines(keepends=True)
    end_idx = None
    for i in range(1, len(lines)):
        stripped = lines[i].strip()
        if stripped == "---":
            end_idx = i
            break

    if end_idx is None:
        # No closing fence (e.g., partial-write crash). Strip the orphan
        # opening fence from the returned body so a subsequent serialize
        # doesn't produce a doubled ``---`` pair.
        return {}, "".join(lines[1:])

    yaml_text = "".join(lines[1:end_idx])
    body = "".join(lines[end_idx + 1:])

    try:
        data = yaml.safe_load(yaml_text) or {}
    except yaml.YAMLError as e:
        logger.warning("Malformed YAML frontmatter: %s", e)
        return {}, body

    if not isinstance(data, dict):
        logger.warning("YAML frontmatter is not a mapping; ignoring.")
        return {}, body

    return data, body


def _serialize_page(frontmatter: dict, body: str) -> str:
    """Render a wiki page as frontmatter + markdown body."""
    yaml_text = yaml.safe_dump(
        frontmatter,
        sort_keys=False,
        default_flow_style=False,
        allow_unicode=True,
    )
    if body and not body.startswith("\n"):
        body = "\n" + body
    return f"---\n{yaml_text}---{body}"


class KnowledgeWiki:
    """File-based knowledge wiki for per-entity learned rules + observations.

    Layout under ``root_dir``::

        <root>/<entity_dir_name>/<slug>.md     # per-entity pages
        <root>/<entity_dir_name>/_template.md  # optional body template
        <root>/index.md                        # auto-generated index
        <root>/log.md                          # append-only global log

    Parameters
    ----------
    root_dir:
        Filesystem directory that holds the wiki. Created if missing.
    entity_dir_name:
        Sub-directory name for per-entity pages. Defaults to ``"entities"``.
    rules_model:
        Optional Pydantic model used by :meth:`get_typed_rules` to parse
        frontmatter into a typed object. If ``None``, ``get_typed_rules``
        returns ``None``. The wiki itself does not enforce this schema on
        writes — callers are responsible for validating their patches.
    """

    def __init__(
        self,
        root_dir: Path,
        entity_dir_name: str = "entities",
        rules_model: type[BaseModel] | None = None,
    ) -> None:
        self.root_dir = Path(root_dir)
        self.entities_dir = self.root_dir / entity_dir_name
        self.index_path = self.root_dir / "index.md"
        self.log_path = self.root_dir / "log.md"
        self.template_path = self.entities_dir / "_template.md"
        self.rules_model = rules_model

        self.entities_dir.mkdir(parents=True, exist_ok=True)

        # Serializes concurrent mutating operations across asyncio tasks.
        self._lock = asyncio.Lock()

    # ------------------------------------------------------------------
    # Read operations
    # ------------------------------------------------------------------

    def lookup(self, entity_key: str, sub_kind: str | None = None) -> str:
        """Read wiki page content for an entity. Returns ``""`` if not found.

        Returns the full page text (frontmatter + body) for LLM context /
        display. Callers that want only rules must call :meth:`get_rules`
        or :meth:`get_typed_rules`.
        """
        slug = _slugify(entity_key)
        page_path = self.entities_dir / f"{slug}.md"
        if page_path.exists():
            return page_path.read_text(encoding="utf-8")
        return ""

    def get_index(self) -> dict[str, list[str]]:
        """Parse index.md into ``{entity_slug: [sub_kinds]}`` mapping."""
        if not self.index_path.exists():
            return {}

        result: dict[str, list[str]] = {}
        for line in self.index_path.read_text(encoding="utf-8").splitlines():
            parts = [p.strip() for p in line.split("|")]
            if (
                len(parts) >= 4
                and parts[1]
                and parts[1] != "Entity"
                and not parts[1].startswith("-")
            ):
                slug = _slugify(parts[1])
                sub_kinds = [t.strip() for t in parts[2].split(",") if t.strip()]
                result[slug] = sub_kinds

        return result

    def get_rules(self, entity_key: str, sub_kind: str | None = None) -> dict:
        """Return raw YAML frontmatter as a dict. Empty dict if no page / no frontmatter."""
        content = self.lookup(entity_key, sub_kind)
        if not content:
            return {}
        frontmatter, _body = _parse_frontmatter(content)
        return frontmatter or {}

    def get_typed_rules(
        self, entity_key: str, sub_kind: str | None = None,
    ) -> Optional[BaseModel]:
        """Return frontmatter parsed via the consumer-supplied ``rules_model``.

        Returns ``None`` if no ``rules_model`` was configured, the page does
        not exist, or parsing fails (logged at ERROR).
        """
        if self.rules_model is None:
            return None

        rules = self.get_rules(entity_key, sub_kind)
        if not rules:
            return None

        try:
            return self.rules_model(**rules)
        except Exception as e:
            logger.error(
                "Invalid frontmatter for entity %r against %s: %s",
                entity_key,
                self.rules_model.__name__,
                e,
            )
            return None

    # ------------------------------------------------------------------
    # Page construction helpers
    # ------------------------------------------------------------------

    def _render_template_body(self, entity_key: str, sub_kind: str | None) -> str:
        """Return the default markdown body for a new entity page (no frontmatter)."""
        sub_kind_str = sub_kind or ""
        if self.template_path.exists():
            template = self.template_path.read_text(encoding="utf-8")
            # The template may itself include a frontmatter block — strip it;
            # we only want the body here.
            _fm, body = _parse_frontmatter(template)
            body = body.replace("{{entity_key}}", entity_key)
            body = body.replace("{{sub_kind}}", sub_kind_str)
            return body

        sub_kind_line = f"- {sub_kind_str}\n" if sub_kind_str else ""
        return (
            f"\n# {entity_key}\n\n"
            f"## Sub-Kinds\n{sub_kind_line}\n"
            f"## Layout Observations\n\n"
            f"## Observation Log\n"
        )

    def _load_page(
        self, slug: str, entity_key: str, sub_kind: str | None,
    ) -> tuple[dict, str, Path]:
        """Load existing page (or seed defaults). Returns (frontmatter, body, path)."""
        page_path = self.entities_dir / f"{slug}.md"
        if page_path.exists():
            content = page_path.read_text(encoding="utf-8")
            frontmatter, body = _parse_frontmatter(content)
            if not frontmatter:
                frontmatter = self._seed_frontmatter(entity_key, sub_kind)
        else:
            frontmatter = self._seed_frontmatter(entity_key, sub_kind)
            body = self._render_template_body(entity_key, sub_kind)
        return frontmatter, body, page_path

    def _seed_frontmatter(self, entity_key: str, sub_kind: str | None) -> dict:
        """Build the minimal frontmatter for a brand-new page."""
        fm: dict = {
            "entity_key": entity_key,
            "version": 1,
            "last_human_correction": "",
        }
        if sub_kind:
            fm["sub_kind"] = sub_kind
        return fm

    # ------------------------------------------------------------------
    # Write operations (all async; hold self._lock)
    # ------------------------------------------------------------------

    async def update_index(self, entity_key: str, sub_kind: str | None = None) -> None:
        """Add entry to index.md if not present."""
        async with self._lock:
            self._update_index_locked(entity_key, sub_kind)

    def _update_index_locked(self, entity_key: str, sub_kind: str | None) -> None:
        slug = _slugify(entity_key)
        index = self.get_index()
        sub_kind_str = sub_kind or ""

        if slug in index and sub_kind_str in index[slug]:
            return  # already present

        if slug in index:
            if sub_kind_str:
                index[slug].append(sub_kind_str)
        else:
            index[slug] = [sub_kind_str] if sub_kind_str else []

        now = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        lines = [
            "# Entity Index\n",
            "| Entity | Sub-Kinds | Last Updated |",
            "|--------|-----------|--------------|",
        ]
        for s, kinds in sorted(index.items()):
            kinds_str = ", ".join(k for k in kinds if k)
            lines.append(f"| {s} | {kinds_str} | {now} |")

        self.index_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    async def write_observation(
        self,
        entity_key: str,
        sub_kind: str | None,
        observation: str,
        source_ref: str = "",
        confidence: float = 0.0,
    ) -> Path:
        """Append observation to entity page body. Never touches frontmatter.

        If the page does not exist, creates it from the template (which
        includes seed frontmatter).
        """
        async with self._lock:
            slug = _slugify(entity_key)
            frontmatter, body, page_path = self._load_page(slug, entity_key, sub_kind)
            now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")

            # Append observation to body only.
            entry = (
                f"\n### {now} | {source_ref} | confidence={confidence:.2f}\n"
                f"{observation}\n"
            )
            body = body + entry

            page_path.write_text(_serialize_page(frontmatter, body), encoding="utf-8")

            # Append to log.md
            log_entry = (
                f"## [{now}] observe | {entity_key} | {source_ref}\n"
                f"{observation}\n\n"
            )
            with self.log_path.open("a", encoding="utf-8") as f:
                f.write(log_entry)

            # Update index inline (we already hold the lock).
            self._update_index_locked(entity_key, sub_kind)

            return page_path

    def promote_human_correction(
        self,
        entity_key: str,
        sub_kind: str | None,
        frontmatter_patch: dict,
    ) -> Path:
        """Merge a human correction into the entity's YAML frontmatter.

        The patch is shallow-merged on top of existing frontmatter, version
        is bumped, and ``last_human_correction`` is stamped with the current
        UTC ISO timestamp. A human-readable audit note is appended to both
        the page body and the global log.

        Validation of the patch (e.g., regex compilation, schema fit) is the
        caller's responsibility — pass a ``rules_model`` to ``__init__`` and
        check ``get_typed_rules()`` after writing if you need strict typing.

        **Concurrent-write safety:** This method is synchronous and does NOT
        acquire the wiki's async lock. Callers MUST NOT invoke this while a
        concurrent agent loop is running ``write_observation`` against the
        same wiki — doing so can interleave with an in-flight observation
        write and overwrite it. Human corrections are a control-plane
        operation expected to happen between agent runs, not during.
        """
        slug = _slugify(entity_key)
        frontmatter, body, page_path = self._load_page(slug, entity_key, sub_kind)

        # Shallow merge: nested dicts in the patch fully replace their parents.
        frontmatter.update(frontmatter_patch)
        frontmatter["entity_key"] = entity_key
        if sub_kind:
            frontmatter["sub_kind"] = sub_kind
        frontmatter["version"] = int(frontmatter.get("version", 0)) + 1
        frontmatter["last_human_correction"] = datetime.now(timezone.utc).isoformat()

        now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")
        patch_keys = ", ".join(sorted(frontmatter_patch.keys())) or "(none)"
        entry = (
            f"\n### {now} HUMAN CORRECTION\n"
            f"- Frontmatter keys updated: {patch_keys}\n"
        )
        body = body + entry

        page_path.write_text(_serialize_page(frontmatter, body), encoding="utf-8")

        log_entry = (
            f"## [{now}] correction | {entity_key}\n"
            f"- Frontmatter keys updated: {patch_keys}\n\n"
        )
        with self.log_path.open("a", encoding="utf-8") as f:
            f.write(log_entry)

        self._update_index_locked(entity_key, sub_kind)

        return page_path
