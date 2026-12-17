from __future__ import annotations

import html
import os
from pathlib import Path

import streamlit as st
from dotenv import load_dotenv

from auth import AdminPermissionError, AuthError, AuthManager, UserAccount
from book_agent import (
    AUDIENCE_PROFILES,
    BookWriterAgent,
    list_saved_books,
    load_book_from_json,
    save_book_to_disk,
    slugify_title,
)
from claude_client import ClaudeAPIError, ClaudeClient
from exporters import (
    export_cover_png,
    export_docx,
    export_epub,
    export_markdown,
    export_pdf,
    export_publishing_kit,
)
from models import BookBlueprint, BookConfig, CompletedBook, WrittenChapter

APP_DIR = Path(__file__).resolve().parent
for _env_name in (".env", "abc.env"):
    _env_path = APP_DIR / _env_name
    if _env_path.is_file():
        load_dotenv(_env_path, override=False)
load_dotenv(override=False)

SAVED_BOOKS_DIR = APP_DIR / "generated_books"
USERS_DB_PATH = APP_DIR / "users.db"

st.set_page_config(
    page_title="AI Book Publishing Studio (Claude)",
    page_icon="📚",
    layout="wide",
)

CUSTOM_CSS = """
<style>
.hero-banner {
    background: linear-gradient(135deg, #1b263b 0%, #2d3a54 60%, #415a77 100%);
    color: #ffffff;
    padding: 1.6rem 2rem;
    border-radius: 14px;
    margin-bottom: 1.25rem;
    box-shadow: 0 8px 24px rgba(15, 23, 42, 0.14);
}
.hero-banner h1 {
    margin: 0 0 0.35rem 0;
    font-size: 1.9rem;
    font-weight: 700;
}
.hero-banner p {
    margin: 0;
    opacity: 0.92;
    font-size: 1rem;
}
.book-card {
    background: #f8f6f1;
    border: 1px solid #e5dfd3;
    border-radius: 12px;
    padding: 1.25rem 1.4rem;
    margin-bottom: 1rem;
    color: #1f2937;
}
.chapter-reader {
    background: #fffdf9;
    border: 1px solid #e7e1d5;
    border-radius: 10px;
    padding: 1.8rem 2rem;
    font-family: Georgia, "Times New Roman", serif;
    line-height: 1.75;
    color: #1a1a1a;
    max-height: 620px;
    overflow-y: auto;
}
.login-header {
    background: linear-gradient(135deg, #1b263b 0%, #324a6d 100%);
    color: #ffffff;
    padding: 1.6rem 1.8rem;
    border-radius: 14px;
    text-align: center;
    margin-bottom: 1.2rem;
}
</style>
"""
st.markdown(CUSTOM_CSS, unsafe_allow_html=True)


def _get_export_bundle(book: CompletedBook) -> dict[str, bytes]:
    """Generate and cache cover image + export bytes for the active book."""
    cache_key = (
        f"{book.blueprint.title}|{book.total_words}|{book.trim_size}|"
        f"{book.brand_name}|{book.blueprint.cover_motif}|{'-'.join(book.blueprint.cover_palette)}"
    )
    if (
        st.session_state.get("_export_cache_key") != cache_key
        or "_export_bundle" not in st.session_state
    ):
        cover_png = export_cover_png(book)
        st.session_state["_export_bundle"] = {
            "cover": cover_png,
            "epub": export_epub(book, cover_png=cover_png),
            "pdf": export_pdf(book, cover_png=cover_png),
            "docx": export_docx(book, cover_png=cover_png),
            "md": export_markdown(book),
            "kit": export_publishing_kit(book),
        }
        st.session_state["_export_cache_key"] = cache_key
    return st.session_state["_export_bundle"]


