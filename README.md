# AI Book Publishing Agent (Python + Streamlit + Claude)

An autonomous AI book-writing and publishing studio built with **Python**, **Streamlit**, and **Claude** (supporting both OpenAI-compatible gateways and Anthropic direct APIs), protected by a **Login-Only Gate** and **Admin-Only Account Management**.

Enter **only the book topic** and **who the reader is** (`Kids`, `Middle Grade`, `Teenagers / YA`, `Adults`, `All Ages`, or `Custom`) — the agent discovers the story/concept, designs a custom front cover, plans all chapters, writes the entire book with chapter-to-chapter continuity, and compiles **ready-to-publish** files:

- **Front Cover (`.png`)** — High-resolution `1600×2560` AI-designed book cover embedded automatically into your EPUB, PDF, and DOCX files.
- **EPUB eBook (`.epub`)** — Standards-compliant EPUB 3.0 + NCX with cover page, title page, copyright page, and chapters for Amazon KDP, Apple Books, Kobo, and Google Play Books.
- **Print-Ready PDF (`.pdf`)** — Formatted paperback interior (`6"×9"`, `5.5"×8.5"`, `8.5"×11"`, or `A5`) with full-bleed cover page, title page, copyright page, dedication, table of contents, running headers, and page numbers.
- **Word Manuscript (`.docx`)** — Print-sized OpenXML `.docx` with cover page, heading styles, page breaks, and page numbers.
- **Markdown (`.md`) & KDP Publishing Kit (`.txt`)** — Full manuscript plus back-cover blurb, 7 KDP search keywords, and bookstore categories.

## Authentication & Admin Panel

- Visitors see **only the Login page** (no public sign-up).
- Only a logged-in **Administrator** can open the **🛡️ Admin Panel** to create accounts, activate/disable users, reset passwords, or delete accounts.
- On first startup (when `users.db` has no admin yet), an initial admin is created from `ADMIN_USERNAME` / `ADMIN_PASSWORD` in `.env`/`abc.env` (defaulting to `admin` / `Admin@1234` — update it immediately inside the Admin Panel).

## Setup & Run

1. Install dependencies:
   ```bash
   pip install -r requirements.txt
   ```

2. Configure `abc.env` or `.env`:
   ```env
   ANTHROPIC_API_KEY=your-api-key-here
   OPENAI_BASE_URL=https://your-provider-base-url/v1
   CLAUDE_MODEL=your-model-id
   ```

3. Start the Streamlit app (restart fresh if it was already running):
   ```bash
   streamlit run app.py
   ```
"# Book-wirter-agent" 
