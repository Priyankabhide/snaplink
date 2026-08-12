"""Short-code generation."""

import pytest

from app.services.codegen import (
    ALPHABET,
    CODE_LENGTH,
    RESERVED_CODES,
    generate_code,
    is_reserved,
    is_valid_alias,
)


def test_code_has_the_expected_length_and_alphabet():
    code = generate_code()

    assert len(code) == CODE_LENGTH
    assert set(code) <= set(ALPHABET)


def test_alphabet_is_base62():
    assert len(ALPHABET) == 62
    assert len(set(ALPHABET)) == 62


def test_codes_are_not_sequential():
    """Sequential codes would let anyone enumerate every link in the system."""
    codes = {generate_code() for _ in range(200)}

    # 200 draws from 62**7 should essentially never collide.
    assert len(codes) == 200


def test_length_is_configurable():
    assert len(generate_code(12)) == 12


@pytest.mark.parametrize("alias", ["abc", "my-link", "my_link", "A1b2C3", "a" * 32])
def test_valid_aliases_are_accepted(alias):
    assert is_valid_alias(alias)


@pytest.mark.parametrize(
    "alias",
    [
        "ab",  # too short
        "a" * 33,  # too long
        "has space",
        "has/slash",
        "has.dot",
        "has?query",
        "emoji-\U0001f600",
        "",
    ],
)
def test_invalid_aliases_are_rejected(alias):
    assert not is_valid_alias(alias)


@pytest.mark.parametrize("alias", ["api", "API", "docs", "health", "static"])
def test_route_shadowing_aliases_are_reserved(alias):
    """`GET /<code>` sits at the root, so these would collide with real routes."""
    assert is_reserved(alias)


def test_reserved_list_covers_the_api_prefix():
    assert "api" in RESERVED_CODES


def test_ordinary_alias_is_not_reserved():
    assert not is_reserved("my-campaign")