def _render_login_page(auth: AuthManager) -> None:
    """Render ONLY the login screen for unauthenticated visitors (no public signup)."""
    _, center_col, _ = st.columns([1, 1.35, 1])
    with center_col:
        st.markdown(
            """
            <div class="login-header">
              <h1 style="margin:0 0 0.3rem 0;font-size:1.75rem;">📚 AI Book Publishing Studio</h1>
              <p style="margin:0;opacity:0.9;">Authorized Sign-In Only — Accounts are provisioned by an Administrator</p>
            </div>
            """,
            unsafe_allow_html=True,
        )

        with st.form("login_form"):
            identifier = st.text_input("Username or Email", placeholder="Enter your username or email")
            password = st.text_input("Password", type="password", placeholder="Enter your password")
            login_submitted = st.form_submit_button("🔐 Sign In", type="primary", use_container_width=True)

        if login_submitted:
            try:
                user = auth.authenticate(identifier, password)
                st.session_state["current_user_id"] = user.id
                st.session_state["active_page"] = "studio"
                st.rerun()
            except AuthError as exc:
                st.error(str(exc))

        st.caption("Need an account? Contact your workspace administrator.")


def _render_admin_panel(auth: AuthManager, current_user: UserAccount) -> None:
    """Admin-only panel for creating and managing user accounts."""
    if current_user.role != "admin":
        st.error("Access denied: only administrators can access the Admin Panel.")
        return

    st.markdown(
        """
        <div class="hero-banner">
          <h1>🛡️ Admin Panel — Account Management</h1>
          <p>Only logged-in administrators can create new accounts, manage access, or reset user passwords.</p>
        </div>
        """,
        unsafe_allow_html=True,
    )

    if auth.has_only_default_admin_password():
        st.warning(
            "Security notice: the default `admin` account is still using the initial bootstrap password. "
            "Please update your password below."
        )

    col_create, col_pw = st.columns([1.25, 1])

    with col_create:
        st.subheader("➕ Create New Account")
        with st.form("admin_create_user_form", clear_on_submit=True):
            new_username = st.text_input("Username", placeholder="e.g. editor_riya")
            new_email = st.text_input("Email", placeholder="e.g. riya@yourbrand.com")
            new_password = st.text_input("Initial Password", type="password", placeholder="Minimum 6 characters")
            new_role = st.selectbox("Account Role", ["user", "admin"], index=0)
            create_btn = st.form_submit_button("Create Account", type="primary", use_container_width=True)

        if create_btn:
            try:
                created = auth.create_user_by_admin(
                    acting_admin_id=current_user.id,
                    username=new_username,
                    email=new_email,
                    password=new_password,
                    role=new_role,
                )
                st.success(f"Account created for **{created.username}** (`{created.role}`).")
            except (AuthError, AdminPermissionError) as exc:
                st.error(str(exc))

    with col_pw:
        st.subheader("🔑 Change My Admin Password")
        with st.form("admin_change_own_pw", clear_on_submit=True):
            cur_pw = st.text_input("Current Password", type="password")
            nxt_pw = st.text_input("New Password", type="password", placeholder="Minimum 6 characters")
            cnf_pw = st.text_input("Confirm New Password", type="password")
            pw_btn = st.form_submit_button("Update My Password", use_container_width=True)

        if pw_btn:
            if nxt_pw != cnf_pw:
                st.error("New passwords do not match.")
            else:
                try:
                    auth.change_own_password(current_user.id, cur_pw, nxt_pw)
                    st.success("Your admin password has been updated.")
                except AuthError as exc:
                    st.error(str(exc))

    st.divider()
    st.subheader("👥 Existing Accounts")
    try:
        users = auth.list_users_by_admin(current_user.id)
    except AdminPermissionError as exc:
        st.error(str(exc))
        return

    for u in users:
        status_badge = "🟢 Active" if u.is_active else "🔴 Disabled"
        role_badge = "🛡️ ADMIN" if u.role == "admin" else "👤 USER"
        with st.expander(f"{role_badge} • **{u.username}** ({u.email}) — {status_badge}"):
            st.caption(f"User ID: {u.id} | Created by: {u.created_by or '—'} | Created: {u.created_at}")
            c1, c2, c3 = st.columns([1.2, 1.8, 1])

            with c1:
                if u.id != current_user.id:
                    toggle_label = "Disable Account" if u.is_active else "Activate Account"
                    if st.button(toggle_label, key=f"toggle_{u.id}", use_container_width=True):
                        try:
                            auth.set_user_active_by_admin(current_user.id, u.id, not u.is_active)
                            st.rerun()
                        except (AuthError, AdminPermissionError) as exc:
                            st.error(str(exc))
                else:
                    st.info("Current session")

            with c2:
                reset_pw = st.text_input(
                    "New password",
                    type="password",
                    key=f"reset_pw_input_{u.id}",
                    placeholder="Min 6 chars",
                    label_visibility="collapsed",
                )
                if st.button("Reset Password", key=f"reset_pw_btn_{u.id}", use_container_width=True):
                    try:
                        auth.reset_password_by_admin(current_user.id, u.id, reset_pw)
                        st.success(f"Password reset for {u.username}.")
                    except (AuthError, AdminPermissionError) as exc:
                        st.error(str(exc))

            with c3:
                if u.id != current_user.id:
                    if st.button("🗑️ Delete", key=f"del_{u.id}", use_container_width=True):
                        try:
                            auth.delete_user_by_admin(current_user.id, u.id)
                            st.rerun()
                        except (AuthError, AdminPermissionError) as exc:
                            st.error(str(exc))


