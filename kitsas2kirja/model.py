"""Immutable voucher data. Source IDs, codes and dates retain their original values."""
from dataclasses import dataclass, field
from hashlib import sha256

Code = int | str
Raw = str | bytes


@dataclass(frozen=True, slots=True)
class Posting:
    id: Code
    line_no: int
    voucher_id: Code
    kind: Code | None
    date: str | None
    account: Code | None
    allocation_id: Code | None
    description: str | None
    debit_cents: int | None
    credit_cents: int | None
    balance_item_id: Code | None
    vat_rate: int | float | str | None
    vat_code: Code | None
    partner_id: Code | None
    period_start: str | None
    period_end: str | None
    archive_id: str | None
    metadata: Raw | None = field(repr=False)
    # Only populated when the source explicitly supplies a per-line VAT amount.
    vat_cents: int | None = None


@dataclass(frozen=True, slots=True)
class Attachment:
    id: Code
    voucher_id: Code
    filename: str | None
    role: str | None
    mime_type: str | None
    source_hash: Raw | None
    content: bytes = field(repr=False)
    created_at: str | None
    metadata: Raw | None = field(repr=False)

    @property
    def sha256_hex(self) -> str:
        return sha256(self.content).hexdigest()


@dataclass(frozen=True, slots=True)
class Voucher:
    id: Code
    date: str | None
    kind: Code | None
    status: Code | None
    number: Code | None
    series: str | None
    description: str | None
    partner_id: Code | None
    invoice_date: str | None
    due_date: str | None
    reference: str | None
    metadata: Raw | None = field(repr=False)
    postings: tuple[Posting, ...]
    attachments: tuple[Attachment, ...]
