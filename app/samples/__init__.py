"""Fictional sample documents for the "try a sample" buttons and the demo."""

from __future__ import annotations

from dataclasses import dataclass
from importlib import resources


@dataclass(frozen=True)
class Sample:
    id: str
    title: str
    blurb: str
    filename: str

    def text(self) -> str:
        return resources.files(__package__).joinpath(self.filename).read_text(encoding="utf-8")


SAMPLES: tuple[Sample, ...] = (
    Sample("lease", "Apartment lease", "12-month rental with renewal and entry terms", "lease.txt"),
    Sample("tos", "Cloud storage terms", "Subscription terms of service", "tos.txt"),
    Sample(
        "offer", "Job offer letter", "Offer with bonus, non-compete and arbitration", "offer.txt"
    ),
)

BY_ID = {sample.id: sample for sample in SAMPLES}