def _render_sidebar(auth: AuthManager, current_user: UserAccount) -> dict:
    with st.sidebar:
        role_label = "Administrator" if current_user.role == "admin" else "Author Account"
        st.markdown(f"### 👤 {current_user.username}")
        st.caption(f"Role: **{role_label}** ({current_user.email})")

        if st.button("🚪 Sign Out", use_container_width=True):
            for key in ("current_user_id", "active_page", "active_book", "_export_bundle", "_export_cache_key"):
                st.session_state.pop(key, None)
            st.rerun()

        if current_user.role == "admin":
            st.divider()
            nav_choice = st.radio(
                "Workspace View",
                ["📚 Book Publishing Studio", "🛡️ Admin Panel"],
                index=0 if st.session_state.get("active_page", "studio") == "studio" else 1,
            )
            st.session_state["active_page"] = "admin" if nav_choice.startswith("🛡️") else "studio"
        else:
            st.session_state["active_page"] = "studio"
            with st.expander("🔐 Change My Password"):
                with st.form("user_change_pw", clear_on_submit=True):
                    cur_pw = st.text_input("Current Password", type="password")
                    new_pw = st.text_input("New Password", type="password")
                    if st.form_submit_button("Update Password", use_container_width=True):
                        try:
                            auth.change_own_password(current_user.id, cur_pw, new_pw)
                            st.success("Password updated.")
                        except AuthError as exc:
                            st.error(str(exc))

        if st.session_state.get("active_page") == "admin":
            return {}

        st.divider()
        st.header("🔑 Claude & Brand Settings")

        provider_label = st.selectbox(
            "API Provider Format",
            [
                "OpenAI-Compatible (/chat/completions)",
                "Anthropic Direct (/v1/messages)",
            ],
            index=0,
            help="Use OpenAI-Compatible for OpenRouter, LiteLLM, custom gateways, or OpenAI-compatible Claude proxies.",
        )
        provider_mode = (
            "openai" if provider_label.startswith("OpenAI-Compatible") else "anthropic"
        )

        env_base_url = (
            os.getenv("OPENAI_BASE_URL")
            or os.getenv("API_BASE_URL")
            or os.getenv("BASE_URL")
            or os.getenv("ANTHROPIC_BASE_URL")
            or ""
        )
        if provider_mode == "openai":
            base_url = st.text_input(
                "OpenAI-Compatible Base URL",
                value=env_base_url or "http://localhost:20128/v1",
                placeholder="http://localhost:20128/v1",
                help="Endpoint base URL (default: http://localhost:20128/v1 for local OmniRoute, or any OpenAI-compatible provider URL). Can also be set as OPENAI_BASE_URL in abc.env.",
            )
        else:
            base_url = st.text_input(
                "Anthropic Base URL",
                value=env_base_url or "https://api.anthropic.com",
                placeholder="https://api.anthropic.com",
            )

        env_key = (
            os.getenv("ANTHROPIC_API_KEY")
            or os.getenv("OPENAI_API_KEY")
            or os.getenv("CLAUDE_API_KEY")
            or ""
        )
        api_key = st.text_input(
            "API Key",
            value=env_key,
            type="password",
            placeholder="sk-...",
            help="Loaded automatically from abc.env, .env, or environment.",
        )
        if env_key:
            st.caption("✅ API key loaded from environment / `abc.env`")

        env_model = (
            os.getenv("CLAUDE_MODEL")
            or os.getenv("OPENAI_MODEL")
            or os.getenv("MODEL")
            or ""
        )
        model_choices = [
            "antigravity/claude-opus-4-6-thinking",
            "antigravity/claude-sonnet-4-6",
            "anthropic/claude-sonnet-4.5",
            "claude-sonnet-4-6",
            "anthropic/claude-3.7-sonnet",
            "claude-opus-4-6",
            "claude-haiku-4-5",
            "Custom model ID...",
        ]
        default_model_idx = (
            model_choices.index(env_model)
            if env_model in model_choices
            else (len(model_choices) - 1 if env_model else 0)
        )
        selected_model = st.selectbox("Claude Model", model_choices, index=default_model_idx)
        if selected_model == "Custom model ID...":
            model_id = st.text_input(
                "Custom Model ID",
                value=env_model or "antigravity/claude-opus-4-6-thinking",
                help="Enter the exact model ID expected by your OpenAI-compatible provider.",
            )
        else:
            model_id = selected_model

        if st.button("🔌 Test API Connection", use_container_width=True):
            try:
                test_client = ClaudeClient(
                    api_key=api_key,
                    model=model_id,
                    provider_mode=provider_mode,
                    base_url=base_url,
                    timeout_seconds=45,
                    max_retries=1,
                )
                reply = test_client.generate(
                    system_prompt="Reply with only the word OK.",
                    user_prompt="Connection check.",
                    max_tokens=1024,
                    temperature=1.0,
                )
                st.success(f"Connected! Model replied: {reply[:40]}")
            except Exception as exc:
                st.error(f"Connection failed: {exc}")

        st.divider()
        st.subheader("🏷️ Your Book Brand")
        brand_name = st.text_input("Brand / Imprint Name", value="Krushi Books")
        author_name = st.text_input("Author / Pen Name", value="Krushi Editorial Studio")

        st.divider()
        st.subheader("📖 Format & Length")
        length_preset = st.selectbox(
            "Book Length",
            [
                "Short Book (5 chapters)",
                "Standard Book (8 chapters)",
                "Full Novel / Guide (12 chapters)",
            ],
            index=1,
        )
        chapter_map = {
            "Short Book (5 chapters)": 5,
            "Standard Book (8 chapters)": 8,
            "Full Novel / Guide (12 chapters)": 12,
        }
        chapter_count = chapter_map[length_preset]

        words_per_chapter = st.slider(
            "Approx. Words per Chapter",
            min_value=500,
            max_value=2500,
            value=1100,
            step=100,
        )
        trim_size = st.selectbox(
            "Print Trim Size (PDF & DOCX)",
            ["6x9", "5.5x8.5", "8.5x11", "A5"],
            index=0,
            help="6x9 is the most popular Amazon KDP trade paperback size.",
        )
        language = st.text_input("Book Language", value="English")

        st.divider()
        st.subheader("🗂️ Saved Books Library")
        owner_filter = None if current_user.role == "admin" else current_user.username
        saved = list_saved_books(SAVED_BOOKS_DIR, owner_username=owner_filter)
        if not saved:
            st.caption("Generated books will appear here automatically.")
        else:
            for json_path, title, reader in saved[:10]:
                label = f"📘 {title[:30]}{'…' if len(title) > 30 else ''}"
                if st.button(label, key=f"load_{json_path}", use_container_width=True, help=f"Reader: {reader}"):
                    st.session_state["active_book"] = load_book_from_json(json_path)
                    st.session_state.pop("_export_bundle", None)
                    st.rerun()

    return {
        "api_key": api_key,
        "model": model_id,
        "provider_mode": provider_mode,
        "base_url": base_url.strip(),
        "brand_name": brand_name.strip() or "Independent Publishing House",
        "author_name": author_name.strip() or "Editorial Studio",
        "chapter_count": chapter_count,
        "words_per_chapter": words_per_chapter,
        "trim_size": trim_size,
        "language": language.strip() or "English",
    }


