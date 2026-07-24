# zip-from-scratch

A ZIP archive **writer** built from scratch in pure Python. It emits the raw
byte structure of the ZIP / PKZIP file format (PKWARE's `APPNOTE.TXT`) by
hand — no `zipfile` in the writer. The proof that the bytes are correct: both
the real `/usr/bin/unzip` binary **and** Python's `zipfile` module read and
extract the archives byte-for-byte identically.

## What it does

It writes, by hand, the four structures that make up a ZIP file:

| Structure                     | Signature      |
|-------------------------------|----------------|
| Local File Header             | `PK\x03\x04`   |
| File data (stored, method 0)  | —              |
| Central Directory record      | `PK\x01\x02`   |
| End Of Central Directory      | `PK\x05\x06`   |

For each entry it fills in the real fields: compression method `0` (store),
CRC-32, compressed size == uncompressed size, the file-name length, the
relative offset of the local header, and a (roughly correct) MS-DOS
date/time stamp. Non-ASCII names additionally get an Info-ZIP Unicode Path
Extra Field (`0x7075`) so that `unzip` builds which ignore the UTF-8 flag
still reconstruct the name correctly.

### API

```python
from zip_scratch import ZipWriter, read_zip

w = ZipWriter()
w.add_file("hello.txt", b"Hello, world!\n")
w.add_file("a/b.txt", b"nested")            # sub-paths use "/"
blob = w.close()                             # -> bytes of a complete .zip

names_to_data = read_zip(blob)               # companion reader, store only
```

### CLI

```bash
python zip_scratch.py out.zip file1 file2 ...
```

Creates `out.zip` from real files on disk.

## What it does **NOT** do

This is a focused teaching-quality implementation of the ZIP *container*
layout. It deliberately does **not** implement:

- **Compression.** Only the *Store* method (0, uncompressed) is written.
  There is no Deflate or any other compression — files are stored verbatim,
  so the archive is not smaller than the input.
- **ZIP64.** No support for archives or members ≥ 4 GiB, or ≥ 65535 entries.
- **Encryption.** No traditional PKWARE or AES encryption.
- **Data descriptors / streaming.** Sizes and CRC are known up front and
  written into the local header directly (no `PK\x07\x08` descriptors).
- **Archive/file comments** and any extra fields beyond the single Unicode
  Path field that non-ASCII names require for `unzip` interop. ASCII names
  carry no extra field at all.
- **A general-purpose reader.** `read_zip()` parses only *stored* archives
  (raises on any compressed entry). It is a convenience/round-trip helper,
  not a full ZIP reader.

## Honest note on CRC-32

The CRC-32 checksum is computed with the standard library's `zlib.crc32`.
Reimplementing CRC-32 is **not** the point of this project — the point is the
ZIP container byte layout. The checksum is treated as a black-box primitive.

The `zipfile` module is used **only in the tests** as a reference oracle; it
is never imported by `zip_scratch.py`.

## Tests

```bash
python -m unittest -v
```

Two independent oracles are used:

1. **Python `zipfile`** (always run, hermetic): builds an archive with text,
   binary-with-NUL-bytes, an empty file, a sub-path (`a/b.txt`) and a Unicode
   name, then asserts `testzip()` is `None`, the name list matches, and every
   entry's `read()` is byte-identical to the original.
2. **Real `/usr/bin/unzip`** (skipped unless `unzip` is installed): extracts
   our archive into a temp directory and checks every file is byte-identical,
   and that `unzip -t` reports “No errors”.

Edge cases covered: empty file (size 0, CRC 0), data at/around block
boundaries (511/512/513/1023/1024/1025/4096 bytes), and sub-path names.

## License

MIT — see [LICENSE](LICENSE).
