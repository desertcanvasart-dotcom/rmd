#!/usr/bin/env python3
from __future__ import annotations

from pathlib import Path

from reportlab.graphics.shapes import Drawing, Line, Polygon, Rect, String
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.platypus import (
    BaseDocTemplate,
    Frame,
    Image,
    KeepTogether,
    PageBreak,
    PageTemplate,
    Paragraph,
    Spacer,
    Table,
    TableStyle,
)
from reportlab.platypus.tableofcontents import TableOfContents


ROOT = Path(__file__).resolve().parent.parent
OUTPUT = ROOT / "Read-My-Data-Travel-Agency-Playbook.pdf"
SCREENSHOT = Path("/Users/islamhussein/Desktop/CleanShot 2026-07-12 at 21.18.07@2x.png")

INK = colors.HexColor("#173F3B")
DEEP = colors.HexColor("#194743")
CREAM = colors.HexColor("#FAF7F0")
PAPER = colors.HexColor("#FFFEFB")
GOLD = colors.HexColor("#D99A27")
TERRACOTTA = colors.HexColor("#B75335")
MINT = colors.HexColor("#EAF3EF")
PALE_GOLD = colors.HexColor("#FFF3D4")
PALE_RED = colors.HexColor("#FBEAE3")
LINE_COLOR = colors.HexColor("#DCCFBD")
MUTED = colors.HexColor("#6E6A62")


class PlaybookDocTemplate(BaseDocTemplate):
    def __init__(self, filename: str):
        super().__init__(
            filename,
            pagesize=A4,
            leftMargin=19 * mm,
            rightMargin=19 * mm,
            topMargin=21 * mm,
            bottomMargin=18 * mm,
            title="Read My Data - Travel Agency Playbook",
            author="Read My Data",
            subject="Operating guide for travel agencies",
        )
        frame = Frame(
            self.leftMargin,
            self.bottomMargin,
            self.width,
            self.height,
            id="content",
            leftPadding=0,
            rightPadding=0,
            topPadding=0,
            bottomPadding=0,
        )
        self.addPageTemplates(PageTemplate(id="main", frames=[frame], onPage=draw_page))

    def afterFlowable(self, flowable):
        if isinstance(flowable, Paragraph):
            style = flowable.style.name
            if style in {"H1", "H2"}:
                level = 0 if style == "H1" else 1
                text = flowable.getPlainText()
                key = f"heading-{level}-{self.seq.nextf('heading')}"
                self.canv.bookmarkPage(key)
                self.canv.addOutlineEntry(text, key, level=level, closed=False)
                self.notify("TOCEntry", (level, text, self.page, key))


def draw_page(canvas, doc):
    canvas.saveState()
    if doc.page == 1:
        canvas.setFillColor(DEEP)
        canvas.rect(0, 0, A4[0], A4[1], fill=1, stroke=0)
        canvas.setFillColor(GOLD)
        canvas.rect(0, 0, 8 * mm, A4[1], fill=1, stroke=0)
    else:
        canvas.setStrokeColor(LINE_COLOR)
        canvas.setLineWidth(0.5)
        canvas.line(19 * mm, A4[1] - 14 * mm, A4[0] - 19 * mm, A4[1] - 14 * mm)
        canvas.setFont("Helvetica-Bold", 8)
        canvas.setFillColor(INK)
        canvas.drawString(19 * mm, A4[1] - 10.5 * mm, "READ MY DATA")
        canvas.setFont("Helvetica", 8)
        canvas.setFillColor(MUTED)
        canvas.drawRightString(A4[0] - 19 * mm, A4[1] - 10.5 * mm, "TRAVEL AGENCY PLAYBOOK")
        canvas.line(19 * mm, 12 * mm, A4[0] - 19 * mm, 12 * mm)
        canvas.setFont("Helvetica", 8)
        canvas.drawString(19 * mm, 8 * mm, "Verified calculations. Better operating decisions.")
        canvas.drawRightString(A4[0] - 19 * mm, 8 * mm, str(doc.page))
    canvas.restoreState()


styles = getSampleStyleSheet()
styles.add(ParagraphStyle(
    name="CoverKicker", fontName="Helvetica-Bold", fontSize=9, leading=12,
    textColor=GOLD, tracking=2.2, spaceAfter=10,
))
styles.add(ParagraphStyle(
    name="CoverTitle", fontName="Times-Bold", fontSize=31, leading=34,
    textColor=CREAM, spaceAfter=12,
))
styles.add(ParagraphStyle(
    name="CoverSub", fontName="Helvetica", fontSize=13, leading=19,
    textColor=colors.HexColor("#D7E3DF"), spaceAfter=12,
))
styles.add(ParagraphStyle(
    name="H1", fontName="Times-Bold", fontSize=23, leading=27,
    textColor=INK, spaceBefore=2, spaceAfter=11, keepWithNext=True,
))
styles.add(ParagraphStyle(
    name="H2", fontName="Helvetica-Bold", fontSize=13, leading=17,
    textColor=INK, spaceBefore=10, spaceAfter=5, keepWithNext=True,
))
styles.add(ParagraphStyle(
    name="H3", fontName="Helvetica-Bold", fontSize=10.5, leading=14,
    textColor=TERRACOTTA, spaceBefore=8, spaceAfter=3, keepWithNext=True,
))
styles.add(ParagraphStyle(
    name="Body", fontName="Helvetica", fontSize=9.3, leading=14,
    textColor=colors.HexColor("#2C302E"), spaceAfter=6,
))
styles.add(ParagraphStyle(
    name="Small", fontName="Helvetica", fontSize=7.8, leading=11,
    textColor=MUTED, spaceAfter=4,
))
styles.add(ParagraphStyle(
    name="PlayBullet", fontName="Helvetica", fontSize=9, leading=13,
    leftIndent=11, firstLineIndent=-7, bulletIndent=0, textColor=colors.HexColor("#2C302E"), spaceAfter=3,
))
styles.add(ParagraphStyle(
    name="CalloutTitle", fontName="Helvetica-Bold", fontSize=10.5, leading=14,
    textColor=INK, spaceAfter=3,
))
styles.add(ParagraphStyle(
    name="CalloutBody", fontName="Helvetica", fontSize=8.7, leading=13,
    textColor=colors.HexColor("#343735"),
))
styles.add(ParagraphStyle(
    name="TableHead", fontName="Helvetica-Bold", fontSize=7.6, leading=9.5,
    textColor=colors.white,
))
styles.add(ParagraphStyle(
    name="TableBody", fontName="Helvetica", fontSize=7.6, leading=10.2,
    textColor=colors.HexColor("#2C302E"),
))
styles.add(ParagraphStyle(
    name="TableBodyBold", fontName="Helvetica-Bold", fontSize=7.6, leading=10.2,
    textColor=INK,
))
styles.add(ParagraphStyle(
    name="TOCHeading", fontName="Times-Bold", fontSize=23, leading=27,
    textColor=INK, spaceAfter=14,
))
styles.add(ParagraphStyle(
    name="Quote", fontName="Times-Italic", fontSize=14, leading=20,
    textColor=INK, leftIndent=10, rightIndent=10, alignment=TA_CENTER, spaceAfter=10,
))