def _render_completed_book(book: CompletedBook) -> None:
    bp = book.blueprint
    bundle = _get_export_bundle(book)
    file_slug = slugify_title(bp.title)

    subtitle_block = (
        f'<div style="font-style:italic;color:#4b5563;margin-bottom:0.5rem;">{html.escape(bp.subtitle)}</div>'
        if bp.subtitle
        else ""
    )

    col_cover, col_info = st.columns([1, 2.3])
    with col_cover:
        st.image(bundle["cover"], caption="AI-Designed Front Cover (1600×2560)", use_container_width=True)
    with col_info:
        st.markdown(
            f"""
            <div class="book-card">
              <div style="font-size:0.85rem;text-transform:uppercase;letter-spacing:0.08em;color:#6b7280;">
                {html.escape(bp.book_type)} • {html.escape(bp.genre)} • For {html.escape(book.target_reader)}
              </div>
              <h2 style="margin:0.25rem 0 0.2rem 0;">{html.escape(bp.title)}</h2>
              {subtitle_block}
              <div style="font-size:0.95rem;color:#374151;margin-bottom:0.8rem;">
                By <strong>{html.escape(book.author_name)}</strong> • Published by <strong>{html.escape(book.brand_name)}</strong> •
                <strong>{len(book.chapters)}</strong> Chapters • <strong>{book.total_words:,}</strong> Words
              </div>
              <div style="font-size:0.92rem;color:#4b5563;line-height:1.55;">
                {html.escape(bp.story_premise)}
              </div>
            </div>
            """,
            unsafe_allow_html=True,
        )

    st.subheader("⬇️ Ready-to-Publish Downloads (All Include Cover Page)")
    d0, d1, d2, d3, d4, d5 = st.columns(6)
    with d0:
        st.download_button(
            "🎨 Cover (PNG)",
            data=bundle["cover"],
            file_name=f"{file_slug}_cover.png",
            mime="image/png",
            use_container_width=True,
            help="High-res 1600×2560 front cover for KDP eBook & marketing.",
        )
    with d1:
        st.download_button(
            "📱 EPUB eBook",
            data=bundle["epub"],
            file_name=f"{file_slug}.epub",
            mime="application/epub+zip",
            use_container_width=True,
            type="primary",
            help="Includes Cover Page. Ready for Amazon KDP, Apple Books, Kobo & Google Play.",
        )
    with d2:
        st.download_button(
            f"🖨️ PDF ({book.trim_size})",
            data=bundle["pdf"],
            file_name=f"{file_slug}_{book.trim_size}.pdf",
            mime="application/pdf",
            use_container_width=True,
            help="Includes Cover Page on Page 1, title, copyright & page numbers.",
        )
    with d3:
        st.download_button(
            "📝 Word (.docx)",
            data=bundle["docx"],
            file_name=f"{file_slug}.docx",
            mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            use_container_width=True,
            help="Editable formatted manuscript with Cover Page on Page 1.",
        )
    with d4:
        st.download_button(
            "📄 Markdown",
            data=bundle["md"],
            file_name=f"{file_slug}.md",
            mime="text/markdown",
            use_container_width=True,
        )
    with d5:
        st.download_button(
            "🚀 KDP Kit",
            data=bundle["kit"],
            file_name=f"{file_slug}_publishing_kit.txt",
            mime="text/plain",
            use_container_width=True,
            help="Back-cover blurb, 7 KDP keywords, and bookstore categories.",
        )

    tab_read, tab_cover, tab_blueprint, tab_kit = st.tabs(
        ["📖 Read Full Book", "🎨 Cover Page Details", "🧭 Story Concept & Outline", "📣 Store Listing & Blurb"]
    )

    with tab_read:
        chapter_labels = [f"Chapter {c.number}: {c.title} ({c.word_count:,} words)" for c in book.chapters]
        selected_idx = st.selectbox(
            "Jump to Chapter",
            range(len(chapter_labels)),
            format_func=lambda i: chapter_labels[i],
        )
        ch = book.chapters[selected_idx]
        paragraphs_html = "".join(
            '<p style="text-align:center;letter-spacing:0.3em;color:#666;">* * *</p>'
            if p.strip() == "* * *"
            else f"<p>{html.escape(p.strip())}</p>"
            for p in ch.content.split("\n\n")
            if p.strip()
        )
        st.markdown(
            f"""
            <div class="chapter-reader">
              <div style="text-align:center;font-size:0.85rem;letter-spacing:0.15em;color:#666;text-transform:uppercase;">
                Chapter {ch.number}
              </div>
              <h2 style="text-align:center;margin-top:0.2rem;margin-bottom:1.5rem;">{html.escape(ch.title)}</h2>
              {paragraphs_html}
            </div>
            """,
            unsafe_allow_html=True,
        )

    with tab_cover:
        cc1, cc2 = st.columns([1, 1.4])
        with cc1:
            st.image(bundle["cover"], width=360)
        with cc2:
            st.markdown(f"**Front Cover Tagline:** {bp.cover_tagline or '(Auto-generated from genre)'}")
            st.markdown(f"**Artwork Motif:** `{bp.cover_motif}`")
            st.markdown(f"**Color Palette:** `{'`  `'.join(bp.cover_palette)}`")
            st.info(
                "This cover is automatically embedded as Page 1 in your downloadable **EPUB**, "
                "**PDF**, and **DOCX** files, and can also be downloaded separately as a 1600×2560 PNG."
            )

    with tab_blueprint:
        st.markdown(f"**Premise:** {bp.story_premise}")
        st.markdown(f"**Tone & Voice:** {bp.tone_guide}")
        st.markdown(f"**Characters / Core Themes:** {bp.characters_or_themes}")
        st.markdown(f"**Dedication:** *{bp.dedication}*")
        st.divider()
        for cp in bp.chapters:
            with st.expander(f"Chapter {cp.number}: {cp.title}"):
                st.write(cp.summary)
                if cp.key_beats:
                    for beat in cp.key_beats:
                        st.markdown(f"- {beat}")

    with tab_kit:
        st.markdown("#### Back-Cover / Store Blurb")
        st.info(bp.blurb)
        c1, c2 = st.columns(2)
        with c1:
            st.markdown("#### Suggested Categories")
            for cat in bp.categories:
                st.markdown(f"- {cat}")
        with c2:
            st.markdown("#### 7 Amazon KDP Search Keywords")
            for kw in bp.keywords[:7]:
                st.code(kw, language=None)
        st.markdown("#### Author & Publisher Note")
        st.write(book.author_note)


