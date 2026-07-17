from __future__ import annotations

from datetime import datetime, timezone
from io import BytesIO
from typing import Any

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import (
    BaseDocTemplate, Frame, KeepTogether, PageTemplate, Paragraph, Spacer, Table, TableStyle,
)


INK = colors.HexColor("#173F3C")
ORANGE = colors.HexColor("#C45A35")
GOLD = colors.HexColor("#D79A2B")
PAPER = colors.HexColor("#FBF8F2")
MIST = colors.HexColor("#EDF4F1")
LINE = colors.HexColor("#DED5C8")
MUTED = colors.HexColor("#756F68")
ALERT = colors.HexColor("#FFF0E7")


def _text(value: Any) -> str:
    replacements = {
        "\u00d7": "x", "\u2013": "-", "\u2014": "-", "\u2018": "'", "\u2019": "'",
        "\u201c": '"', "\u201d": '"', "\u2026": "...", "\u00a0": " ", "&": "&amp;",
        "<": "&lt;", ">": "&gt;",
    }
    result = str(value if value is not None else "")
    for source, target in replacements.items():
        result = result.replace(source, target)
    return result


def _metric_value(card: dict[str, Any]) -> str:
    value = card.get("value")
    if value is None:
        return "Not available"
    format_name = card.get("format")
    if format_name in {"percent", "percentage"}:
        return f"{float(value):.1%}"
    if format_name in {"currency", "money"}:
        return f"${float(value):,.0f}"
    if format_name in {"decimal", "ratio"}:
        return f"{float(value):,.2f}"
    if isinstance(value, float) and not value.is_integer():
        return f"{value:,.1f}"
    return f"{float(value):,.0f}" if isinstance(value, (int, float)) else _text(value)


