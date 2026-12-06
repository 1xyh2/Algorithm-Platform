# Luogu Father

Core domain vocabulary for the Luogu Father algorithm practice, online judging, contest, and live classroom teaching platform.

## Language

### Organization & Roles

**Organization（机构）**:
An independent school, training center, or OI team that isolates its own teachers, students, classes, contests, discussions, and shared code templates while sharing the platform-wide problem bank.
_Avoid_: Tenant, School, Institution

**Super Admin（超级管理员）**:
A platform-level administrator who manages `Organization`s, `Org Admin` accounts, cross-organization problem bank governance, and system health, while also holding full teaching capabilities.
_Avoid_: Root, System Admin

**Org Admin（机构管理员）**:
An administrator scoped to a single `Organization` who manages its `Teacher`s, `Class`es, `Student`s, and organization-shared templates, and holds a strict superset of `Teacher` capabilities within that `Organization`.
_Avoid_: Institution Role, School Admin, Manager

**Teacher（教师）**:
An instructor belonging to a single `Organization` who manages assigned `Class`es, authors problems, `Assignment`s, and `Contest`s, and operates the `Teaching Board`.
_Avoid_: Coach, Instructor

**Student（学生）**:
A learner belonging to a single `Organization` who may enroll in zero or more `Class`es within that `Organization` to practice, complete `Assignment`s, join `Contest`s, and share live code in class.
_Avoid_: Learner, Pupil, Member

**Class（班级）**:
A teaching cohort within an `Organization` that links one or more `Teacher`s (lead and co-teachers) with zero or more `Student`s for `Assignment`s, `Contest`s, attendance, and `Teaching Board` sessions.
_Avoid_: Group, Cohort, Room

### Judging & Execution

**Judge Engine（评测引擎）**:
An independent, reusable execution and grading service that compiles and runs source code under time and memory limits, without knowing about users, classes, problems, or contests.
_Avoid_: Evaluator, backend runner

**Custom Run（自测运行）**:
A single execution of code against user-supplied input that returns stdout, stderr, and resource usage without affecting problem statistics or contest standings.
_Avoid_: Test submission, dry run

**Submission（提交记录）**:
A graded evaluation of code against a problem's test cases that produces a `Verdict` (such as AC, WA, TLE, MLE, RE, or CE) and counts toward practice progress or contest standings.
_Avoid_: Run, attempt

**Test Bundle（测试数据包）**:
An immutable, versioned package of test inputs, expected outputs, grading metadata, and optional `Special Judge` source identified independently of platform problems.
_Avoid_: Problem data folder, testcase dump

**Special Judge（自定义评测 / SPJ）**:
A sandboxed custom checker program that evaluates a program's output against the input and reference answer when multiple valid outputs or custom scoring rules apply.
_Avoid_: Custom validator, grading script

**Verdict（评测结果）**:
A standardized evaluation outcome produced by the `Judge Engine` (`AC`, `WA`, `TLE`, `MLE`, `RE`, `CE`, `OLE`, `PE`, or `SE`) for an individual test case or overall `Submission`.
_Avoid_: Status code, result label

### Practice & Competitions

**Assignment（作业）**:
A teacher-curated set of problems assigned to students for practice, focused on completion progress rather than timed live ranking.
_Avoid_: Homework pack, exercise bundle

**Contest（比赛）**:
A time-bounded competitive or examination event scoped to a single `Organization` with scoring rules and standings; an exam is a Contest configured with stricter visibility or scoreboard rules rather than a separate engine.
_Avoid_: Exam system, match

**Exam Mode（考试模式）**:
A strict configuration preset on a `Contest` that hides student-facing standings and discussions, restricts roster access, blocks external `Coding Workspace` browsing, and optionally enforces a single-device Redis session lock with proctor alerts.
_Avoid_: Separate exam module, proctoring system

**Scoreboard Freeze（封榜）**:
A late-contest window during which the student-facing `Contest` standings stop updating and mark new `Submission`s as pending while `Teacher`s continue viewing live rankings until unfreeze.
_Avoid_: Board lock, blind mode

**Upsolving（赛后补题）**:
Post-contest practice on `Contest` problems tracked separately from formal rankings so `Student`s can solve missed problems without altering finalized contest results.
_Avoid_: Virtual contest, late submission

### Problem Bank & Classroom

