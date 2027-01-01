"""
Tests for pycover.py.

The CompilerTests compile programs with each installed version of GCC, then compare the output of
pycover to the output of the gcov tool from the same version.  The other tests do not need a compiler.
"""
import base64
import collections
import contextlib
import hashlib
import io
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(os.path.dirname(TESTS_DIR), "pycover.py")

sys.path.insert(0, os.path.dirname(TESTS_DIR))

import pycover

STAMP = 0x12345678

ON_TREE = pycover.GCovIOConst.GCOV_FLAG_ARC_ON_TREE
FAKE = pycover.GCovIOConst.GCOV_FLAG_ARC_FAKE

CPP_SOURCE = """\
#include <csetjmp>
#include <cstdio>
#include <stdexcept>
#include "inline.h"
template<class T> T largest(T a, T b) { return a > b ? a : b; }
struct Global { int x; Global() : x(1) {} ~Global() { x = 0; } };
static Global global;
int thrower(int n) { if (n > 2) throw std::runtime_error("x"); return n; }
int catcher(int n)
{
    try { return thrower(n); } catch (const std::exception &e) { return -1; }
}
int never_called(int a) { if (a) return 1; return 2; }
int one_line(int n) { int s = 0; for (int i = 0; i < n; i++) { if (i % 2 || i % 3) s += i; } return s; }
static jmp_buf jump;
int jumper() { volatile int c = 0; if (setjmp(jump) == 0) { c++; longjmp(jump, 1); } return c; }
int main()
{
    int s = 0;
    for (int i = 0; i < 5; i++)
        s += inlined(i);
    s += largest(1, 2) + (largest(1.5, 2.5) > 2);
    s += catcher(1) + catcher(5) + one_line(7) + jumper();
    return s > 0 ? 0 : 1;
}
"""

CPP_HEADER = """\
inline int inlined(int a)
{
    if (a > 2 && a < 4)
        return a * 2;
    return a;
}
"""


