"""Generate the example corpus: twelve documents of the fictional company Northwind Outfitters.

    uv run python examples/generate_corpus.py

Writes ``examples/corpus/`` (PDF, DOCX, XLSX, HTML, Markdown, plain text and an ``index.html`` for the crawl demo).
The documents are deterministic text, so ``questions.json`` can name the document that answers each question.
"""

from __future__ import annotations

import textwrap
import zipfile
from datetime import datetime
from pathlib import Path

from docx import Document
from openpyxl import Workbook

ROOT = Path(__file__).resolve().parent
CORPUS = ROOT / "corpus"
FIXED = datetime(2025, 1, 15, 9, 0, 0)

# ---------------------------------------------------------------------------------------------- PDF


class PdfBuilder:
    """A minimal text PDF writer (Helvetica, A4 portrait): headings are larger and bold, so parsers that detect
    headings by font size find them."""

    WIDTH, HEIGHT, MARGIN = 595, 842, 64

    def __init__(self) -> None:
        self.pages: list[list[str]] = [[]]
        self.y = self.HEIGHT - self.MARGIN

    def _line(self, text: str, size: int, bold: bool, leading: float) -> None:
        if self.y - leading < self.MARGIN:
            self.pages.append([])
            self.y = self.HEIGHT - self.MARGIN
        escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        font = "F2" if bold else "F1"
        self.pages[-1].append(f"BT /{font} {size} Tf {self.MARGIN} {self.y:.1f} Td ({escaped}) Tj ET")
        self.y -= leading

    def heading(self, text: str, size: int = 16) -> None:
        self.y -= 10
        self._line(text, size, True, size + 8)

    def paragraph(self, text: str, size: int = 11) -> None:
        for line in textwrap.wrap(text, width=88):
            self._line(line, size, False, size + 4)
        self.y -= 8

    def bullets(self, items: list[str], size: int = 11) -> None:
        for item in items:
            wrapped = textwrap.wrap(item, width=84)
            for i, line in enumerate(wrapped):
                self._line(("- " if i == 0 else "  ") + line, size, False, size + 4)
        self.y -= 8

    def to_bytes(self) -> bytes:
        objects: list[bytes] = []

        def add(body: str | bytes) -> int:
            objects.append(body if isinstance(body, bytes) else body.encode("latin-1"))
            return len(objects)

        add("<< /Type /Catalog /Pages 2 0 R >>")
        add("")  # pages, filled below
        add("<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>")
        add("<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>")
        page_ids: list[int] = []
        for commands in self.pages:
            stream = "\n".join(commands).encode("latin-1", "replace")
            content_id = add(b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream")
            page_ids.append(
                add(
                    f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {self.WIDTH} {self.HEIGHT}] "
                    f"/Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> /Contents {content_id} 0 R >>"
                )
            )
        kids = " ".join(f"{i} 0 R" for i in page_ids)
        objects[1] = f"<< /Type /Pages /Kids [{kids}] /Count {len(page_ids)} >>".encode("latin-1")
        out = bytearray(b"%PDF-1.4\n")
        offsets: list[int] = []
        for number, body in enumerate(objects, start=1):
            offsets.append(len(out))
            out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
        xref = len(out)
        out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
        for offset in offsets:
            out += f"{offset:010d} 00000 n \n".encode()
        out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
        return bytes(out)


def write_pdf(name: str, title: str, sections: list[tuple[str, list[tuple[str, str]]]]) -> None:
    pdf = PdfBuilder()
    pdf.heading(title, 22)
    for heading, items in sections:
        pdf.heading(heading, 16)
        for kind, text in items:
            if kind == "p":
                pdf.paragraph(text)
            else:
                pdf.bullets(text.split("|"))
    (CORPUS / name).write_bytes(pdf.to_bytes())


# ---------------------------------------------------------------------------------------------- content