**Problem Importer（题目导入器）**:
A standardized ingestion contract (`schema_version: "1.0"`) that accepts normalized problem statements, samples, assets, and metadata from Web UI uploads or decoupled crawler scripts (Luogu, Codeforces, AtCoder) without coupling scrapers to core platform internals.
_Avoid_: Built-in crawler, scraper module

**Test Case Generator（测试数据生成器）**:
An automated and manually overridable workflow that produces and verifies `.in`/`.out` suites for problems missing official private test data by running `Input Generator`s and a `Reference Solution` inside the `Judge Engine` sandbox.
_Avoid_: Mock cases, fake data

**Input Generator（输入数据生成器）**:
A sandboxed program (authored manually or generated by an LLM) that reads structured `<tier> <seed>` parameters from `stdin` and emits deterministic test input files for the `Test Case Generator`.
_Avoid_: Data script, randomizer

**Reference Solution（标程）**:
A verified solution program (`标程`, authored manually or generated by an LLM) that must pass 100% of a problem's samples before producing authoritative expected outputs for a `Test Bundle`.
_Avoid_: Std code, answer key

**Data Issue Report（数据报错）**:
A student- or teacher-submitted report tied to a `Submission` flagging suspected faulty test data on a problem, routing review and guarded downgrade back to `draft`.
_Avoid_: Bug ticket, bad-case complaint

**Promotion Request（公开题库审核）**:
A `Teacher`- or `Org Admin`-submitted request to promote a published `Org Only` problem with a valid `Test Bundle` into `Platform Public` under `Super Admin` stewardship.
_Avoid_: Publish ticket, Sharing proposal

**Coding Workspace（在线编程）**:
A user's private, folder-organized multi-file environment for authoring standalone or problem-bound single-file code, running `Custom Run`s, submitting solutions, and opting in to `Live Session` code sharing.
_Avoid_: Online IDE, Scratchpad, Code Editor

**Live Session（直播课堂）**:
A time-bounded real-time classroom session belonging to a single `Class`, started and ended by a `Teacher`, within which students opt in to share live code and receive `Teaching Board` broadcasts and `Live Whiteboard` updates.
_Avoid_: Room, Live Room, Classroom Channel

**Teaching Board（教学看板）**:
A teacher-only live classroom view combining multi-student real-time code sharing (grid, focus, remote annotation, and class-wide showcase) with a `Live Whiteboard`.
_Avoid_: Screen share, live stream

**Live Whiteboard（互动白板）**:
An interactive diagramming canvas operated by the teacher inside the `Teaching Board` and synced read-only to students in real time.
_Avoid_: Drawing pad, slide deck

**Broadcast Stage（广播舞台）**:
The single authoritative class-wide view (`idle`, `whiteboard`, `showcase_code`, or `split`) published from a `Teaching Board` to all students in a `Live Session`, decoupled from each teacher's private grid or focus inspection.
_Avoid_: Live Screen, Teacher View, Main Canvas

**Attendance Session（课堂点名）**:
A formal, teacher-initiated roll-call event scoped to a single `Class` with a check-in window, dynamic check-in code, and per-student attendance records, serving as the authoritative source for class attendance rates.
_Avoid_: Daily check-in, Sign-in sheet, Class check-in

**Daily Check-in（每日打卡）**:
A `Student`'s personal once-per-day homepage check-in paired with a daily fortune (`运势`) and activity streak, used solely for learner motivation and excluded from `Class` attendance.
_Avoid_: Attendance check-in, Roll call, Sign-in

### Community & Knowledge

**Code Template（代码模板）**:
A structured, single-language algorithm code template scoped to an `Organization` (either `Org Shared` or `Private`), pairing reusable source code with optional Markdown notes, controlled topic tags, revision history, and optional `Teacher` verification.
_Avoid_: Snippet, Boilerplate, 板子

**Discussion Thread（讨论区）**:
An `Organization`-isolated Markdown discussion topic attached either to a specific problem (`Problem Discussion`) or to the organization/class forum (`Org Forum`), supporting category tags, two-level replies, and moderation controls.
_Avoid_: Post, Topic, Forum Entry

**Template Comment（模板评论）**:
A lightweight question, edge-case note, or improvement reply attached directly to a `Code Template` detail page, kept separate from the main `Discussion Thread` feed.
_Avoid_: Review, Annotation