class FileBuilder:
    """
    Builds notes and data files without using a compiler.
    """
    def __init__(self, major=11, big_endian=False):
        self.pack = ">I" if big_endian else "<I"
        self.unit = 1 if major >= 12 else 4
        self.has_checksum = major >= 12
        self.version = b"%c%d0*" % (ord("A") + major // 10, major % 10)

    def u32(self, *values):
        return b"".join(struct.pack(self.pack, value & 0xffffffff) for value in values)

    def u64(self, *values):
        return b"".join(self.u32(value, value >> 32) for value in values)

    def quad(self, text):
        return text if self.pack == ">I" else text[::-1]

    def string(self, text):
        data = text.encode() + b"\0"
        data += b"\0" * (-len(data) % self.unit)
        return self.u32(len(data) // self.unit) + data

    def record(self, tag, data):
        return self.u32(tag, len(data) // self.unit) + data

    def header(self, magic, stamp):
        checksum = self.u32(99) if self.has_checksum else b""
        return self.quad(magic) + self.quad(self.version) + self.u32(stamp) + checksum

    def notes(self, functions, stamp=STAMP, cwd="/work"):
        """
        Each function is a (ident, name, block count, {block: arcs}, {block: lines}) tuple.
        """
        data = self.header(b"gcno", stamp) + self.string(cwd) + self.u32(1)
        for ident, name, blocks, arcs, lines in functions:
            data += self.record(0x01000000, self.u32(ident, 1, 2) + self.string(name) + self.u32(0) +
                                self.string("t.c") + self.u32(1, 1, 9, 1))
            data += self.record(0x01410000, self.u32(blocks))
            for block, arcList in arcs.items():
                data += self.record(0x01430000, self.u32(block, *[v for arc in arcList for v in arc]))
            for block, numbers in lines.items():
                data += self.record(0x01450000, self.u32(block, 0) + self.string("t.c") + self.u32(*numbers) + self.u32(0, 0))
        return data

    def data(self, functions, stamp=STAMP, cfg=2):
        """
        Each function is a (ident, counters) tuple, where the counters can be a negative
        count of counters that are all zero.
        """
        data = self.header(b"gcda", stamp) + self.record(0xa1000000, self.u32(1, 5))
        for ident, counters in functions:
            data += self.record(0x01000000, self.u32(ident, 1, cfg))
            if isinstance(counters, int):
                data += self.u32(0x01a10000, counters * 8 // self.unit)
            else:
                data += self.record(0x01a10000, self.u64(*counters))
        return data + self.u32(0)


# if (x) { line 3 } on line 2, with the end of the function on line 4
BRANCH_FUNCTION = (7, "branch", 5,
                   {0: [(2, 0)], 2: [(3, 0), (4, ON_TREE)], 3: [(4, ON_TREE)], 4: [(1, ON_TREE)]},
                   {2: [2], 3: [3], 4: [4]})

# The arc out of the entry block does not have a counter
TREE_ENTRY_FUNCTION = (8, "tree_entry", 3, {0: [(2, ON_TREE)], 2: [(1, 0)]}, {2: [6]})


class PyCoverTestCase(unittest.TestCase):

    def setUp(self):
        self.dir = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)

    def path(self, *names):
        return os.path.join(self.dir, *names)

    def write(self, name, content):
        path = self.path(name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as fh:
            fh.write(content)
        return path

    def pycover(self, *args, code=0):
        result = subprocess.run([sys.executable, SCRIPT] + list(args), capture_output=True, text=True, cwd=self.dir)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        return result

    def capture(self, *args, code=0):
        result = self.pycover("--quiet", "--capture", "--output-file", self.path("out.info"), *args, code=code)
        if code != 0:
            self.assertFalse(os.path.exists(self.path("out.info")))
            return result
        with open(self.path("out.info")) as fh:
            return fh.read().splitlines()


class SyntheticFileTests(PyCoverTestCase):

    def check_branch(self, builder):
        self.write("t.gcno", builder.notes([BRANCH_FUNCTION]))
        self.write("t.gcda", builder.data([(7, [5, 2])]))
        self.assertEqual(self.capture("-d", self.dir), [
            "TN:", "SF:/work/t.c", "FN:1,branch", "FNDA:5,branch", "FNF:1", "FNH:1",
            "BRDA:2,0,0,2", "BRDA:2,0,1,3", "BRF:2", "BRH:2",
            "DA:2,5", "DA:3,2", "DA:4,5", "LF:3", "LH:3", "end_of_record"])

    def test_word_lengths(self):
        self.check_branch(FileBuilder(11))

    def test_byte_lengths(self):
        self.check_branch(FileBuilder(13))

    def test_big_endian(self):
        self.check_branch(FileBuilder(11, big_endian=True))
        self.check_branch(FileBuilder(13, big_endian=True))

    def test_branch_not_taken_is_not_hit(self):
        builder = FileBuilder()
        self.write("t.gcno", builder.notes([BRANCH_FUNCTION]))
        self.write("t.gcda", builder.data([(7, [5, 0])]))
        lines = self.capture("-d", self.dir)
        self.assertIn("BRDA:2,0,0,0", lines)
        self.assertIn("BRH:1", lines)

    def test_zero_counters_are_omitted(self):
        for major in (11, 13):
            builder = FileBuilder(major)
            self.write("t.gcno", builder.notes([BRANCH_FUNCTION, TREE_ENTRY_FUNCTION]))
            self.write("t.gcda", builder.data([(7, -2), (8, [4])]))
            lines = self.capture("-d", self.dir)
            self.assertIn("FNDA:0,branch", lines)
            self.assertIn("BRDA:2,0,0,-", lines)
            self.assertIn("FNDA:4,tree_entry", lines)

    def test_last_function_and_entry_arc_on_tree(self):
        builder = FileBuilder()
        self.write("t.gcno", builder.notes([BRANCH_FUNCTION, TREE_ENTRY_FUNCTION]))
        self.write("t.gcda", builder.data([(7, [1, 1]), (8, [3])]))
        lines = self.capture("-d", self.dir)
        self.assertIn("FNDA:3,tree_entry", lines)
        self.assertIn("DA:6,3", lines)

    def test_multiple_data_paths_are_added(self):
        builder = FileBuilder()
        self.write("g/t.gcno", builder.notes([BRANCH_FUNCTION]))
        self.write("a/t.gcda", builder.data([(7, [5, 2])]))
        self.write("b/t.gcda", builder.data([(7, [1, 1])]))
        lines = self.capture("-d", self.path("a"), "-d", self.path("b"), "-g", self.path("g"))
        self.assertIn("FNDA:6,branch", lines)
        self.assertIn("DA:3,3", lines)

    def test_same_name_in_unrelated_paths(self):
        builder = FileBuilder()
        for stamp, name in enumerate("ab"):
            self.write(name + "/t.gcno", builder.notes([BRANCH_FUNCTION], stamp, "/" + name))
            self.write(name + "/t.gcda", builder.data([(7, [stamp + 1, 0])], stamp))
        lines = self.capture("-d", self.path("a"), "-d", self.path("b"))
        self.assertEqual([line for line in lines if line.startswith(("SF", "FNDA"))],
                         ["SF:/a/t.c", "FNDA:1,branch", "SF:/b/t.c", "FNDA:2,branch"])

    def test_mismatched_files_are_errors(self):
        builder = FileBuilder()
        self.write("t.gcno", builder.notes([BRANCH_FUNCTION]))
        for data in (builder.data([(7, [1, 1])], stamp=1), builder.data([(7, [1, 1])], cfg=5), builder.data([(7, [1])])):
            self.write("t.gcda", data)
            self.assertIn("ERROR: ", self.capture("-d", self.dir, code=1).stderr)

    def test_corrupt_files_are_errors(self):
        builder = FileBuilder()
        notes = builder.notes([BRANCH_FUNCTION])
        data = builder.data([(7, [1, 1])])
        self.write("t.gcno", notes)
        for content in (b"", b"junk" * 10, data[:-10], data[:30]):
            self.write("t.gcda", content)
            self.capture("-d", self.dir, code=1)
            self.pycover("--parse", self.path("t.gcda"), code=1)
        self.write("t.gcda", data)
        for content in (b"", notes[:-10], notes.replace(builder.u32(0x01410000, 1, 5), builder.u32(0x01410000, 1, 2))):
            self.write("t.gcno", content)
            self.capture("-d", self.dir, code=1)
            self.pycover("--parse", self.path("t.gcno"), code=1)

    def test_unsupported_version(self):
        builder = FileBuilder(11)
        builder.version = b"408R"
        self.write("t.gcno", builder.notes([BRANCH_FUNCTION]))
        self.write("t.gcda", builder.data([(7, [1, 1])]))
        self.assertIn("Unsupported file version", self.capture("-d", self.dir, code=1).stderr)

    def test_ignore_errors(self):
        builder = FileBuilder()
        self.write("bad.gcda", b"junk" * 10)
        self.write("t.gcno", builder.notes([BRANCH_FUNCTION]))
        self.write("t.gcda", builder.data([(7, [5, 2])]))
        self.capture("-d", self.dir, code=1)
        self.assertIn("FNDA:5,branch", self.capture("-d", self.dir, "--ignore-errors"))

    def test_filters_and_recursion(self):
        builder = FileBuilder()
        for name in ("one", "two", "sub/three"):
            function = (7, os.path.basename(name)) + BRANCH_FUNCTION[2:]
            self.write(name + ".gcno", builder.notes([function]))
            self.write(name + ".gcda", builder.data([(7, [1, 1])]))

        def names(*args):
            return [line.split(",")[1] for line in self.capture("-d", self.dir, *args) if line.startswith("FN:")]

        self.assertEqual(names(), ["one", "two", "three"])
        self.assertEqual(names("-e", "one.*"), ["two", "three"])
        self.assertEqual(names("-i", "one.*;sub/*"), ["one", "three"])
        self.assertEqual(names("-i", "*", "-e", "t*"), ["one"])
        self.assertEqual(names("--no-recursion"), ["one", "two"])

    def test_save_round_trip(self):
        for major in (11, 13):
            for bigEndian in (False, True):
                builder = FileBuilder(major, bigEndian)
                for cls, content in ((pycover.GCovNotesFile, builder.notes([BRANCH_FUNCTION])),
                                     (pycover.GCovDataFile, builder.data([(7, [5, 2]), (8, -1)]))):
                    gcovFile = cls(self.write("in", content))
                    gcovFile.load()
                    gcovFile.save(self.path("out"))
                    with open(self.path("out"), "rb") as fh:
                        self.assertEqual(fh.read(), content)

    def test_parse(self):
        builder = FileBuilder()
        self.write("t.gcno", builder.notes([BRANCH_FUNCTION]))
        self.write("t.gcda", builder.data([(7, [5, 2])]))
        self.assertIn("Name=branch Source=t.c", self.pycover("--parse", self.path("t.gcno")).stdout)
        self.assertIn("Values=[5, 2]", self.pycover("--parse", self.path("t.gcda")).stdout)

    def test_reset(self):
        builder = FileBuilder()
        self.write("t.gcno", builder.notes([BRANCH_FUNCTION]))
        self.write("t.gcda", builder.data([(7, [5, 2])]))
        processor = pycover.GCovProcessor([self.dir])
        with contextlib.redirect_stdout(io.StringIO()):
            processor.populate_coverage_map()
            processor.populate_coverage_map()
        graph, = [graph for item in processor.coverage_map.values() for graph in item.function_graphs.values()]
        self.assertEqual(graph.execution_count, 5)

    def test_solve_graph_again(self):
        builder = FileBuilder()
        notes = pycover.GCovNotesFile(self.write("t.gcno", builder.notes([BRANCH_FUNCTION])))
        with contextlib.redirect_stdout(io.StringIO()):
            notes.load()
            graph, = notes.pull_graphs()
        for expected in (5, 10):
            graph.apply_counters([5, 2])
            graph.solve_graph()
            self.assertEqual(graph.execution_count, expected)


class CommandLineTests(PyCoverTestCase):

    def test_version(self):
        self.assertIn(pycover.__version__, self.pycover("--version").stdout)

    def test_usage_errors(self):
        self.pycover("--unknown", code=2)
        self.pycover(code=2)
        self.pycover("--capture", "--parse", code=2)
        self.pycover("--capture", code=2)
        self.pycover("--parse", "file.txt", code=2)

    def test_modifiers_need_a_trace_operation(self):
        for option in ("--checksum", "--derive-func-data", "--subtract=x"):
            self.pycover("--zerocounters", "-d", self.dir, option, code=2)

    def test_no_data_files(self):
        self.assertIn("No .gcda files", self.capture("-d", self.dir, code=1).stderr)


def trace(body, source="/src/a.c", testname=""):
    return "TN:%s\nSF:%s\n%s\nend_of_record\n" % (testname, source, "\n".join(body.split()))


class TraceFileTests(PyCoverTestCase):

    ONE = trace("FN:1,f FN:5,g FNDA:2,f FNDA:0,g BRDA:2,0,0,2 BRDA:2,0,1,0 BRDA:6,0,0,- BRDA:6,0,1,- DA:1,2 DA:2,2 DA:6,0")
    TWO = trace("FN:1,f FN:5,g FNDA:1,f FNDA:3,g BRDA:2,0,0,0 BRDA:2,0,1,1 BRDA:6,0,0,3 BRDA:6,0,1,0 DA:1,1 DA:2,1 DA:6,3")

    def run_trace(self, *args, code=0):
        """
        Runs an operation and returns the lines of the output without the totals.
        """
        result = self.pycover("-o", self.path("out.info"), *args, code=code)
        if code != 0:
            self.assertFalse(os.path.exists(self.path("out.info")))
            return result
        with open(self.path("out.info")) as fh:
            lines = fh.read().split()
        os.unlink(self.path("out.info"))
        return [line for line in lines if line.split(":")[0] not in pycover.GCovTraceFile.SUMMARY_KEYS]

    def write_traces(self):
        return self.write("one.info", self.ONE.encode()), self.write("two.info", self.TWO.encode())

    def test_merge(self):
        one, two = self.write_traces()
        self.assertEqual(self.run_trace("--merge", one, two), trace(
            "FN:1,f FN:5,g FNDA:3,f FNDA:3,g BRDA:2,0,0,2 BRDA:2,0,1,1 BRDA:6,0,0,3 BRDA:6,0,1,0 DA:1,3 DA:2,3 DA:6,3").split())

    def test_merge_totals(self):
        one, two = self.write_traces()
        self.pycover("--merge", "-o", self.path("out.info"), one, two)
        with open(self.path("out.info")) as fh:
            lines = fh.read().split()
        for total in ("FNF:2", "FNH:2", "BRF:4", "BRH:3", "LF:3", "LH:3"):
            self.assertIn(total, lines)

    def test_merge_keeps_tests_and_sources_apart(self):
        one = self.write("one.info", (trace("DA:1,1", testname="x") + trace("DA:1,2", "/src/b.c", "x")).encode())
        two = self.write("two.info", trace("DA:1,4", testname="y").encode())
        self.assertEqual(self.run_trace("-m", one, two), [
            "TN:x", "SF:/src/a.c", "DA:1,1", "end_of_record", "SF:/src/b.c", "DA:1,2", "end_of_record",
            "TN:y", "SF:/src/a.c", "DA:1,4", "end_of_record"])

    def test_merge_reads_lcov_formats(self):
        body = trace("FN:1,4,ns::f(int,int) FNDA:2,ns::f(int,int) BRDA:2,e0,1,2 DA:1,2,abc")
        self.assertEqual(self.run_trace("-m", self.write("one.info", body.encode())), body.split())

    def test_merge_checksum_mismatch(self):
        one = self.write("one.info", trace("DA:1,1,abc DA:2,1").encode())
        two = self.write("two.info", trace("DA:1,1,xyz DA:2,1").encode())
        self.run_trace("-m", one, two, code=1)
        self.assertEqual(self.run_trace("-m", one, two, "--ignore-errors"), trace("DA:1,1,abc DA:2,1").split())
        self.assertEqual(self.run_trace("-m", one, "--no-checksum"), trace("DA:1,1 DA:2,1").split())

    def test_corrupt_trace_files(self):
        one, _ = self.write_traces()
        for content in ("junk", "DA:1,1\n", "SF:/a\nDA:1,1\n", "SF:/a\nDA:x,1\nend_of_record\n", "SF:/a\nDA:1,-1\nend_of_record\n",
                        "SF:/a\nDA:1\nend_of_record\n", "SF:/a\nFNDA:1,f\nend_of_record\n", "SF:/a\nSF:/b\nend_of_record\n"):
            bad = self.write("bad.info", content.encode())
            self.assertIn("bad.info: Line", self.run_trace("-m", one, bad, code=1).stderr)
            self.run_trace("-m", bad, "--ignore-errors", code=1)
            self.assertIn("DA:1,2", self.run_trace("-m", one, bad, "--ignore-errors"))

    def test_usage(self):
        one, _ = self.write_traces()
        self.run_trace("--merge", code=2)
        self.run_trace("--remove", one, code=2)
        self.pycover("--merge", one, code=2)
        self.pycover("--zerocounters", code=2)
        self.pycover("--zerocounters", "-d", self.dir, "extra", code=2)

    def test_remove(self):
        path = self.write("in.info", "".join(trace("DA:1,1", name) for name in ("/usr/include/x.h", "/src/gen.y", "/src/a.c")).encode())
        self.assertEqual(self.run_trace("--remove", path, "/usr/*", "gen.?"), trace("DA:1,1").split())
        self.assertIn("None of the source files", self.pycover("-r", path, "nope", "-o", path).stderr)
        self.pycover("-r", path, "/usr/*", "-o", path)
        with open(path) as fh:
            self.assertNotIn("/usr/", fh.read())

    def test_subtract(self):
        one, two = self.write_traces()
        both = self.write("both.info", (self.ONE + self.TWO).encode())
        self.assertEqual(self.run_trace("-m", both, "--subtract", two), self.ONE.split())
        # The counts do not go below zero and a block with nothing left was not executed
        self.assertEqual(self.run_trace("-m", one, "--subtract", both), trace(
            "FN:1,f FN:5,g FNDA:0,f FNDA:0,g BRDA:2,0,0,- BRDA:2,0,1,- BRDA:6,0,0,- BRDA:6,0,1,- DA:1,0 DA:2,0 DA:6,0").split())

    def test_subtract_from_capture(self):
        builder = FileBuilder()
        self.write("t.gcno", builder.notes([BRANCH_FUNCTION]))
        self.write("t.gcda", builder.data([(7, [5, 2])]))
        baseline = self.write("base.info", trace("DA:2,4 DA:3,9", "/work/t.c").encode())
        lines = self.capture("-d", self.dir, "--subtract", baseline)
        self.assertEqual([line for line in lines if line.startswith("DA")], ["DA:2,1", "DA:3,0", "DA:4,5"])

    def test_checksum(self):
        source = self.write("a.c", b"int a;\n\tint b;\n")
        path = self.write("in.info", trace("DA:1,1 DA:2,1", source).encode())
        expected = [base64.b64encode(hashlib.md5(text).digest()).decode().rstrip("=") for text in (b"int a;", b"\tint b;")]
        self.assertEqual(self.run_trace("-m", path, "--checksum"), trace("DA:1,1,%s DA:2,1,%s" % tuple(expected), source).split())
        os.unlink(source)
        self.run_trace("-m", path, "--checksum", code=1)
        self.assertIn("DA:1,1", self.run_trace("-m", path, "--checksum", "--ignore-errors"))

    def test_derive_function_data(self):
        path = self.write("in.info", trace("FN:1,f FN:5,g FN:9,h FN:20,none FNDA:7,h DA:2,3 DA:3,9 DA:6,0 DA:9,1").encode())
        lines = self.run_trace("-m", path, "--derive-func-data")
        self.assertEqual([line for line in lines if line.startswith("FNDA")], ["FNDA:3,f", "FNDA:0,g", "FNDA:7,h"])

    def test_zerocounters(self):
        for name in ("a.gcda", "a.gcno", "keep.gcda", "a.c", "sub/b.gcda"):
            self.write(name, b"")

        def remaining():
            return sorted(os.path.relpath(os.path.join(path, name), self.dir) for path, _, names in os.walk(self.dir) for name in names)

        self.assertIn("Deleted 1 ", self.pycover("-z", "-d", self.dir, "-e", "keep*", "--no-recursion").stdout)
        self.assertEqual(remaining(), ["a.c", "a.gcno", "keep.gcda", "sub/b.gcda"])
        self.assertIn("Deleted 2 ", self.pycover("-z", "-d", self.dir, "-d", self.path("sub")).stdout)
        self.assertEqual(remaining(), ["a.c", "a.gcno"])


class ResourceTests(PyCoverTestCase):

    def test_resources_are_written_to_the_folder(self):
        resources = pycover.GenHTMLResources
        resources.write_css(self.dir)
        for name in ("amber", "emerald", "ruby", "glass", "snow", "updown"):
            getattr(resources, "write_png_" + name)(self.dir)
            with open(self.path(name + ".png"), "rb") as fh:
                self.assertEqual(fh.read(), base64.b64decode(getattr(resources, name.upper() + "_PNG")))
        self.assertTrue(os.path.getsize(self.path("gcov.css")) > 0)


def find_compilers():
    suffixes = ["-%d" % version for version in range(9, 15)]
    return [suffix for suffix in suffixes if all(shutil.which(tool + suffix) for tool in ("gcc", "gcov"))]

def parse_info(lines):
    files = {}
    for line in lines:
        key, _, value = line.partition(":")
        if key == "SF":
            current = files[value] = {"lines": {}, "branches": {}, "functions": {}}
        elif key == "DA":
            number, count = value.split(",")
            assert int(number) not in current["lines"], "duplicate line"
            current["lines"][int(number)] = int(count)
        elif key == "BRDA":
            number, block, branch, taken = value.split(",")
            branches = current["branches"].setdefault(int(number), {})
            assert (block, branch) not in branches, "duplicate branch"
            branches[(block, branch)] = 0 if taken == "-" else int(taken)
        elif key == "FNDA":
            count, name = value.split(",", 1)
            current["functions"][name] = int(count)
    for current in files.values():
        current["branches"] = {number: sorted(branches.values()) for number, branches in current["branches"].items()}
    return files


@unittest.skipUnless(find_compilers(), "GCC is not installed")
class CompilerTests(PyCoverTestCase):

    def gcov(self, suffix, objectName):
        output = subprocess.run(["gcov" + suffix, "--json-format", "--stdout", "--branch-probabilities", objectName],
                                cwd=self.dir, capture_output=True, check=True).stdout
        report = json.loads(output.splitlines()[0])
        files = {}
        for entry in report["files"]:
            lines = collections.Counter()
            branches = collections.defaultdict(list)
            for line in entry["lines"]:
                lines[line["line_number"]] += line["count"]
                branches[line["line_number"]] += [branch["count"] for branch in line["branches"]]
            files[os.path.normpath(os.path.join(self.dir, entry["file"]))] = {
                "lines": dict(lines),
                "branches": {number: sorted(counts) for number, counts in branches.items() if counts},
                "functions": {function["name"]: function["execution_count"] for function in entry["functions"]}}
        return files

    def compare(self, suffix, compiler, source):
        name = os.path.splitext(source)[0]
        subprocess.run([compiler + suffix, "-w", "-O0", "--coverage", "-c", source, "-o", name + ".o"], cwd=self.dir, check=True)
        subprocess.run([compiler + suffix, "--coverage", name + ".o", "-o", name], cwd=self.dir, check=True)
        for _ in range(2):
            subprocess.run([self.path(name)], cwd=self.dir, check=True, stdout=subprocess.DEVNULL)

        self.maxDiff = None
        self.assertEqual(parse_info(self.capture("-d", self.dir)), self.gcov(suffix, name + ".o"))

    def test_c(self):
        for name in ("branch_counts.c", "branch_counts.h"):
            shutil.copy(os.path.join(TESTS_DIR, name), self.dir)
        for suffix in find_compilers():
            with self.subTest(compiler="gcc" + suffix):
                for name in ("branch_counts.gcda", "out.info"):
                    with contextlib.suppress(FileNotFoundError):
                        os.unlink(self.path(name))
                self.compare(suffix, "gcc", "branch_counts.c")

    def test_cpp(self):
        self.write("program.cpp", CPP_SOURCE.encode())
        self.write("inline.h", CPP_HEADER.encode())
        for suffix in find_compilers():
            if shutil.which("g++" + suffix) is None:
                continue
            with self.subTest(compiler="g++" + suffix):
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(self.path("program.gcda"))
                self.compare(suffix, "g++", "program.cpp")


if __name__ == "__main__":
    unittest.main()
