# Solution graphs on grading sheets

A grading sheet (Bewertungsbogen, a `task_rubrics` row) can carry a solution
graph (Lösungsgraph): a JSON document of a graph contract, today `routes-v1`,
whose specification belongs to the rubric overlay (`docs/routes-v1.md` in
benger-rubric). The reference route stays the backbone, and at every point
where a defensible other decision changes the structure a decision (Weiche)
holds positions, which may nest. The platform stores the graph and its
history, checks its envelope, lets a grading pick a sheet by an immutable
revision and lets a task have two active sheets. What the nodes mean, how a
graph is validated, apportioned, scored and projected back to `criteria`,
`structure` and `penalties` is the overlay's.

Everything here sits behind the platform flag `solution_graphs` (off by
default, [feature-flags.md](feature-flags.md)) where a person asks for it.
Switching it off never changes a grade: stored revisions stay selectable and
a second active sheet keeps grading where a judge config asks for it.

## Storage

`task_rubric_graphs` (migration 212, `project_models.TaskRubricGraph`) holds
one row per revision of a sheet's graph, numbered per sheet (`version`). The
newest row is the sheet's current graph, and an `AFTER INSERT` trigger
copies its revision id to `task_rubrics.graph_revision_id`, so every writer
keeps that column, raw SQL included. A `BEFORE UPDATE` trigger keeps the
table append-only (only `actor_id` may become NULL, for its `ON DELETE SET
NULL`); the task and project cascades still delete. Like
`task_rubric_versions`, `rubric_id` is no foreign key, so the history of a
discarded candidate is kept.

| Column | Content |
|---|---|
| `rubric_id`, `task_id`, `project_id` | the sheet, its task and project |
| `version` | 1, 2, ... per sheet; the newest is current |
| `change` | `recorded` (a writer stored it) |
| `contract`, `scoring_version` | the document's `contract` and `scoring_version` |
| `revision_id` | sha256 of the canonical JSON of everything but the `revision` record |
| `parent_revision` | the document's `revision.parent_revision` |
| `document_sha256` | sha256 of the whole canonical document, `revision` record included |
| `document` | the graph |
| `actor_id`, `created_at` | who wrote it, when |

A sheet's `criteria`, `structure` and `penalties` are the projection of its
current graph. The platform cannot compute that projection, so the writer
(the overlay that owns the contract) passes both in one call.

## The envelope and the base rule

`task_rubric_graphs.validate_graph_document` checks what the platform knows
of a graph: `contract` is one of `GRAPH_CONTRACTS` (`routes-v1`),
`scoring_version` is a positive integer, `root` a string, `nodes` and
`edges` lists, `revision.parent_revision` null or a revision id, the
canonical document at most 2 MB, and `revision.revision_id` equals the
sha256 the platform recomputes with the canonical JSON of the contract
(sorted keys, no spaces, UTF-8 kept). A document whose id does not match is
refused, so a revision id names one content for good.

`record_graph_revision` also checks the base. A sheet's first graph names no
parent, or a revision already recorded for the same task (a revised copy of
another sheet's graph, such as a scholar-revised graph of a generated one).
Every later revision names the sheet's current revision as its parent; a
stale base, for example a concurrent save from a second editor, raises
`GraphRevisionConflict`. The check locks the sheet row first, so two
writers of one sheet take turns, and a sheet that an edit of a graded sheet
replaced (archived, `superseded_by`) takes no new revision: the conflict
names the sheet at the end of the `superseded_by` chain (`successor_id`)
and its current revision, so a stale editor cannot fork the sheet and can
rebase on the sheet that now carries the edits. A revision also names one
key (Notenschlüssel) per task: a sheet takes a revision that another sheet
of the task carries as its current graph only with the same `grade_scale`,
else the write is refused with a validation error and another key needs a
new revision. A document with the current revision id changes
only its `revision` record (approvals, header defaults) and is recorded as a
new row with the same revision id; an identical document records nothing.

## Writing a graph

`task_rubric_service.create_task_rubric(..., graph=document)` records the
graph as the new sheet's first revision. `edit_task_rubric(..., graph=document)`
takes the new graph with its projection (`structure`, `penalties`): a graph
whose revision id differs from the current one is a content change, so a
sheet that has already graded answers is cloned as for any content change,
and the clone records the graph. An outline, penalty or key
(Notenschlüssel) edit of a sheet that carries a graph is refused with a
validation error unless it comes with a new graph revision: the outline
would no longer be the graph's projection, and a revision must name one
sheet key. A title edit stays possible.

The platform routes never write graphs, because only the overlay that owns
the contract can check that an outline is a graph's projection. They read:

- `GET /api/projects/{id}/task-rubrics/{rubric_id}/graphs`: the sheet's
  revisions as summaries, oldest first (empty without a graph);
- `GET /api/projects/{id}/task-rubrics/{rubric_id}/graphs/{version}`: one
  revision with its document.

Both answer 404 `feature_disabled` while `solution_graphs` is off for the
caller and 403 for a caller who may not see every task's content (a graph is
solution content). The sheet responses carry `graph_revision_id`.

