"""Barcode normalization, for comparing one edition across services."""

from typing import Final

# A UPC-A has 12 digits. An EAN-13 and a GTIN-14 of the same product are the UPC
# with zeros in front.
_UPC_LENGTH: Final = 12


def normalize_barcode(barcode: str | None) -> str | None:
    """One spelling for every padding of a barcode, or None when there is none.

    >>> normalize_barcode("0720642442524")
    '720642442524'
    >>> normalize_barcode("15775166622")
    '015775166622'
    """
    digits = (barcode or "").replace(" ", "").replace("-", "").lstrip("0")
    if not digits.isdecimal():
        return None
    return digits.zfill(_UPC_LENGTH)
