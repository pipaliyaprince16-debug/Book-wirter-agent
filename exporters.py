from __future__ import annotations

import html
import io
import re
import uuid
import zipfile
from xml.sax.saxutils import escape as xml_escape

from reportlab.lib.enums import TA_CENTER, TA_JUSTIFY, TA_LEFT
from reportlab.lib.pagesizes import A5, inch
from reportlab.lib.styles import ParagraphStyle
from reportlab.platypus import (
    BaseDocTemplate,
    Frame,
    Image as RLImage,
    NextPageTemplate,
    PageBreak,
    PageTemplate,
    Paragraph,
    Spacer,
)

from cover_generator import generate_cover_png
from models import CompletedBook

TRIM_SIZES: dict[str, tuple[float, float]] = {
    "6x9": (6.0 * inch, 9.0 * inch),
    "5.5x8.5": (5.5 * inch, 8.5 * inch),
    "8.5x11": (8.5 * inch, 11.0 * inch),
    "A5": A5,
}

# Twips (1 inch = 1440 twips) for DOCX page size
DOCX_TRIM_TWIPS: dict[str, tuple[int, int]] = {
    "6x9": (8640, 12960),
    "5.5x8.5": (7920, 12240),
    "8.5x11": (12240, 15840),
    "A5": (8391, 11906),
}

LANGUAGE_CODES: dict[str, str] = {
    "english": "en",
    "spanish": "es",
    "french": "fr",
    "german": "de",
    "italian": "it",
    "portuguese": "pt",
    "hindi": "hi",
}


def _lang_code(language: str) -> str:
    return LANGUAGE_CODES.get(language.strip().lower(), "en")


def _split_paragraphs(text: str) -> list[str]:
    """Split chapter prose into clean non-empty paragraphs."""
    normalized = text.replace("\r\n", "\n").strip()
    blocks = re.split(r"\n\s*\n", normalized)
    result: list[str] = []
    for block in blocks:
        # Handle single-newline lines within prose gracefully
        lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
        if not lines:
            continue
        if len(lines) == 1 and re.match(r"^(\*\s*\*\s*\*|---|###)$", lines[0]):
            result.append("* * *")
        else:
            result.append(" ".join(lines))
    return result


def _inline_md_to_html(text: str) -> str:
    """Safely escape text and convert simple **bold** / *italic* markdown to XHTML."""
    escaped = html.escape(text, quote=False)
    escaped = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", escaped)
    escaped = re.sub(r"\*(.+?)\*", r"<em>\1</em>", escaped)
    return escaped


def _inline_md_to_rl_xml(text: str) -> str:
    """Safely escape text and convert simple **bold** / *italic* markdown for ReportLab."""
    escaped = xml_escape(text)
    escaped = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", escaped)
    escaped = re.sub(r"\*(.+?)\*", r"<i>\1</i>", escaped)
    return escaped


def _strip_md_markers(text: str) -> str:
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)
    text = re.sub(r"\*(.+?)\*", r"\1", text)
    return text


# ---------------------------------------------------------------------------
# 1. EPUB 3.0 + NCX EXPORTER (Amazon KDP / Apple Books / Kobo Ready)
# ---------------------------------------------------------------------------

EPUB_CSS = """\
body {
  font-family: Georgia, "Times New Roman", serif;
  font-size: 1em;
  line-height: 1.6;
  margin: 5%;
  color: #1a1a1a;
}
h1, h2, h3 {
  font-family: Georgia, "Times New Roman", serif;
  font-weight: normal;
  text-align: center;
  line-height: 1.25;
}
.title-page {
  text-align: center;
  margin-top: 22%;
}
.book-title {
  font-size: 2.1em;
  letter-spacing: 0.03em;
  margin-bottom: 0.4em;
}
.book-subtitle {
  font-size: 1.15em;
  font-style: italic;
  color: #444;
  margin-bottom: 2.5em;
}
.book-author {
  font-size: 1.1em;
  letter-spacing: 0.08em;
  text-transform: uppercase;
  margin-top: 2em;
}
.book-imprint {
  font-size: 0.9em;
  color: #555;
  margin-top: 3em;
}
.copyright-page {
  font-size: 0.85em;
  line-height: 1.5;
  margin-top: 40%;
  color: #333;
}
.dedication-page {
  text-align: center;
  font-style: italic;
  margin-top: 30%;
  font-size: 1.05em;
}
.chapter-kicker {
  text-align: center;
  font-size: 0.85em;
  letter-spacing: 0.16em;
  text-transform: uppercase;
  color: #555;
  margin-top: 12%;
  margin-bottom: 0.4em;
}
.chapter-title {
  text-align: center;
  font-size: 1.55em;
  margin-top: 0;
  margin-bottom: 2em;
}
p {
  margin: 0;
  text-indent: 1.5em;
  text-align: justify;
}
p.first {
  text-indent: 0;
}
p.scene-break {
  text-indent: 0;
  text-align: center;
  margin: 1.3em 0;
  letter-spacing: 0.35em;
  color: #555;
}
.about-box p {
  text-indent: 0;
  margin-bottom: 0.9em;
}
nav#toc ol {
  list-style-type: none;
  padding-left: 0;
}
nav#toc li {
  margin: 0.5em 0;
}
nav#toc a {
  text-decoration: none;
  color: #1a1a1a;
}
"""


