"""Chat attachments: accept every file and present it to a text model.

Every regular file is accepted - executable or not, any extension, any MIME
type.  Nothing is rejected by suffix or sniffed content, and attached files
are never executed, unpacked or handed to another program.  These helpers only
decide how to show the bytes in a prompt:

* decodable text is inlined (bounded to a character budget);
* binary data (including ``.exe``/executables) gets metadata plus a bounded
  hex preview of the header;
* unreadable/missing files become a readable error block instead of raising.
"""

from __future__ import annotations

import codecs
import mimetypes
import os
from dataclasses import dataclass
from pathlib import Path

DEFAULT_TEXT_CHARS = 4000
DEFAULT_BINARY_BYTES = 256
DEFAULT_TOTAL_CHARS = 8192
DEFAULT_ATTACHMENT_PROMPT = "Analyze the attached file(s)."

_SAMPLE_BYTES = 64 * 1024

# Suffixes that mark an executable/script payload even when the extension is
# all we have (e.g. an empty placeholder or a script without a shebang).
_EXECUTABLE_SUFFIXES = {
    ".appimage", ".bat", ".bash", ".cmd", ".com", ".cpl", ".dll", ".exe",
    ".jar", ".msi", ".msix", ".out", ".ps1", ".psm1", ".run", ".scr", ".sh",
    ".sys", ".vbe", ".vbs", ".wsf", ".wsh", ".zsh",
}


@dataclass
class AttachmentInfo:
    """A snapshot of one attached file, ready to render into a prompt."""

    path: str
    name: str
    size: int
    kind: str  # text | binary | missing | directory | error
    format: str = "file"
    executable: bool = False
    preview: str = ""
    shown: int = 0
    truncated: bool = False
    error: str = ""

    @property
    def ok(self) -> bool:
        return self.kind in ("text", "binary")


def format_size(num: int) -> str:
    """Compact human-readable byte count."""
    num = max(0, int(num))
    if num < 1024:
        return f"{num} B"
    units = ("KB", "MB", "GB", "TB")
    value = float(num)
    for unit in units:
        value /= 1024.0
        if value < 1024.0 or unit == units[-1]:
            return f"{value:.1f} {unit}" if value < 100 else f"{value:.0f} {unit}"
    return f"{num} B"


