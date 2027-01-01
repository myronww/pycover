# PyCover audit report

**Date:** 2027-01-01. **Audited version:** commit `8b08ff4` (version 1.0.0). Line numbers refer to `pycover.py` in that commit unless another file is named.

## Summary

PyCover 1.0.0 could not capture coverage from GCC 11, the one version it documented as supported. With GCC 9 and 10 it ran, but the results were wrong. Every failure exited with code 0, so a build script could not detect it.

The audit found 36 issues: 5 critical, 10 high, 12 medium and 9 low. 35 are fixed. One (M-08) is partly fixed: six advertised options were never implemented, and now report an error instead of silently doing nothing.

After the fixes, the line, branch and function counts match `gcov` for the C and C++ test programs at `-O0` with GCC 9, 10, 11, 12, 13 and 14. There is one deliberate difference at shared lines, described under [Verification](#verification).

## Scope and method

The audit covered `pycover.py`, the test program and makefile, `README.md` and the repository configuration. It had three parts:

1. A review of all of the code against the GCC source (`gcov.c` from GCC 9 and `gcov.cc` from GCC 13).
2. Runs of the original script on C and C++ programs built with GCC 9 to 14, compared with `gcov --json-format` from the same version.
3. Hand-built `.gcno` and `.gcda` files for cases that compilers rarely produce, such as big-endian and corrupt files.

| Original script | C test program | C++ test program |
| --- | --- | --- |
| GCC 9, 10 | Wrong results | Crash (`TypeError`), partial file |
| GCC 11 | Crash (`MemoryError`), no file | Crash (`MemoryError`), no file |
| GCC 12, 13, 14 | Crash (`OSError`), no file | Crash (`OSError`), no file |

All twelve runs exited with code 0.

## Critical findings

These prevent the tool from working, or report code that ran as code that did not.

| ID | Location | Problem | Fix |
| --- | --- | --- | --- |
| C-01 | 1524 `read_record` | GCC 11 and later store a counter record with only zeros as a negative length and no data. This was read as a huge length, which exhausted memory. | Negative lengths are decoded as zero counters. |
| C-02 | 1390 `_load_file_header`, 1524 | GCC 12 changed lengths from words to bytes and added a checksum to the header. Newer files failed with "Un-recognized tag". | The version is decoded and both layouts are supported. Versions before GCC 9 are rejected with a clear message. |
| C-03 | 1782 `create_trace_summary` | The last function in each data file was dropped, so it was always reported as never executed. | Every function is added when it is announced. |
| C-04 | 2278 `solve_graph` | A function was treated as never executed if the arc out of its entry block had no counter of its own. Reproduced with a hand-built file. | The solver depends only on which arcs are known. |
| C-05 | 3268, 3276 | All exceptions, including option errors, were caught and the process exited with 0. | Exit codes are 0 for success, 1 for a processing error and 2 for a usage error. |

## High findings

These produce incorrect coverage data.

| ID | Location | Problem | Fix |
| --- | --- | --- | --- |
| H-01 | 2118 `set_post_processed_fields` | The exit block was assumed to be the last block, but it is block 1. Calls were reported as branches: 113 lines of `branch_counts.c` had wrong branch data. | Branches are selected by the rule that `gcov` uses, from the arc flags. |
| H-02 | 1093 `write_sourcefile_section` | A line with several blocks was written several times, which inflated the line totals (441 entries for 405 lines) and the counts. | Each line is written once, with the count calculated as `gcov` does. |
| H-03 | 1093, 2073 `apply_line_set` | Lines from headers and inlined functions were reported against the wrong source file. | The source file of each line is tracked. |
| H-04 | 909 | Branches that were never taken were counted as hit in `BRH`. | Only branches with a count above zero are hits. |
| H-05 | 2278 `solve_graph` | The graph was left partly unsolved for blocks with no recorded incoming arcs, such as exception handlers. Capture then crashed with a `TypeError`. | These blocks are solved with a count of zero, as in `gcov`. |
| H-06 | 2831 `populate_coverage_map` | With more than one `--data-path`, the graph was solved after each path and the next one failed with "Unsolvable function graph". The data was not combined. | Counters are added from all paths first, then solved once. |
| H-07 | 2983 `_process_data_file` | Data from an older build was combined with the current notes file without any check. | The stamp, checksums and counter count must match. |
| H-08 | 2983 | Files with the same relative name in two data paths were merged, even if unrelated. | Coverage is keyed by notes file. |
| H-09 | 3099, 2770 | `--exclude-patterns` overwrote the include patterns. Neither was ever applied, and the separator was `:` instead of the documented `;`. | Both filters work as documented. |
| H-10 | 1390, 1420, 1524 | Big-endian files were detected, but still read as little-endian. | The byte order is used for all reads and writes. |

## Medium findings

These are failures in specific situations, or misleading behaviour.

| ID | Location | Problem | Fix |
| --- | --- | --- | --- |
| M-01 | 1093, 2909 | A source file that was not found was left out without a message. The compile directory in the notes file was ignored. | The compile directory is used, and a warning is printed if the location is still unknown. |
| M-02 | 2719 `unpack_line_set` | A line record without a file name raised `UnboundLocalError`. | The current file carries over between records, as the format specifies. |
| M-03 | 1831, 2638 | Any unknown record type stopped processing, although the format is designed to allow skipping. | Unknown records are skipped. |
| M-04 | 1485, 1524 | Truncated files and files of the wrong type were not detected reliably. | The file type and all lengths are checked. |
| M-05 | 2862 `reset` | Raised `RuntimeError` if the coverage map was not empty. | The map is cleared. |
| M-06 | 3066 `operation_capture` | Reported success when there were no data files. | This is an error. |
| M-07 | 3211, 3212 | `--version` failed with a usage error and `--quiet` had no effect. | Both work. |
| M-08 | 3122, 3168, 3172 | `--merge`, `--remove` and `--zerocounters` did nothing and reported success. `--subtract`, `--checksum` and `--derive-func-data` were ignored. | **Partly fixed.** They report that they are not implemented, and the help says so. |
| M-09 | 3202 | `--extended-path`, `--no-recursion` and `--ignore-errors` were ignored. | All three are implemented. |
| M-10 | 744, 753 | The CSS and PNG writers ignored the folder argument. The PNG writer always failed with a `TypeError`. | Files are written to the folder in binary mode. |
| M-11 | 1372 `save`, 1454, 1616, 1634 | Saving always failed. The header was incomplete, and strings and records were encoded incorrectly. | Saved files are identical to the files that were loaded. |
| M-12 | 1093 | Functions generated by the compiler, such as static initializers, were reported as user code. | They are left out, as in `gcov`. |

## Low findings

| ID | Location | Problem | Fix |
| --- | --- | --- | --- |
| L-01 | 1 | The script started `/usr/bin/python`, which does not exist on many systems, and hid all warnings. | It uses `python3` from the path. |
| L-02 | 1939, 3126 | Printing an arc failed with a `TypeError`. `--parse` printed Python object names for `.gcda` files. | Both print readable values. |
| L-03 | 978 | Debug output for four hard-coded function names was left in. | Removed. |
| L-04 | 956 | Two names for one source file produced duplicate sections. | One section is written for each file. |
| L-05 | 1903, 928, 2278 | The program summary and solver used the built-in `sum` function as a value. Line checksums were formatted as numbers, although they are text. | Corrected, or removed where obsolete. |
| L-06 | 2870 and others | Unreachable and unfinished code, such as `_export_trace_file`. | Removed. |
| L-07 | `tests/` | There were no automated tests. `branch_counts.c` did not compile with GCC 14. | 24 tests were added. The prototypes are in a new header, so line numbers still match the reference files. |
| L-08 | `tests/makefile` | The default target did nothing, the tool names `geninfo.pl` and `genhtml.pl` are not the ones that lcov installs, and `clean` deleted the committed `html_ref` files. | The targets work, and `clean` only removes generated files. |
| L-09 | `README.md`, `.DS_Store` | The format description was for GCC 4.2, and there were no usage instructions. A macOS system file was committed. | The README is updated and the file is removed. |

## Verification

| Check | Result |
| --- | --- |
| New test suite, fixed code | 24 of 24 tests pass |
| New test suite, original code | Fails |
| C and C++ programs at `-O0`, GCC 9 to 14, compared with `gcov` | Identical in the test suite |
| 240 randomly generated C programs at `-O0`, `-O1` and `-O2` compared with `gcov` | 236 identical, 4 with the difference described below |
| `branch_counts.c` with GCC 13, totals compared with `geninfo` from lcov 2.0 | Identical: 259 of 405 lines, 47 of 58 functions, 44 of 130 branches |
| `genhtml` report from a PyCover trace file | Succeeds |

**Deliberate difference from gcov.** When the same line is compiled into several functions, for example by inlining, `gcov` can discard the counts from some of them. It can report 0 for a line that was executed. PyCover adds the counts from all of the functions. This explained all 11 differing lines that were examined, mostly at `-O2`.

## Remaining items

- The six options in M-08 need to be implemented or removed.
- HTML report generation is listed as in progress in the README. The `.info` files work with `genhtml` in the meantime.
- Only code that was run is included. An object file without a `.gcda` file does not appear in the report.
- GCC 15 and later, and Clang, were not tested.
- The big-endian support was tested with hand-built files, not on a big-endian machine.