def _wrap_xhtml(title: str, body_html: str, lang: str = "en") -> str:
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        "<!DOCTYPE html>\n"
        f'<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" xml:lang="{lang}">\n'
        "<head>\n"
        f"  <title>{html.escape(title)}</title>\n"
        '  <link rel="stylesheet" type="text/css" href="style.css" />\n'
        "</head>\n"
        "<body>\n"
        f"{body_html}\n"
        "</body>\n"
        "</html>\n"
    )


def export_cover_png(book: CompletedBook) -> bytes:
    """Render and return the book's front cover as a 1600x2560 PNG."""
    return generate_cover_png(book)


def export_epub(book: CompletedBook, cover_png: bytes | None = None) -> bytes:
    """Compile the CompletedBook into a standards-compliant EPUB 3.0 archive with Cover Page."""
    bp = book.blueprint
    lang = _lang_code(book.language)
    book_uuid = f"urn:uuid:{uuid.uuid4()}"
    cover_bytes = cover_png if cover_png is not None else generate_cover_png(book)

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        # 1. mimetype MUST be first and stored uncompressed
        zf.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)

        # 2. META-INF/container.xml
        container_xml = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">\n'
            "  <rootfiles>\n"
            '    <rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>\n'
            "  </rootfiles>\n"
            "</container>\n"
        )
        zf.writestr("META-INF/container.xml", container_xml)

        # 3. Stylesheet & Cover Image
        zf.writestr("OEBPS/style.css", EPUB_CSS)
        zf.writestr("OEBPS/images/cover.png", cover_bytes)

        cover_body = (
            '<div style="text-align:center;margin:0;padding:0;">\n'
            f'  <img src="images/cover.png" alt="{html.escape(bp.title)} Cover" '
            'style="max-width:100%;max-height:100vh;height:auto;" />\n'
            "</div>"
        )
        zf.writestr("OEBPS/cover.xhtml", _wrap_xhtml(f"{bp.title} — Cover", cover_body, lang))

        # 4. Front matter
        subtitle_html = (
            f'<div class="book-subtitle">{html.escape(bp.subtitle)}</div>'
            if bp.subtitle
            else ""
        )
        title_body = (
            '<div class="title-page">\n'
            f'  <h1 class="book-title">{html.escape(bp.title)}</h1>\n'
            f"  {subtitle_html}\n"
            f'  <div class="book-author">{html.escape(book.author_name)}</div>\n'
            f'  <div class="book-imprint">{html.escape(book.brand_name)}</div>\n'
            "</div>"
        )
        zf.writestr("OEBPS/title.xhtml", _wrap_xhtml(bp.title, title_body, lang))

        copyright_body = (
            '<div class="copyright-page">\n'
            f"  <p class=\"first\"><strong>{html.escape(bp.title)}</strong></p>\n"
            f"  <p class=\"first\">Copyright &#169; {book.year} {html.escape(book.author_name)}</p>\n"
            f"  <p class=\"first\">Published by {html.escape(book.brand_name)}</p>\n"
            '  <p class="first">All rights reserved. No part of this publication may be reproduced, '
            "distributed, or transmitted in any form without prior written permission of the publisher, "
            "except for brief quotations in reviews.</p>\n"
            '  <p class="first">ISBN: [Insert ISBN before distribution]</p>\n'
            "</div>"
        )
        zf.writestr("OEBPS/copyright.xhtml", _wrap_xhtml("Copyright", copyright_body, lang))

        dedication_body = (
            '<div class="dedication-page">\n'
            f'  <p class="first">{html.escape(bp.dedication)}</p>\n'
            "</div>"
        )
        zf.writestr("OEBPS/dedication.xhtml", _wrap_xhtml("Dedication", dedication_body, lang))

        # 5. Chapters
        chapter_files: list[tuple[str, str, str]] = []
        for ch in book.chapters:
            filename = f"chapter_{ch.number:02d}.xhtml"
            paras = _split_paragraphs(ch.content)
            para_html_lines: list[str] = []
            is_first_para = True
            for p in paras:
                if p == "* * *":
                    para_html_lines.append('  <p class="scene-break">* * *</p>')
                    is_first_para = True
                else:
                    cls = ' class="first"' if is_first_para else ""
                    para_html_lines.append(f"  <p{cls}>{_inline_md_to_html(p)}</p>")
                    is_first_para = False

            ch_body = (
                f'<div class="chapter-kicker">Chapter {ch.number}</div>\n'
                f'<h1 class="chapter-title">{html.escape(ch.title)}</h1>\n'
                + "\n".join(para_html_lines)
            )
            zf.writestr(f"OEBPS/{filename}", _wrap_xhtml(f"Chapter {ch.number}: {ch.title}", ch_body, lang))
            chapter_files.append((f"ch{ch.number:02d}", filename, f"Chapter {ch.number}: {ch.title}"))

        # 6. Author & Publisher Note
        note_paras = _split_paragraphs(book.author_note)
        note_html = "\n".join(f"  <p>{_inline_md_to_html(p)}</p>" for p in note_paras)
        about_body = (
            '<div class="about-box">\n'
            '  <h1 class="chapter-title">Author &amp; Publisher Note</h1>\n'
            f"{note_html}\n"
            f"  <p><em>Published by {html.escape(book.brand_name)}</em></p>\n"
            "</div>"
        )
        zf.writestr("OEBPS/about.xhtml", _wrap_xhtml("Author & Publisher Note", about_body, lang))

        # 7. EPUB 3 nav.xhtml
        nav_items = [
            '      <li><a href="cover.xhtml">Cover</a></li>',
            '      <li><a href="title.xhtml">Title Page</a></li>',
            '      <li><a href="copyright.xhtml">Copyright</a></li>',
            '      <li><a href="dedication.xhtml">Dedication</a></li>',
        ]
        for _, fname, label in chapter_files:
            nav_items.append(f'      <li><a href="{fname}">{html.escape(label)}</a></li>')
        nav_items.append('      <li><a href="about.xhtml">Author &amp; Publisher Note</a></li>')

        nav_body = (
            '<nav epub:type="toc" id="toc">\n'
            "  <h1>Table of Contents</h1>\n"
            "  <ol>\n"
            + "\n".join(nav_items)
            + "\n  </ol>\n"
            "</nav>"
        )
        zf.writestr("OEBPS/nav.xhtml", _wrap_xhtml("Table of Contents", nav_body, lang))

        # 8. EPUB 2 toc.ncx
        nav_points: list[str] = []
        toc_entries = [
            ("cover", "cover.xhtml", "Cover"),
            ("title", "title.xhtml", "Title Page"),
            ("dedication", "dedication.xhtml", "Dedication"),
            *chapter_files,
            ("about", "about.xhtml", "Author & Publisher Note"),
        ]
        for play_order, (item_id, href, label) in enumerate(toc_entries, start=1):
            nav_points.append(
                f'    <navPoint id="navPoint-{play_order}" playOrder="{play_order}">\n'
                f"      <navLabel><text>{xml_escape(label)}</text></navLabel>\n"
                f'      <content src="{href}"/>\n'
                "    </navPoint>"
            )

        toc_ncx = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">\n'
            "  <head>\n"
            f'    <meta name="dtb:uid" content="{book_uuid}"/>\n'
            '    <meta name="dtb:depth" content="1"/>\n'
            '    <meta name="dtb:totalPageCount" content="0"/>\n'
            '    <meta name="dtb:maxPageNumber" content="0"/>\n'
            "  </head>\n"
            f"  <docTitle><text>{xml_escape(bp.title)}</text></docTitle>\n"
            "  <navMap>\n"
            + "\n".join(nav_points)
            + "\n  </navMap>\n</ncx>\n"
        )
        zf.writestr("OEBPS/toc.ncx", toc_ncx)

        # 9. OEBPS/content.opf
        subjects = "\n".join(
            f"    <dc:subject>{xml_escape(kw)}</dc:subject>" for kw in bp.keywords
        )
        manifest_chapters = "\n".join(
            f'    <item id="{cid}" href="{fname}" media-type="application/xhtml+xml"/>'
            for cid, fname, _ in chapter_files
        )
        spine_chapters = "\n".join(
            f'    <itemref idref="{cid}"/>' for cid, _, _ in chapter_files
        )

        content_opf = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<package xmlns="http://www.idpf.org/2007/opf" unique-identifier="BookId" version="3.0">\n'
            '  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">\n'
            f'    <dc:identifier id="BookId">{book_uuid}</dc:identifier>\n'
            f"    <dc:title>{xml_escape(bp.title)}</dc:title>\n"
            f"    <dc:creator>{xml_escape(book.author_name)}</dc:creator>\n"
            f"    <dc:publisher>{xml_escape(book.brand_name)}</dc:publisher>\n"
            f"    <dc:language>{lang}</dc:language>\n"
            f"    <dc:description>{xml_escape(bp.blurb)}</dc:description>\n"
            '    <meta name="cover" content="cover-image"/>\n'
            f"{subjects}\n"
            "  </metadata>\n"
            "  <manifest>\n"
            '    <item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>\n'
            '    <item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>\n'
            '    <item id="css" href="style.css" media-type="text/css"/>\n'
            '    <item id="cover-image" href="images/cover.png" media-type="image/png" properties="cover-image"/>\n'
            '    <item id="cover" href="cover.xhtml" media-type="application/xhtml+xml"/>\n'
            '    <item id="title" href="title.xhtml" media-type="application/xhtml+xml"/>\n'
            '    <item id="copyright" href="copyright.xhtml" media-type="application/xhtml+xml"/>\n'
            '    <item id="dedication" href="dedication.xhtml" media-type="application/xhtml+xml"/>\n'
            f"{manifest_chapters}\n"
            '    <item id="about" href="about.xhtml" media-type="application/xhtml+xml"/>\n'
            "  </manifest>\n"
            '  <spine toc="ncx">\n'
            '    <itemref idref="cover"/>\n'
            '    <itemref idref="title"/>\n'
            '    <itemref idref="copyright"/>\n'
            '    <itemref idref="dedication"/>\n'
            '    <itemref idref="nav"/>\n'
            f"{spine_chapters}\n"
            '    <itemref idref="about"/>\n'
            "  </spine>\n"
            "</package>\n"
        )
        zf.writestr("OEBPS/content.opf", content_opf)

    return buf.getvalue()