def handbook() -> None:
    write_pdf(
        "handbook.pdf",
        "Northwind Outfitters Employee Handbook",
        [
            (
                "1. Welcome",
                [
                    (
                        "p",
                        "Northwind Outfitters was founded in 2009 in Harbor City. This handbook explains how we work together: "
                        "working hours, leave, conduct and travel. It applies to every employee and contractor.",
                    ),
                ],
            ),
            (
                "2. Working hours",
                [
                    (
                        "p",
                        "HB-2.1 Core hours. Everyone is available between 10:00 and 15:00 local time on working days. The standard "
                        "week is 40 hours, and teams agree start and finish times that suit their work.",
                    ),
                    (
                        "p",
                        "HB-2.2 Overtime. Overtime must be approved by your manager before it is worked and is recorded in the "
                        "timesheet system by the end of the week.",
                    ),
                ],
            ),
            (
                "3. Leave",
                [
                    (
                        "p",
                        "HB-3.1 Annual leave. Employees receive 24 days of paid annual leave per year, accruing monthly. Public "
                        "holidays are additional.",
                    ),
                    (
                        "p",
                        "HB-3.2 Sick leave. Employees receive 10 paid sick days per year. A medical note is needed after three "
                        "consecutive days.",
                    ),
                    (
                        "p",
                        "HB-3.3 Parental leave. Each parent receives 16 weeks of fully paid parental leave, to be taken within "
                        "the first 12 months after a birth or adoption.",
                    ),
                    (
                        "p",
                        "HB-3.4 Carry-over. Up to 5 unused annual leave days may be carried into the next year and must be used "
                        "by the end of March.",
                    ),
                ],
            ),
            (
                "4. Conduct",
                [
                    (
                        "p",
                        "HB-4.1 Respect. We treat colleagues, partners and visitors with courtesy, and we do not tolerate "
                        "harassment or discrimination of any kind.",
                    ),
                    (
                        "p",
                        "HB-4.2 Conflicts of interest. Employees must disclose any outside business interest or family "
                        "relationship that could influence their work to the compliance team within 10 business days of "
                        "becoming aware of it.",
                    ),
                ],
            ),
            (
                "5. Travel",
                [
                    (
                        "p",
                        "HB-5.1 Booking. Business travel is booked through the travel desk in economy class. Rail is preferred "
                        "for trips under four hours. Expenses follow the expense policy.",
                    ),
                ],
            ),
        ],
    )


def returns_policy() -> None:
    write_pdf(
        "returns-policy.pdf",
        "Northwind Outfitters Returns Policy",
        [
            (
                "1. Returning an item",
                [
                    (
                        "p",
                        "RET-1.1 Return window. Shoppers may return an unused item with its tags attached within 30 days of "
                        "delivery for a refund or an exchange.",
                    ),
                    ("p", "RET-1.2 Proof of purchase. A receipt or order number is needed for every return."),
                ],
            ),
            (
                "2. Refunds",
                [
                    (
                        "p",
                        "RET-2.1 Refund timing. Refunds are issued to the original payment method within 7 business days after "
                        "the returned item reaches the warehouse.",
                    ),
                    (
                        "p",
                        "RET-2.2 Shipping costs. Return shipping is free for exchanges and charged at a flat rate of 6 dollars "
                        "for refunds.",
                    ),
                ],
            ),
            (
                "3. Items that cannot be returned",
                [
                    (
                        "p",
                        "RET-3.2 Final sale items. Items marked final sale, gift cards and personalised products cannot be "
                        "returned or exchanged.",
                    ),
                ],
            ),
            (
                "4. Damaged and defective items",
                [
                    (
                        "p",
                        "RET-4.3 Defects. If an item arrives damaged or develops a manufacturing defect, contact the warranty "
                        "team instead of returning it to a store. See the warranty terms for what is covered.",
                    ),
                ],
            ),
        ],
    )


def _docx_base(title: str) -> Document:
    doc = Document()
    doc.core_properties.created = FIXED
    doc.core_properties.modified = FIXED
    doc.core_properties.author = "Northwind Outfitters"
    doc.core_properties.title = title
    doc.add_heading(title, level=1)
    return doc


