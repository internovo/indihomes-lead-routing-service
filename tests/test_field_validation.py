import pytest

from app.utils.field_validation import InvalidFieldNameError, validate_field_name


def test_accepts_normal_identifier():
    assert validate_field_name("projectName", "COSMOS_PROJECT_CODE_FIELD") == "projectName"
    assert validate_field_name("salesPerson", "X") == "salesPerson"
    assert validate_field_name("_underscored1", "X") == "_underscored1"


def test_rejects_empty():
    with pytest.raises(InvalidFieldNameError):
        validate_field_name("", "COSMOS_PROJECT_CODE_FIELD")


def test_rejects_sql_injection_attempt():
    with pytest.raises(InvalidFieldNameError):
        validate_field_name("projectName FROM c; DROP TABLE x --", "COSMOS_PROJECT_CODE_FIELD")


def test_rejects_spaces():
    with pytest.raises(InvalidFieldNameError):
        validate_field_name("project Name", "X")


def test_rejects_quotes():
    with pytest.raises(InvalidFieldNameError):
        validate_field_name("projectName'", "X")


def test_rejects_leading_digit():
    with pytest.raises(InvalidFieldNameError):
        validate_field_name("1projectName", "X")


def test_rejects_dot_path_traversal_style():
    with pytest.raises(InvalidFieldNameError):
        validate_field_name("a.b", "X")