# ---------------------------------------------------------------------------
# 2. PRINT-READY PDF EXPORTER (6x9 / 5.5x8.5 / A5 / 8.5x11 via ReportLab)
# ---------------------------------------------------------------------------

def export_pdf(book: CompletedBook, cover_png: bytes | None = None) -> bytes:
    """Compile the CompletedBook into a print-ready paperback interior PDF with Cover Page."""
    bp = book.blueprint
    page_w, page_h = TRIM_SIZES.get(book.trim_size, TRIM_SIZES["6x9"])
    cover_bytes = cover_png if cover_png is not None else generate_cover_png(book)

    margin_lr = 0.72 * inch
    margin_tb = 0.78 * inch

    buf = io.BytesIO()
    doc = BaseDocTemplate(
        buf,
        pagesize=(page_w, page_h),
        leftMargin=margin_lr,
        rightMargin=margin_lr,
        topMargin=margin_tb,
        bottomMargin=margin_tb,
        title=bp.title,
        author=book.author_name,
    )

    cover_frame = Frame(
        0,
        0,
        page_w,
        page_h,
        leftPadding=0,
        rightPadding=0,
        topPadding=0,
        bottomPadding=0,
        id="cover",
    )

    frame = Frame(
        margin_lr,
        margin_tb,
        page_w - 2 * margin_lr,
        page_h - 2 * margin_tb,
        id="normal",
    )

    def _draw_front_matter(canvas, doc_obj):
        # Clean front matter pages without headers/page numbers
        pass

    def _draw_body_page(canvas, doc_obj):
        canvas.saveState()
        canvas.setFont("Times-Roman", 8.5)
        canvas.setFillColorRGB(0.38, 0.38, 0.38)
        # Running header
        header_text = bp.title if doc_obj.page % 2 == 1 else book.author_name
        canvas.drawCentredString(page_w / 2.0, page_h - 0.50 * inch, header_text[:65])
        # Centered page number
        canvas.drawCentredString(page_w / 2.0, 0.45 * inch, str(doc_obj.page))
        canvas.restoreState()

    doc.addPageTemplates(
        [
            PageTemplate(id="CoverPage", frames=[cover_frame], onPage=_draw_front_matter),
            PageTemplate(id="FrontMatter", frames=[frame], onPage=_draw_front_matter),
            PageTemplate(id="Body", frames=[frame], onPage=_draw_body_page),
        ]
    )

    styles = {
        "title": ParagraphStyle(
            "BookTitle",
            fontName="Times-Bold",
            fontSize=24,
            leading=30,
            alignment=TA_CENTER,
            spaceAfter=10,
        ),
        "subtitle": ParagraphStyle(
            "BookSubtitle",
            fontName="Times-Italic",
            fontSize=13,
            leading=18,
            alignment=TA_CENTER,
            spaceAfter=28,
        ),
        "author": ParagraphStyle(
            "BookAuthor",
            fontName="Times-Roman",
            fontSize=12,
            leading=16,
            alignment=TA_CENTER,
            spaceAfter=14,
        ),
        "imprint": ParagraphStyle(
            "Imprint",
            fontName="Times-Italic",
            fontSize=10,
            leading=14,
            alignment=TA_CENTER,
        ),
        "copyright": ParagraphStyle(
            "Copyright",
            fontName="Times-Roman",
            fontSize=9,
            leading=13.5,
            alignment=TA_LEFT,
            spaceAfter=8,
        ),
        "dedication": ParagraphStyle(
            "Dedication",
            fontName="Times-Italic",
            fontSize=11,
            leading=16,
            alignment=TA_CENTER,
        ),
        "toc_heading": ParagraphStyle(
            "TocHeading",
            fontName="Times-Bold",
            fontSize=15,
            leading=20,
            alignment=TA_CENTER,
            spaceAfter=18,
        ),
        "toc_item": ParagraphStyle(
            "TocItem",
            fontName="Times-Roman",
            fontSize=10.5,
            leading=16,
            alignment=TA_LEFT,
            spaceAfter=4,
        ),
        "kicker": ParagraphStyle(
            "ChapterKicker",
            fontName="Times-Roman",
            fontSize=9.5,
            leading=12,
            alignment=TA_CENTER,
            spaceAfter=4,
        ),
        "chapter_title": ParagraphStyle(
            "ChapterTitle",
            fontName="Times-Bold",
            fontSize=17,
            leading=22,
            alignment=TA_CENTER,
            spaceAfter=22,
        ),
        "body_first": ParagraphStyle(
            "BodyFirst",
            fontName="Times-Roman",
            fontSize=10.8,
            leading=15.5,
            alignment=TA_JUSTIFY,
            firstLineIndent=0,
            spaceAfter=2,
        ),
        "body": ParagraphStyle(
            "Body",
            fontName="Times-Roman",
            fontSize=10.8,
            leading=15.5,
            alignment=TA_JUSTIFY,
            firstLineIndent=16,
            spaceAfter=2,
        ),
        "scene_break": ParagraphStyle(
            "SceneBreak",
            fontName="Times-Roman",
            fontSize=10.8,
            leading=16,
            alignment=TA_CENTER,
            spaceBefore=10,
            spaceAfter=10,
        ),
    }

    story: list = []

    # Cover Page (Page 1, full-bleed)
    cover_img = RLImage(io.BytesIO(cover_bytes), width=page_w, height=page_h)
    story.append(cover_img)
    story.append(NextPageTemplate("FrontMatter"))
    story.append(PageBreak())

    # Title Page
    story.append(Spacer(1, page_h * 0.22))
    story.append(Paragraph(xml_escape(bp.title), styles["title"]))
    if bp.subtitle:
        story.append(Paragraph(xml_escape(bp.subtitle), styles["subtitle"]))
    story.append(Spacer(1, 0.35 * inch))
    story.append(Paragraph(xml_escape(book.author_name.upper()), styles["author"]))
    story.append(Spacer(1, 1.1 * inch))
    story.append(Paragraph(xml_escape(book.brand_name), styles["imprint"]))
    story.append(PageBreak())

    # Copyright Page
    story.append(Spacer(1, page_h * 0.42))
    story.append(Paragraph(f"<b>{xml_escape(bp.title)}</b>", styles["copyright"]))
    story.append(
        Paragraph(
            f"Copyright &copy; {book.year} by {xml_escape(book.author_name)}",
            styles["copyright"],
        )
    )
    story.append(Paragraph(f"Published by {xml_escape(book.brand_name)}", styles["copyright"]))
    story.append(
        Paragraph(
            "All rights reserved. No part of this book may be reproduced or transmitted in any form "
            "or by any means without written permission from the publisher, except for brief quotations "
            "in critical articles or reviews.",
            styles["copyright"],
        )
    )
    story.append(Paragraph("ISBN: [Insert ISBN before printing]", styles["copyright"]))
    story.append(PageBreak())

    # Dedication Page
    story.append(Spacer(1, page_h * 0.30))
    story.append(Paragraph(xml_escape(bp.dedication), styles["dedication"]))
    story.append(PageBreak())

    # Table of Contents
    story.append(Spacer(1, 0.35 * inch))
    story.append(Paragraph("Contents", styles["toc_heading"]))
    for ch in book.chapters:
        story.append(
            Paragraph(
                f"Chapter {ch.number}: {xml_escape(ch.title)}",
                styles["toc_item"],
            )
        )
    story.append(Paragraph("Author &amp; Publisher Note", styles["toc_item"]))

    # Switch to Body page template for chapters
    story.append(NextPageTemplate("Body"))
    story.append(PageBreak())

    for idx, ch in enumerate(book.chapters):
        if idx > 0:
            story.append(PageBreak())
        story.append(Spacer(1, 0.45 * inch))
        story.append(Paragraph(f"CHAPTER {ch.number}", styles["kicker"]))
        story.append(Paragraph(xml_escape(ch.title), styles["chapter_title"]))

        is_first_para = True
        for para in _split_paragraphs(ch.content):
            if para == "* * *":
                story.append(Paragraph("* &nbsp; * &nbsp; *", styles["scene_break"]))
                is_first_para = True
            else:
                style = styles["body_first"] if is_first_para else styles["body"]
                story.append(Paragraph(_inline_md_to_rl_xml(para), style))
                is_first_para = False

    # Author & Publisher Note
    story.append(PageBreak())
    story.append(Spacer(1, 0.45 * inch))
    story.append(Paragraph("Author &amp; Publisher Note", styles["chapter_title"]))
    for para in _split_paragraphs(book.author_note):
        story.append(Paragraph(_inline_md_to_rl_xml(para), styles["body_first"]))
        story.append(Spacer(1, 6))
    story.append(Spacer(1, 10))
    story.append(
        Paragraph(f"<i>Published by {xml_escape(book.brand_name)}</i>", styles["imprint"])
    )

    doc.build(story)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# 3. PURE-PYTHON DOCX EXPORTER (Print-Sized OpenXML Word Document)
