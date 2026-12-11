import pytest

from assay import totp
from assay.errors import Invalid

RFC = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"  # base32 of "12345678901234567890" (RFC 6238 appendix B, SHA1)


def test_rfc6238_vectors():
    assert totp.code(RFC, at=59, digits=8) == "94287082"
    assert totp.code(RFC, at=1111111109, digits=8) == "07081804"
    assert totp.code(RFC, at=59) == "287082"


def test_secret_is_normalised():
    assert totp.code("gezd gnbv gy3t qojq gezd gnbv gy3t qojq", at=59) == "287082"


def test_bad_secret_names_no_value():
    with pytest.raises(Invalid) as e:
        totp.code("not!base32", at=59)
    assert "not!base32" not in str(e.value)
    assert e.value.code == "bad_totp_secret"
