"""zip_scratch.py -- A ZIP archive writer built from scratch in pure Python.

This module writes the raw byte structure of the ZIP / PKZIP file format
(see PKWARE's APPNOTE.TXT) entirely by hand:

    * Local File Header      (signature PK\\x03\\x04)
    * File data              (stored uncompressed, method 0 = "Store")
    * Central Directory       (signature PK\\x01\\x02, one record per file)
    * End Of Central Directory / EOCD (signature PK\\x05\\x06)

Only the *Store* method (0, uncompressed) is implemented -- see README.

The CRC-32 checksum is computed with ``zlib.crc32``. That is the standard
checksum ZIP uses; reimplementing CRC-32 is not the point of this project,
the point is the ZIP *container* byte layout. This dependency is documented
honestly in the README.

Nothing here imports ``zipfile`` -- that module is only used by the tests as
a reference oracle.
"""

from __future__ import annotations

import struct
import sys
import time
import zlib

# --- ZIP format constants ---------------------------------------------------

_SIG_LOCAL = 0x04034B50   # b"PK\x03\x04"  Local File Header
_SIG_CDIR = 0x02014B50    # b"PK\x01\x02"  Central Directory record
_SIG_EOCD = 0x06054B50    # b"PK\x05\x06"  End Of Central Directory

_METHOD_STORE = 0         # compression method 0 == stored / uncompressed
_VERSION_NEEDED = 20      # 2.0 -- enough for basic store + folders
_VERSION_MADE_BY = 20

# General purpose bit flag: bit 11 signals that the file name is UTF-8.
_FLAG_UTF8 = 0x0800

# Info-ZIP Unicode Path Extra Field header id. Some ``unzip`` builds ignore
# the UTF-8 flag (bit 11) and mangle non-ASCII names via CP437; this extra
# field carries the UTF-8 name explicitly so those readers reconstruct it
# correctly. It is only emitted for names that are not pure ASCII.
_EXTRA_UNICODE_PATH = 0x7075


def _unicode_path_extra(name_bytes: bytes) -> bytes:
    """Build an Info-ZIP Unicode Path Extra Field (0x7075) for ``name_bytes``.

    Layout of the field data:
        Version   1 byte  (= 1)
        NameCRC32 4 bytes (CRC-32 of the standard file-name field)
        UnicodeName  variable  (UTF-8 name, no trailing NUL)
    """
    version = 1
    name_crc = zlib.crc32(name_bytes) & 0xFFFFFFFF
    field_data = struct.pack("<BI", version, name_crc) + name_bytes
    return struct.pack("<HH", _EXTRA_UNICODE_PATH, len(field_data)) + field_data