# ---------------------------------------------------------------------------

def _docx_paragraph(
    text: str,
    style: str | None = None,
    align: str | None = None,
    first_line_indent: int = 0,
    space_before: int = 0,
    space_after: int = 120,
    page_break_before: bool = False,
    bold: bool = False,
    italic: bool = False,
    font_size_half_pts: int | None = None,
) -> str:
    p_pr_parts: list[str] = []
    if style:
        p_pr_parts.append(f'<w:pStyle w:val="{style}"/>')
    if page_break_before:
        p_pr_parts.append("<w:pageBreakBefore/>")
    if align:
        p_pr_parts.append(f'<w:jc w:val="{align}"/>')
    if space_before or space_after:
        p_pr_parts.append(
            f'<w:spacing w:before="{space_before}" w:after="{space_after}" w:line="312" w:lineRule="auto"/>'
        )
    if first_line_indent:
        p_pr_parts.append(f'<w:ind w:firstLine="{first_line_indent}"/>')

    p_pr = f"<w:pPr>{''.join(p_pr_parts)}</w:pPr>" if p_pr_parts else ""

    r_pr_parts: list[str] = ['<w:rFonts w:ascii="Georgia" w:hAnsi="Georgia"/>']
    if bold:
        r_pr_parts.append("<w:b/>")
    if italic:
        r_pr_parts.append("<w:i/>")
    if font_size_half_pts:
        r_pr_parts.append(f'<w:sz w:val="{font_size_half_pts}"/>')
    r_pr = f"<w:rPr>{''.join(r_pr_parts)}</w:rPr>"

    safe_text = xml_escape(_strip_md_markers(text))
    return f'<w:p>{p_pr}<w:r>{r_pr}<w:t xml:space="preserve">{safe_text}</w:t></w:r></w:p>'