def P(text: str, style: str = "Body") -> Paragraph:
    return Paragraph(text, styles[style])


def bullets(items: list[str]) -> list[Paragraph]:
    return [Paragraph(f"- {item}", styles["PlayBullet"]) for item in items]


def section(title: str, kicker: str | None = None) -> list:
    result = []
    if kicker:
        result.append(P(kicker.upper(), "CoverKicker"))
    result.append(P(title, "H1"))
    return result


def callout(title: str, body: str, fill=MINT, border=LINE_COLOR):
    content = [[P(title, "CalloutTitle")], [P(body, "CalloutBody")]]
    table = Table(content, colWidths=[170 * mm], hAlign="LEFT")
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), fill),
        ("BOX", (0, 0), (-1, -1), 0.8, border),
        ("LINEBEFORE", (0, 0), (0, -1), 3, GOLD),
        ("LEFTPADDING", (0, 0), (-1, -1), 11),
        ("RIGHTPADDING", (0, 0), (-1, -1), 11),
        ("TOPPADDING", (0, 0), (0, 0), 9),
        ("BOTTOMPADDING", (0, -1), (0, -1), 9),
    ]))
    return table


def data_table(headers: list[str], rows: list[list[str]], widths=None, compact=False):
    body = [[P(cell, "TableHead") for cell in headers]]
    for row in rows:
        body.append([
            P(str(cell), "TableBodyBold" if index == 0 else "TableBody")
            for index, cell in enumerate(row)
        ])
    table = Table(body, colWidths=widths, repeatRows=1, hAlign="LEFT")
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), INK),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [PAPER, colors.HexColor("#F4EFE6")]),
        ("GRID", (0, 0), (-1, -1), 0.35, LINE_COLOR),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 5),
        ("RIGHTPADDING", (0, 0), (-1, -1), 5),
        ("TOPPADDING", (0, 0), (-1, -1), 4 if compact else 6),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4 if compact else 6),
    ]))
    return table


def workflow_drawing():
    width, height = 480, 100
    drawing = Drawing(width, height)
    labels = [
        ("1", "Upload", "CSV, TSV, XLSX"),
        ("2", "Confirm", "Mapping and rules"),
        ("3", "Review", "Health report"),
        ("4", "Ask", "Verified questions"),
        ("5", "Act", "Owner and deadline"),
    ]
    box_w, gap, y = 82, 17, 25
    for index, (number, title, subtitle) in enumerate(labels):
        x = index * (box_w + gap)
        drawing.add(Rect(x, y, box_w, 58, rx=7, ry=7, fillColor=CREAM, strokeColor=LINE_COLOR, strokeWidth=1))
        drawing.add(Rect(x, y + 41, 20, 17, rx=6, ry=6, fillColor=GOLD, strokeColor=GOLD))
        drawing.add(String(x + 10, y + 46, number, textAnchor="middle", fontName="Helvetica-Bold", fontSize=8, fillColor=INK))
        drawing.add(String(x + 10, y + 28, title, fontName="Helvetica-Bold", fontSize=9, fillColor=INK))
        drawing.add(String(x + 10, y + 13, subtitle, fontName="Helvetica", fontSize=6.7, fillColor=MUTED))
        if index < len(labels) - 1:
            x1, x2, yy = x + box_w + 3, x + box_w + gap - 4, y + 29
            drawing.add(Line(x1, yy, x2, yy, strokeColor=TERRACOTTA, strokeWidth=1.5))
            drawing.add(Polygon([x2, yy, x2 - 5, yy + 3, x2 - 5, yy - 3], fillColor=TERRACOTTA, strokeColor=TERRACOTTA))
    return drawing


def scorecard_table():
    rows = [
        ["Commercial", "Revenue, profit, margin", "Are sales producing enough retained value?", "Weekly / monthly"],
        ["Portfolio", "Profit and profit per passenger by package", "Which products deserve promotion, redesign, or review?", "Monthly"],
        ["Demand", "Lead source and conversion", "Which channels bring valuable, convertible demand?", "Weekly"],
        ["Customer", "Concentration and recurring mix", "How fragile and repeatable is revenue?", "Monthly"],
        ["Execution", "Cancellations, deposits, anomalies", "Where is revenue at risk right now?", "Daily / weekly"],
        ["Cash", "Operating cash flow and working capital", "Are profits turning into usable cash?", "Monthly / quarterly"],
    ]
    return data_table(
        ["Lens", "Primary measures", "Management question", "Cadence"], rows,
        [25 * mm, 44 * mm, 76 * mm, 25 * mm], compact=True,
    )


