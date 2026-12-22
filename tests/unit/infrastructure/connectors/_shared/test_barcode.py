"""One spelling for a barcode, so that one edition compares equal across services."""

import pytest

from src.infrastructure.connectors._shared.barcode import normalize_barcode


@pytest.mark.parametrize(
    ("stated", "normalized"),
    [
        # One product as a UPC-A, an EAN-13, and a GTIN-14.
        ("720642442524", "720642442524"),
        ("0720642442524", "720642442524"),
        ("00720642442524", "720642442524"),
        # A UPC-A that starts with a zero of its own.
        ("015775166622", "015775166622"),
        ("0015775166622", "015775166622"),
        ("4988067002709", "4988067002709"),
        ("7 20642-44252 4", "720642442524"),
        ("", None),
        ("0000000000000", None),
        ("[none]", None),
        (None, None),
    ],
)
def test_every_padding_reads_as_one_barcode(stated: str | None, normalized: str | None):
    assert normalize_barcode(stated) == normalized