def _docx_cover_image_paragraph(rel_id: str, width_emu: int, height_emu: int) -> str:
    return (
        "<w:p>"
        "<w:pPr><w:jc w:val=\"center\"/><w:spacing w:before=\"0\" w:after=\"0\"/></w:pPr>"
        "<w:r><w:drawing>"
        "<wp:inline distT=\"0\" distB=\"0\" distL=\"0\" distR=\"0\">"
        f"<wp:extent cx=\"{width_emu}\" cy=\"{height_emu}\"/>"
        "<wp:docPr id=\"1\" name=\"Book Cover\"/>"
        "<wp:cNvGraphicFramePr><a:graphicFrameLocks noChangeAspect=\"1\"/></wp:cNvGraphicFramePr>"
        "<a:graphic><a:graphicData uri=\"http://schemas.openxmlformats.org/drawingml/2006/picture\">"
        "<pic:pic>"
        "<pic:nvPicPr><pic:cNvPr id=\"0\" name=\"cover.png\"/><pic:cNvPicPr/></pic:nvPicPr>"
        "<pic:blipFill>"
        f"<a:blip r:embed=\"{rel_id}\"/>"
        "<a:stretch><a:fillRect/></a:stretch>"
        "</pic:blipFill>"
        "<pic:spPr>"
        f"<a:xfrm><a:off x=\"0\" y=\"0\"/><a:ext cx=\"{width_emu}\" cy=\"{height_emu}\"/></a:xfrm>"
        "<a:prstGeom prst=\"rect\"><a:avLst/></a:prstGeom>"
        "</pic:spPr>"
        "</pic:pic>"
        "</a:graphicData></a:graphic>"
        "</wp:inline>"
        "</w:drawing></w:r>"
        "</w:p>"
    )