## Two active sheets per task

Two practice grades per submission (the exam creator's sheet and the
generated sheet ranked first in blind review) need two active sheets. A task
keeps exactly one sheet with `status = 'active'` (`ux_task_rubrics_one_active`),
which is what every reader of "the active sheet" reads, mirrors into
`task.data["bewertungsbogen"]` and grades by default. It may have one more,
`status = 'second_active'` (`ux_task_rubrics_one_second_active`), which is
never mirrored and grades only where a judge config asks for it.

- `activate_task_rubric(db, rubric, task, slot=2)` makes a sheet the second
  active one (the previous one becomes a candidate); `slot=1` makes it the
  active one. Moving the active sheet to the second slot removes the mirror.
  The review rule of `rubric_review_required` applies to both slots.
- `POST /api/projects/{id}/task-rubrics/{rubric_id}/activate?slot=2` does
  the same and needs the flag `solution_graphs`.
- An edit that clones a second active sheet makes the clone the second
  active sheet. Archiving it frees the slot.
- A member who may read a revealed task's sheet sees both active sheets.
- A project import keeps at most one second active sheet per task, as it
  does for the active one.

## Selecting a sheet

`metric_parameters.rubric_selector` of a sheet judge (`task_rubric_resolution`):

| Selector | Sheet |
|---|---|
| none, or `slot: 1` | the task's active sheet (today's rule, with the unchecked fallback of `rubric_review_required`, which never takes the second active sheet) |
| `slot: 2` | the task's second active sheet; none, no fallback |
| `generator_model_id` | that generator's newest sheet that is not archived (today's rule); it may be the second active sheet, since the selector names the sheet |
| `graph_revisions: {task_id: {rubric_id, revision_id}}` | that sheet of the task, archived sheets included, when its current graph is that revision |

The revision selector pins content by sheet and revision, as a grading
records them (`details.rubric_id`, `details.graph_revision_id`): a task the
map does not name, or whose named sheet does not carry the revision as its
current graph, has no sheet (the grading is held as `rubric_missing`),
never another sheet. A bare revision id instead of the object pins the one
sheet of the task whose current graph it is; when several sheets carry it,
the pin is ambiguous and grades nothing rather than guessing. A revision
names one sheet key per task, but the key a grading applies can be the
exam's own Notenschlüssel, which wins over the sheet's and may change
later. So every sheet grading records the table it graded with,
`details.grade_scale_used` (the complete table, projected onto the sheet
total, with `source` the step that won: `project`, `rubric` or `default`)
and its `details.grade_scale_sha256`. A replay is a pin entry marked as
one, `{rubric_id, revision_id, replay: true, grade_scale_used}`: it grades
with the recorded table whatever key applies today
(`details.grade_scale_replayed: true`), so the replay gives the same
Notenpunkte for the same points. A replay entry without a valid table (a
grading from before the table was recorded) pins nothing, so the grading
fails as `rubric_missing` instead of grading with another key. A pin entry
without the marker is a plain pinned campaign: it grades with today's key
and carries no replay flag. The drift report and the recompute of a key
change skip replayed grades, which are off today's key on purpose, while
still checking the other grades of the same row (a row whose headline
grade is a replay keeps its pass flag), and report how many rows
held one (`replays_skipped`); the recompute refreshes the
recorded table of every other grading whose grade it rewrites. On a project that requires the check a rejected
sheet never grades. The map wins over `generator_model_id` and `slot`. Every reader that
sizes or runs a sheet judge (the bulk cells, the immediate grading, the cost
estimate, the staleness check of `grading_basis`) goes through the same
rule.

A grading of a sheet that carries a graph records the revision it was graded
with as `details.graph_revision_id`, next to `details.rubric_id`.

## Grading on the graph

The two-pass judge on the graph (a route declaration, then the binary
requirement judge on the resolved route) is the rubric overlay's: it plugs
in as an inline judge (`evaluation/inline_judges.py`) that reads the sheet's
current graph. The platform gives it what the calls need and runs it
several times per answer:

- `ml_evaluation.judge_calls` holds the calls: a structured call with the
  judge's model, settings, retries and output budget (`structured_call`),
  today's binary requirement judge on a given sheet
  (`binary_sheet_judgment`), the evidence check as a quote function
  (`quote_verifier`) and a ledger that meters every call of a judgment
  (`CallLedger`).
- An inline judge that provides `aggregate` is run
  `metric_parameters.aggregated_runs` times (at most five) on the same
  answer, concurrently, and one row stores the aggregate, in the bulk cells
  and on submit alike; each run gets its `run_index` so it can draw with its
  own seed. Three runs, aggregated with at least two usable, give a live
  practice grade.

## Not yet here

The application of approved penalties across runs, the student view of a
graph grading, the one-pass fallback on the projection per campaign, the
load test and the replay tool build on this storage, the selector and the
aggregated runs and follow separately. The export and import of graph
revisions follow too: until then an exported sheet imports without its graph (see
[project-migration.md](../project-migration.md)).
