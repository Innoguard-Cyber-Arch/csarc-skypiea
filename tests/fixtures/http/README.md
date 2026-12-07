# Recorded HTTP responses

Tests replay these files instead of calling the network.

- `arxiv-id-2302.12173.xml`, `arxiv-search-indirect-prompt-injection.xml`:
  arXiv API responses recorded on 2026-12-07. arXiv metadata is CC0.
- `openalex-W4388886073.json`: an OpenAlex work recorded on 2026-12-07 and
  trimmed to the fields the tests read. OpenAlex data is CC0.
- `openalex-W1000000001-synthetic.json`: a synthetic closed-access work with
  the same shape. Its DOI uses the `10.5555` test prefix.
