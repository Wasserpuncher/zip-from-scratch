"""Tests for zip_scratch.

Two independent oracles verify that the hand-built archives are genuine ZIPs:

1. Python's ``zipfile`` module (always available -- hermetic).
2. The real ``/usr/bin/unzip`` binary (skipped if not installed).

``zipfile`` is used ONLY here as a reference reader, never in the writer.
"""

import io
import os
import shutil
import subprocess
import tempfile
import unittest
import zipfile

import zip_scratch


# A representative set of entries: text, binary with NUL bytes, an empty file,
# a nested sub-path, and a Unicode name.
SAMPLE = {
    "hello.txt": b"Hello, world!\n",
    "binary.dat": bytes(range(256)) + b"\x00\x00\x00\xff",
    "empty.txt": b"",
    "a/b.txt": b"nested file contents",
    "grusse-über.txt": "Grüße über UTF-8 – café\n".encode("utf-8"),
}


def build_sample() -> bytes:
    w = zip_scratch.ZipWriter()
    for name, data in SAMPLE.items():
        w.add_file(name, data)
    return w.close()


class ZipfileOracleTests(unittest.TestCase):
    """Verify our archive with Python's zipfile as the reference reader."""

    def setUp(self):
        self.blob = build_sample()

    def test_is_valid_zip(self):
        self.assertTrue(zipfile.is_zipfile(io.BytesIO(self.blob)))

    def test_no_crc_errors(self):
        with zipfile.ZipFile(io.BytesIO(self.blob)) as zf:
            self.assertIsNone(zf.testzip())

    def test_namelist_matches(self):
        with zipfile.ZipFile(io.BytesIO(self.blob)) as zf:
            self.assertEqual(zf.namelist(), list(SAMPLE.keys()))

    def test_read_each_entry_byte_identical(self):
        with zipfile.ZipFile(io.BytesIO(self.blob)) as zf:
            for name, data in SAMPLE.items():
                self.assertEqual(zf.read(name), data, f"mismatch for {name!r}")

    def test_all_stored_method(self):
        with zipfile.ZipFile(io.BytesIO(self.blob)) as zf:
            for info in zf.infolist():
                self.assertEqual(info.compress_type, zipfile.ZIP_STORED)
                self.assertEqual(info.compress_size, info.file_size)

    def test_ascii_names_carry_no_extra_field(self):
        # The Unicode path extra field is only emitted for non-ASCII names.
        with zipfile.ZipFile(io.BytesIO(self.blob)) as zf:
            for info in zf.infolist():
                if info.filename.isascii():
                    self.assertEqual(info.extra, b"", f"{info.filename!r} has extra")
                else:
                    self.assertNotEqual(info.extra, b"")


class EdgeCaseTests(unittest.TestCase):
    def test_empty_file_size_and_crc_zero(self):
        w = zip_scratch.ZipWriter()
        w.add_file("empty.txt", b"")
        blob = w.close()
        with zipfile.ZipFile(io.BytesIO(blob)) as zf:
            info = zf.getinfo("empty.txt")
            self.assertEqual(info.file_size, 0)
            self.assertEqual(info.compress_size, 0)
            self.assertEqual(info.CRC, 0)  # CRC-32 of empty data is 0
            self.assertEqual(zf.read("empty.txt"), b"")

    def test_block_boundary_sizes(self):
        # Data at and around common block boundaries (512, 1024, 4096).
        for size in (511, 512, 513, 1023, 1024, 1025, 4096):
            with self.subTest(size=size):
                data = bytes((i * 7) & 0xFF for i in range(size))
                w = zip_scratch.ZipWriter()
                w.add_file(f"blk_{size}.bin", data)
                blob = w.close()
                with zipfile.ZipFile(io.BytesIO(blob)) as zf:
                    self.assertIsNone(zf.testzip())
                    self.assertEqual(zf.read(f"blk_{size}.bin"), data)

    def test_subpath_name(self):
        w = zip_scratch.ZipWriter()
        w.add_file("deep/sub/dir/file.txt", b"x")
        blob = w.close()
        with zipfile.ZipFile(io.BytesIO(blob)) as zf:
            self.assertEqual(zf.namelist(), ["deep/sub/dir/file.txt"])
            self.assertEqual(zf.read("deep/sub/dir/file.txt"), b"x")

    def test_add_after_close_raises(self):
        w = zip_scratch.ZipWriter()
        w.close()
        with self.assertRaises(ValueError):
            w.add_file("x", b"y")


class ReadZipRoundTripTests(unittest.TestCase):
    """Our own reader parses our own writer's output."""

    def test_round_trip(self):
        blob = build_sample()
        self.assertEqual(zip_scratch.read_zip(blob), SAMPLE)

    @unittest.skipUnless(shutil.which("zip"), "system 'zip' not available")
    def test_read_zip_from_system_zip(self):
        # read_zip must also handle an archive produced by /usr/bin/zip -0.
        with tempfile.TemporaryDirectory() as td:
            (a := os.path.join(td, "one.txt"))
            with open(a, "wb") as fh:
                fh.write(b"first file\n")
            b = os.path.join(td, "two.bin")
            with open(b, "wb") as fh:
                fh.write(bytes(range(200)))
            out = os.path.join(td, "sys.zip")
            subprocess.run(
                ["zip", "-0", "-q", "-j", out, a, b],
                check=True, cwd=td,
            )
            with open(out, "rb") as fh:
                blob = fh.read()
            parsed = zip_scratch.read_zip(blob)
            self.assertEqual(parsed["one.txt"], b"first file\n")
            self.assertEqual(parsed["two.bin"], bytes(range(200)))


@unittest.skipUnless(shutil.which("unzip"), "system 'unzip' not available")
class UnzipInteropTests(unittest.TestCase):
    """Extract our archive with the real /usr/bin/unzip binary."""

    def _write_archive(self, directory: str) -> str:
        blob = build_sample()
        path = os.path.join(directory, "scratch.zip")
        with open(path, "wb") as fh:
            fh.write(blob)
        return path

    def test_unzip_extracts_byte_identical(self):
        with tempfile.TemporaryDirectory() as td:
            archive = self._write_archive(td)
            dest = os.path.join(td, "out")
            os.makedirs(dest)
            subprocess.run(
                ["unzip", "-q", archive, "-d", dest],
                check=True,
            )
            for name, data in SAMPLE.items():
                extracted = os.path.join(dest, name)
                self.assertTrue(os.path.exists(extracted), f"missing {name!r}")
                with open(extracted, "rb") as fh:
                    self.assertEqual(fh.read(), data, f"mismatch for {name!r}")

    def test_unzip_test_reports_no_errors(self):
        with tempfile.TemporaryDirectory() as td:
            archive = self._write_archive(td)
            proc = subprocess.run(
                ["unzip", "-t", archive],
                check=True, capture_output=True, text=True,
            )
            self.assertIn("No errors", proc.stdout)


if __name__ == "__main__":
    unittest.main()