def expense_policy() -> None:
    doc = _docx_base("Northwind Outfitters Expense Policy")
    doc.add_heading("1. Scope", level=2)
    doc.add_paragraph(
        "EXP-1.1 This policy covers travel, meals, lodging and equipment bought on behalf of Northwind Outfitters."
    )
    doc.add_heading("2. Meals", level=2)
    doc.add_paragraph(
        "EXP-2.1 The daily meal allowance is 60 dollars for domestic travel and 85 dollars for international travel. "
        "Alcohol is not reimbursed."
    )
    doc.add_heading("3. Lodging", level=2)
    doc.add_paragraph(
        "EXP-3.1 Hotel rooms are reimbursed up to 180 dollars per night, or 240 dollars in the cities listed in the table below."
    )
    table = doc.add_table(rows=1, cols=3)
    table.style = "Table Grid"
    for cell, label in zip(table.rows[0].cells, ("City", "Nightly limit", "Notes"), strict=True):
        cell.text = label
    for row in (
        ("Harbor City", "180", "Standard rate"),
        ("Metro East", "240", "High-cost city"),
        ("Lakeside", "240", "High-cost city"),
    ):
        cells = table.add_row().cells
        for cell, value in zip(cells, row, strict=True):
            cell.text = value
    doc.add_heading("4. Mileage", level=2)
    doc.add_paragraph("EXP-4.2 Business use of a personal car is reimbursed at 0.62 dollars per mile.")
    doc.add_heading("5. Receipts", level=2)
    doc.add_paragraph(
        "EXP-5.4 A receipt is required for every expense above 25 dollars. Claims must be submitted within 30 days of the "
        "expense, and claims without a receipt are returned to the employee."
    )
    doc.add_heading("6. Approvals", level=2)
    doc.add_paragraph(
        "EXP-6.1 A manager approves claims under 500 dollars. A director approves claims of 500 dollars or more."
    )
    doc.save(CORPUS / "expense-policy.docx")


def onboarding_checklist() -> None:
    doc = _docx_base("New Hire Onboarding Checklist")
    doc.add_heading("Day 1", level=2)
    for item in (
        "Collect your badge and laptop from the front desk.",
        "Sign the handbook acknowledgment and the confidentiality agreement.",
        "Meet your manager and agree your first-week plan.",
    ):
        doc.add_paragraph(item, style="List Bullet")
    doc.add_heading("Day 2 to 3", level=2)
    for item in (
        "Set up multi-factor authentication on your accounts with the IT desk.",
        "Attend the security briefing and read the IT security guide.",
        "Get access to the expense system and the timesheet system.",
    ):
        doc.add_paragraph(item, style="List Bullet")
    doc.add_heading("First week", level=2)
    doc.add_paragraph(
        "You are paired with an onboarding buddy who answers day-to-day questions and introduces you to the people you will "
        "work with. Meet your buddy on your first morning and again at the end of the week."
    )
    doc.add_heading("First month", level=2)
    doc.add_paragraph(
        "Enroll in benefits within 30 days of your start date. Book a check-in with your manager for the end of the month."
    )
    doc.save(CORPUS / "onboarding-checklist.docx")


def remote_work() -> None:
    (CORPUS / "remote-work.md").write_text(
        """# Remote Work Policy

Northwind Outfitters supports remote work for roles that do not need a physical presence.

## Eligibility

RW-1.1 Employees become eligible for regular remote work after three months of service and with their manager's agreement.

## Equipment and allowances

RW-2.3 Home office equipment. Each remote employee receives a one-time home office equipment stipend of 400 dollars for a desk,
chair or monitor.

RW-3.2 Internet. A monthly internet stipend of 40 dollars is paid with salary.

## In-office days

RW-4.1 Teams meet in the office at least two days per week. The days are set by each team lead and published on the team
calendar.

## Security at home

Work on company laptops only, keep full-disk encryption on, and never share your screen with unmanaged devices.
""",
        encoding="utf-8",
        newline="\n",
    )


def warranty() -> None:
    (CORPUS / "warranty.md").write_text(
        """# Northwind Outfitters Warranty Terms

## Coverage

WAR-1.2 Warranty period. Northwind products are covered against manufacturing defects for 24 months from the date of purchase.

## Exclusions

WAR-2.1 The warranty does not cover normal wear and tear, damage from misuse, accidents, or repairs made by anyone other than
Northwind.

## How to claim

WAR-3.4 Claim requirements. A claim needs the proof of purchase and clear photos of the defect. Send them to the warranty team
through the support form; claims are answered within 5 business days.

## Resolution

WAR-4.1 Remedy. Northwind decides whether to repair or replace a defective product.
""",
        encoding="utf-8",
        newline="\n",
    )