def _sniff_format(head: bytes) -> tuple[str, bool]:
    """Return (format label, executable flag) from the file's leading bytes."""
    if head.startswith(b"MZ"):
        return "PE/DOS executable", True
    if head.startswith(b"\x7fELF"):
        return "ELF executable", True
    if head[:4] in (
        b"\xcf\xfa\xed\xfe", b"\xce\xfa\xed\xfe",
        b"\xfe\xed\xfa\xcf", b"\xfe\xed\xfa\xce",
    ):
        return "Mach-O executable", True
    if head.startswith(b"\xca\xfe\xba\xbe"):
        return "Mach-O universal / Java class", True
    if head.startswith(b"#!"):
        return "script (shebang)", True
    if head.startswith(b"\x00asm"):
        return "WebAssembly module", False
    if head.startswith(b"dex\n"):
        return "Android DEX", False
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "PNG image", False
    if head.startswith(b"\xff\xd8\xff"):
        return "JPEG image", False
    if head.startswith((b"GIF87a", b"GIF89a")):
        return "GIF image", False
    if head.startswith(b"RIFF"):
        return "RIFF media", False
    if head.startswith(b"%PDF-"):
        return "PDF document", False
    if head.startswith((b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")):
        return "ZIP archive", False
    if head.startswith(b"\x1f\x8b"):
        return "GZIP archive", False
    if head.startswith(b"7z\xbc\xaf\x27\x1c"):
        return "7-Zip archive", False
    if head.startswith(b"Rar!\x1a\x07"):
        return "RAR archive", False
    if head.startswith(b"SQLite format 3\x00"):
        return "SQLite database", False
    if head.startswith(b"OggS"):
        return "Ogg media", False
    if head.startswith(b"fLaC"):
        return "FLAC audio", False
    if head.startswith(b"ID3") or head[:2] in (b"\xff\xfb", b"\xff\xf3", b"\xff\xf2"):
        return "MP3 audio", False
    return "binary data", False


def _decode_text(raw: bytes) -> str | None:
    """Decode bytes as text when they plausibly are text; else return None."""
    if raw.startswith(codecs.BOM_UTF32_LE) or raw.startswith(codecs.BOM_UTF32_BE):
        try:
            return raw.decode("utf-32")
        except UnicodeDecodeError:
            return raw.decode("utf-32", errors="replace")
    if raw.startswith(codecs.BOM_UTF16_LE) or raw.startswith(codecs.BOM_UTF16_BE):
        try:
            return raw.decode("utf-16")
        except UnicodeDecodeError:
            return raw.decode("utf-16", errors="replace")
    if raw.startswith(codecs.BOM_UTF8):
        return raw.decode("utf-8-sig", errors="replace")
    if b"\x00" in raw:
        return None
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        pass
    # Windows text files are often cp1252; accept them when control bytes are
    # negligible.  Arbitrary binary data fails this check and gets a hexdump.
    try:
        candidate = raw.decode("cp1252")
    except UnicodeDecodeError:
        candidate = raw.decode("latin-1")
    controls = sum(
        1 for ch in candidate if ord(ch) < 32 and ch not in "\t\n\r\f\b"
    )
    if controls <= max(1, len(candidate) // 100):
        return candidate
    return None


def _hexdump(data: bytes) -> str:
    lines: list[str] = []
    for offset in range(0, len(data), 16):
        chunk = data[offset:offset + 16]
        hex_part = " ".join(f"{byte:02x}" for byte in chunk).ljust(47)
        ascii_part = "".join(
            chr(byte) if 32 <= byte < 127 else "." for byte in chunk
        )
        lines.append(f"{offset:08x}  {hex_part}  |{ascii_part}|")
    return "\n".join(lines) or "(empty)"


def inspect_attachment(
    path: str | os.PathLike[str],
    *,
    text_limit: int = DEFAULT_TEXT_CHARS,
    binary_limit: int = DEFAULT_BINARY_BYTES,
) -> AttachmentInfo:
    """Inspect any regular file.  Never raises and never rejects by type."""
    raw_path = os.fspath(path)
    try:
        absolute = os.path.abspath(os.path.expanduser(raw_path))
    except Exception:
        absolute = raw_path
    name = os.path.basename(absolute.rstrip("\\/")) or absolute or raw_path
    suffix = Path(name).suffix.lower()

    if os.path.isdir(absolute):
        return AttachmentInfo(
            path=absolute, name=name, size=0, kind="directory",
            format="directory",
            error="directories are not attached - choose a file instead",
        )
    if not os.path.exists(absolute):
        return AttachmentInfo(
            path=absolute, name=name, size=0, kind="missing", format="missing",
            executable=suffix in _EXECUTABLE_SUFFIXES,
            error="file not found",
        )
    try:
        size = os.path.getsize(absolute)
    except OSError as exc:
        return AttachmentInfo(
            path=absolute, name=name, size=0, kind="error", format="error",
            executable=suffix in _EXECUTABLE_SUFFIXES,
            error=f"cannot stat file: {exc}",
        )

    try:
        with open(absolute, "rb") as fh:
            head = fh.read(_SAMPLE_BYTES)
    except OSError as exc:
        return AttachmentInfo(
            path=absolute, name=name, size=size, kind="error", format="error",
            executable=suffix in _EXECUTABLE_SUFFIXES,
            error=f"cannot read file: {exc}",
        )

    sniff_format, magic_exec = _sniff_format(head)
    executable = bool(magic_exec or suffix in _EXECUTABLE_SUFFIXES)
    decoded = _decode_text(head)

    if decoded is not None:
        limit = max(0, int(text_limit))
        preview = decoded[:limit]
        truncated = len(decoded) > limit or size > len(head)
        fmt = sniff_format if sniff_format != "binary data" else "text"
        if fmt == "text" and suffix:
            guessed, _ = mimetypes.guess_type(name)
            if guessed and guessed.startswith("text/"):
                fmt = f"text ({guessed})"
        return AttachmentInfo(
            path=absolute, name=name, size=size, kind="text", format=fmt,
            executable=executable, preview=preview, shown=len(preview),
            truncated=truncated,
        )

    limit_bytes = max(0, int(binary_limit))
    preview_bytes = head[:limit_bytes]
    truncated = size > len(preview_bytes)
    fmt = sniff_format
    if fmt == "binary data":
        guessed, _ = mimetypes.guess_type(name)
        if guessed:
            fmt = guessed
        elif suffix:
            fmt = f"{suffix.lstrip('.').upper()} binary"
    return AttachmentInfo(
        path=absolute, name=name, size=size, kind="binary", format=fmt,
        executable=executable, preview=_hexdump(preview_bytes),
        shown=len(preview_bytes), truncated=truncated,
    )


def render_attachment(info: AttachmentInfo) -> str:
    """Render one attachment as a prompt block the model can read."""
    header = f"=== ATTACHED FILE: {info.name} ==="
    lines = [
        header,
        f"Path: {info.path}",
        f"Size: {info.size} bytes ({format_size(info.size)})",
        "Type: " + info.format + (" [executable]" if info.executable else ""),
    ]
    if info.kind == "text":
        if info.truncated:
            lines.append(
                f"Content (text; first {info.shown} characters shown, "
                f"file is {info.size} bytes):"
            )
        else:
            lines.append("Content (text):")
        lines.append(info.preview if info.preview else "(empty file)")
    elif info.kind == "binary":
        if info.executable:
            note = (
                "Executable/binary file attached as data only - it was NOT "
                "executed by LocalForge."
            )
        else:
            note = "Binary file attached as data (not executed)."
        lines.append(note)
        if info.truncated:
            lines.append(
                f"Hex preview (first {info.shown} of {info.size} bytes):"
            )
        else:
            lines.append(f"Hex preview ({info.shown} bytes):")
        lines.append(info.preview if info.preview else "(empty file)")
    else:
        lines.append(f"Attachment error: {info.error or info.kind}")
    lines.append(f"=== END ATTACHED FILE: {info.name} ===")
    return "\n".join(lines)


def format_attachments(
    paths: list[str] | tuple[str, ...],
    *,
    total_chars: int = DEFAULT_TOTAL_CHARS,
    text_chars: int = DEFAULT_TEXT_CHARS,
    binary_bytes: int = DEFAULT_BINARY_BYTES,
) -> str:
    """Format every path into one bounded attachment-context block."""
    items = [os.fspath(p) for p in paths]
    if not items:
        return ""
    budget = max(240, int(total_chars))
    # Reserve room for a possible "omitted files" footer on multi-file input
    # so the returned block stays within the requested budget.
    reserve = min(96, max(0, budget - 240)) if len(items) > 1 else 0
    block_budget = budget - reserve
    header = f"[ATTACHMENTS: {len(items)} file(s)]"
    parts = [header]
    used = len(header)
    omitted = 0
    for index, path in enumerate(items):
        info = inspect_attachment(
            path, text_limit=text_chars, binary_limit=binary_bytes
        )
        block = render_attachment(info)
        room = block_budget - used - 2  # two newlines between blocks
        if room <= 140:
            omitted = len(items) - index
            break
        if len(block) > room:
            marker = "\n...[attachment truncated to fit context budget]..."
            block = block[:max(0, room - len(marker))] + marker
        parts.append(block)
        used += len(block) + 2
    if omitted:
        parts.append(
            f"[{omitted} more attachment(s) omitted - context budget reached]"
        )
    result = "\n\n".join(parts)
    if len(result) > budget:
        result = result[:budget]
    return result
