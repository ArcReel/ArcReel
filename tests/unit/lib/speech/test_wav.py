import random
import re
import struct
import wave
from io import BytesIO

import pytest

from lib.speech.wav import _CHUNK, _EMPTY_FILLER_IDS, _SCAN_WINDOW, _SIZE, _has_list_subchunks, normalize_wav_header

_PCM_FMT = struct.pack("<HHIIHH", 1, 1, 24000, 48000, 2, 16)
_SAMPLES = b"\x01\x02\x03\x04" * 120


def _chunk(name: bytes, body: bytes, *, size: int | None = None) -> bytes:
    return struct.pack("<4sI", name, len(body) if size is None else size) + body + b"\0" * (len(body) % 2)


def _riff(*chunks: bytes, size: int | None = None) -> bytes:
    body = b"WAVE" + b"".join(chunks)
    return struct.pack("<4sI", b"RIFF", len(body) if size is None else size) + body


@pytest.mark.parametrize(
    ("riff_size", "data_size"),
    [
        (0x7FFFFFBF, 0x7FFFFF9B),
        (0x7FFFFFFF, 0x7FFFFFFF),
        (0xFFFFFFFF, 0xFFFFFFFF),
        (0xFFFFFFFF, 0xFFFFFFDB),
        (0xFFFFFFFF, None),
        (None, 0xFFFFFFFF),
        (0, 0),
    ],
)
def test_normalize_streaming_sizes_preserves_chunks_and_pcm(riff_size: int | None, data_size: int | None):
    prefix = (_chunk(b"JUNK", b"abc"), _chunk(b"fmt ", _PCM_FMT), _chunk(b"fact", struct.pack("<I", 240)))
    suffix = (_chunk(b"LIST", b"INFO" + _chunk(b"INAM", b"clip\0")), _chunk(b"zzzz", b"extra"))
    streamed = _riff(*prefix, _chunk(b"data", _SAMPLES, size=data_size), *suffix, size=riff_size)
    expected = _riff(*prefix, _chunk(b"data", _SAMPLES), *suffix)

    normalized = normalize_wav_header(streamed)

    assert normalized == expected
    with wave.open(BytesIO(normalized), "rb") as wav:
        assert wav.getnframes() == 240
        assert wav.getnframes() / wav.getframerate() == 0.01
        assert wav.readframes(240) == _SAMPLES


def test_normalize_preserves_padding_after_odd_pcm_size():
    pcm24 = struct.pack("<HHIIHH", 1, 1, 24000, 72000, 3, 24)
    prefix = _chunk(b"fmt ", pcm24)
    samples = b"\x11\x22\x33" * 3
    tail = _chunk(b"JUNK", b"ab")
    streamed = _riff(prefix, _chunk(b"data", samples, size=0xFFFFFFFF), tail, size=0xFFFFFFFF)

    assert normalize_wav_header(streamed) == _riff(prefix, _chunk(b"data", samples), tail)


def test_normalize_preserves_unpadded_odd_trailing_chunk_at_eof():
    prefix = _chunk(b"fmt ", _PCM_FMT)
    unpadded_tail = struct.pack("<4sI", b"JUNK", 3) + b"abc"
    streamed = _riff(prefix, _chunk(b"data", _SAMPLES, size=0xFFFFFFFF), unpadded_tail, size=0xFFFFFFFF)
    expected = _riff(prefix, _chunk(b"data", _SAMPLES), unpadded_tail)

    normalized = normalize_wav_header(streamed)

    assert normalized == expected
    with wave.open(BytesIO(normalized), "rb") as wav:
        assert wav.getnframes() == 240
        assert wav.readframes(240) == _SAMPLES