def export_docx(book: CompletedBook, cover_png: bytes | None = None) -> bytes:
    """Compile the CompletedBook into a print-formatted .docx with Cover Page."""
    bp = book.blueprint
    pg_w, pg_h = DOCX_TRIM_TWIPS.get(book.trim_size, DOCX_TRIM_TWIPS["6x9"])
    cover_bytes = cover_png if cover_png is not None else generate_cover_png(book)

    # Fit 1600x2560 cover inside printable area (1 twip = 635 EMUs, margin = 1080 twips each side)
    avail_w_emu = (pg_w - 2160) * 635
    avail_h_emu = (pg_h - 2160) * 635
    ratio = 1600 / 2560
    if avail_w_emu / avail_h_emu > ratio:
        img_h_emu = avail_h_emu
        img_w_emu = int(img_h_emu * ratio)
    else:
        img_w_emu = avail_w_emu
        img_h_emu = int(img_w_emu / ratio)

    body_parts: list[str] = []

    # Cover Page (Page 1)
    body_parts.append(_docx_cover_image_paragraph("rId3", img_w_emu, img_h_emu))

    # Title Page
    body_parts.append(_docx_paragraph("", page_break_before=True, space_before=2400, space_after=0))
    body_parts.append(
        _docx_paragraph(
            bp.title,
            style="Title",
            align="center",
            space_after=200,
            bold=True,
            font_size_half_pts=52,
        )
    )
    if bp.subtitle:
        body_parts.append(
            _docx_paragraph(
                bp.subtitle,
                align="center",
                space_after=600,
                italic=True,
                font_size_half_pts=28,
            )
        )
    body_parts.append(
        _docx_paragraph(
            book.author_name.upper(),
            align="center",
            space_before=480,
            space_after=1400,
            font_size_half_pts=24,
        )
    )
    body_parts.append(
        _docx_paragraph(
            book.brand_name,
            align="center",
            italic=True,
            font_size_half_pts=22,
        )
    )

    # Copyright Page
    body_parts.append(
        _docx_paragraph(
            bp.title,
            page_break_before=True,
            space_before=4200,
            space_after=120,
            bold=True,
            font_size_half_pts=20,
        )
    )
    body_parts.append(
        _docx_paragraph(
            f"Copyright © {book.year} {book.author_name}",
            space_after=100,
            font_size_half_pts=18,
        )
    )
    body_parts.append(
        _docx_paragraph(
            f"Published by {book.brand_name}",
            space_after=160,
            font_size_half_pts=18,
        )
    )
    body_parts.append(
        _docx_paragraph(
            "All rights reserved. No part of this publication may be reproduced, stored in a "
            "retrieval system, or transmitted in any form or by any means without the prior "
            "written permission of the publisher.",
            space_after=160,
            font_size_half_pts=18,
        )
    )
    body_parts.append(
        _docx_paragraph(
            "ISBN: [Insert ISBN before publication]",
            space_after=120,
            font_size_half_pts=18,
        )
    )

    # Dedication Page
    body_parts.append(
        _docx_paragraph(
            bp.dedication,
            page_break_before=True,
            align="center",
            space_before=3000,
            italic=True,
            font_size_half_pts=22,
        )
    )

    # Chapters
    for ch in book.chapters:
        body_parts.append(
            _docx_paragraph(
                f"CHAPTER {ch.number}",
                page_break_before=True,
                align="center",
                space_before=600,
                space_after=80,
                font_size_half_pts=20,
            )
        )
        body_parts.append(
            _docx_paragraph(
                ch.title,
                style="Heading1",
                align="center",
                space_after=400,
                bold=True,
                font_size_half_pts=34,
            )
        )

        is_first_para = True
        for para in _split_paragraphs(ch.content):
            if para == "* * *":
                body_parts.append(
                    _docx_paragraph(
                        "*   *   *",
                        align="center",
                        space_before=200,
                        space_after=200,
                        font_size_half_pts=22,
                    )
                )
                is_first_para = True
            else:
                body_parts.append(
                    _docx_paragraph(
                        para,
                        align="both",
                        first_line_indent=0 if is_first_para else 360,
                        space_after=60,
                        font_size_half_pts=22,
                    )
                )
                is_first_para = False

    # Author & Publisher Note
    body_parts.append(
        _docx_paragraph(
            "Author & Publisher Note",
            style="Heading1",
            page_break_before=True,
            align="center",
            space_before=600,
            space_after=360,
            bold=True,
            font_size_half_pts=30,
        )
    )
    for para in _split_paragraphs(book.author_note):
        body_parts.append(
            _docx_paragraph(
                para,
                align="both",
                space_after=160,
                font_size_half_pts=22,
            )
        )
    body_parts.append(
        _docx_paragraph(
            f"Published by {book.brand_name}",
            align="center",
            space_before=240,
            italic=True,
            font_size_half_pts=20,
        )
    )

    document_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
        'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" '
        'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture">\n'
        "  <w:body>\n"
        + "\n".join(body_parts)
        + f"""
    <w:sectPr>
      <w:footerReference w:type="default" r:id="rId2"/>
      <w:pgSz w:w="{pg_w}" w:h="{pg_h}"/>
      <w:pgMar w:top="1080" w:right="1080" w:bottom="1080" w:left="1080" w:header="720" w:footer="720" w:gutter="0"/>
      <w:titlePg/>
    </w:sectPr>
  </w:body>
</w:document>
"""
    )

    content_types_xml = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Default Extension="png" ContentType="image/png"/>
  <Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
  <Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>
  <Override PartName="/word/footer1.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.footer+xml"/>
