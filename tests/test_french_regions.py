"""A small French town missing from the city list still counts by its region."""
import pytest

import prefilter


@pytest.mark.parametrize("location, area", [
    ("Vedène, Provence-Alpes-Côte d'Azur Region, France", "out"),  # Vinci, Dec 2026
    ("Rennes, Brittany, France", "out"),
    ("Provence, France", "out"),
    ("Île-de-France, France", "home"),
    ("Paris Region, France", "home"),
    ("France", "vague"),  # may still be Paris: the job page is checked when scored
])
def test_french_regions_decide_the_area(location, area):
    assert prefilter.target_area(location) == area
