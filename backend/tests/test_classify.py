import pytest

from app.ingestion.classify import classify_category, classify_doc_type, document_number


@pytest.mark.parametrize("title,expected", [
    ("Doc 45 - Infringement - Car 12 - Causing a collision with car 1", "decision"),
    ("Doc 46 - Decision - Car 22 - Alleged forcing Car 18 off track", "decision"),
    ("Doc 40 - Summons - Car 12 - Alleged causing a collision", "summons"),
    ("Doc 50 - Final Race Classification", "classification"),
    ("Doc 3 - Race Director's Event Notes", "notes"),
    ("Doc 9 - Decision - Qualifying SC2-SC1 times", "other"),
])
def test_doc_types(title, expected):
    assert classify_doc_type(title) == expected


@pytest.mark.parametrize("text,expected", [
    ("Car 12 caused a collision with Car 1", "collision"),
    ("Alleged forcing Car 18 off track", "forcing_off_track"),
    ("forcing another driver off of the track", "forcing_off_track"),
    ("Leaving the track and gaining a lasting advantage", "leaving_track_advantage"),
    ("Impeding of car 12", "impeding"),
    ("Unsafe rejoin in Turn 4", "unsafe_rejoin"),
    ("Alleged rejoining the track unsafely", "unsafe_rejoin"),
    ("More than one change of direction", "change_of_direction"),
    ("Failure to follow Race Director's instructions", "instructions"),
    ("Unsafe release", "unsafe_release"),
    ("Pit lane speeding", "pit_lane_speeding"),
    ("Something else entirely", "other"),
])
def test_categories(text, expected):
    assert classify_category(text) == expected


def test_document_number():
    assert document_number("Doc 45 - Infringement") == 45
    assert document_number("Infringement") is None
