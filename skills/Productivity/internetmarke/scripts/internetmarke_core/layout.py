"""Deterministic placement of recipients on a stamp sheet."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Slot:
    label_x: int
    label_y: int
    page: int

    def as_api(self) -> dict[str, int]:
        return {"labelX": self.label_x, "labelY": self.label_y, "page": self.page}


@dataclass(frozen=True)
class SheetPlan:
    capacity: int
    columns: int
    rows: int
    slots: tuple[Slot, ...]

    @property
    def pages(self) -> int:
        return max(1, (len(self.slots) + self.capacity - 1) // self.capacity)


def plan_sheet(count: int, columns: int, rows: int) -> SheetPlan:
    if count < 0:
        raise ValueError("count must not be negative")
    if columns < 1 or rows < 1:
        raise ValueError("columns and rows must be positive")
    capacity = columns * rows
    slots: list[Slot] = []
    for index in range(count):
        page = index // capacity + 1
        within = index % capacity
        label_x = within % columns + 1
        label_y = within // columns + 1
        slots.append(Slot(label_x=label_x, label_y=label_y, page=page))
    return SheetPlan(
        capacity=capacity,
        columns=columns,
        rows=rows,
        slots=tuple(slots),
    )
