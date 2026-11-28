"""Small deterministic PDF writer for the invoice document.

The writer uses only Python's standard library. It emits PDF 1.4 with the
built-in Helvetica fonts and fixed metadata, so identical payloads produce
identical bytes across runs.
"""

from __future__ import annotations

import hashlib
import zlib
from pathlib import Path

from .money import format_eur

PAGE_WIDTH = 595.28
PAGE_HEIGHT = 841.89
MARGIN = 48.0


def _pdf_string(text: str) -> str:
    data = text.encode("cp1252")
    out: list[str] = []
    for byte in data:
        char = chr(byte)
        if char in "\\()":
            out.append("\\" + char)
        elif 32 <= byte <= 126:
            out.append(char)
        else:
            out.append(f"\\{byte:03o}")
    return "(" + "".join(out) + ")"


def _color(color: tuple[float, float, float]) -> str:
    return " ".join(f"{value:.3f}" for value in color)


def text_width(
    text: str,
    size: float,
    bold: bool = False,
    mono: bool = False,
) -> float:
    """Approximate Helvetica width; stable and adequate for wrapping/layout."""
    if mono:
        return len(text) * size * 0.6
    narrow = set("il.,:;'!|()[] ")
    wide = set("MW@%&")
    total = 0.0
    for char in text:
        if char in narrow:
            factor = 0.28
        elif char in wide:
            factor = 0.86
        elif char.isupper():
            factor = 0.64
        elif char.isdigit():
            factor = 0.56
        else:
            factor = 0.52
        if bold:
            factor += 0.025
        total += factor * size
    return total


def wrap_text(
    text: str,
    max_width: float,
    size: float,
    bold: bool = False,
    mono: bool = False,
) -> list[str]:
    words = text.split()
    if not words:
        return [""]
    lines: list[str] = []
    current = words[0]
    for word in words[1:]:
        candidate = f"{current} {word}"
        if text_width(candidate, size, bold, mono) <= max_width:
            current = candidate
        else:
            lines.append(current)
            current = word
    lines.append(current)
    return lines


