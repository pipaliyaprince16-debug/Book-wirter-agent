from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import List


@dataclass
class BookConfig:
    """Configuration for generating a complete book."""

    topic: str
    target_reader: str
    api_key: str = ""
    model: str = "antigravity/claude-opus-4-6-thinking"
    provider_mode: str = "openai"
    base_url: str = "http://localhost:20128/v1"
    brand_name: str = "Independent Publishing House"
    author_name: str = "Editorial Studio"
    chapter_count: int = 8
    words_per_chapter: int = 1200
    trim_size: str = "6x9"
    language: str = "English"


@dataclass
class ChapterPlan:
    """Outline details for a single chapter."""

    number: int
    title: str
    summary: str
    key_beats: List[str] = field(default_factory=list)


@dataclass
class BookBlueprint:
    """Complete story concept, audience calibration, and chapter outline."""

    title: str
    subtitle: str
    book_type: str
    genre: str
    tone_guide: str
    story_premise: str
    characters_or_themes: str
    dedication: str
    blurb: str
    keywords: List[str] = field(default_factory=list)
    categories: List[str] = field(default_factory=list)
    chapters: List[ChapterPlan] = field(default_factory=list)
    cover_tagline: str = ""
    cover_palette: List[str] = field(default_factory=lambda: ["#141E30", "#243B55", "#E2B04A"])
    cover_motif: str = "celestial"


@dataclass
class WrittenChapter:
    """A fully written chapter with continuity summary."""

    number: int
    title: str
    content: str
    word_count: int
    summary: str


@dataclass
class CompletedBook:
    """Final compiled book ready for export and publishing."""

    blueprint: BookBlueprint
    chapters: List[WrittenChapter]
    author_note: str
    brand_name: str
    author_name: str
    target_reader: str
    topic: str
    trim_size: str = "6x9"
    year: int = field(default_factory=lambda: datetime.now().year)
    language: str = "English"
    created_by: str = ""

    @property
    def total_words(self) -> int:
        return sum(ch.word_count for ch in self.chapters)
