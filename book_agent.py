from __future__ import annotations

import json
import re
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

from claude_client import ClaudeClient
from models import (
    BookBlueprint,
    BookConfig,
    ChapterPlan,
    CompletedBook,
    WrittenChapter,
)

AUDIENCE_PROFILES: dict[str, str] = {
    "Kids (Ages 5–8)": (
        "Early readers / children ages 5 to 8. Use warm, vivid, sensory language, "
        "short-to-medium sentences, playful rhythm, gentle humor, clear emotional beats, "
        "whimsical imagery, and age-safe stakes with an uplifting, reassuring resolution."
    ),
    "Middle Grade (Ages 9–12)": (
        "Middle-grade readers ages 9 to 12. Use energetic, imaginative storytelling, "
        "relatable young protagonists, friendship and discovery themes, witty dialogue, "
        "brisk pacing, curiosity-driven mystery/adventure, and zero explicit adult content."
    ),
    "Teenagers / YA (Ages 13–17)": (
        "Teenagers and Young Adult readers ages 13 to 17. Use an authentic, emotionally "
        "resonant coming-of-age voice, sharp dialogue, high personal stakes, identity and "
        "belonging themes, compelling cliffhangers, and cinematic modern pacing."
    ),
    "Young Adults / New Adult (Ages 18–25)": (
        "New Adult readers ages 18 to 25. Explore independence, ambition, self-discovery, "
        "complex relationships, and real-world choices with vivid, contemporary prose."
    ),
    "Adults (18+)": (
        "Adult readers (18+). Use rich, nuanced, publication-grade prose, layered character "
        "psychology or authoritative real-world depth, sophisticated vocabulary, thematic "
        "resonance, and mature, immersive pacing."
    ),
    "All Ages / Family": (
        "General / All-Ages audience. Craft timeless, accessible prose with warmth, heart, "
        "and layered meaning that delights younger readers on the surface and resonates deeply "
        "with adults."
    ),
}


def get_audience_guidance(target_reader: str) -> str:
    """Return detailed writing-style calibration for the selected reader group."""
    if target_reader in AUDIENCE_PROFILES:
        return AUDIENCE_PROFILES[target_reader]
    return (
        f"Target audience: {target_reader}. Calibrate vocabulary, sentence complexity, "
        "emotional tone, pacing, examples, and content appropriateness specifically for "
        f"{target_reader}."
    )


def extract_json_object(raw_text: str) -> dict:
    """Extract and parse a JSON object from Claude output, tolerating code fences."""
    cleaned = raw_text.strip()
    fence_match = re.search(r"```(?:json)?\s*(\{.*\})\s*```", cleaned, re.DOTALL)
    if fence_match:
        cleaned = fence_match.group(1)
    else:
        first_brace = cleaned.find("{")
        last_brace = cleaned.rfind("}")
        if first_brace != -1 and last_brace != -1 and last_brace > first_brace:
            cleaned = cleaned[first_brace : last_brace + 1]

    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        # Remove trailing commas before } or ] if present
        fixed = re.sub(r",\s*([}\]])", r"\1", cleaned)
        return json.loads(fixed)


def clean_chapter_prose(raw_prose: str, chapter_num: int, chapter_title: str) -> str:
    """Strip accidental duplicate chapter headings or markdown wrappers from chapter prose."""
    text = raw_prose.strip()
    lines = text.splitlines()
    if lines:
        first = lines[0].strip().lstrip("#").strip()
        pattern = re.compile(
            rf"^(?:chapter\s+{chapter_num}\b[:.\-\s]*|chapter\s+\w+[:.\-\s]*{re.escape(chapter_title[:20])})",
            re.IGNORECASE,
        )
        if pattern.match(first) or first.lower() == chapter_title.lower():
            lines = lines[1:]
            while lines and not lines[0].strip():
                lines.pop(0)
    return "\n".join(lines).strip()


def count_words(text: str) -> int:
    return len(re.findall(r"\b\w+(?:['’-]\w+)*\b", text))