class Canvas:
    def __init__(self, font_family: str = "helvetica") -> None:
        self.pages: list[str] = []
        self.ops: list[str] = [self._background()]
        self.font_family = font_family
        self.images: list[dict] = []

    @staticmethod
    def _background() -> str:
        return f"1 1 1 rg 0 0 {PAGE_WIDTH:.2f} {PAGE_HEIGHT:.2f} re f"

    def new_page(self) -> None:
        if self.ops:
            self.pages.append("\n".join(self.ops))
            self.ops = [self._background()]

    def text(
        self,
        x: float,
        y: float,
        value: str,
        size: float = 10,
        bold: bool = False,
        color: tuple[float, float, float] = (0.0, 0.0, 0.0),
        italic: bool = False,
        char_spacing: float = 0.0,
    ) -> None:
        font = "F3" if italic else ("F2" if bold else "F1")
        spacing_prefix = f"{char_spacing:.2f} Tc " if char_spacing else ""
        spacing_suffix = " 0 Tc" if char_spacing else ""
        self.ops.append(
            "BT "
            f"/{font} {size:.2f} Tf "
            f"{_color(color)} rg "
            f"{spacing_prefix}"
            f"1 0 0 1 {x:.2f} {y:.2f} Tm "
            f"{_pdf_string(value)} Tj{spacing_suffix} ET"
        )

    def text_right(
        self,
        right: float,
        y: float,
        value: str,
        size: float = 10,
        bold: bool = False,
        color: tuple[float, float, float] = (0.0, 0.0, 0.0),
        italic: bool = False,
    ) -> None:
        self.text(
            right - text_width(value, size, bold, self.font_family == "plex"),
            y,
            value,
            size,
            bold,
            color,
            italic,
        )

    def text_center(
        self,
        center: float,
        y: float,
        value: str,
        size: float = 10,
        bold: bool = False,
        color: tuple[float, float, float] = (0.0, 0.0, 0.0),
        italic: bool = False,
    ) -> None:
        self.text(
            center - text_width(value, size, bold, self.font_family == "plex") / 2,
            y,
            value,
            size,
            bold,
            color,
            italic,
        )

    def line(
        self,
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        width: float = 0.6,
        color: tuple[float, float, float] = (0.35, 0.35, 0.35),
    ) -> None:
        self.ops.append(
            f"{_color(color)} RG {width:.2f} w {x1:.2f} {y1:.2f} m {x2:.2f} {y2:.2f} l S"
        )

    def rect(
        self,
        x: float,
        y: float,
        width: float,
        height: float,
        fill: tuple[float, float, float] | None = None,
        stroke: tuple[float, float, float] | None = None,
        line_width: float = 0.5,
    ) -> None:
        if fill is not None:
            self.ops.append(f"{_color(fill)} rg {x:.2f} {y:.2f} {width:.2f} {height:.2f} re f")
        if stroke is not None:
            self.ops.append(
                f"{_color(stroke)} RG {line_width:.2f} w "
                f"{x:.2f} {y:.2f} {width:.2f} {height:.2f} re S"
            )

    def image(
        self,
        x: float,
        y: float,
        width: float,
        height: float,
        data: bytes,
        pixel_width: int,
        pixel_height: int,
    ) -> None:
        name = f"Im{len(self.images) + 1}"
        self.images.append(
            {
                "name": name,
                "data": data,
                "width": pixel_width,
                "height": pixel_height,
            }
        )
        self.ops.append(
            f"q {width:.2f} 0 0 {height:.2f} {x:.2f} {y:.2f} cm /{name} Do Q"
        )

    def save(
        self,
        path: Path,
        *,
        title: str,
        author: str,
        subject: str,
        creation_date: str,
    ) -> None:
        self.new_page()
        pages = self.pages or [""]
        objects: list[str | bytes] = []

        def add(value: str | bytes) -> int:
            objects.append(value)
            return len(objects)

        add("<< /Type /Catalog /Pages 2 0 R >>")
        pages_index = add("")
        page_refs: list[int] = []
        content_refs: list[int] = []
        for content in pages:
            page_refs.append(add(""))
            stream = content.encode("cp1252", errors="replace")
            content_refs.append(add(f"<< /Length {len(stream)} >>\nstream\n{content}\nendstream"))
        if self.font_family == "plex":
            font_dir = Path(__file__).resolve().parents[2] / "assets" / "fonts"
            specs = {
                "F1": (
                    "IBMPlexMono-Regular.ttf",
                    "IBMPlexMono-Regular",
                    32,
                    0,
                    80,
                    [-260, -350, 648, 1119],
                ),
                "F2": (
                    "IBMPlexMono-Bold.ttf",
                    "IBMPlexMono-Bold",
                    32,
                    0,
                    120,
                    [-307, -350, 637, 1150],
                ),
                "F3": (
                    "IBMPlexMono-Italic.ttf",
                    "IBMPlexMono-Italic",
                    96,
                    -9,
                    80,
                    [-195, -350, 728, 1126],
                ),
            }
            font_refs: dict[str, int] = {}
            widths = " ".join(["600"] * 224)
            for resource, (filename, ps_name, flags, italic_angle, stem_v, bbox) in specs.items():
                data = (font_dir / filename).read_bytes()
                compressed = zlib.compress(data, 9)
                file_ref = add(
                    b"<< /Length "
                    + str(len(compressed)).encode("ascii")
                    + b" /Length1 "
                    + str(len(data)).encode("ascii")
                    + b" /Filter /FlateDecode"
                    + b" >>\nstream\n"
                    + compressed
                    + b"\nendstream"
                )
                descriptor_ref = add(
                    f"<< /Type /FontDescriptor /FontName /{ps_name} /Flags {flags} "
                    f"/FontBBox [{' '.join(str(value) for value in bbox)}] "
                    f"/ItalicAngle {italic_angle} /Ascent 1025 /Descent -275 "
                    f"/CapHeight 698 /StemV {stem_v} /FontFile2 {file_ref} 0 R >>"
                )
                font_refs[resource] = add(
                    f"<< /Type /Font /Subtype /TrueType /BaseFont /{ps_name} "
                    f"/FirstChar 32 /LastChar 255 /Widths [{widths}] "
                    f"/FontDescriptor {descriptor_ref} 0 R /Encoding /WinAnsiEncoding >>"
                )
        else:
            font_refs = {
                "F1": add(
                    "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>"
                ),
                "F2": add(
                    "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>"
                ),
                "F3": add(
                    "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Oblique /Encoding /WinAnsiEncoding >>"
                ),
            }
        font_resource = (
            f"/F1 {font_refs['F1']} 0 R /F2 {font_refs['F2']} 0 R "
            f"/F3 {font_refs['F3']} 0 R"
        )
        image_refs: dict[str, int] = {}
        for image in self.images:
            data = image["data"]
            image_refs[image["name"]] = add(
                f"<< /Type /XObject /Subtype /Image /Width {image['width']} "
                f"/Height {image['height']} /ColorSpace /DeviceRGB "
                f"/BitsPerComponent 8 /Filter /DCTDecode /Length {len(data)} >>\n"
                .encode("ascii")
                + b"stream\n"
                + data
                + b"\nendstream"
            )
        xobject_resource = ""
        if image_refs:
            entries = " ".join(
                f"/{name} {ref} 0 R" for name, ref in image_refs.items()
            )
            xobject_resource = f"/XObject << {entries} >> "
        for index, (page_ref, content_ref) in enumerate(zip(page_refs, content_refs)):
            objects[page_ref - 1] = (
                "<< /Type /Page /Parent 2 0 R "
                f"/MediaBox [0 0 {PAGE_WIDTH:.2f} {PAGE_HEIGHT:.2f}] "
                f"/Resources << /Font << {font_resource} >> {xobject_resource}>> "
                f"/Contents {content_ref} 0 R >>"
            )
        objects[pages_index - 1] = (
            "<< /Type /Pages /Kids ["
            + " ".join(f"{ref} 0 R" for ref in page_refs)
            + f"] /Count {len(page_refs)} >>"
        )
        date = creation_date.replace("-", "")
        info = (
            "<< /Title "
            + _pdf_string(title)
            + " /Author "
            + _pdf_string(author)
            + " /Subject "
            + _pdf_string(subject)
            + " /Creator (ebay-invoice-export) /Producer (ebay-invoice-export deterministic PDF) "
            + f"/CreationDate (D:{date}000000+01'00') >>"
        )
        info_index = add(info)
        digest = hashlib.md5(
            (title + creation_date + "".join(pages)).encode("utf-8")
        ).hexdigest()

        buffer = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
        offsets: list[int] = [0]
        for number, value in enumerate(objects, start=1):
            offsets.append(len(buffer))
            body = value if isinstance(value, bytes) else value.encode("cp1252")
            buffer.extend(f"{number} 0 obj\n".encode("ascii"))
            buffer.extend(body)
            buffer.extend(b"\nendobj\n")
        xref = len(buffer)
        buffer.extend(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
        buffer.extend(b"0000000000 65535 f \n")
        for offset in offsets[1:]:
            buffer.extend(f"{offset:010d} 00000 n \n".encode("ascii"))
        buffer.extend(
            (
                f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R "
                f"/Info {info_index} 0 R /ID [<{digest}> <{digest}>] >>\n"
                f"startxref\n{xref}\n%%EOF\n"
            ).encode("ascii")
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(bytes(buffer))


def _date_de(value: str) -> str:
    parts = str(value).split("-")
    if len(parts) == 3 and all(part.isdigit() for part in parts):
        return f"{parts[2]}.{parts[1]}.{parts[0]}"
    return str(value)


def _country_de(value: str) -> str:
    text = str(value).strip()
    return "Deutschland" if text.upper() == "DE" else text


def _contact_name(name: str) -> str:
    marker = "Inh. "
    if marker in name:
        return name.split(marker, 1)[1].strip()
    return name.strip()


def _vat_de(value: str) -> str:
    compact = str(value).replace(" ", "").upper()
    if compact.startswith("DE") and len(compact) > 2:
        return f"DE {compact[2:]}"
    return str(value).strip()


def _quantity_de(line: dict) -> str:
    if str(line.get("description", "")).strip().lower() == "versandkosten":
        return "pauschal"
    return f"{int(line.get('quantity', 1))},00 Stk"


def render_invoice(payload: dict, path: Path) -> None:
    canvas = Canvas(font_family="plex")
    seller = payload["seller"]
    buyer = payload["buyer"]
    left = 58.5
    right = 553.0
    seller_name = str(seller.get("name", "")).strip()
    street = str(seller.get("street", "")).strip()
    postal_city = f"{seller.get('postal_code', '')} {seller.get('city', '')}".strip()
    contact = _contact_name(seller_name)
    seller_country = _country_de(str(seller.get("country", "")))
    buyer_country = _country_de(str(buyer.get("country", "")))

    logo_path = Path(__file__).resolve().parents[2] / "assets" / "branding" / "ogi-logo.jpg"
    if logo_path.is_file():
        canvas.image(442.0, 750.0, 110.0, 52.0, logo_path.read_bytes(), 170, 80)

    canvas.text(left, 697.5, f"{seller_name} \u2013 {street}", 8.5)
    canvas.text(left + 4, 686.0, postal_city, 8.5)

    y = 668
    for line in (
        buyer["name"],
        buyer["street"],
        f"{buyer['postal_code']} {buyer['city']}",
        buyer_country,
    ):
        if str(line).strip():
            canvas.text(left + 1, y, str(line), 10.5, italic=True)
        y -= 13

    detail_x = 355.3
    value_x = 455.0
    detail_y = 699.5
    for label, value in (
        ("RECHNUNGS-NR.", payload["invoice_number"]),
        ("RECHNUNGSDATUM", _date_de(payload["invoice_date"])),
        ("REFERENZ", payload["order_id"]),
        ("LIEFERDATUM", _date_de(str(payload.get("service_date", "")))),
        ("IHR ANSPRECHPARTNER", contact),
    ):
        canvas.text(detail_x, detail_y, label, 7.2, False, (0.35, 0.35, 0.35))
        canvas.text(value_x, detail_y, str(value), 7.5, True)
        detail_y -= 8.6

    canvas.text(
        left,
        530.5,
        f"RECHNUNG NR. {payload['invoice_number']}",
        10.5,
        True,
        char_spacing=2.0,
    )

    canvas.text(left, 485.5, "Sehr geehrte Damen und Herren,", 10.5)
    canvas.text(
        left,
        461.5,
        "vielen Dank für Ihren Auftrag und das damit verbundene Vertrauen!",
        9.5,
    )
    canvas.text(
        left,
        446.5,
        "Hiermit stelle ich Ihnen die folgenden Leistungen in Rechnung:",
        9.5,
    )

    header_y = 415.3
    canvas.text(left, header_y, "BESCHREIBUNG", 8, True)
    canvas.text_right(410, header_y, "MENGE", 8, True)
    canvas.text_right(495, header_y, "EINZELPREIS", 8, True)
    canvas.text_right(right, header_y, "GESAMTPREIS", 8, True)
    canvas.line(left, header_y - 10.8, right, header_y - 10.8, 0.5)

    row_y = 387.7
    for line in payload["lines"]:
        description = f"{line['position']}. {line['description']}"
        description_lines = wrap_text(description, 270, 9, mono=True)
        for offset, text in enumerate(description_lines):
            canvas.text(left, row_y - offset * 11, text, 9)
        canvas.text_right(410, row_y, _quantity_de(line), 9)
        canvas.text_right(495, row_y, format_eur(int(line["unit_gross_cents"])), 9)
        canvas.text_right(right, row_y, format_eur(int(line["gross_cents"])), 9)
        separator_y = row_y - (len(description_lines) - 1) * 11 - 10
        canvas.line(left, separator_y, right, separator_y, 0.25, (0.75, 0.75, 0.75))
        row_y = separator_y - 16.8

    totals = payload["totals"]
    tax_note = str(payload.get("tax_note", "")).strip()
    total_y = row_y
    canvas.text(left, total_y, "Gesamtbetrag netto", 9)
    canvas.text_right(right, total_y, format_eur(int(totals["net_cents"])), 9)

    tax_y = total_y - 26
    canvas.text(left, tax_y, "Umsatzsteuer", 9)
    canvas.text_right(right, tax_y, format_eur(int(totals["tax_cents"])), 9)
    if tax_note:
        canvas.text(left, tax_y - 12, tax_note, 7.5, False, (0.35, 0.35, 0.35))

    gross_y = tax_y - 38
    canvas.text(left, gross_y, "Gesamtbetrag brutto", 10, True)
    canvas.text_right(right, gross_y, format_eur(int(totals["gross_cents"])), 10, True)
    canvas.line(left, gross_y - 9, right, gross_y - 9, 0.6)

    notes = [str(note) for note in payload.get("notes", [])]
    if any("dankend erhalten" in note for note in notes):
        payment_text = "Betrag erhalten, wir bedanken uns für Ihren Einkauf."
    else:
        payment_text = next(
            (note for note in notes if "Zahlbar" in note),
            "Zahlbar innerhalb von 14 Tagen ohne Abzug.",
        )
    canvas.text(left, 213, payment_text, 9.5)
    canvas.text(left, 165, "Mit freundlichen Grüßen", 10.5)
    canvas.text(left, 141, contact, 10.5)

    vat_id = str(seller.get("vat_id", "")).strip()
    tax_id = str(seller.get("tax_id", "")).strip()
    email = str(seller.get("email", "")).strip()
    phone = str(seller.get("phone", "")).strip()
    footer_line_1 = "  ".join(
        part
        for part in (
            " \u2013 ".join(
                part
                for part in (seller_name, street, postal_city, seller_country)
                if part
            ),
            f"TEL. {phone}" if phone else "",
        )
        if part
    )
    footer_line_2 = "  ".join(
        part
        for part in (
            f"E-MAIL {email}" if email else "",
            f"UST.-ID {_vat_de(vat_id)}" if vat_id else "",
            f"STEUER-NR. {tax_id}" if tax_id else "",
            f"INHABER/-IN {contact}",
        )
        if part
    )
    bank_line = str(seller.get("bank_line", "")).replace(" · ", "  ").strip()
    footer_line_3 = f"BANK {bank_line}" if bank_line else ""
    for fy, text in ((46.7, footer_line_1), (36.0, footer_line_2), (25.4, footer_line_3)):
        if text:
            canvas.text(left, fy, text, 7, True)
    canvas.text_right(right, 25.4, "1/1", 7)

    canvas.save(
        path,
        title=f"Rechnung {payload['invoice_number']}",
        author=seller["name"],
        subject=f"Rechnung zur eBay-Bestellung {payload['order_id']}",
        creation_date=str(payload["invoice_date"]),
    )