def checklist(title: str, items: list[str]):
    rows = [[P(title, "CalloutTitle")]] + [[P(f"[ ] {item}", "CalloutBody")] for item in items]
    table = Table(rows, colWidths=[170 * mm], hAlign="LEFT")
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), PALE_GOLD),
        ("BACKGROUND", (0, 1), (-1, -1), PAPER),
        ("BOX", (0, 0), (-1, -1), 0.8, LINE_COLOR),
        ("INNERGRID", (0, 1), (-1, -1), 0.25, LINE_COLOR),
        ("LEFTPADDING", (0, 0), (-1, -1), 9),
        ("RIGHTPADDING", (0, 0), (-1, -1), 9),
        ("TOPPADDING", (0, 0), (-1, -1), 6),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
    ]))
    return table


def build_story():
    story = []

    # Cover
    story += [
        Spacer(1, 43 * mm),
        P("OPERATING PLAYBOOK", "CoverKicker"),
        P("Read My Data<br/>for Travel Agencies", "CoverTitle"),
        P("How to turn booking spreadsheets and financial statements into verified decisions - from first upload to a repeatable management cadence.", "CoverSub"),
        Spacer(1, 15 * mm),
    ]
    cover_box = Table([
        [P("WHO THIS IS FOR", "CoverKicker")],
        [Paragraph("Owners, general managers, commercial leaders, finance teams, sales managers, and analysts in travel agencies and tour operators.", ParagraphStyle("CoverBox", parent=styles["Body"], textColor=CREAM, fontSize=10, leading=15))],
    ], colWidths=[155 * mm])
    cover_box.setStyle(TableStyle([
        ("BOX", (0, 0), (-1, -1), 0.8, colors.HexColor("#63807B")),
        ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#24534E")),
        ("LEFTPADDING", (0, 0), (-1, -1), 12),
        ("RIGHTPADDING", (0, 0), (-1, -1), 12),
        ("TOPPADDING", (0, 0), (-1, -1), 10),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 10),
    ]))
    story += [cover_box, Spacer(1, 34 * mm), P("Validation release - 2026", "CoverSub"), PageBreak()]

    # How to use + TOC
    story += section("How to use this playbook", "Start here")
    story.append(P("Read My Data is a decision workspace, not a magic spreadsheet reader. Its value comes from combining clean source data, confirmed business definitions, verified calculations, and a disciplined operating rhythm."))
    story.append(callout("The core promise", "The application only answers questions it can map to recognized fields and verified formulas. When required data is missing, it tells you what is missing instead of inventing an answer."))
    story.append(Spacer(1, 6))
    story.append(P("Use the playbook in three ways", "H2"))
    story += bullets([
        "First-time setup: follow Chapters 1-4 to prepare and validate your first booking file.",
        "Management routine: follow Chapters 5-10 to turn reports into owned actions.",
        "Finance and governance: use Chapters 11-15 for statements, security, pilots, and deployment.",
    ])
    story.append(Spacer(1, 8))
    story.append(P("Contents", "TOCHeading"))
    toc = TableOfContents()
    toc.levelStyles = [
        ParagraphStyle("TOC0", fontName="Helvetica-Bold", fontSize=9, leading=14, leftIndent=0, textColor=INK, spaceBefore=2),
        ParagraphStyle("TOC1", fontName="Helvetica", fontSize=8, leading=12, leftIndent=12, textColor=MUTED),
    ]
    story += [toc, PageBreak()]

    # 1
    story += section("1. What the application does", "The operating model")
    story.append(P("The application converts two kinds of spreadsheets into management-ready analysis: transaction-level travel bookings and multi-period financial statements. It does not modify the source workbook. It creates an isolated analytical workspace and saves the confirmed mapping and definitions for reuse."))
    story.append(workflow_drawing())
    story.append(P("What happens after upload", "H2"))
    story += bullets([
        "The file is validated for format, size, archive safety, and readable rows.",
        "Column headings are mapped to stable travel concepts such as package, revenue, profit, passengers, status, and booking date.",
        "You confirm mappings and business definitions before relying on KPIs.",
        "The health report is generated from server-selected formulas.",
        "Plain-English questions are interpreted into allowlisted calculations; the generated SQL and result table remain visible.",
        "Workspaces, definitions, feedback, and audit activity persist so the analysis can be reopened.",
    ])
    story.append(P("What it deliberately does not do", "H2"))
    story += bullets([
        "It does not execute arbitrary user SQL or generated Python.",
        "It does not guess the meaning of an unsupported question.",
        "It does not prove causality; it surfaces measurable signals for management validation.",
        "It does not replace accounting review, commercial judgment, or source-system controls.",
    ])
    story.append(callout("Best mental model", "Treat Read My Data as an analytical control layer between spreadsheets and management action: source data in, definitions confirmed, evidence out, decision recorded."))
    story.append(PageBreak())

    # 2
    story += section("2. Ten-minute quick start", "From zero to first report")
    story.append(P("Use this sequence the first time. Do not begin with a broad question before confirming the mapping and definitions."))
    quick_rows = [
        ["1", "Choose mode", "Travel Operations for booking rows; Financial Statements for a three-statement workbook."],
        ["2", "Download template", "Use the built-in template if your current spreadsheet is inconsistent."],
        ["3", "Upload", "CSV, TSV, or XLSX for travel; XLSX for financial statements."],
        ["4", "Review mapping", "Confirm every core field, especially revenue, supplier cost, profit, status, passengers, and booking date."],
        ["5", "Confirm definitions", "Set confirmed/cancelled statuses, reporting scope, profit definition, conversion definition, and thresholds."],
        ["6", "Read coverage", "Separate ready capabilities from missing-data limitations."],
        ["7", "Review report", "Start with exceptions: cancellations, deposits, concentration, weak packages, and unusual movements."],
        ["8", "Ask one decision question", "Example: Which packages combine low total profit and low profit per passenger?"],
        ["9", "Assign action", "Name an owner, deadline, and follow-up metric outside the application."],
        ["10", "Export", "Download the Excel report for review packs or action tracking."],
    ]
    story.append(data_table(["Step", "Action", "Success condition"], quick_rows, [14 * mm, 38 * mm, 118 * mm]))
    story.append(Spacer(1, 8))
    story.append(callout("First-session rule", "Spend more time confirming data meaning than admiring the dashboard. A beautifully calculated wrong definition is still wrong.", PALE_GOLD, GOLD))
    story.append(P("Recommended first five questions", "H2"))
    story += bullets([
        "Which package produced the highest and lowest total net profit?",
        "What is profit per passenger by package?",
        "Which lead source should I focus on?",
        "What is the cancellation rate, and which statuses count as cancelled?",
        "Are there unusual monthly revenue or profit movements?",
    ])
    story.append(PageBreak())

    # 3
    story += section("3. Prepare a trustworthy bookings file", "Data in determines value out")
    story.append(P("Use one row per booking whenever possible. Consistent row grain is the foundation of every rate, ranking, trend, and exception."))
    field_rows = [
        ["Package", "Core", "Commercial product, itinerary, or package family", "Portfolio rankings"],
        ["Revenue", "Core", "Booking value under the agreed reporting policy", "Sales, margin, trends"],
        ["Net profit", "Core", "Retained contribution under the agreed definition", "Profit rankings and decisions"],
        ["Supplier cost", "Recommended", "Direct third-party fulfillment cost", "Alternative profit calculation"],
        ["Passengers", "Recommended", "Pax attached to the booking", "Profit per passenger"],
        ["Status", "Recommended", "Current lifecycle status", "Confirmation, cancellation, deposits"],
        ["Booking date", "Recommended", "Consistent booking-created date", "Trends and anomalies"],
        ["Lead source", "Recommended", "Acquisition channel", "Channel quality"],
        ["Salesperson", "Recommended", "Responsible consultant or agent", "Sales performance"],
        ["Customer", "Optional", "Stable customer identifier", "Concentration"],
        ["Lead ID", "Optional", "Stable enquiry identifier", "Unique-lead conversion"],
        ["Revenue type", "Optional", "Recurring or one-time classification", "Revenue durability"],
        ["Quantity", "Optional", "Units, nights, tickets, or rooms", "Price-volume decomposition"],
    ]
    story.append(data_table(["Field", "Priority", "Meaning to agree", "Unlocks"], field_rows, [31 * mm, 25 * mm, 67 * mm, 47 * mm], compact=True))
    story.append(P("Data hygiene rules", "H2"))
    story += bullets([
        "Keep currency and tax treatment consistent across all rows.",
        "Do not mix quotes, enquiries, and confirmed bookings unless status clearly distinguishes them.",
        "Use stable package, salesperson, source, and customer names; spelling variants split results.",
        "Use real dates, not labels such as 'last month'.",
        "Avoid merged cells, subtotal rows, blank header rows, and formulas that return inconsistent types.",
        "Remove direct personal identifiers before pilot use unless your approved policy explicitly permits them.",
    ])
    story.append(PageBreak())

    # 4
    story += section("4. Confirm definitions before trusting KPIs", "The semantic control point")
    definition_rows = [
        ["Reporting scope", "All / exclude cancelled / confirmed only", "Controls which rows enter most management calculations."],
        ["Profit", "Mapped net profit / revenue minus supplier cost", "Controls every profit card, ranking, and recommendation."],
        ["Conversion", "Confirmed rows / all rows OR confirmed unique leads / unique leads", "Controls the conversion denominator."],
        ["Statuses", "Confirmed, cancelled, deposit pending", "Controls rate cards and operational alerts."],
        ["Materiality", "Percentage of revenue", "Controls large-booking warnings."],
        ["Movement threshold", "Month-over-month percentage", "Controls trend-break warnings."],
        ["Trend period", "Monthly / quarterly / yearly", "Controls report aggregation."],
        ["Fiscal start", "Month 1-12", "Aligns periods with the agency calendar."],
    ]
    story.append(data_table(["Definition", "Available choice", "Why it changes the answer"], definition_rows, [34 * mm, 64 * mm, 72 * mm]))
    story.append(P("Definition workshop", "H2"))
    story.append(P("Run a 30-minute workshop with commercial and finance owners. For each definition, write the selected rule, the system-of-record equivalent, the owner, and the approval date. Revisit the definitions when products, accounting policies, or booking workflows change."))
    story.append(callout("Example: 'Which package should I stop selling?'", "The application interprets this as a portfolio signal using the weakest supported profit result. Management should then validate demand, strategic role, capacity commitments, customer importance, and remediation options before discontinuing anything.", PALE_RED, TERRACOTTA))
    story.append(checklist("Definition sign-off", [
        "Commercial and finance agree on revenue and profit treatment.",
        "Every status value is assigned or intentionally excluded.",
        "The reporting scope matches the management question.",
        "Conversion denominator matches how the agency tracks leads.",
        "Fiscal calendar and thresholds are documented.",
    ]))
    story.append(PageBreak())

    # 5
    story += section("5. Read the agency health report", "Move from cards to causes")
    story.append(P("Read the report from top to bottom in four passes: scale, efficiency, exceptions, then drivers. Never interpret a single card without its denominator, period, and scope."))
    if SCREENSHOT.exists():
        image = Image(str(SCREENSHOT))
        image._restrictSize(170 * mm, 104 * mm)
        story += [image, P("Example agency health report using hypothetical booking data. The live report adapts to the fields available in the uploaded file.", "Small")]
    story.append(scorecard_table())
    story.append(P("Interpretation sequence", "H2"))
    story += bullets([
        "Scale: bookings, revenue, passengers. Is the agency growing or shrinking?",
        "Efficiency: profit, margin, conversion, profit per passenger. Is activity producing value?",
        "Risk: cancellations, deposits, concentration, material bookings. Where is performance fragile?",
        "Drivers: package, salesperson, source, customer, revenue type, time. What explains the result?",
    ])
    story.append(callout("Do not confuse total profit with unit economics", "A package can lead in total profit because it has high volume while producing weak profit per passenger. Review both before changing price, promotion, or capacity."))
    story.append(PageBreak())

    # 6
    story += section("6. Ask questions the system can verify", "Better prompts, better decisions")
    story.append(P("A strong question contains a metric, a dimension, a comparison, and sometimes a time frame. The application handles recognized business language and returns a clarification when it cannot verify the request."))
    q_rows = [
        ["Portfolio", "Which package produced the highest net profit?", "Total retained value by package"],
        ["Unit economics", "What is profit per passenger by package?", "Efficiency independent of passenger volume"],
        ["Channel", "Which lead source should I focus on?", "Commercial channel value, not only lead count"],
        ["Sales", "Who is the best salesperson by net profit?", "Value created by salesperson"],
        ["Conversion", "What is the lead conversion rate?", "Confirmed unique leads / unique leads"],
        ["Risk", "How concentrated is revenue among customers?", "Dependence on a small customer set"],
        ["Durability", "What is recurring versus one-time revenue?", "Repeatability of revenue mix"],
        ["Growth", "Is growth driven by price, volume, or new customers?", "Growth decomposition when fields exist"],
        ["Anomaly", "Are there unusual monthly movements?", "Threshold-based trend breaks"],
    ]
    story.append(data_table(["Decision", "Question to ask", "What the answer means"], q_rows, [29 * mm, 73 * mm, 68 * mm]))
    story.append(P("Prompt patterns", "H2"))
    story += bullets([
        "Ranking: 'Top 5 packages by total net profit.'",
        "Comparison: 'Revenue and net profit by lead source.'",
        "Average: 'Average revenue by market.'",
        "Decision: 'Which package should I review for discontinuation?'",
        "Unit economics: 'Profit per passenger by package.'",
        "Exception: 'Show unusual bookings or monthly movements.'",
    ])
    story.append(callout("When you receive a clarification", "Do not repeatedly rephrase a question that the dataset cannot support. Open Analysis Coverage, identify the missing field, and either map the correct column, upload a richer file, or use a supported proxy with an explicit limitation.", PALE_GOLD, GOLD))
    story.append(PageBreak())

    # 7
    story += section("7. Package portfolio playbook", "Promote, repair, monitor, or stop")
    story.append(P("Portfolio decisions should combine total contribution, unit economics, demand, strategic role, and operational constraints. The application supplies the first two directly and supporting demand signals where fields permit."))
    matrix_rows = [
        ["High total / high unit", "Protect and scale", "Availability, quality, supplier capacity, targeted promotion"],
        ["High total / low unit", "Repair economics", "Price, supplier terms, inclusions, upsell, channel mix"],
        ["Low total / high unit", "Test demand", "Awareness, targeting, sales enablement, departure frequency"],
        ["Low total / low unit", "Review or redesign", "Strategic role, commitments, remediation cost, exit timing"],
    ]
    story.append(data_table(["Position", "Default posture", "Management investigation"], matrix_rows, [43 * mm, 38 * mm, 89 * mm]))
    story.append(P("Decision sequence", "H2"))
    story += bullets([
        "Rank packages by total net profit.",
        "Compare profit per passenger to separate scale from efficiency.",
        "Check trends and whether performance is persistent or period-specific.",
        "Check lead source, market, salesperson, cancellations, and deposit risk.",
        "Quantify remediation options before discontinuation.",
        "Assign a decision owner and review date.",
    ])
    story.append(checklist("Package review record", [
        "Current total profit and rank recorded.",
        "Profit per passenger and trend recorded.",
        "Volume, cancellations, and channel mix considered.",
        "Supplier and strategic constraints documented.",
        "Action classified: promote, reprice, renegotiate, redesign, monitor, or stop.",
        "Owner, deadline, and success metric assigned.",
    ]))
    story.append(PageBreak())

    # 8
    story += section("8. Channel and sales playbook", "Optimize for value, not vanity")
    story.append(P("Lead volume alone can reward channels that create activity but little profit. Compare sources and salespeople using value, conversion, cancellation behavior, and mix."))
    story.append(data_table(
        ["Signal", "Likely interpretation", "Next action"],
        [
            ["High leads, low conversion", "Weak targeting or follow-up", "Review audience, response time, qualification, scripts"],
            ["High revenue, low profit", "Discounting or expensive product/channel mix", "Inspect margins, fees, commissions, package mix"],
            ["High profit, low volume", "Efficient but under-scaled source", "Test incremental spend or wider coverage"],
            ["High cancellation", "Expectation, payment, or qualification issue", "Inspect promises, deposit timing, and cancellation reasons"],
            ["One salesperson dominates", "Key-person risk or transferable practice", "Document method, balance pipeline, coach team"],
        ],
        [42 * mm, 61 * mm, 67 * mm],
    ))
    story.append(P("Weekly commercial review", "H2"))
    story += bullets([
        "Review lead source profit and conversion together.",
        "Review salesperson profit, not only booking count.",
        "Identify channels with deposit and cancellation risk.",
        "Choose no more than three experiments for the next cycle.",
        "Define the expected metric movement before launching each experiment.",
    ])
    story.append(callout("Attribution warning", "Lead source is only as reliable as the source captured on each booking. If the field is overwritten, inconsistently named, or last-touch only, label the limitation before reallocating budget.", PALE_RED, TERRACOTTA))
    story.append(PageBreak())

    # 9
    story += section("9. Customer and revenue-quality playbook", "Measure durability and fragility")
    story.append(P("A strong month can still be fragile if revenue depends on one customer, one unusual booking, or one-time sales. Use concentration, recurring mix, and materiality together."))
    story.append(data_table(
        ["Question", "Required fields", "Decision use"],
        [
            ["How concentrated is revenue?", "Customer + revenue", "Key-account risk and diversification"],
            ["Recurring vs one-time revenue?", "Revenue type + revenue", "Revenue durability and planning confidence"],
            ["Any material booking?", "Booking ID + revenue", "One-off distortion and forecast risk"],
            ["Price, volume, or new customers?", "Date + revenue + quantity; customer recommended", "Explain growth quality"],
            ["Unusual monthly movement?", "Date + revenue or profit", "Investigate trend breaks"],
        ],
        [64 * mm, 50 * mm, 56 * mm],
    ))
    story.append(P("Management actions", "H2"))
    story += bullets([
        "For concentration: create account retention plans and diversify acquisition.",
        "For one-time dependence: separate repeatable run-rate from exceptional revenue.",
        "For material bookings: explain the transaction in the monthly pack and normalize forecasts.",
        "For recurring revenue: validate that the classification reflects actual repeatability, not a convenient label.",
        "For growth decomposition: distinguish higher prices from more units and new-customer expansion.",
    ])
    story.append(callout("Thresholds are alerts, not verdicts", "A concentration or movement threshold tells management where to investigate. It does not determine whether the exposure is acceptable; that depends on liquidity, contracts, strategic importance, and risk appetite."))
    story.append(PageBreak())

    # 10
    story += section("10. Trends, anomalies, and operating cadence", "Turn insight into habit")
    story.append(P("The most valuable implementation is not a one-time report. It is a reliable cadence in which the same definitions, cuts, and decision records are reviewed repeatedly."))
    cadence_rows = [
        ["Daily", "Deposit pending, cancellations, material bookings", "Operations / sales", "Resolve exceptions"],
        ["Weekly", "Conversion, lead sources, salesperson value, near-term package issues", "Commercial lead", "Run experiments and unblock pipeline"],
        ["Monthly", "Revenue, profit, margin, package portfolio, concentration, trend breaks", "GM + finance + commercial", "Reallocate, reprice, renegotiate"],
        ["Quarterly", "Strategy, financial statements, cash, liquidity, leverage, benchmarks", "Leadership / owners", "Change portfolio and resource plan"],
    ]
    story.append(data_table(["Cadence", "Review", "Owner", "Decision output"], cadence_rows, [24 * mm, 70 * mm, 38 * mm, 38 * mm]))
    story.append(P("Monthly meeting agenda - 60 minutes", "H2"))
    agenda = [
        ["0-5", "Confirm period, scope, definitions, and coverage limitations"],
        ["5-15", "Review top-line cards and trend movements"],
        ["15-30", "Review package, channel, sales, customer, and unit-economics drivers"],
        ["30-40", "Review cancellations, deposits, material bookings, and anomalies"],
        ["40-52", "Decide no more than five actions with owners and target metrics"],
        ["52-60", "Close previous actions and record unresolved data issues"],
    ]
    story.append(data_table(["Minutes", "Agenda"], agenda, [28 * mm, 142 * mm], compact=True))
    story.append(P("Action log format", "H2"))
    story.append(data_table(
        ["Evidence", "Decision", "Owner", "Due", "Success metric", "Review"],
        [["Package X: low unit profit", "Renegotiate supplier rate", "Commercial", "15 Aug", "+3 margin points", "Sep meeting"]],
        [45 * mm, 42 * mm, 25 * mm, 18 * mm, 24 * mm, 22 * mm], compact=True,
    ))
    story.append(PageBreak())

    # 11
    story += section("11. Financial statement diagnostic", "From sales activity to business resilience")
    story.append(P("Use Financial Statements mode when you have an XLSX workbook containing an income statement, balance sheet, and cash-flow statement across multiple periods. The diagnostic complements transaction analysis by testing whether commercial performance becomes profit, cash, and resilience."))
    financial_rows = [
        ["Profitability", "Revenue, gross margin, operating profit, net income", "Is the business making money, and are margins weakening?"],
        ["Cash", "Operating cash flow, net income gap, funding source", "Are accounting profits turning into cash?"],
        ["Working capital", "Inventory, receivables, payables, cash conversion cycle", "How long is cash trapped?"],
        ["Cost", "Cost growth, SG&A / gross profit", "Where is money leaking?"],
        ["Liquidity", "Current ratio, quick ratio", "Can near-term obligations be met?"],
        ["Leverage", "Net debt / EBITDA, interest coverage", "Can the debt load be serviced?"],
        ["Balance sheet", "Goodwill and intangibles / total assets", "How much of the asset base is soft?"],
        ["Integrity", "Balance, cash, and retained-earnings reconciliations", "Do the statements agree?"],
    ]
    story.append(data_table(["Lens", "Measures", "Management question"], financial_rows, [31 * mm, 68 * mm, 71 * mm]))
    story.append(P("High-value finance questions", "H2"))
    story += bullets([
        "Is the business actually making money?",
        "How has gross margin trended?",
        "Is operating profit growing faster or slower than revenue?",
        "What is the difference between net income and operating cash flow?",
        "What is the cash conversion cycle?",
        "Are receivables growing faster than sales?",
        "Is the business funded by earnings or new financing?",
        "What is the main constraint: demand, margin, or cash?",
    ])
    story.append(PageBreak())

    # 12
    story += section("12. Data quality, reconciliation, and evidence", "Know when not to trust the result")
    story.append(P("The financial quality score is not cosmetic. It reflects missing mappings, duplicate lines, period alignment, signs, missing values, and reconciliation results."))
    story.append(data_table(
        ["Check", "Pass means", "Failure response"],
        [
            ["Balance sheet", "Assets approximately equal liabilities and equity", "Review mapping, signs, consolidation, and omitted lines"],
            ["Cash movement", "Balance-sheet cash change matches reported net cash change", "Review cash-flow mapping and period basis"],
            ["Retained earnings", "Movement matches net income less dividends", "Review dividends, prior adjustments, and mapping"],
            ["Periods", "All statements contain aligned reporting periods", "Do not compare incomplete periods"],
            ["Signs", "Balances and expenses follow expected conventions", "Normalize or remap before interpretation"],
        ],
        [38 * mm, 67 * mm, 65 * mm],
    ))
    story.append(P("Disclosure and benchmark controls", "H2"))
    story += bullets([
        "Narrative note sheets are screened for one-offs, restructuring, impairment, accounting changes, reclassifications, restatements, and related-party items.",
        "Peer benchmarks must include period, industry or sector, and source metadata to support comparability.",
        "The application shows formula, unit, favorable direction, and comparability warnings for each supported benchmark.",
        "User-supplied benchmarks are not independently verified.",
    ])
    story.append(callout("Stop condition", "Do not present a definitive management conclusion when the report is classified 'Not reliable', a material reconciliation fails, or a required mapping is disputed. Resolve the data issue or label the analysis preliminary.", PALE_RED, TERRACOTTA))
    story.append(PageBreak())

    # 13
    story += section("13. Pilot and adoption playbook", "Build trust before scale")
    story.append(P("The application includes guided pilot runs so agencies can validate both calculations and usefulness with anonymized data. A pilot should test decisions, not only whether buttons work."))
    pilot_rows = [
        ["1. Recruit", "Select owner, commercial, sales, finance, and analyst participants."],
        ["2. Consent", "Use an anonymous participant code and confirm data anonymization."],
        ["3. Baseline", "Record how long the current spreadsheet process takes and common disputes."],
        ["4. Execute", "Complete the six guided questions for the selected mode."],
        ["5. Rate", "Mark each answer Correct or Needs review and add specific notes."],
        ["6. Reconcile", "Compare answers to source reports and document definition differences."],
        ["7. Improve", "Convert approved answers into regression cases."],
        ["8. Decide", "Approve, limit, or stop rollout based on evidence."],
    ]
    story.append(data_table(["Stage", "Required action"], pilot_rows, [35 * mm, 135 * mm]))
    story.append(P("Pilot success measures", "H2"))
    story += bullets([
        "At least 90 percent of supported pilot answers are rated correct after definitions are agreed.",
        "Every Needs review case has an owner and disposition.",
        "Monthly preparation time is materially reduced.",
        "Users can explain the formula and source fields behind key decisions.",
        "No direct personal identifiers are used outside the approved policy.",
        "The team demonstrates one real decision improved by the workflow.",
    ])
    story.append(PageBreak())

    # 14
    story += section("14. Security, privacy, and workspace governance", "Operate responsibly")
    story.append(P("The application can run locally, in a controlled pilot, or in a containerized environment. Production safety depends on configuration and operating discipline as well as code."))
    governance_rows = [
        ["Access", "Use named hashed accounts; remove shared pilot passwords before multi-user production."],
        ["Secrets", "Use independent signing and encryption secrets stored outside the project folder."],
        ["Encryption", "Enable encrypted uploads at rest and protect the key separately from backups."],
        ["Retention", "Set an approved inactivity retention period and review deletion events."],
        ["Transport", "Use HTTPS and secure cookies behind a trusted reverse proxy."],
        ["Ownership", "Confirm each workspace is visible only to the authenticated owner."],
        ["Audit", "Review metadata activity for uploads, exports, mapping changes, and authentication."],
        ["Backup", "Create and test database-plus-upload backups on an approved schedule."],
        ["Monitoring", "Monitor readiness, errors, latency, storage, and schema version."],
    ]
    story.append(data_table(["Control", "Agency practice"], governance_rows, [34 * mm, 136 * mm]))
    story.append(P("Built-in technical controls", "H2"))
    story += bullets([
        "PBKDF2 credentials, signed expiring sessions, HTTP-only cookies, origin checks, and login throttling.",
        "Safe upload streaming, archive checks, content limits, CSP, frame protection, and safe rendering.",
        "Owner-scoped workspaces, optional encrypted uploads, retention, and metadata-only audit events.",
        "Versioned database migrations, consistent backups, readiness checks, request IDs, structured logs, and metrics.",
    ])
    story.append(callout("Key custody", "If encrypted storage is enabled and the encryption key is lost, the uploaded workspaces cannot be recovered. Back up the key in an approved secret manager, separately from the data archive.", PALE_RED, TERRACOTTA))
    story.append(PageBreak())

    # 15
    story += section("15. Deployment and operating checklist", "From local validation to production")
    story.append(P("The supplied Docker image runs as a non-root user, stores state under /data, applies migrations on startup, and exposes health, readiness, and Prometheus metrics."))
    story.append(checklist("Before launch", [
        "Production password hashes generated; no plaintext pilot passwords retained.",
        "Stable signing secret and separate encryption key configured.",
        "HTTPS reverse proxy configured; secure cookies enabled.",
        "Retention period approved and configured.",
        "Persistent /data volume configured and capacity monitored.",
        "Backup job scheduled and restore test completed.",
        "Readiness and metrics connected to monitoring with named alert owners.",
        "Single-worker constraint understood for this SQLite/process-local release.",
        "Pilot evidence and data-definition sign-off approved.",
    ]))
    story.append(P("Operational endpoints", "H2"))
    story.append(data_table(
        ["Endpoint", "Purpose", "Expected state"],
        [
            ["/api/health", "Process liveness", "HTTP 200"],
            ["/api/ready", "SQLite, writes, schema, templates", "HTTP 200 and ok=true"],
            ["/api/metrics", "Prometheus operational measures", "Scrape succeeds"],
            ["/api/security/status", "Configuration gaps", "Production baseline ready"],
            ["/api/storage/status", "Workspace count and bytes", "Within capacity and policy"],
        ],
        [40 * mm, 78 * mm, 52 * mm],
    ))
    story.append(P("Backup rhythm", "H2"))
    story += bullets([
        "Run a consistent backup before every application upgrade.",
        "Schedule backups according to the maximum acceptable data loss window.",
        "Store archives and encryption keys separately.",
        "Test restore into an empty data directory and verify readiness before declaring success.",
    ])
    story.append(PageBreak())

    # 16
    story += section("16. Master question library", "Use cases by management role")
    question_rows = [
        ["Owner / GM", "Is the business making money? What is the main constraint? Which metric unlocks the most?"],
        ["Commercial", "Which packages and lead sources create the most profit? What should be repaired or scaled?"],
        ["Sales manager", "Which salesperson creates the most profit? Where is conversion weak?"],
        ["Operations", "Which bookings await deposits? Where are cancellations or unusual movements rising?"],
        ["Marketing", "Which source creates profit and conversion, not only volume?"],
        ["Product", "What is profit per passenger? Which package has weak total and unit economics?"],
        ["Finance", "How are margin, cash conversion, liquidity, leverage, costs, and reconciliations trending?"],
        ["Risk", "How concentrated is revenue? How much of the balance sheet is soft?"],
    ]
    story.append(data_table(["Role", "Questions to make routine"], question_rows, [38 * mm, 132 * mm]))
    story.append(P("A complete decision question", "H2"))
    story.append(P("Use this formula when a meeting drifts into vague discussion:"))
    story.append(P("'For [period and scope], compare [metric] by [dimension], explain any [threshold or exception], and identify the items management should investigate.'", "Quote"))
    story.append(P("Example: 'For confirmed bookings this quarter, compare net profit and profit per passenger by package, flag movements above 40 percent, and identify the two packages management should investigate.'"))
    story.append(callout("Remember", "The system produces evidence and a transparent interpretation. Management owns the decision, the context, and the consequences."))
    story.append(PageBreak())

    # Appendix
    story += section("Appendix A. Reusable monthly checklist", "Print or copy")
    story.append(checklist("Data and definitions", [
        "Correct source file and reporting period uploaded.",
        "Row grain and currency treatment unchanged.",
        "Core fields mapped and coverage reviewed.",
        "Statuses, scope, profit, and conversion definitions confirmed.",
        "Known limitations written into the review pack.",
    ]))
    story.append(Spacer(1, 8))
    story.append(checklist("Analysis", [
        "Top-line revenue, profit, margin, bookings, and passengers reviewed.",
        "Total and unit package economics reviewed together.",
        "Channel and salesperson value reviewed with conversion.",
        "Customer concentration and recurring mix reviewed.",
        "Deposits, cancellations, material bookings, and trend breaks investigated.",
        "Financial cash, liquidity, leverage, and reconciliation reviewed when available.",
    ]))
    story.append(Spacer(1, 8))
    story.append(checklist("Action and control", [
        "Every decision has an owner, date, and success metric.",
        "Previous actions closed or escalated.",
        "Needs review answers recorded with specific notes.",
        "Report exported and stored under the approved policy.",
        "Backup and operational status checked.",
    ]))
    story.append(PageBreak())

    story += section("Appendix B. Source modules", "For administrators")
    modules = [
        ["app/domain.py", "Travel field dictionary and automatic mapping"],
        ["app/engine.py", "Secure ingestion and allowlisted DuckDB calculations"],
        ["app/semantics.py", "Business definitions and reporting scope"],
        ["app/analyst.py", "Verified travel question interpretation"],
        ["app/report.py", "Agency health report"],
        ["app/financial.py", "Financial statements and diagnostics"],
        ["app/coverage.py", "Capability readiness"],
        ["app/exporter.py", "Safe formatted Excel exports"],
        ["app/storage.py", "Workspaces, audit, feedback, migrations, backups"],
        ["app/server.py", "API, authentication, security, pilots, operations"],
        ["static/index.html", "Responsive user interface"],
        ["Dockerfile / compose.yaml", "Container deployment"],
    ]
    story.append(data_table(["Module", "Responsibility"], modules, [55 * mm, 115 * mm]))
    story.append(Spacer(1, 12))
    story.append(P("Final operating principle", "H2"))
    story.append(P("Clean data creates reliable measures. Agreed definitions create trust. Visible formulas create accountability. A consistent management cadence creates value."))
    story.append(callout("The goal is not more dashboards", "The goal is faster, better-evidenced travel decisions with fewer arguments about whose spreadsheet is correct.", PALE_GOLD, GOLD))

    return story


def main():
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    doc = PlaybookDocTemplate(str(OUTPUT))
    doc.multiBuild(build_story())
    print(OUTPUT)


if __name__ == "__main__":
    main()