@pytest.mark.parametrize("padding_id", [b"JUNK", b"PAD "])
@pytest.mark.parametrize("padding_at_eof", [False, True])
def test_normalize_preserves_empty_padding_in_trailing_chain(padding_id: bytes, padding_at_eof: bool):
    prefix = _chunk(b"fmt ", _PCM_FMT)
    samples = _SAMPLES * 50
    padding = _chunk(padding_id, b"")
    metadata = _chunk(b"LIST", b"INFO" + _chunk(b"INAM", b"clip\0"))
    suffix = (metadata, padding) if padding_at_eof else (padding, metadata)
    streamed = _riff(prefix, _chunk(b"data", samples, size=0xFFFFFFFF), *suffix, size=0xFFFFFFFF)

    normalized = normalize_wav_header(streamed)

    with wave.open(BytesIO(normalized), "rb") as wav:
        assert wav.getnframes() == 12_000
        assert wav.readframes(12_000) == samples
    assert normalized == _riff(prefix, _chunk(b"data", samples), *suffix)


@pytest.mark.parametrize("chunk_like_samples", [b"JUNK\0\0\0\0", _chunk(b"JUNK", b"\x01\x02\x03\x04")])
def test_normalize_rejects_ambiguous_pcm_and_filler_boundary(chunk_like_samples: bytes):
    samples = _SAMPLES[: -len(chunk_like_samples)] + chunk_like_samples
    prefix = _chunk(b"fmt ", _PCM_FMT)
    streamed = _riff(prefix, _chunk(b"data", samples, size=0xFFFFFFFF), size=0xFFFFFFFF)

    with pytest.raises(ValueError, match="Invalid WAV: cannot determine PCM data length"):
        normalize_wav_header(streamed)


@pytest.mark.parametrize("suffix", [b"", _chunk(b"LIST", b"INFO" + _chunk(b"INAM", b"clip\0"))], ids=["eof", "list"])
def test_normalize_does_not_truncate_pcm_ending_with_ascii_and_silence(suffix: bytes):
    samples = _SAMPLES[:-8] + b"ABCD\x00\x00\x00\x00"
    prefix = _chunk(b"fmt ", _PCM_FMT)
    streamed = _riff(prefix, _chunk(b"data", samples, size=0xFFFFFFFF), suffix, size=0xFFFFFFFF)

    normalized = normalize_wav_header(streamed)

    assert normalized == _riff(prefix, _chunk(b"data", samples), suffix)
    with wave.open(BytesIO(normalized), "rb") as wav:
        assert wav.getnframes() == 240
        assert wav.readframes(240) == samples


def test_normalize_repairs_extensible_pcm_and_float_riff_streaming_sizes():
    pcm_subformat = bytes.fromhex("01000000 0000 1000 8000 00aa00389b71")
    ext_fmt = struct.pack("<HHIIHHHHI", 0xFFFE, 1, 24000, 48000, 2, 16, 22, 16, 4) + pcm_subformat
    ext_streamed = _riff(_chunk(b"fmt ", ext_fmt), _chunk(b"data", _SAMPLES, size=0xFFFFFFFF), size=0xFFFFFFFF)
    ext_normalized = normalize_wav_header(ext_streamed)

    assert ext_normalized == _riff(_chunk(b"fmt ", ext_fmt), _chunk(b"data", _SAMPLES))
    with wave.open(BytesIO(ext_normalized), "rb") as wav:
        assert wav.getnframes() == 240

    float_fmt = struct.pack("<HHIIHHH", 3, 1, 24000, 96000, 4, 32, 0)
    float_chunks = (
        _chunk(b"fmt ", float_fmt),
        _chunk(b"fact", struct.pack("<I", 1)),
        _chunk(b"data", struct.pack("<f", 0.5)),
    )
    assert normalize_wav_header(_riff(*float_chunks, size=0xFFFFFFFF)) == _riff(*float_chunks)


@pytest.mark.parametrize(
    "content",
    [
        _riff(_chunk(b"fmt ", _PCM_FMT), _chunk(b"data", _SAMPLES), _chunk(b"JUNK", b"abc")),
        _riff(_chunk(b"fmt ", _PCM_FMT), _chunk(b"data", b""), _chunk(b"JUNK", b"abc")),
        _riff(
            _chunk(b"fmt ", struct.pack("<HHIIHH", 1, 1, 8000, 8000, 1, 8)),
            struct.pack("<4sI", b"data", 1) + b"\x80",
        ),
        _riff(
            _chunk(b"fmt ", struct.pack("<HHIIHHH", 3, 1, 24000, 96000, 4, 32, 0)),
            _chunk(b"fact", struct.pack("<I", 1)),
            _chunk(b"data", struct.pack("<f", 0.5)),
        ),
        b"",
        b"ID3\x03\x00\x00",
        b"fLaC\x00",
        b"OggS\x00",
        b"OpusHead",
        b"RIFF\x04\x00\x00\x00WEBP",
    ],
    ids=["pcm", "empty-pcm-with-tail", "unpadded-pcm", "float", "empty", "mp3", "flac", "ogg", "opus", "other-riff"],
)
def test_normalize_passes_through_valid_wav_and_other_formats(content: bytes):
    assert normalize_wav_header(content) == content


