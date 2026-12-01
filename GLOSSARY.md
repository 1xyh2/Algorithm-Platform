# Algorithm Platform

Core domain vocabulary for the algorithm practice, online judging, contest, and live classroom teaching platform.

## Language

### Judging & Execution

**Judge Engine**:
An independent, reusable execution and grading service that compiles and runs source code under time and memory limits, without knowing about users, classes, problems, or contests.
_Avoid_: Evaluator, backend runner

**Custom Run**:
A single execution of code against user-supplied input that returns stdout, stderr, and resource usage without affecting problem statistics or contest standings.
_Avoid_: Test submission, dry run

**Submission**:
A graded evaluation of code against a problem's test cases that produces a verdict (such as AC, WA, TLE, MLE, RE, or CE) and counts toward practice progress or contest standings.
_Avoid_: Run, attempt

### Practice & Competitions

**Assignment**:
A teacher-curated set of problems assigned to students for practice, focused on completion progress rather than timed live ranking.
_Avoid_: Homework pack, exercise bundle

**Contest**:
A time-bounded competitive or examination event with scoring rules and standings; an exam is a Contest configured with stricter visibility or scoreboard rules rather than a separate engine.
_Avoid_: Exam system, match

### Problem Bank & Classroom

**Problem Importer**:
A standardized ingestion contract that accepts normalized problem statements, samples, and metadata from external crawler scripts (Luogu, Codeforces, AtCoder) without coupling scrapers to the core platform.
_Avoid_: Built-in crawler, scraper module

**Test Case Generator**:
A workflow that creates basic input/output test cases for problems missing official private test data by running generated inputs through a verified reference solution via the `Judge Engine`.
_Avoid_: Mock cases, fake data

**Teaching Board**:
A teacher-only live classroom view combining multi-student real-time code sharing (grid, focus, remote annotation, and class-wide showcase) with a `Live Whiteboard`.
_Avoid_: Screen share, live stream

**Live Whiteboard**:
An interactive diagramming canvas operated by the teacher inside the `Teaching Board` and synced read-only to students in real time.
_Avoid_: Drawing pad, slide deck
