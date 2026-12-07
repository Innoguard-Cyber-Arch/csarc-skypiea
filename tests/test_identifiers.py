import pytest

from csarc_skypiea.identifiers import (
    Identifier,
    IdentifierError,
    parse_identifier,
)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "10.1145/3605764.3623985",
            Identifier("doi", "10.1145/3605764.3623985"),
        ),
        ("doi:10.1145/ABC", Identifier("doi", "10.1145/abc")),
        ("https://doi.org/10.1145/ABC", Identifier("doi", "10.1145/abc")),
        ("2302.12173", Identifier("arxiv", "2302.12173")),
        ("arXiv:2302.12173v2", Identifier("arxiv", "2302.12173", "v2")),
        ("cs/0101001", Identifier("arxiv", "cs/0101001")),
        (
            "https://arxiv.org/abs/2302.12173v1",
            Identifier("arxiv", "2302.12173", "v1"),
        ),
        (
            "https://arxiv.org/pdf/2302.12173.pdf",
            Identifier("arxiv", "2302.12173"),
        ),
        ("10.48550/arXiv.2302.12173", Identifier("arxiv", "2302.12173")),
        (
            "https://example.org/report.pdf",
            Identifier("url", "https://example.org/report.pdf"),
        ),
    ],
)
def test_parse_identifier(text: str, expected: Identifier) -> None:
    assert parse_identifier(text) == expected


@pytest.mark.parametrize(
    "text", ["hello", "doi:11.1/x", "file:///etc/passwd", ""]
)
def test_unrecognized_input(text: str) -> None:
    with pytest.raises(IdentifierError):
        parse_identifier(text)
