"""Story type classification for the orchestra pipeline."""

from __future__ import annotations

from .config import StoryType

# ---------------------------------------------------------------------------
# Prefix -> StoryType mapping
# ---------------------------------------------------------------------------
_PREFIX_MAP: dict[str, StoryType] = {
    "AV": StoryType.MOBILE_UI,
    "AX": StoryType.MOBILE_UI,
    "AC": StoryType.MOBILE_UI,
    "IX": StoryType.MOBILE_UI,
    "WV": StoryType.WEBSITE,
    "WC": StoryType.WEBSITE,
    "CP": StoryType.CONTENT,
    "RA": StoryType.CONTENT,
    "PZ": StoryType.CONTENT,
    "RAG": StoryType.CONTENT,    # RAG Architecture
    "PF": StoryType.BACKEND,
    "SC": StoryType.MOBILE_UI,     # Sensory Choreography
    "IP": StoryType.MOBILE_UI,     # iOS Platform
    "MD": StoryType.MOBILE_UI,     # Micro-Delight
    "LS": StoryType.MOBILE_UI,     # Large Screen (iPad)
    "CI": StoryType.CROSS_CUTTING, # Contextual Intelligence
    "XS": StoryType.CROSS_CUTTING, # Cross-Surface
    "AN": StoryType.BACKEND,       # Analytics
    "FN": StoryType.BACKEND,       # Foundation
    "MK": StoryType.CROSS_CUTTING, # Marketing
    "ND": StoryType.BACKEND,       # News Data (pipeline, APIs, ranking)
    "NF": StoryType.MOBILE_UI,     # News Frontend (app UI)
    "NW": StoryType.WEBSITE,       # News Website
}

# story.type field (from PRD JSON) -> StoryType
_TYPE_FIELD_MAP: dict[str, StoryType] = {
    "mobile": StoryType.MOBILE_UI,
    "mobile_ui": StoryType.MOBILE_UI,
    "ios": StoryType.MOBILE_UI,
    "website": StoryType.WEBSITE,
    "web": StoryType.WEBSITE,
    "content": StoryType.CONTENT,
    "backend": StoryType.BACKEND,
    "performance": StoryType.BACKEND,
    "cross_cutting": StoryType.CROSS_CUTTING,
    "cross": StoryType.CROSS_CUTTING,
}


def _extract_prefix(story_id: str) -> str | None:
    """Return the alphabetic prefix before the first dash, or None."""
    dash = story_id.find("-")
    if dash > 0:
        return story_id[:dash].upper()
    return None


def classify_story(
    story_id: str,
    story_type: str | None = None,
    story_title: str = "",
) -> StoryType:
    """Determine the pipeline type for a story.

    Resolution order:
      1. Story ID prefix (most reliable, set by PRD convention).
      2. Explicit ``story_type`` field from the PRD JSON.
      3. Fallback to MOBILE_UI.
    """
    # 1. ID prefix
    prefix = _extract_prefix(story_id)
    if prefix and prefix in _PREFIX_MAP:
        return _PREFIX_MAP[prefix]

    # 2. Explicit type field
    if story_type:
        key = story_type.strip().lower().replace("-", "_")
        if key in _TYPE_FIELD_MAP:
            return _TYPE_FIELD_MAP[key]

    # 3. Fallback
    return StoryType.MOBILE_UI
