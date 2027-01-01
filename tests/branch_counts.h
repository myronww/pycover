/*
  Prototypes for the functions in branch_counts.c that are called before they are
  defined.  GCC 14 and later do not accept calls to undeclared functions.

  These are in a header so that the line numbers in branch_counts.c continue to match
  the reference files, branch_counts.c.gcov and html_ref.
 */
#ifndef BRANCH_COUNTS_H
#define BRANCH_COUNTS_H

int func_call(int throw);
int func_echo(int val);
int func_compare(int eval, int aval);
void probe_simpleblock(void);
void probe_simplebranch(void);
void probe_simplebranch_withcalls(void);
void probe_simpleelse(void);
void probe_multiplepaths(void);
void probe_multiplepaths_withcalls_nothrow(void);
void probe_multiplepaths_decisioncall(void);
void probe_simplecall(void);
void probe_multiplecall(void);
void probe_multiplepaths_withcalls(void);
void probe_whilewithgotos(void);
void probe_switchwithbreaks(void);
void probe_switchwithgotos(void);

#endif