@pytest.mark.parametrize(
    ("content", "reason"),
    [
        (b"RIFF\xff\xff\xff\xffWAV", "truncated RIFF header"),
        (_riff(_chunk(b"data", _SAMPLES)), "expected one data chunk after fmt"),
        (_riff(_chunk(b"fmt ", _PCM_FMT)), "missing fmt or data"),
        (_riff(_chunk(b"fmt ", _PCM_FMT[:8]), _chunk(b"data", _SAMPLES)), "truncated fmt chunk"),
        (_riff(_chunk(b"fmt ", _PCM_FMT), _chunk(b"data", _SAMPLES), size=1000), "RIFF size does not match"),
        (_riff(_chunk(b"fmt ", _PCM_FMT), _chunk(b"data", _SAMPLES, size=600)), "truncated b'data' chunk"),
        (_riff(_chunk(b"fmt ", _PCM_FMT), _chunk(b"data", b"x")), "incomplete PCM frame"),
        (_riff(_chunk(b"fmt ", _PCM_FMT), _chunk(b"data", _SAMPLES), b"JUN"), "truncated chunk header"),
        (_riff(_chunk(b"fmt ", _PCM_FMT), _chunk(b"data", _SAMPLES), b"\0" * 8), "invalid chunk ID"),
        (
            _riff(
                _chunk(b"fmt ", struct.pack("<HHIIHH", 1, 1, 8000, 8000, 1, 8)),
                _chunk(b"data", b"\x80", size=0xFFFFFFFF),
            ),
            "cannot determine PCM data length",
        ),
    ],
)
def test_normalize_rejects_corrupt_or_ambiguous_wav(content: bytes, reason: str):
    with pytest.raises(ValueError, match=f"Invalid WAV: {reason}"):
        normalize_wav_header(content)


_REF_TRAILING_FOURCC = re.compile(rb"[A-Za-z0-9]{2,4} *")


def _reference_find_data_size(content: bytes, start: int, frame_size: int) -> int:
    """Original naive 2-byte backward scanner used as a differential oracle."""
    end = len(content)
    boundaries = {end: False}
    structured_boundary = None
    for offset in range((end - _CHUNK.size) & ~1, start - 1, -2):
        size = _SIZE.unpack_from(content, offset + 4)[0]
        chunk_end = offset + _CHUNK.size + size
        if chunk_end == end:
            next_chunk = end
        else:
            next_chunk = chunk_end + (size & 1)
            if size & 1 and (next_chunk > end or content[next_chunk - 1] != 0):
                continue
        has_list = boundaries.get(next_chunk)
        if has_list is None or not _REF_TRAILING_FOURCC.fullmatch(content, offset, offset + 4):
            continue
        name = content[offset : offset + 4]
        if size == 0 and name not in _EMPTY_FILLER_IDS:
            continue
        if name == b"LIST":
            list_start = offset + _CHUNK.size
            if size < 4 or not _REF_TRAILING_FOURCC.fullmatch(content, list_start, list_start + 4):
                continue
            has_list = has_list or _has_list_subchunks(content, list_start, chunk_end)
        boundaries[offset] = has_list
        if has_list:
            structured_boundary = offset

    candidate_boundaries = boundaries if structured_boundary is None else (structured_boundary,)
    sizes = []
    for boundary in candidate_boundaries:
        span = boundary - start
        if span % frame_size == 0:
            sizes.append(span)
        if span > 0 and span % 2 == 0 and content[boundary - 1] == 0 and (span - 1) % frame_size == 0:
            sizes.append(span - 1)
        if len(sizes) > 1:
            break
    if len(sizes) != 1:
        raise ValueError("Invalid WAV: cannot determine PCM data length")
    return sizes[0]


