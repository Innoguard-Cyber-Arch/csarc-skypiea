"""Minimal PDF checks with the standard library only.

This module checks the PDF header and trailer, and reads title candidates
for ``scan``: the document information title, the XMP title, and the text
of the first content stream, which is usually the first page. It is not a
general text extractor; files whose text it cannot read stay unmatched.
"""

import re
import zlib

HEADER = b"%PDF-"
TRAILER = b"%%EOF"
MEDIA_TYPE = "application/pdf"
# Limits that keep a hostile file from using much memory or time.
MAX_STREAMS = 50
MAX_INFLATED = 4 * 1024 * 1024
TEXT_CHARS = 2000

_STREAM = re.compile(rb"stream\r?\n(.*?)\r?\nendstream", re.DOTALL)
_INFO_TITLE = re.compile(rb"/Title\s*(\((?:\\.|[^\\)])*\)|<[0-9A-Fa-f\s]*>)")
_XMP_TITLE = re.compile(rb"<dc:title>.*?<rdf:li[^>]*>(.*?)</rdf:li>", re.DOTALL)
_TEXT_OP = re.compile(rb"\((?:\\.|[^\\)])*\)|<[0-9A-Fa-f\s]+>|\bTJ\b|\bTj\b")
_ESCAPES = {
    b"n": b"\n",
    b"r": b"\r",
    b"t": b"\t",
    b"b": b"\b",
    b"f": b"\f",
    b"(": b"(",
    b")": b")",
    b"\\": b"\\",
}


def is_pdf(data: bytes) -> bool:
    """Return whether ``data`` has a PDF header and an end-of-file marker."""
    return HEADER in data[:1024] and TRAILER in data[-2048:]


def title_candidates(data: bytes) -> list[str]:
    """Return possible titles: metadata titles, then first-page text."""
    found = []
    if match := _INFO_TITLE.search(data):
        found.append(_pdf_string(match.group(1)))
    streams = list(_streams(data))
    for raw in [data, *streams]:
        if match := _XMP_TITLE.search(raw):
            found.append(match.group(1).decode("utf-8", "replace"))
            break
    for stream in streams:
        if b"BT" in stream and (text := _stream_text(stream)):
            found.append(text)
            break
    return [" ".join(t.split()) for t in found if t.strip()]


def _streams(data: bytes) -> list[bytes]:
    result = []
    for match in _STREAM.finditer(data):
        if len(result) >= MAX_STREAMS:
            break
        raw = match.group(1)
        try:
            inflater = zlib.decompressobj()
            result.append(inflater.decompress(raw, MAX_INFLATED))
        except zlib.error:
            result.append(raw)
    return result


def _stream_text(stream: bytes) -> str:
    parts: list[str] = []
    for token in _TEXT_OP.findall(stream):
        if token in (b"TJ", b"Tj"):
            continue
        parts.append(_pdf_string(token))
        if sum(map(len, parts)) > TEXT_CHARS:
            break
    return "".join(parts)


def _pdf_string(token: bytes) -> str:
    if token.startswith(b"<"):
        digits = re.sub(rb"\s", b"", token[1:-1])
        raw = bytes.fromhex((digits + b"0" * (len(digits) % 2)).decode())
    else:
        raw = _unescape(token[1:-1])
    if raw.startswith(b"\xfe\xff"):
        return raw[2:].decode("utf-16-be", "replace")
    return raw.decode("latin-1")


def _unescape(body: bytes) -> bytes:
    out = bytearray()
    index = 0
    while index < len(body):
        char = body[index : index + 1]
        if char != b"\\":
            out += char
            index += 1
            continue
        following = body[index + 1 : index + 2]
        if following in _ESCAPES:
            out += _ESCAPES[following]
            index += 2
        elif following.isdigit():
            octal = re.match(rb"[0-7]{1,3}", body[index + 1 :])
            digits = octal.group(0) if octal else b"0"
            out.append(int(digits, 8) & 0xFF)
            index += 1 + len(digits)
        else:
            index += 2
    return bytes(out)
