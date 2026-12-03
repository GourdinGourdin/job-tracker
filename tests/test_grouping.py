"""Which postings count as the same job listed in several cities."""

import pytest

from ui_common import normalise_title


@pytest.mark.parametrize("a, b", [
    ("Security Engineer - Paris", "Security Engineer - London"),
    ("Product Manager (Paris)", "Product Manager"),
    ("Data Scientist (m/f)", "Data Scientist H/F"),
    ("Fullstack Engineer (x/f/m) - Paris", "Fullstack Engineer M/F"),
    ("Care Expert - Belgium 🇧🇪", "Care Expert - Spain 🇪🇸"),
    ("Business Developer - Paris, France", "Business Developer, Remote"),
])
def test_same_job(a, b):
    assert normalise_title(a) == normalise_title(b)


@pytest.mark.parametrize("a, b", [
    ("Security Engineer, Infrastructure", "Security Engineer, Product"),
    ("AI Applied Engineer, Director", "AI Applied Engineer"),
    ("Account Executive - Enterprise", "Account Executive - Paris"),
    ("Fullstack Engineer - Tech Foundations", "Fullstack Engineer - Growth"),
])
def test_different_jobs(a, b):
    assert normalise_title(a) != normalise_title(b)