</Types>
"""

    root_rels_xml = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
</Relationships>
"""

    doc_rels_xml = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>
  <Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/footer" Target="footer1.xml"/>
  <Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="media/cover.png"/>
</Relationships>
"""

    styles_xml = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:style w:type="paragraph" w:default="1" w:styleId="Normal">
    <w:name w:val="Normal"/>
    <w:rPr>
      <w:rFonts w:ascii="Georgia" w:hAnsi="Georgia"/>
      <w:sz w:val="22"/>
    </w:rPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="Title">
    <w:name w:val="Title"/>
    <w:basedOn w:val="Normal"/>
    <w:pPr><w:jc w:val="center"/></w:pPr>
    <w:rPr><w:b/><w:sz w:val="52"/></w:rPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="Heading1">
    <w:name w:val="heading 1"/>
    <w:basedOn w:val="Normal"/>
    <w:pPr><w:keepNext/><w:outlineLvl w:val="0"/></w:pPr>
    <w:rPr><w:b/><w:sz w:val="34"/></w:rPr>
  </w:style>
</w:styles>
"""

    footer_xml = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:ftr xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:p>
    <w:pPr><w:jc w:val="center"/></w:pPr>
    <w:r>
      <w:rPr><w:rFonts w:ascii="Georgia" w:hAnsi="Georgia"/><w:sz w:val="18"/></w:rPr>
      <w:fldSimple w:instr="PAGE"/>
    </w:r>
  </w:p>