def dos_datetime(t: float) -> tuple[int, int]:
    """Convert a Unix timestamp into a (dos_time, dos_date) pair.

    MS-DOS date/time packs the fields into two 16-bit words:

        time = hour<<11 | minute<<5 | second//2   (2-second resolution)
        date = (year-1980)<<9 | month<<4 | day

    The resolution is coarse (2 s) and DOS cannot represent years before
    1980, so timestamps are only "roughly correct" -- that is inherent to
    the format, not a shortcut.
    """
    lt = time.localtime(t)
    year = lt.tm_year
    if year < 1980:
        # DOS epoch floor. Clamp to 1980-01-01 00:00:00.
        return 0, (1 << 5) | 1
    dos_time = (lt.tm_hour << 11) | (lt.tm_min << 5) | (lt.tm_sec // 2)
    dos_date = ((year - 1980) << 9) | (lt.tm_mon << 4) | lt.tm_mday
    return dos_time, dos_date


class ZipWriter:
    """Assemble a ZIP archive one file at a time, in memory.

    Usage::

        w = ZipWriter()
        w.add_file("hello.txt", b"hi")
        w.add_file("a/b.txt", b"nested")
        blob = w.close()          # -> bytes of a complete .zip
    """

    def __init__(self) -> None:
        self._chunks: list[bytes] = []   # everything written so far
        self._offset = 0                 # current byte offset into the file
        self._central: list[bytes] = []  # central-directory records
        self._count = 0
        self._closed = False

    def _write(self, data: bytes) -> None:
        self._chunks.append(data)
        self._offset += len(data)

    def add_file(self, name: str, data: bytes, mtime: float | None = None) -> None:
        """Append one file entry (local header + data) to the archive.

        ``name``   the archive path, e.g. ``"a/b.txt"``. Forward slashes are
                   the ZIP path separator. Encoded as UTF-8 (flag bit 11 set).
        ``data``   the raw file contents (stored uncompressed).
        ``mtime``  optional Unix timestamp; defaults to now.
        """
        if self._closed:
            raise ValueError("cannot add to a closed ZipWriter")
        if mtime is None:
            mtime = time.time()

        name_bytes = name.encode("utf-8")
        crc = zlib.crc32(data) & 0xFFFFFFFF
        size = len(data)  # store: compressed size == uncompressed size
        dos_time, dos_date = dos_datetime(mtime)

        # Only attach the Unicode path extra field when the name is non-ASCII;
        # plain ASCII names need nothing beyond the flag.
        is_ascii = all(b < 0x80 for b in name_bytes)
        extra = b"" if is_ascii else _unicode_path_extra(name_bytes)

        local_offset = self._offset

        # --- Local File Header (30 bytes fixed + name + extra) ---
        local_header = struct.pack(
            "<IHHHHHIIIHH",
            _SIG_LOCAL,        # signature  PK\x03\x04
            _VERSION_NEEDED,   # version needed to extract
            _FLAG_UTF8,        # general purpose bit flag (UTF-8 name)
            _METHOD_STORE,     # compression method (0 = store)
            dos_time,          # last mod file time
            dos_date,          # last mod file date
            crc,               # CRC-32
            size,              # compressed size
            size,              # uncompressed size
            len(name_bytes),   # file name length
            len(extra),        # extra field length
        )
        self._write(local_header)
        self._write(name_bytes)
        self._write(extra)
        self._write(data)

        # --- Central Directory record (46 bytes fixed + name + extra + comment) ---
        central = struct.pack(
            "<IHHHHHHIIIHHHHHII",
            _SIG_CDIR,         # signature  PK\x01\x02
            _VERSION_MADE_BY,  # version made by
            _VERSION_NEEDED,   # version needed to extract
            _FLAG_UTF8,        # general purpose bit flag
            _METHOD_STORE,     # compression method
            dos_time,          # last mod file time
            dos_date,          # last mod file date
            crc,               # CRC-32
            size,              # compressed size
            size,              # uncompressed size
            len(name_bytes),   # file name length
            len(extra),        # extra field length
            0,                 # file comment length
            0,                 # disk number start
            0,                 # internal file attributes
            0,                 # external file attributes
            local_offset,      # relative offset of local header
        )
        self._central.append(central + name_bytes + extra)
        self._count += 1

    def close(self) -> bytes:
        """Write the central directory + EOCD and return the full archive."""
        if self._closed:
            raise ValueError("ZipWriter already closed")

        cd_offset = self._offset
        for rec in self._central:
            self._write(rec)
        cd_size = self._offset - cd_offset

        # --- End Of Central Directory (22 bytes fixed + comment) ---
        eocd = struct.pack(
            "<IHHHHIIH",
            _SIG_EOCD,      # signature  PK\x05\x06
            0,              # number of this disk
            0,              # disk where central directory starts
            self._count,    # number of CD records on this disk
            self._count,    # total number of CD records
            cd_size,        # size of central directory (bytes)
            cd_offset,      # offset of start of central directory
            0,              # comment length
        )
        self._write(eocd)

        self._closed = True
        return b"".join(self._chunks)


def read_zip(blob: bytes) -> dict[str, bytes]:
    """Parse a *stored* (method 0) ZIP archive back into ``{name: data}``.

    This is a small companion reader. It locates the EOCD, walks the central
    directory, and reads each file's data using the offset and sizes recorded
    there. It only understands method 0 (store); a compressed entry raises
    ``ValueError``. ZIP64 and archive comments beyond a plain EOCD are not
    handled.
    """
    # Find the EOCD signature. It sits at the end; scan backwards to allow a
    # (here always empty) trailing comment.
    eocd_sig = struct.pack("<I", _SIG_EOCD)
    idx = blob.rfind(eocd_sig)
    if idx < 0:
        raise ValueError("not a ZIP archive: no EOCD signature found")

    (_, _disk, _cd_disk, _cd_here, total, _cd_size,
     cd_offset, _comment_len) = struct.unpack("<IHHHHIIH", blob[idx:idx + 22])

    result: dict[str, bytes] = {}
    pos = cd_offset
    for _ in range(total):
        if struct.unpack("<I", blob[pos:pos + 4])[0] != _SIG_CDIR:
            raise ValueError("corrupt central directory")
        (_sig, _made, _needed, _flag, method, _t, _d, crc,
         csize, usize, name_len, extra_len, comment_len,
         _disk, _iattr, _eattr, local_offset) = struct.unpack(
            "<IHHHHHHIIIHHHHHII", blob[pos:pos + 46])
        name = blob[pos + 46:pos + 46 + name_len].decode("utf-8")
        pos += 46 + name_len + extra_len + comment_len

        if method != _METHOD_STORE:
            raise ValueError(f"unsupported compression method {method} for {name!r}")

        # Read the local header to find where the data actually starts (its
        # name/extra lengths may differ from the central record's).
        lh = local_offset
        (_lsig, _lneeded, _lflag, _lmethod, _lt, _ld, _lcrc,
         _lcsize, _lusize, lname_len, lextra_len) = struct.unpack(
            "<IHHHHHIIIHH", blob[lh:lh + 30])
        data_start = lh + 30 + lname_len + lextra_len
        data = blob[data_start:data_start + csize]

        if zlib.crc32(data) & 0xFFFFFFFF != crc:
            raise ValueError(f"CRC mismatch for {name!r}")
        result[name] = data

    return result


def _main(argv: list[str]) -> int:
    if len(argv) < 2:
        prog = argv[0] if argv else "zip_scratch.py"
        sys.stderr.write(f"usage: {prog} out.zip file1 [file2 ...]\n")
        return 2

    out_path = argv[1]
    files = argv[2:]
    if not files:
        sys.stderr.write("error: no input files given\n")
        return 2

    import os

    w = ZipWriter()
    for path in files:
        with open(path, "rb") as fh:
            data = fh.read()
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            mtime = None
        # Use the path as-is for the archive name (relative separators kept).
        arcname = path.replace(os.sep, "/")
        w.add_file(arcname, data, mtime=mtime)

    blob = w.close()
    with open(out_path, "wb") as out:
        out.write(blob)
    print(f"wrote {out_path} ({len(blob)} bytes, {len(files)} file(s))")
    return 0


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv))