def _render_studio(settings: dict, current_user: UserAccount) -> None:
    st.markdown(
        """
        <div class="hero-banner">
          <h1>📚 AI Book Publishing Agent</h1>
          <p>Enter only your <strong>topic</strong> and <strong>target reader</strong> — Claude invents the story, designs the cover page, writes the entire book, and compiles ready-to-publish EPUB, PDF &amp; DOCX files.</p>
        </div>
        """,
        unsafe_allow_html=True,
    )

    if "topic_input" not in st.session_state:
        st.session_state["topic_input"] = ""

    with st.expander("💡 Need inspiration? Click a sample topic", expanded=False):
        s1, s2, s3 = st.columns(3)
        if s1.button("Clockwork Bakery (Kids)", use_container_width=True):
            st.session_state["topic_input"] = "A curious kid discovers a secret clockwork city hidden beneath their grandfather's bakery."
            st.session_state["reader_preset"] = "Kids (Ages 5–8)"
        if s2.button("Shadow Academy (Teenagers)", use_container_width=True):
            st.session_state["topic_input"] = "A scholarship student at a boarding school realizes the library's locked wing predicts future tragedies."
            st.session_state["reader_preset"] = "Teenagers / YA (Ages 13–17)"
        if s3.button("Calm Mind Rituals (Adults)", use_container_width=True):
            st.session_state["topic_input"] = "Ancient morning habits and mindful living principles for busy modern professionals."
            st.session_state["reader_preset"] = "Adults (18+)"

    reader_options = [*AUDIENCE_PROFILES.keys(), "Custom..."]
    default_reader = st.session_state.get("reader_preset", "Teenagers / YA (Ages 13–17)")
    default_idx = reader_options.index(default_reader) if default_reader in reader_options else 2

    with st.form("book_generator_form"):
        col_topic, col_reader = st.columns([2, 1])
        with col_topic:
            topic = st.text_area(
                "1. What is the book topic or idea?",
                value=st.session_state["topic_input"],
                height=105,
                placeholder="e.g., A lonely lighthouse keeper who receives bottled letters from 100 years in the future...",
            )
        with col_reader:
            reader_choice = st.selectbox(
                "2. Who is the reader?",
                reader_options,
                index=default_idx,
            )
            custom_reader = ""
            if reader_choice == "Custom...":
                custom_reader = st.text_input(
                    "Describe your target reader",
                    placeholder="e.g., First-time entrepreneurs in their 20s",
                )

        submitted = st.form_submit_button(
            "✨ Find Story, Design Cover & Write Entire Book",
            type="primary",
            use_container_width=True,
        )

    if submitted:
        st.session_state["topic_input"] = topic
        target_reader = custom_reader.strip() if reader_choice == "Custom..." else reader_choice

        if not topic.strip():
            st.error("Please enter a book topic first.")
        elif not target_reader:
            st.error("Please describe your target reader.")
        elif not settings["api_key"].strip():
            st.error(
                "Please enter your API Key in the left sidebar (or set ANTHROPIC_API_KEY in abc.env)."
            )
        else:
            config = BookConfig(
                topic=topic.strip(),
                target_reader=target_reader,
                api_key=settings["api_key"],
                model=settings["model"],
                provider_mode=settings["provider_mode"],
                base_url=settings["base_url"],
                brand_name=settings["brand_name"],
                author_name=settings["author_name"],
                chapter_count=settings["chapter_count"],
                words_per_chapter=settings["words_per_chapter"],
                trim_size=settings["trim_size"],
                language=settings["language"],
            )

            status_box = st.empty()
            progress_bar = st.progress(0.0)
            blueprint_container = st.container()
            stream_header = st.empty()
            stream_preview = st.empty()

            def _on_stage(message: str, frac: float) -> None:
                status_box.info(f"🤖 {message}")
                progress_bar.progress(min(1.0, max(0.0, frac)))

            def _on_blueprint(bp: BookBlueprint) -> None:
                with blueprint_container:
                    st.success(f"Story & Cover Concept Discovered: **{bp.title}** ({bp.book_type} — {bp.genre})")
                    with st.expander("📋 View Discovered Story & Chapter Outline", expanded=False):
                        st.write(bp.story_premise)
                        for cp in bp.chapters:
                            st.markdown(f"**Chapter {cp.number}: {cp.title}** — {cp.summary}")

            def _on_stream(ch_num: int, partial_text: str) -> None:
                stream_header.markdown(f"**Live Drafting — Chapter {ch_num}**")
                tail = partial_text[-2200:] if len(partial_text) > 2200 else partial_text
                stream_preview.markdown(tail)

            def _on_chapter_done(ch: WrittenChapter) -> None:
                stream_header.markdown(
                    f"✅ Completed **Chapter {ch.number}: {ch.title}** ({ch.word_count:,} words)"
                )

            try:
                client = ClaudeClient(
                    api_key=config.api_key,
                    model=config.model,
                    provider_mode=config.provider_mode,
                    base_url=config.base_url,
                )
                agent = BookWriterAgent(client)
                completed_book = agent.generate_full_book(
                    config=config,
                    on_stage=_on_stage,
                    on_blueprint=_on_blueprint,
                    on_chapter_stream=_on_stream,
                    on_chapter_done=_on_chapter_done,
                    created_by=current_user.username,
                )
                saved_dir = save_book_to_disk(completed_book, SAVED_BOOKS_DIR)
                st.session_state["active_book"] = completed_book
                st.session_state.pop("_export_bundle", None)
                status_box.success(
                    f"🎉 Book & Cover finished ({completed_book.total_words:,} words) and saved to `{saved_dir.name}`!"
                )
                stream_preview.empty()
            except ClaudeAPIError as exc:
                st.error(f"Claude API Error: {exc}")
            except Exception as exc:
                st.error(f"Unexpected error while creating the book: {exc}")

    if "active_book" in st.session_state:
        st.divider()
        _render_completed_book(st.session_state["active_book"])


def main() -> None:
    auth = AuthManager(USERS_DB_PATH)
    auth.ensure_initial_admin()

    user_id = st.session_state.get("current_user_id")
    current_user = auth.get_user_by_id(user_id) if user_id else None

    if current_user is None or not current_user.is_active:
        st.session_state.pop("current_user_id", None)
        _render_login_page(auth)
        return

    settings = _render_sidebar(auth, current_user)
    if st.session_state.get("active_page") == "admin" and current_user.role == "admin":
        _render_admin_panel(auth, current_user)
    else:
        _render_studio(settings, current_user)


if __name__ == "__main__":
    main()
