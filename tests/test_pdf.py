from conftest import make_pdf

from csarc_skypiea.pdf import is_pdf, title_candidates


def test_is_pdf() -> None:
    assert is_pdf(make_pdf("x"))
    assert not is_pdf(b"<html>%PDF-</html>")
    assert not is_pdf(make_pdf("x")[:-8])


def test_title_candidates_read_info_and_first_page() -> None:
    data = make_pdf("A Study \\(Draft\\) of Things", info_title="Info Title")
    assert title_candidates(data) == [
        "Info Title",
        "A Study \\(Draft\\) of Things",
    ]


def test_title_candidates_of_text_free_pdf() -> None:
    assert title_candidates(b"%PDF-1.7\n%%EOF\n") == []
