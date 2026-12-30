"""read_file paging: 2000 lines / 50 KiB per page, 1-based line-number prefixes."""

import os
import re
import shutil
import tempfile
import unittest

from harness.agent.tools import ToolError
from harness.agent.workspace import READ_PAGE_BYTES, READ_PAGE_LINES, _ws_read


class ReadPaging(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)

    def _write(self, name, text):
        with open(os.path.join(self.dir, name), "w") as fh:
            fh.write(text)
        return name

    def test_small_file_returns_its_lines_with_number_prefixes(self):
        """Should return a small file's content unchanged, each line prefixed with its 1-based number."""
        self._write("a.txt", "hello\nworld\n")
        self.assertEqual(_ws_read(self.dir, "a.txt"), "1: hello\n2: world\n")
        self._write("b.txt", "hi")
        self.assertEqual(_ws_read(self.dir, "b.txt"), "1: hi")

    def test_explicit_offset_and_limit_read_one_range(self):
        """Should return only the requested lines, numbered by their position in the file."""
        self._write("a.txt", "\n".join(f"line {i}" for i in range(1, 11)) + "\n")
        self.assertEqual(_ws_read(self.dir, "a.txt", 5, 2), "5: line 5\n6: line 6\n")

    def test_file_larger_than_one_page_paginates_by_offset(self):
        """Should cap the first page at 2000 lines and give the second page by offset."""
        self._write("big.txt", "\n".join(f"line {i}" for i in range(1, READ_PAGE_LINES + 6)) + "\n")
        first = _ws_read(self.dir, "big.txt")
        lines = first.splitlines()
        self.assertEqual(lines[0], "1: line 1")
        self.assertEqual(lines[READ_PAGE_LINES - 1], f"{READ_PAGE_LINES}: line {READ_PAGE_LINES}")
        self.assertEqual(lines[-1], f"... (output truncated, use offset={READ_PAGE_LINES + 1} to continue)")
        second = _ws_read(self.dir, "big.txt", READ_PAGE_LINES + 1)
        self.assertEqual(second.splitlines()[0], f"{READ_PAGE_LINES + 1}: line {READ_PAGE_LINES + 1}")
        self.assertEqual(second.splitlines()[-1], f"{READ_PAGE_LINES + 5}: line {READ_PAGE_LINES + 5}")
        self.assertNotIn("truncated", second)

    def test_limit_above_the_page_cap_is_capped(self):
        """Should not return more than one page even when limit asks for more."""
        self._write("big.txt", "\n".join(f"line {i}" for i in range(1, READ_PAGE_LINES + 2)) + "\n")
        page = _ws_read(self.dir, "big.txt", 1, READ_PAGE_LINES + 500)
        self.assertIn(f"... (output truncated, use offset={READ_PAGE_LINES + 1} to continue)", page)

    def test_byte_cap_stops_a_page_before_50_kib(self):
        """Should stop a page at 50 KiB and name the next offset in the truncation notice."""
        self._write("wide.txt", "\n".join(f"line {i} " + "x" * 100 for i in range(1, 601)) + "\n")
        first = _ws_read(self.dir, "wide.txt")
        self.assertLessEqual(len(first.encode()), READ_PAGE_BYTES + 60)  # the page plus its notice
        match = re.search(r"\.\.\. \(output truncated, use offset=(\d+) to continue\)$", first)
        self.assertIsNotNone(match, "the byte-capped page should carry the truncation notice")
        nxt = int(match.group(1))
        self.assertGreater(nxt, 1)
        self.assertLess(nxt, 601)
        second = _ws_read(self.dir, "wide.txt", nxt)
        self.assertTrue(second.startswith(f"{nxt}: line {nxt} "))
        self.assertNotIn("truncated", second)

    def test_offset_past_the_end_is_an_error(self):
        """Should refuse an offset past the last line."""
        self._write("a.txt", "one\ntwo\n")
        with self.assertRaises(ToolError):
            _ws_read(self.dir, "a.txt", 3)


if __name__ == "__main__":
    unittest.main()