def it_security() -> None:
    (CORPUS / "it-security.html").write_text(
        """<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>IT Security Guide</title>
<style>body{font-family:sans-serif}</style></head>
<body>
<nav><a href="index.html">Library</a></nav>
<header><p>Northwind Outfitters internal</p></header>
<h1>IT Security Guide</h1>
<h2>Passwords</h2>
<p>SEC-1.2 Passwords must be at least 14 characters long and must not be reused across systems. A password manager is provided
to every employee.</p>
<h2>Multi-factor authentication</h2>
<p>SEC-3.1 Multi-factor authentication is mandatory for email, the VPN and the expense system.</p>
<h2>Lost or stolen devices</h2>
<p>SEC-5.4 A lost or stolen laptop or phone must be reported to the security desk within 2 hours of discovery, day or night.</p>
<h2>Encryption</h2>
<p>SEC-7.1 Every laptop must have full-disk encryption enabled before it is used for work. The IT desk checks this at onboarding.</p>
<table><tr><th>Contact</th><th>Channel</th></tr><tr><td>Security desk</td><td>security@northwind.example</td></tr></table>
<script>console.log("analytics")</script>
<footer>Updated quarterly.</footer>
</body></html>
""",
        encoding="utf-8",
        newline="\n",
    )


def product_faq() -> None:
    (CORPUS / "product-faq.html").write_text(
        """<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Product FAQ</title></head>
<body>
<nav><a href="index.html">Library</a></nav>
<h1>Product FAQ</h1>
<h2>Summit Shell Jacket</h2>
<h3>Is the Summit Shell Jacket waterproof?</h3>
<p>Yes. The Summit Shell Jacket has a 20,000 mm waterproof rating and fully taped seams.</p>
<h3>How do I wash it?</h3>
<p>Machine wash cold on a gentle cycle and tumble dry on low. Do not use fabric softener.</p>
<h2>Trail Pack 40</h2>
<h3>What sizes does the Trail Pack 40 come in?</h3>
<p>The Trail Pack 40 comes in two torso sizes, small and regular, and holds 40 litres. The product code is TP-40.</p>
<h3>Can I carry it on a plane?</h3>
<p>Yes, when it is not fully packed it fits most cabin baggage limits.</p>
<h2>Ridge Duffel</h2>
<h3>Is the Ridge Duffel available yet?</h3>
<p>The Ridge Duffel is planned for a September launch and will be sold in three sizes.</p>
</body></html>
""",
        encoding="utf-8",
        newline="\n",
    )


def meeting_notes() -> None:
    (CORPUS / "meeting-notes.txt").write_text(
        """Product planning meeting, 14 March

Attendees: Dana Whitfield, Marcus Webb, Priya Raman, Elena Park.

Agenda
1. Ridge Duffel launch
2. Packaging suppliers
3. Spring promotion

Decisions

The Ridge Duffel launch is planned for September. Dana Whitfield owns the launch plan and reports progress every two weeks.
The launch budget of 120,000 dollars was approved.

Priya Raman will compare two packaging suppliers and bring a recommendation to the April meeting.

The spring promotion runs for three weeks starting the first Monday of May. Elena Park will prepare the banner copy.

Actions
Dana Whitfield: share the launch timeline by 28 March.
Priya Raman: supplier comparison by the April meeting.
Elena Park: banner copy by 15 April.
""",
        encoding="utf-8",
        newline="\n",
    )