def test_find_data_size_matches_naive_oracle_across_random_and_edge_payloads():
    from lib.speech.wav import _find_data_size

    rng = random.Random(20260410)
    prefix = _chunk(b"fmt ", _PCM_FMT)
    data_start = 12 + len(prefix) + 8
    list_info = _chunk(b"LIST", b"INFO" + _chunk(b"INAM", b"voice\0") + _chunk(b"ICMT", b"odd"))

    cases: list[tuple[bytes, int]] = [
        # Empty, tiny, and ASCII-heavy adversarial payloads
        (_riff(prefix, _chunk(b"data", b"A" * 64, size=0xFFFFFFFF), size=0xFFFFFFFF), 2),
        (_riff(prefix, _chunk(b"data", b"LISTINFOJUNK" * 16, size=0xFFFFFFFF), list_info, size=0xFFFFFFFF), 2),
        (_riff(prefix, _chunk(b"data", b" " * 64, size=0xFFFFFFFF), _chunk(b"ab  ", b"xyz"), size=0xFFFFFFFF), 2),
        (
            _riff(
                prefix, _chunk(b"data", b"\x00" * 64, size=0xFFFFFFFF), _chunk(b"PAD ", b""), list_info, size=0xFFFFFFFF
            ),
            2,
        ),
        (
            _riff(
                prefix, _chunk(b"data", b"\x11\x22\x33" * 7, size=0xFFFFFFFF), _chunk(b"abc ", b"123"), size=0xFFFFFFFF
            ),
            3,
        ),
        # Unpadded odd trailing chunk at EOF
        (
            _riff(
                prefix,
                _chunk(b"data", _SAMPLES, size=0xFFFFFFFF),
                struct.pack("<4sI", b"xy  ", 5) + b"12345",
                size=0xFFFFFFFF,
            ),
            2,
        ),
    ]

    for i in range(40):
        frame_size = rng.choice((1, 2, 3, 4, 6))
        n_frames = rng.randint(1, 512)
        if i % 3 == 0:
            # ASCII-heavy bytes to stress false-positive FourCC filtering
            pcm = bytes(
                rng.choices(
                    b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789 \x00\x01", k=frame_size * n_frames
                )
            )
        else:
            pcm = rng.randbytes(frame_size * n_frames)
        tails = []
        mode = i % 5
        if mode == 1:
            tails.append(list_info)
        elif mode == 2:
            tails.append(_chunk(b"JUNK", rng.randbytes(rng.randint(0, 17))))
            tails.append(list_info)
        elif mode == 3:
            tails.append(_chunk(b"ab  ", rng.randbytes(rng.randint(1, 15))))
        elif mode == 4:
            tails.append(struct.pack("<4sI", b"JUNK", 3) + b"xyz")
        payload = _riff(prefix, _chunk(b"data", pcm, size=0xFFFFFFFF), *tails, size=0xFFFFFFFF)
        cases.append((payload, frame_size))

    for payload, frame_size in cases:
        try:
            expected = _reference_find_data_size(payload, data_start, frame_size)
        except ValueError:
            with pytest.raises(ValueError, match="Invalid WAV: cannot determine PCM data length"):
                _find_data_size(payload, data_start, frame_size)
        else:
            assert _find_data_size(payload, data_start, frame_size) == expected


@pytest.mark.parametrize("delta", [-4, -2, 0, 2, 4])
def test_normalize_window_boundary_straddling_chunks(delta: int):
    """Chunk headers right across _SCAN_WINDOW boundaries must be detected identically."""
    prefix = _chunk(b"fmt ", _PCM_FMT)
    pcm_len = _SCAN_WINDOW + delta
    pcm = b"\x05\x06" * (pcm_len // 2)
    tail = _chunk(b"LIST", b"INFO" + _chunk(b"INAM", b"boundary\0"))
    streamed = _riff(prefix, _chunk(b"data", pcm, size=0xFFFFFFFF), tail, size=0xFFFFFFFF)
    expected = _riff(prefix, _chunk(b"data", pcm), tail)

    assert normalize_wav_header(streamed) == expected
