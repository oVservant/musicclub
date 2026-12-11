"""Property tests for the fuzzy-matching key used by the Plex duplicate check."""

from hypothesis import given
from hypothesis import strategies as st

import musicctl


@given(st.text())
def test_idempotent(text):
    once = musicctl.norm(text)
    assert musicctl.norm(once) == once


@given(st.text())
def test_only_letters_and_digits(text):
    result = musicctl.norm(text)
    assert result == "" or result.isalnum()


def test_accents_do_not_change_the_key():
    assert musicctl.norm("Motörhead") == musicctl.norm("Motorhead")
    assert musicctl.norm("Sigur Rós") == musicctl.norm("Sigur Ros")
    assert musicctl.norm("Björk") == musicctl.norm("Bjork")


def test_case_punctuation_and_ampersand():
    assert musicctl.norm("AC/DC") == musicctl.norm("acdc")
    assert musicctl.norm("Simon & Garfunkel") == musicctl.norm("Simon and Garfunkel")
    assert musicctl.norm("Godspeed You! Black Emperor") == musicctl.norm(
        "godspeed you black emperor"
    )


def test_non_latin_text_is_kept():
    assert musicctl.norm("椎名林檎") == "椎名林檎"