def org_directory() -> None:
    people = [
        ("Aiden Brooks", "Chief Executive Officer", "Executive", "Harbor City", 1001),
        ("Marcus Webb", "Chief Financial Officer", "Finance", "Harbor City", 1002),
        ("Priya Raman", "Director of Logistics", "Logistics", "Harbor City", 1003),
        ("Dana Whitfield", "Head of Product", "Product", "Harbor City", 1004),
        ("Elena Park", "Marketing Manager", "Marketing", "Metro East", 1005),
        ("Tomas Lindqvist", "Warehouse Supervisor", "Logistics", "Lakeside", 1006),
        ("Sofia Alvarez", "Security Lead", "IT", "Harbor City", 1007),
        ("Noah Fischer", "Accounts Payable Specialist", "Finance", "Harbor City", 1008),
        ("Grace Okafor", "People Operations Manager", "People", "Metro East", 1009),
        ("Liam Chen", "Software Engineer", "IT", "Harbor City", 1010),
        ("Hannah Weiss", "Product Designer", "Product", "Metro East", 1011),
        ("Omar Haddad", "Procurement Manager", "Logistics", "Lakeside", 1012),
        ("Yuki Tanaka", "Quality Engineer", "Product", "Harbor City", 1013),
        ("Isabel Moreau", "Legal Counsel", "Legal", "Harbor City", 1014),
        ("Kwame Mensah", "Support Team Lead", "Support", "Metro East", 1015),
        ("Chloe Bennett", "Content Editor", "Marketing", "Metro East", 1016),
        ("Rafael Duarte", "Data Analyst", "Finance", "Harbor City", 1017),
        ("Mei Lin", "Warranty Specialist", "Support", "Lakeside", 1018),
        ("Jonas Berg", "Facilities Coordinator", "Operations", "Harbor City", 1019),
        ("Amara Singh", "Recruiter", "People", "Metro East", 1020),
    ]
    departments = ["Logistics", "Support", "Marketing", "Product", "IT", "Finance", "Operations", "People"]
    titles = ["Analyst", "Coordinator", "Specialist", "Associate", "Technician"]
    first = [
        "Ava",
        "Ben",
        "Cara",
        "Dev",
        "Esme",
        "Finn",
        "Gita",
        "Hugo",
        "Ines",
        "Jude",
        "Kira",
        "Leo",
        "Maya",
        "Nico",
        "Opal",
    ]
    last = [
        "Abbott",
        "Barros",
        "Cole",
        "Dietrich",
        "Ekström",
        "Farouk",
        "Gallo",
        "Hart",
        "Ito",
        "Jovanovic",
        "Keller",
        "Lopez",
        "Moss",
        "Nair",
        "Ortiz",
    ]
    n = 0
    while len(people) < 50:
        name = f"{first[n % len(first)]} {last[(n * 4 + 3 + n // len(first)) % len(last)]}"
        if name not in {p[0] for p in people}:
            people.append(
                (
                    name,
                    f"{departments[n % len(departments)]} {titles[n % len(titles)]}",
                    departments[n % len(departments)],
                    ("Harbor City", "Metro East", "Lakeside")[n % 3],
                    1021 + len(people) - 20,
                )
            )
        n += 1
    wb = Workbook()
    ws = wb.active
    ws.title = "Directory"
    ws.append(["Name", "Title", "Department", "Location", "Extension", "Email"])
    for name, title, dept, location, ext in people:
        ws.append(
            [
                name,
                title,
                dept,
                location,
                ext,
                name.lower().replace(" ", ".").replace("ö", "o") + "@northwind.example",
            ]
        )
    wb.properties.created = FIXED
    wb.properties.modified = FIXED
    wb.save(CORPUS / "org-directory.xlsx")


def parts_catalog() -> None:
    suppliers = ["Kestrel Hardware", "Alder Textiles", "Birchline Fasteners", "Cobalt Foam Works"]
    rows = [
        ("ZP-4471", "Coil zipper 70 cm, black", "Kestrel Hardware", 1.85, 14),
        ("ZP-4472", "Coil zipper 70 cm, olive", "Kestrel Hardware", 1.85, 14),
        ("ZP-4473", "Coil zipper 55 cm, black", "Kestrel Hardware", 1.60, 14),
        ("ZP-4480", "Waterproof zipper 60 cm, black", "Kestrel Hardware", 3.40, 21),
        ("BK-2290", "Side-release buckle 25 mm", "Birchline Fasteners", 0.42, 10),
        ("BK-2291", "Side-release buckle 20 mm", "Birchline Fasteners", 0.38, 10),
        ("BK-2305", "Cam buckle 25 mm, steel", "Birchline Fasteners", 0.95, 12),
        ("WB-1105", "Nylon webbing 25 mm, per metre", "Alder Textiles", 0.55, 7),
        ("WB-1106", "Nylon webbing 38 mm, per metre", "Alder Textiles", 0.80, 7),
        ("FB-3320", "Ripstop fabric 40D, per metre", "Alder Textiles", 4.90, 18),
        ("FB-3321", "Ripstop fabric 70D, per metre", "Alder Textiles", 5.75, 18),
        ("FB-3340", "Taped-seam laminate, per metre", "Alder Textiles", 8.20, 28),
        ("FM-6001", "Back panel foam 8 mm", "Cobalt Foam Works", 1.15, 16),
        ("FM-6002", "Back panel foam 12 mm", "Cobalt Foam Works", 1.60, 16),
        ("DR-7015", "Drawcord 4 mm, per metre", "Alder Textiles", 0.22, 7),
        ("DR-7016", "Cord lock, two-hole", "Birchline Fasteners", 0.12, 7),
        ("RV-5200", "Rivet, 8 mm, pack of 100", "Birchline Fasteners", 6.30, 9),
        ("TH-8801", "Bonded thread, 1000 m reel", "Alder Textiles", 3.10, 12),
        ("LB-9100", "Woven label, brand, pack of 500", "Alder Textiles", 12.00, 20),
        ("LB-9101", "Care label, pack of 500", "Alder Textiles", 9.00, 20),
        ("HK-4010", "Carabiner hook, 30 mm", "Birchline Fasteners", 1.70, 11),
        ("HK-4011", "D-ring, 25 mm", "Birchline Fasteners", 0.30, 11),
        ("HD-2501", "Hood stiffener insert", "Cobalt Foam Works", 0.75, 15),
        ("SH-3003", "Shoulder strap pad", "Cobalt Foam Works", 1.95, 15),
        ("VL-1220", "Hook-and-loop tape 20 mm, per metre", "Alder Textiles", 0.65, 8),
        ("PL-6600", "Pole sleeve, tent, 9 mm", "Alder Textiles", 0.90, 13),
        ("ST-5150", "Aluminium tent stake, 18 cm", "Kestrel Hardware", 0.58, 17),
        ("ST-5151", "Aluminium tent stake, 23 cm", "Kestrel Hardware", 0.66, 17),
        ("GR-7700", "Rubber grommet 10 mm", "Kestrel Hardware", 0.09, 6),
        ("SN-9900", "Press snap set", "Kestrel Hardware", 0.15, 6),
    ]
    wb = Workbook()
    ws = wb.active
    ws.title = "Parts"
    ws.append(["Part Number", "Description", "Supplier", "Unit Cost", "Lead Time Days"])
    for row in rows:
        ws.append(list(row))
    _ = suppliers
    wb.properties.created = FIXED
    wb.properties.modified = FIXED
    wb.save(CORPUS / "parts-catalog.xlsx")


