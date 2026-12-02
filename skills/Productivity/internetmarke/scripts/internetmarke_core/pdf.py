"""Minimal PDF writer for mock sheets; real sheets come from DHL."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .config import Address
from .layout import SheetPlan

PAGE_WIDTH = 595.28
PAGE_HEIGHT = 841.89
MARGIN = 28.0
GAP = 8.0


def _pdf_literal(text: str) -> bytes:
    result = bytearray()
    for char in text:
        try:
            encoded = char.encode("cp1252")
        except UnicodeEncodeError:
            encoded = b"?"
        for byte in encoded:
            if byte in (0x28, 0x29, 0x5C):
                result.extend(b"\\")
                result.append(byte)
            elif 32 <= byte <= 126:
                result.append(byte)
            else:
                result.extend(f"\\{byte:03o}".encode("ascii"))
    return bytes(result)


@dataclass
class _Page:
    content: bytes


class _Document:
    def __init__(self) -> None:
        self.pages: list[_Page] = []

    def add_page(self, content: bytes) -> None:
        self.pages.append(_Page(content=content))

    def build(self) -> bytes:
        objects: list[bytes] = []

        def reserve() -> int:
            objects.append(b"")
            return len(objects)

        catalog = reserve()
        pages_root = reserve()
        font = reserve()
        page_ids: list[int] = []
        for page in self.pages:
            page_id = reserve()
            content_id = reserve()
            page_ids.append(page_id)
            objects[page_id - 1] = (
                f"<< /Type /Page /Parent {pages_root} 0 R "
                f"/MediaBox [0 0 {PAGE_WIDTH:.2f} {PAGE_HEIGHT:.2f}] "
                f"/Resources << /Font << /F1 {font} 0 R >> >> "
                f"/Contents {content_id} 0 R >>"
            ).encode("ascii")
            objects[content_id - 1] = (
                f"<< /Length {len(page.content)} >>\nstream\n".encode("ascii")
                + page.content
                + b"\nendstream"
            )
        objects[catalog - 1] = f"<< /Type /Catalog /Pages {pages_root} 0 R >>".encode("ascii")
        kids = " ".join(f"{item} 0 R" for item in page_ids)
        objects[pages_root - 1] = (
            f"<< /Type /Pages /Kids [{kids}] /Count {len(page_ids)} >>".encode("ascii")
        )
        objects[font - 1] = (
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica "
            b"/Encoding /WinAnsiEncoding >>"
        )

        output = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
        offsets = [0]
        for number, body in enumerate(objects, start=1):
            offsets.append(len(output))
            output.extend(f"{number} 0 obj\n".encode("ascii"))
            output.extend(body)
            output.extend(b"\nendobj\n")
        xref_offset = len(output)
        output.extend(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
        output.extend(b"0000000000 65535 f \n")
        for offset in offsets[1:]:
            output.extend(f"{offset:010d} 00000 n \n".encode("ascii"))
        output.extend(
            (
                f"trailer\n<< /Size {len(objects) + 1} /Root {catalog} 0 R >>\n"
                f"startxref\n{xref_offset}\n%%EOF\n"
            ).encode("ascii")
        )
        return bytes(output)


def _rect(x: float, y: float, width: float, height: float) -> bytes:
    return f"q 0.6 w {x:.2f} {y:.2f} {width:.2f} {height:.2f} re S Q\n".encode("ascii")


def _text(x: float, y: float, size: float, text: str) -> bytes:
    return (
        f"BT /F1 {size:.1f} Tf {x:.2f} {y:.2f} Td ".encode("ascii")
        + b"("
        + _pdf_literal(text)
        + b") Tj ET\n"
    )


def _label_content(
    *,
    x: float,
    y: float,
    width: float,
    height: float,
    recipient: dict[str, Any],
    sender: Address,
    product_name: str,
    price_cents: int,
    slot_index: int,
    slot_total: int,
    page: int,
    pages: int,
) -> bytes:
    price = f"{price_cents / 100:.2f} EUR".replace(".", ",")
    lines = [
        (height - 15, 9.0, f"INTERNETMARKE MOCK · {product_name} · {price}"),
        (height - 31, 7.5, f"Bogen {page}/{pages} · Marke {slot_index}/{slot_total}"),
        (height - 52, 8.5, "Empfänger"),
        (height - 66, 10.5, str(recipient.get("name", ""))),
        (height - 80, 9.0, str(recipient.get("street", ""))),
        (
            height - 94,
            9.0,
            f"{recipient.get('postal_code', '')} {recipient.get('city', '')}".strip(),
        ),
        (height - 114, 7.5, "Absender"),
        (height - 126, 8.0, sender.name),
        (height - 138, 8.0, sender.street),
        (height - 150, 8.0, f"{sender.postal_code} {sender.city}".strip()),
    ]
    content = bytearray(_rect(x, y, width, height))
    for offset, size, line in lines:
        if not line:
            continue
        content.extend(_text(x + 8, y + offset, size, line[:90]))
    return bytes(content)


def render_mock_sheet(
    *,
    recipients: list[dict[str, Any]],
    plan: SheetPlan,
    sender: Address,
    product_name: str,
    price_cents: int,
    page_format_id: int,
    sheet_id: str,
) -> bytes:
    if len(recipients) != len(plan.slots):
        raise ValueError("recipient count and slot count differ")
    columns = plan.columns
    rows = plan.rows
    cell_width = (PAGE_WIDTH - 2 * MARGIN - GAP * (columns - 1)) / columns
    cell_height = (PAGE_HEIGHT - 2 * MARGIN - GAP * (rows - 1)) / rows
    document = _Document()
    total_pages = plan.pages
    by_page: dict[int, list[int]] = {}
    for index, slot in enumerate(plan.slots):
        by_page.setdefault(slot.page, []).append(index)
    for page in sorted(by_page):
        content = bytearray()
        for index in by_page[page]:
            slot = plan.slots[index]
            x = MARGIN + (slot.label_x - 1) * (cell_width + GAP)
            y = PAGE_HEIGHT - MARGIN - cell_height - (slot.label_y - 1) * (cell_height + GAP)
            content.extend(
                _label_content(
                    x=x,
                    y=y,
                    width=cell_width,
                    height=cell_height,
                    recipient=recipients[index],
                    sender=sender,
                    product_name=product_name,
                    price_cents=price_cents,
                    slot_index=index + 1,
                    slot_total=len(recipients),
                    page=page,
                    pages=total_pages,
                )
            )
        footer = (
            f"Mockbogen {sheet_id} · Format {page_format_id} · "
            f"{columns}x{rows} = {plan.capacity} Plätze"
        )
        content.extend(_text(MARGIN, 16, 7.5, footer))
        document.add_page(bytes(content))
    return document.build()