class BookWriterAgent:
    """Autonomous multi-stage book authoring agent powered by Anthropic Claude."""

    def __init__(self, client: ClaudeClient) -> None:
        self.client = client

    def plan_book(self, config: BookConfig) -> BookBlueprint:
        """Stage 1: Discover the story/book concept and produce a full chapter blueprint."""
        audience_guide = get_audience_guidance(config.target_reader)

        system_prompt = (
            "You are a bestselling book editor, story architect, and publishing director. "
            "Given ONLY a topic and a target reader group, your job is to invent a complete, "
            "original, commercially compelling book concept that is ready to be written and sold.\n\n"
            "Decide automatically whether the topic and reader fit best as Fiction (a gripping "
            "novel, novella, or storybook) or Narrative Non-Fiction (engaging, story-driven guide), "
            "and design an unforgettable book.\n\n"
            "CRITICAL OUTPUT FORMAT: Return ONLY a single valid JSON object (no commentary before or after) "
            "matching this exact schema:\n"
            "{\n"
            '  "title": "Compelling main book title",\n'
            '  "subtitle": "Clear, marketable subtitle (or empty string if pure fiction)",\n'
            '  "book_type": "Fiction | Narrative Non-Fiction | Children\'s Storybook",\n'
            '  "genre": "Specific bookstore genre",\n'
            '  "tone_guide": "2-3 sentences defining voice, tense/POV, vocabulary, and style",\n'
            '  "story_premise": "Rich 1-paragraph premise / central arc of the entire book",\n'
            '  "characters_or_themes": "Detailed list of main characters (with names, traits, goals) OR core thematic pillars",\n'
            '  "dedication": "Short heartfelt 1-sentence dedication",\n'
            '  "blurb": "Compelling 2-paragraph back-cover sales blurb ready for Amazon KDP",\n'
            '  "cover_tagline": "Short 4-8 word front cover hook line",\n'
            '  "cover_palette": ["#TopBgHex", "#BottomBgHex", "#AccentHex"],\n'
            '  "cover_motif": "celestial | storybook | botanical | geometric | horizon | minimalist",\n'
            '  "keywords": ["keyword 1", "keyword 2", "keyword 3", "keyword 4", "keyword 5", "keyword 6", "keyword 7"],\n'
            '  "categories": ["Primary Bookstore Category", "Secondary Bookstore Category"],\n'
            '  "chapters": [\n'
            "    {\n"
            '      "number": 1,\n'
            '      "title": "Evocative Chapter Title (without the word Chapter 1)",\n'
            '      "summary": "2-3 sentence summary of what happens or is revealed in this chapter",\n'
            '      "key_beats": ["Beat 1", "Beat 2", "Beat 3", "Beat 4"]\n'
            "    }\n"
            "  ]\n"
            "}"
        )

        user_prompt = (
            f"Topic / Idea: {config.topic}\n"
            f"Target Reader: {config.target_reader}\n"
            f"Audience Calibration: {audience_guide}\n"
            f"Language: {config.language}\n"
            f"Exact Number of Chapters Required: {config.chapter_count}\n"
            f"Target Words per Chapter: ~{config.words_per_chapter}\n\n"
            "Invent the complete story/book blueprint now. Ensure every chapter flows logically "
            "from opening hook to rising stakes, climax, and deeply satisfying ending."
        )

        raw = self.client.generate(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            max_tokens=8192,
            temperature=0.8,
        )
        data = extract_json_object(raw)

        chapters_raw = data.get("chapters", [])
        chapters: list[ChapterPlan] = []
        for idx, ch in enumerate(chapters_raw, start=1):
            chapters.append(
                ChapterPlan(
                    number=int(ch.get("number", idx)),
                    title=str(ch.get("title", f"Part {idx}")).strip(),
                    summary=str(ch.get("summary", "")).strip(),
                    key_beats=[str(b).strip() for b in ch.get("key_beats", []) if str(b).strip()],
                )
            )

        if not chapters:
            raise ValueError("Claude returned a blueprint with no chapters. Please try again.")

        raw_palette = data.get("cover_palette")
        cover_palette = (
            [str(c).strip() for c in raw_palette[:3]]
            if isinstance(raw_palette, list) and len(raw_palette) >= 3
            else ["#141E30", "#243B55", "#E2B04A"]
        )

        return BookBlueprint(
            title=str(data.get("title", config.topic[:60])).strip(),
            subtitle=str(data.get("subtitle", "")).strip(),
            book_type=str(data.get("book_type", "Fiction")).strip(),
            genre=str(data.get("genre", "General")).strip(),
            tone_guide=str(data.get("tone_guide", "")).strip(),
            story_premise=str(data.get("story_premise", "")).strip(),
            characters_or_themes=str(data.get("characters_or_themes", "")).strip(),
            dedication=str(data.get("dedication", f"For {config.target_reader} everywhere.")).strip(),
            blurb=str(data.get("blurb", "")).strip(),
            keywords=[str(k).strip() for k in data.get("keywords", []) if str(k).strip()],
            categories=[str(c).strip() for c in data.get("categories", []) if str(c).strip()],
            chapters=chapters,
            cover_tagline=str(data.get("cover_tagline", "")).strip(),
            cover_palette=cover_palette,
            cover_motif=str(data.get("cover_motif", "celestial")).strip().lower(),
        )

    def write_chapter(
        self,
        config: BookConfig,
        blueprint: BookBlueprint,
        chapter_plan: ChapterPlan,
        previous_chapters: list[WrittenChapter],
        stream_callback: Optional[Callable[[str], None]] = None,
    ) -> WrittenChapter:
        """Stage 2: Write a complete, publication-ready chapter with full story continuity."""
        audience_guide = get_audience_guidance(config.target_reader)

        outline_lines = [
            f"  {c.number}. {c.title}: {c.summary}" for c in blueprint.chapters
        ]
        outline_text = "\n".join(outline_lines)

        if previous_chapters:
            prior_summaries = "\n".join(
                f"- Chapter {c.number} ({c.title}): {c.summary}"
                for c in previous_chapters
            )
            last_excerpt = previous_chapters[-1].content[-1400:].strip()
            continuity_block = (
                f"STORY SO FAR:\n{prior_summaries}\n\n"
                f"EXACT ENDING OF PREVIOUS CHAPTER (continue seamlessly from here):\n"
                f"\"\"\"\n{last_excerpt}\n\"\"\""
            )
        else:
            continuity_block = (
                "This is Chapter 1 (the opening chapter). Hook the reader on the very first page."
            )

        is_final = chapter_plan.number == len(blueprint.chapters)
        ending_instruction = (
            "This is the FINAL chapter. Resolve all major story/book threads and deliver a "
            "deeply satisfying, memorable ending."
            if is_final
            else "End this chapter on a natural narrative pull or intriguing turn that makes the reader eager for the next chapter."
        )

        beats_text = "\n".join(f"- {b}" for b in chapter_plan.key_beats) or "- Follow chapter summary."

        system_prompt = (
            f"You are a bestselling author writing '{blueprint.title}' for {config.target_reader}.\n"
            f"Book Type & Genre: {blueprint.book_type} — {blueprint.genre}\n"
            f"Audience Calibration: {audience_guide}\n"
            f"Tone & Style Guide: {blueprint.tone_guide}\n\n"
            "WRITING RULES FOR PUBLISH-READY MANUSCRIPT:\n"
            "1. Write pure, finished book prose in "
            f"{config.language}. Do NOT include meta-commentary, AI disclaimers, or notes.\n"
            "2. Do NOT start with 'Chapter X' or repeat the chapter title as a heading—begin directly "
            "with the opening paragraph of the chapter.\n"
            "3. Use rich scenes, sensory details, natural dialogue (or vivid examples/stories for non-fiction), "
            "and smooth pacing.\n"
            "4. For scene breaks within a chapter, use a single line containing only: * * *\n"
            "5. Avoid markdown bullet lists unless genuinely appropriate for non-fiction.\n"
            f"6. Target length: approximately {config.words_per_chapter} words (do not cut short)."
        )

        user_prompt = (
            f"BOOK PREMISE:\n{blueprint.story_premise}\n\n"
            f"CHARACTERS / CORE PILLARS:\n{blueprint.characters_or_themes}\n\n"
            f"FULL BOOK OUTLINE:\n{outline_text}\n\n"
            f"{continuity_block}\n\n"
            f"NOW WRITE CHAPTER {chapter_plan.number} OF {len(blueprint.chapters)}: \"{chapter_plan.title}\"\n"
            f"Chapter Summary: {chapter_plan.summary}\n"
            f"Required Beats:\n{beats_text}\n\n"
            f"{ending_instruction}"
        )

        # Allocate generous token budget (1 word ≈ 1.4 tokens, plus headroom)
        max_tokens = min(8192, max(2500, int(config.words_per_chapter * 2.2)))

        raw_prose = self.client.generate(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            max_tokens=max_tokens,
            temperature=0.8,
            stream_callback=stream_callback,
        )
        cleaned_prose = clean_chapter_prose(
            raw_prose, chapter_plan.number, chapter_plan.title
        )
        return WrittenChapter(
            number=chapter_plan.number,
            title=chapter_plan.title,
            content=cleaned_prose,
            word_count=count_words(cleaned_prose),
            summary=chapter_plan.summary,
        )

    def write_author_note(self, config: BookConfig, blueprint: BookBlueprint) -> str:
        """Stage 3: Generate a publish-ready Author's Note / Closing Page."""
        system_prompt = (
            "You are a thoughtful book publisher crafting the closing 'Author & Publisher Note' "
            "for a newly published book. Keep it warm, genuine, and 150-250 words."
        )
        user_prompt = (
            f"Book Title: {blueprint.title}\n"
            f"Target Reader: {config.target_reader}\n"
            f"Author / Pen Name: {config.author_name}\n"
            f"Publishing Brand / Imprint: {config.brand_name}\n"
            f"Book Premise: {blueprint.story_premise}\n\n"
            "Write a warm closing note thanking the reader, reflecting briefly on the story/message "
            "of the book, and inviting them to explore more titles from "
            f"{config.brand_name}. Output pure prose only (no heading)."
        )
        return self.client.generate(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            max_tokens=1600,
            temperature=0.7,
        ).strip()

    def generate_full_book(
        self,
        config: BookConfig,
        on_stage: Optional[Callable[[str, float], None]] = None,
        on_blueprint: Optional[Callable[[BookBlueprint], None]] = None,
        on_chapter_stream: Optional[Callable[[int, str], None]] = None,
        on_chapter_done: Optional[Callable[[WrittenChapter], None]] = None,
        created_by: str = "",
    ) -> CompletedBook:
        """Run the full autonomous pipeline from (topic, target_reader) to CompletedBook."""
        if on_stage:
            on_stage("Stage 1/3: Discovering story concept & building chapter blueprint...", 0.05)

        blueprint = self.plan_book(config)
        if on_blueprint:
            on_blueprint(blueprint)

        written_chapters: list[WrittenChapter] = []
        total_chapters = len(blueprint.chapters)

        for idx, ch_plan in enumerate(blueprint.chapters):
            progress = 0.12 + (0.78 * (idx / max(1, total_chapters)))
            if on_stage:
                on_stage(
                    f"Stage 2/3: Writing Chapter {ch_plan.number}/{total_chapters} — {ch_plan.title}...",
                    progress,
                )

            def _stream_cb(partial: str, ch_num: int = ch_plan.number) -> None:
                if on_chapter_stream:
                    on_chapter_stream(ch_num, partial)

            written = self.write_chapter(
                config=config,
                blueprint=blueprint,
                chapter_plan=ch_plan,
                previous_chapters=written_chapters,
                stream_callback=_stream_cb if on_chapter_stream else None,
            )
            written_chapters.append(written)
            if on_chapter_done:
                on_chapter_done(written)

        if on_stage:
            on_stage("Stage 3/3: Polishing front matter, author's note & publishing files...", 0.94)

        author_note = self.write_author_note(config, blueprint)

        completed = CompletedBook(
            blueprint=blueprint,
            chapters=written_chapters,
            author_note=author_note,
            brand_name=config.brand_name,
            author_name=config.author_name,
            target_reader=config.target_reader,
            topic=config.topic,
            trim_size=config.trim_size,
            language=config.language,
            created_by=created_by,
        )

        if on_stage:
            on_stage("Complete! Your book is ready to download and publish.", 1.0)

        return completed