def index_page() -> None:
    links = [
        ("handbook.pdf", "Employee handbook", "working hours, leave, conduct and travel"),
        ("expense-policy.docx", "Expense policy", "meals, lodging, mileage and receipts"),
        ("remote-work.md", "Remote work policy", "eligibility, stipends and in-office days"),
        ("it-security.html", "IT security guide", "passwords, multi-factor authentication and lost devices"),
        ("onboarding-checklist.docx", "Onboarding checklist", "what to do in the first days"),
        ("product-faq.html", "Product FAQ", "jackets, packs and bags"),
        ("org-directory.xlsx", "Organisation directory", "people, titles and extensions"),
        ("meeting-notes.txt", "Product planning notes", "decisions of the March meeting"),
        ("returns-policy.pdf", "Returns policy", "return window and refunds"),
        ("parts-catalog.xlsx", "Parts catalog", "part numbers, suppliers and costs"),
        ("warranty.md", "Warranty terms", "coverage and claims"),
    ]
    items = "\n".join(f'<li><a href="{href}">{title}</a>: {note}</li>' for href, title, note in links)
    (CORPUS / "index.html").write_text(
        f"""<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Northwind Outfitters document library</title></head>
<body>
<h1>Northwind Outfitters document library</h1>
<p>Policies, guides and reference lists for Northwind Outfitters staff.</p>
<ul>
{items}
</ul>
</body></html>
""",
        encoding="utf-8",
        newline="\n",
    )


def main() -> None:
    CORPUS.mkdir(parents=True, exist_ok=True)
    for build in (
        handbook,
        returns_policy,
        expense_policy,
        onboarding_checklist,
        remote_work,
        warranty,
        it_security,
        product_faq,
        meeting_notes,
        org_directory,
        parts_catalog,
        index_page,
    ):
        build()
    # make the zip containers byte-stable: python-docx and openpyxl stamp entries with the current time
    for name in (
        "expense-policy.docx",
        "onboarding-checklist.docx",
        "org-directory.xlsx",
        "parts-catalog.xlsx",
    ):
        _normalise_zip(CORPUS / name)
    print(f"wrote {len(list(CORPUS.iterdir()))} files to {CORPUS}")


def _normalise_zip(path: Path) -> None:
    with zipfile.ZipFile(path) as zin:
        entries = [(info.filename, zin.read(info)) for info in zin.infolist()]
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zout:
        for filename, data in entries:
            info = zipfile.ZipInfo(filename, date_time=(2025, 1, 15, 9, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            zout.writestr(info, data)


if __name__ == "__main__":
    main()
