"""Some sites (Schneider Electric's Jibe feed) send the description as one flat
block of text. The dashboard rebuilds headings, bullets and paragraphs from it."""

from ui_split import _description_html, reflow_flat

FLAT = ("Votre environnement de travail Rejoignez l'activité Industrial Automation à Carros. "
        "Vous intégrerez une équipe internationale. Vos missions Au sein de l'équipe, vous participerez "
        "aux lancements : Contribuer à la préparation des outils. Participer à la création des supports. "
        "Réaliser des contrôles qualité. Profil recherché · Bac+5 en école de commerce · Anglais courant "
        "Ce que nous offrons Un environnement international.")


def test_a_flat_description_gets_headings_and_bullets_back():
    lines = reflow_flat(FLAT).splitlines()
    assert "Votre environnement de travail" in lines
    assert "Vos missions" in lines
    assert "Profil recherché" in lines
    assert "Ce que nous offrons" in lines
    assert "- Contribuer à la préparation des outils." in lines
    assert "- Participer à la création des supports." in lines
    assert "- Réaliser des contrôles qualité." in lines
    assert "- Bac+5 en école de commerce" in lines


def test_the_pane_shows_the_rebuilt_layout():
    pane = _description_html(FLAT)
    assert "<h5>Vos missions</h5>" in pane
    assert "<li>Contribuer à la préparation des outils.</li>" in pane


def test_a_description_that_already_has_lines_is_left_alone():
    text = "About us\nWe build things. Vos missions are many.\n- Analyser des données"
    assert reflow_flat(text) == text


def test_english_flat_description():
    flat = ("Position Overview Schneider Electric has an opportunity for an analyst on our digital team. "
            "What you will do Build dashboards for the sales team. Qualifications A degree in business or data. "
            "What we offer A great place to start your career and grow with us.")
    lines = reflow_flat(flat).splitlines()
    for heading in ("Position Overview", "What you will do", "Qualifications", "What we offer"):
        assert heading in lines