def slugify_title(title: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", title.lower()).strip("-")
    return slug[:60] or "untitled-book"


def save_book_to_disk(book: CompletedBook, base_dir: Path) -> Path:
    """Persist a CompletedBook as JSON so it can be reloaded or re-exported later."""
    base_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    folder = base_dir / f"{timestamp}_{slugify_title(book.blueprint.title)}"
    folder.mkdir(parents=True, exist_ok=True)
    payload = asdict(book)
    (folder / "book.json").write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    return folder


def load_book_from_json(json_path: Path) -> CompletedBook:
    """Restore a CompletedBook from a saved book.json file."""
    data = json.loads(json_path.read_text(encoding="utf-8"))
    bp_raw = data["blueprint"]
    chapters_plan = [ChapterPlan(**cp) for cp in bp_raw.get("chapters", [])]
    blueprint = BookBlueprint(
        title=bp_raw["title"],
        subtitle=bp_raw.get("subtitle", ""),
        book_type=bp_raw.get("book_type", "Fiction"),
        genre=bp_raw.get("genre", "General"),
        tone_guide=bp_raw.get("tone_guide", ""),
        story_premise=bp_raw.get("story_premise", ""),
        characters_or_themes=bp_raw.get("characters_or_themes", ""),
        dedication=bp_raw.get("dedication", ""),
        blurb=bp_raw.get("blurb", ""),
        keywords=bp_raw.get("keywords", []),
        categories=bp_raw.get("categories", []),
        chapters=chapters_plan,
        cover_tagline=bp_raw.get("cover_tagline", ""),
        cover_palette=bp_raw.get("cover_palette", ["#141E30", "#243B55", "#E2B04A"]),
        cover_motif=bp_raw.get("cover_motif", "celestial"),
    )
    written = [WrittenChapter(**ch) for ch in data.get("chapters", [])]
    return CompletedBook(
        blueprint=blueprint,
        chapters=written,
        author_note=data.get("author_note", ""),
        brand_name=data.get("brand_name", "Independent Publishing House"),
        author_name=data.get("author_name", "Editorial Studio"),
        target_reader=data.get("target_reader", "General"),
        topic=data.get("topic", ""),
        trim_size=data.get("trim_size", "6x9"),
        year=data.get("year", datetime.now().year),
        language=data.get("language", "English"),
        created_by=data.get("created_by", ""),
    )


def list_saved_books(base_dir: Path, owner_username: Optional[str] = None) -> list[tuple[Path, str, str]]:
    """Return list of (book_json_path, title, target_reader) newest first."""
    if not base_dir.exists():
        return []
    items: list[tuple[Path, str, str]] = []
    for folder in sorted(base_dir.iterdir(), reverse=True):
        json_file = folder / "book.json"
        if json_file.is_file():
            try:
                data = json.loads(json_file.read_text(encoding="utf-8"))
                if owner_username is not None and data.get("created_by", "") != owner_username:
                    continue
                title = data.get("blueprint", {}).get("title", folder.name)
                reader = data.get("target_reader", "")
                items.append((json_file, title, reader))
            except (OSError, json.JSONDecodeError):
                continue
    return items
