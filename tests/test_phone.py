from app.utils.phone import is_valid_phone, mask_phone, normalize_phone


def test_normalize_10_digit_adds_country_code():
    assert normalize_phone("9876543210") == "919876543210"


def test_normalize_already_has_country_code():
    assert normalize_phone("919876543210") == "919876543210"


def test_normalize_strips_punctuation():
    assert normalize_phone("+91 98765-43210") == "919876543210"


def test_normalize_empty():
    assert normalize_phone("") == ""
    assert normalize_phone(None) == ""


def test_is_valid_phone_true():
    assert is_valid_phone("919876543210") is True


def test_is_valid_phone_false_bad_prefix():
    assert is_valid_phone("911234543210") is False  # starts with 1 after 91, not 6-9


def test_is_valid_phone_false_wrong_length():
    assert is_valid_phone("9198765432") is False


def test_mask_phone():
    assert mask_phone("919876543210") == "****3210"
    assert mask_phone("") == ""
    assert mask_phone("12") == "****"