def build_executive_synthesis_pdf(
    payload: dict[str, Any], snapshot_name: str | None = None,
    generated_at: datetime | None = None, review_status: str = "live",
    reviewed_by: str = "", review_note: str = "",
) -> bytes:
    """Return a management-ready PDF for a verified connected synthesis."""
    generated_at = generated_at or datetime.now(timezone.utc)
    buffer = BytesIO()
    doc = BaseDocTemplate(
        buffer, pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm,
        topMargin=19 * mm, bottomMargin=18 * mm,
        title="Connected Executive Synthesis", author="Read My Data",
    )
    frame = Frame(doc.leftMargin, doc.bottomMargin, doc.width, doc.height, id="body")

    def decorate(canvas, document):
        canvas.saveState()
        canvas.setFillColor(INK)
        canvas.rect(0, A4[1] - 12 * mm, A4[0], 12 * mm, fill=1, stroke=0)
        canvas.setFillColor(colors.white)
        canvas.setFont("Helvetica-Bold", 9)
        canvas.drawString(18 * mm, A4[1] - 7.8 * mm, "READ MY DATA  /  CONNECTED INTELLIGENCE")
        canvas.setFillColor(MUTED)
        canvas.setFont("Helvetica", 8)
        canvas.drawRightString(A4[0] - 18 * mm, 9 * mm, f"Page {document.page}")
        canvas.drawString(18 * mm, 9 * mm, "Verified calculations - scopes are not blended")
        canvas.restoreState()

    doc.addPageTemplates(PageTemplate(id="management", frames=[frame], onPage=decorate))
    base = getSampleStyleSheet()
    title = ParagraphStyle("Title", parent=base["Title"], fontName="Helvetica-Bold", fontSize=25,
                           leading=29, textColor=INK, alignment=TA_LEFT, spaceAfter=4 * mm)
    subtitle = ParagraphStyle("Subtitle", parent=base["BodyText"], fontSize=10, leading=14,
                              textColor=MUTED, spaceAfter=5 * mm)
    h2 = ParagraphStyle("H2", parent=base["Heading2"], fontName="Helvetica-Bold", fontSize=15,
                        leading=18, textColor=INK, spaceBefore=5 * mm, spaceAfter=3 * mm)
    h3 = ParagraphStyle("H3", parent=base["Heading3"], fontName="Helvetica-Bold", fontSize=10,
                        leading=13, textColor=INK, spaceAfter=1.5 * mm)
    body = ParagraphStyle("Body", parent=base["BodyText"], fontSize=9, leading=13, textColor=colors.HexColor("#322F2B"))
    small = ParagraphStyle("Small", parent=body, fontSize=7.8, leading=10.5, textColor=MUTED)
    center = ParagraphStyle("Center", parent=body, alignment=TA_CENTER)
    story = []

    readiness = payload.get("readiness", {})
    constraint = payload.get("constraint", {})
    name = snapshot_name or "Current connected view"
    story.extend([
        Spacer(1, 3 * mm), Paragraph("Connected Executive Synthesis", title),
        Paragraph(
            f"{_text(name)}  |  Generated {generated_at.astimezone().strftime('%d %b %Y, %H:%M %Z')}  |  "
            f"{readiness.get('completed_analyses', 0)} of {readiness.get('total_analyses', 0)} analyses completed  |  "
            f"Review status: {_text(review_status.replace('_', ' ').upper())}",
            subtitle,
        ),
    ])
    if review_status not in {"approved", "live"}:
        review_message = "DRAFT - NOT APPROVED FOR DISTRIBUTION"
        if reviewed_by:
            review_message += f" | Last reviewed by {_text(reviewed_by)}"
        if review_note:
            review_message += f" | {_text(review_note)}"
        review_table = Table([[Paragraph(f"<b>{review_message}</b>", body)]], colWidths=[doc.width])
        review_table.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, -1), ALERT), ("BOX", (0, 0), (-1, -1), 1, ORANGE),
            ("LEFTPADDING", (0, 0), (-1, -1), 10), ("RIGHTPADDING", (0, 0), (-1, -1), 10),
            ("TOPPADDING", (0, 0), (-1, -1), 8), ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
        ]))
        story.extend([review_table, Spacer(1, 4 * mm)])
    readiness_table = Table([
        [Paragraph("ANALYSIS COVERAGE", small), Paragraph("DATASETS", small),
         Paragraph("BUSINESS ASPECTS", small), Paragraph("RELATIONSHIPS", small)],
        [Paragraph(f"<b>{readiness.get('coverage_percent', 0):.1f}%</b>", center),
         Paragraph(f"<b>{readiness.get('datasets', 0)}</b>", center),
         Paragraph(f"<b>{readiness.get('business_aspects', 0)}</b>", center),
         Paragraph(f"<b>{readiness.get('relationships', 0)}</b>", center)],
    ], colWidths=[doc.width / 4] * 4)
    readiness_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), MIST), ("BOX", (0, 0), (-1, -1), 0.7, LINE),
        ("INNERGRID", (0, 0), (-1, -1), 0.4, LINE), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 7), ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
    ]))
    story.extend([readiness_table, Paragraph("Primary constraint", h2)])
    constraint_table = Table([[
        Paragraph(
            f"<b>{_text(constraint.get('primary', 'Not determined'))}: {_text(constraint.get('title', ''))}</b><br/>"
            f"{_text(constraint.get('rationale', ''))}<br/><font color='#756F68'>{_text(constraint.get('classification_note', ''))}</font>",
            body,
        )
    ]], colWidths=[doc.width])
    constraint_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), ALERT), ("BOX", (0, 0), (-1, -1), 0.8, ORANGE),
        ("LEFTPADDING", (0, 0), (-1, -1), 12), ("RIGHTPADDING", (0, 0), (-1, -1), 12),
        ("TOPPADDING", (0, 0), (-1, -1), 10), ("BOTTOMPADDING", (0, 0), (-1, -1), 10),
    ]))
    story.append(constraint_table)

    cards = payload.get("cards", [])
    if cards:
        story.append(Paragraph("Key connected indicators", h2))
        rows = [[Paragraph("Indicator", small), Paragraph("Value", small), Paragraph("Source analysis", small)]]
        rows += [[Paragraph(_text(card.get("label")), body), Paragraph(f"<b>{_text(_metric_value(card))}</b>", body),
                  Paragraph(_text(card.get("source")), small)] for card in cards]
        table = Table(rows, colWidths=[doc.width * .37, doc.width * .18, doc.width * .45], repeatRows=1)
        table.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#EEE8DE")),
            ("GRID", (0, 0), (-1, -1), 0.35, LINE), ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
        ]))
        story.append(table)

    story.append(Paragraph("Diagnostic pillars", h2))
    pillar_rows = [[Paragraph("Pillar", small), Paragraph("Status", small), Paragraph("Verified signal", small)]]
    for pillar in payload.get("pillars", []):
        pillar_rows.append([
            Paragraph(f"<b>{_text(pillar.get('name'))}</b>", body),
            Paragraph(_text(str(pillar.get("status", "")).replace("_", " ").title()), body),
            Paragraph(_text(pillar.get("summary")), small),
        ])
    pillar_table = Table(pillar_rows, colWidths=[doc.width * .16, doc.width * .16, doc.width * .68], repeatRows=1)
    pillar_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), MIST), ("GRID", (0, 0), (-1, -1), 0.35, LINE),
        ("VALIGN", (0, 0), (-1, -1), "TOP"), ("TOPPADDING", (0, 0), (-1, -1), 6),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
    ]))
    story.append(pillar_table)

    findings = payload.get("findings", [])
    if findings:
        story.append(Paragraph("Prioritized findings and actions", h2))
        for index, finding in enumerate(findings[:10], 1):
            block = Table([[
                Paragraph(str(index), ParagraphStyle("Number", parent=center, fontName="Helvetica-Bold", textColor=colors.white)),
                Paragraph(
                    f"<b>{_text(finding.get('title'))}</b>  "
                    f"<font color='#756F68'>[{_text(finding.get('pillar'))} / {_text(finding.get('severity'))}]</font><br/>"
                    f"{_text(finding.get('evidence'))}<br/><b>Action:</b> {_text(finding.get('recommended_action'))}<br/>"
                    f"<font color='#756F68'>Source: {_text(finding.get('source_analysis'))}</font>", body,
                ),
            ]], colWidths=[10 * mm, doc.width - 10 * mm])
            block.setStyle(TableStyle([
                ("BACKGROUND", (0, 0), (0, 0), ORANGE), ("BACKGROUND", (1, 0), (1, 0), PAPER),
                ("BOX", (0, 0), (-1, -1), 0.5, LINE), ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("TOPPADDING", (0, 0), (-1, -1), 8), ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
            ]))
            story.extend([KeepTogether(block), Spacer(1, 2.5 * mm)])

    sources = payload.get("source_analyses", [])
    if sources:
        story.append(Paragraph("Source analyses", h2))
        for source in sources:
            story.append(Paragraph(
                f"<b>{_text(source.get('title'))}</b> - {_text(source.get('summary'))} "
                f"<font color='#756F68'>(linkage confidence: {_text(source.get('confidence') or 'not stated')})</font>",
                body,
            ))
            story.append(Spacer(1, 1.5 * mm))

    gaps = payload.get("gaps", [])
    if gaps:
        story.append(Paragraph("Coverage gaps", h2))
        for gap in gaps[:12]:
            reason = gap.get("reason") or gap.get("status") or "Not available"
            story.append(Paragraph(f"- <b>{_text(gap.get('title'))}</b>: {_text(reason)}", body))

    story.append(Paragraph("Methodology and limitations", h2))
    for label, note in payload.get("methodology", {}).items():
        story.append(Paragraph(f"<b>{_text(label).title()}:</b> {_text(note)}", small))
        story.append(Spacer(1, 1.5 * mm))
    doc.build(story)
    return buffer.getvalue()