</w:ftr>
"""

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types_xml)
        zf.writestr("_rels/.rels", root_rels_xml)
        zf.writestr("word/_rels/document.xml.rels", doc_rels_xml)
        zf.writestr("word/styles.xml", styles_xml)
        zf.writestr("word/footer1.xml", footer_xml)
        zf.writestr("word/media/cover.png", cover_bytes)
        zf.writestr("word/document.xml", document_xml)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# 4. MARKDOWN MANUSCRIPT & BOOKSTORE PUBLISHING KIT EXPORTERS
# ---------------------------------------------------------------------------

def export_markdown(book: CompletedBook) -> bytes:
    """Export the full manuscript as clean Markdown."""
    bp = book.blueprint
    lines = [
        f"# {bp.title}",
        f"*{bp.subtitle}*" if bp.subtitle else "",
        "",
        f"**By {book.author_name}** | Published by **{book.brand_name}** ({book.year})",
        "",
        "---",
        "",
        f"*{bp.dedication}*",
        "",
        "---",
        "",
    ]
    for ch in book.chapters:
        lines.extend([f"## Chapter {ch.number}: {ch.title}", "", ch.content, "", "---", ""])
    lines.extend(["## Author & Publisher Note", "", book.author_note, ""])
    return "\n".join(lines).encode("utf-8")


def export_publishing_kit(book: CompletedBook) -> bytes:
    """Export bookstore metadata (Amazon KDP / Apple Books listing details)."""
    bp = book.blueprint
    lines = [
        "============================================================",
        f"PUBLISHING & STORE LISTING KIT — {book.brand_name.upper()}",
        "============================================================",
        "",
        f"Title:            {bp.title}",
        f"Subtitle:         {bp.subtitle or '(None)'}",
        f"Author / Pen Name:{book.author_name}",
        f"Imprint / Brand:  {book.brand_name}",
        f"Target Reader:    {book.target_reader}",
        f"Book Type:        {bp.book_type}",
        f"Genre:            {bp.genre}",
        f"Total Chapters:   {len(book.chapters)}",
        f"Total Word Count: {book.total_words:,} words",
        f"Print Trim Size:  {book.trim_size}",
        "",
        "--- BACK-COVER / STORE BLURB ---",
        bp.blurb,
        "",
        "--- BOOKSTORE CATEGORIES ---",
        *[f"• {cat}" for cat in bp.categories],
        "",
        "--- SEARCH KEYWORDS (Amazon KDP 7 Slots) ---",
        *[f"{i}. {kw}" for i, kw in enumerate(bp.keywords[:7], start=1)],
        "",
        "--- STORY PREMISE & CHARACTERS / PILLARS ---",
        bp.story_premise,
        "",
        bp.characters_or_themes,
        "",
        "--- CHAPTER BREAKDOWN ---",
        *[
            f"Chapter {ch.number}: {ch.title} ({ch.word_count:,} words)\n  {ch.summary}"
            for ch in book.chapters
        ],
    ]
    return "\n".join(lines).encode("utf-8")
