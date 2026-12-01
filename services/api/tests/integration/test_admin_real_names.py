"""The real-name switches of organizations and groups (shared/real_name_access.py).

Both switches start off. With the org switch on, the org's admins (and
superadmins) see its members' real names wherever the app shows a
pseudonym; with a group switch on, the group's admins see the real names of
the group's members the same way, in every view. Everyone else (graders,
students) keeps the pseudonyms. An LMS account of another org's connection
is never revealed by a switch.

The world: org ``uni`` with group ``kurs``; project ``exam`` attached to
``kurs``; four submissions graded in one run. LMS accounts come from the
link-table fakes of ``test_member_privacy`` (``viewers`` fixture).
"""

from __future__ import annotations

import csv
import io

import pytest
from sqlalchemy import select

from models import OrganizationRole, OrganizationSettingEvent
from tests.integration.test_eval_results_branches import (
    BASE,
    _make_annotation,
    _make_eval_run,
    _make_task_evaluation,
    _setup_project,
)
from tests.integration.test_group_visibility import _as_user, _group, _org
from tests.integration.test_member_privacy import (  # noqa: F401  (fixture)
    _link,
    _person,
    _registration,
    viewers,
)

# The LMS hooks read the link table (fakes of test_member_privacy).
pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("viewers")]


async def _world(db):
    superadmin = await _person(db, "Super Admin", superadmin=True)
    admin = await _person(db, "Org Admin")
    grader = await _person(db, "Grading Contributor")
    gadmin = await _person(db, "Group Leader")
    plain = await _person(db, "Paula Plain", pseudonym="Stille Maus")
    lms = await _person(db, "Lena Lms", pseudonym="Kluge Eule")
    foreign = await _person(db, "Fritz Fremd", pseudonym="Ferner Stern")
    outside = await _person(db, "Olga Outside", pseudonym="Leiser Wind")
    idle = await _person(db, "Ida Idle", pseudonym="Ruhige Bucht")

    uni = await _org(
        db,
        (admin, OrganizationRole.ORG_ADMIN),
        (grader, OrganizationRole.CONTRIBUTOR),
        (gadmin, OrganizationRole.CONTRIBUTOR),
        (plain, OrganizationRole.ANNOTATOR),
        (lms, OrganizationRole.ANNOTATOR),
        (foreign, OrganizationRole.ANNOTATOR),
        (outside, OrganizationRole.ANNOTATOR),
        (idle, OrganizationRole.ANNOTATOR),
    )
    other = await _org(db, (foreign, OrganizationRole.ANNOTATOR))
    await _link(db, await _registration(db, uni), lms)
    await _link(db, await _registration(db, other), foreign)
    kurs = await _group(
        db,
        uni,
        "Kurs",
        (gadmin, True),
        (grader, False),
        (plain, False),
        (lms, False),
        (foreign, False),
        (idle, False),
    )

    exam, tasks = await _setup_project(db, admin, uni, num_tasks=1, link_org=False)
    from project_models import ProjectOrganization

    db.add(
        ProjectOrganization(
            id=f"po-{exam.id[:8]}",
            project_id=exam.id,
            organization_id=uni.id,
            group_id=kurs.id,
            assigned_by=admin.id,
        )
    )
    run = await _make_eval_run(db, exam, admin_id=admin.id)
    for person, score in ((plain, 0.5), (lms, 0.6), (foreign, 0.7), (outside, 0.8)):
        ann = await _make_annotation(db, tasks[0], exam, person.id)
        await _make_task_evaluation(db, run, tasks[0], annotation=ann, metrics={"score": score})
    await db.commit()
    return {
        "superadmin": superadmin, "admin": admin, "grader": grader, "gadmin": gadmin,
        "plain": plain, "lms": lms, "foreign": foreign, "outside": outside, "idle": idle,
        "uni": uni, "other": other, "kurs": kurs, "exam": exam, "run": run,
    }


async def _switch_org(client, w, viewer, enabled, expect=200):
    with _as_user(viewer):
        response = await client.put(
            f"/api/organizations/{w['uni'].id}/real-names", json={"enabled": enabled}
        )
    assert response.status_code == expect, response.text
    return response


async def _switch_group(client, w, viewer, enabled, expect=200):
    with _as_user(viewer):
        response = await client.put(
            f"/api/organizations/{w['uni'].id}/groups/{w['kurs'].id}/real-names",
            json={"enabled": enabled},
        )
    assert response.status_code == expect, response.text
    return response


async def _grid(client, w, viewer, expect=200):
    with _as_user(viewer):
        response = await client.get(
            f"{BASE}/projects/{w['exam'].id}/results/by-task-model"
        )
    assert response.status_code == expect, response.text
    return response.json()


def _labels(body):
    """Annotator column labels of a grid, without the prefix."""
    return {
        name.removeprefix("Annotator: ")
        for mid, name in body["model_names"].items()
        if mid.startswith("annotator:")
    }


def _shown(w, labels, *keys):
    """``keys`` appear by real name, every other submitter by pseudonym."""
    for key in ("plain", "lms", "foreign", "outside"):
        person = w[key]
        if key in keys:
            assert person.name in labels, (key, labels)
            assert person.pseudonym not in labels, (key, labels)
        else:
            assert person.pseudonym in labels, (key, labels)
            assert person.name not in labels, (key, labels)


async def _csv(client, w, viewer):
    with _as_user(viewer):
        response = await client.get(
            f"{BASE}/projects/{w['exam'].id}/results/by-submission"
        )
    assert response.status_code == 200, response.text
    rows = list(csv.DictReader(io.StringIO(response.text)))
    return {row["submitter"] for row in rows}


def _csv_shown(w, submitters, *keys):
    for key in ("plain", "lms", "foreign", "outside"):
        person = w[key]
        if key in keys:
            assert person.name in submitters, (key, submitters)
        else:
            assert person.pseudonym in submitters, (key, submitters)
            assert person.name not in submitters, (key, submitters)


# --------------------------------------------------------------------------- #
# Default and the switch endpoints
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_switches_start_off(async_test_client, async_test_db):
    w = await _world(async_test_db)
    with _as_user(w["admin"]):
        org = await async_test_client.get(f"/api/organizations/{w['uni'].id}")
        groups = await async_test_client.get(f"/api/organizations/{w['uni'].id}/groups")
    assert org.json()["admins_see_real_names"] is False
    assert {g["id"]: g["admins_see_real_names"] for g in groups.json()} == {
        w["kurs"].id: False
    }
    for viewer in ("superadmin", "admin", "gadmin", "grader"):
        _shown(w, _labels(await _grid(async_test_client, w, w[viewer])))
        _csv_shown(w, await _csv(async_test_client, w, w[viewer]))


@pytest.mark.asyncio
async def test_who_may_set_the_switches(async_test_client, async_test_db):
    w = await _world(async_test_db)
    # The org switch: org admins and superadmins only.
    for viewer in ("grader", "gadmin", "plain"):
        await _switch_org(async_test_client, w, w[viewer], True, expect=403)
    await _switch_org(async_test_client, w, w["admin"], True)
    await _switch_org(async_test_client, w, w["superadmin"], False)
    # The group switch: also the group's own admins.
    for viewer in ("grader", "plain"):
        await _switch_group(async_test_client, w, w[viewer], True, expect=403)
    await _switch_group(async_test_client, w, w["gadmin"], True)
    await _switch_group(async_test_client, w, w["admin"], False)
    await _switch_group(async_test_client, w, w["superadmin"], True)

    with _as_user(w["admin"]):
        org = await async_test_client.get(f"/api/organizations/{w['uni'].id}")
    assert org.json()["admins_see_real_names"] is False


@pytest.mark.asyncio
async def test_changes_are_recorded_and_listed_for_admins(async_test_client, async_test_db):
    w = await _world(async_test_db)
    await _switch_org(async_test_client, w, w["admin"], True)
    await _switch_org(async_test_client, w, w["admin"], True)  # no change, no entry
    await _switch_group(async_test_client, w, w["gadmin"], True)
    await _switch_org(async_test_client, w, w["superadmin"], False)

    stored = (
        await async_test_db.execute(
            select(OrganizationSettingEvent).where(
                OrganizationSettingEvent.organization_id == w["uni"].id
            )
        )
    ).scalars().all()
    assert len(stored) == 3

    for viewer in ("admin", "superadmin"):
        with _as_user(w[viewer]):
            response = await async_test_client.get(
                f"/api/organizations/{w['uni'].id}/setting-events"
            )
        assert response.status_code == 200, response.text
        events = response.json()
        assert [(e["group_id"], e["old_value"], e["new_value"]) for e in events] == [
            (None, True, False),
            (w["kurs"].id, False, True),
            (None, False, True),
        ]
        assert [e["actor_user_id"] for e in events] == [
            w["superadmin"].id, w["gadmin"].id, w["admin"].id,
        ]
        assert events[1]["group_name"] == "Kurs"
        assert all(e["setting"] == "admins_see_real_names" for e in events)
    for viewer in ("gadmin", "grader", "plain"):
        with _as_user(w[viewer]):
            response = await async_test_client.get(
                f"/api/organizations/{w['uni'].id}/setting-events"
            )
        assert response.status_code == 403, (viewer, response.text)


# --------------------------------------------------------------------------- #
# Results grid and the per-submission file, per role
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_org_switch_reveals_to_org_admins_and_superadmins_only(async_test_client, async_test_db):
    w = await _world(async_test_db)
    await _switch_org(async_test_client, w, w["admin"], True)

    admin_grid = await _grid(async_test_client, w, w["admin"])
    # The LMS account of another org's connection stays pseudonymous.
    _shown(w, _labels(admin_grid), "plain", "lms", "outside")
    marked = {admin_grid["model_names"][m] for m in admin_grid["real_name_columns"]}
    assert marked == {f"Annotator: {w[k].name}" for k in ("plain", "lms", "outside")}
    # Column ids keep the pseudonym-based key (stored runs key on it).
    assert f"annotator:{w['plain'].pseudonym}" in admin_grid["models"]
    _csv_shown(w, await _csv(async_test_client, w, w["admin"]), "plain", "lms", "outside")
    # The grid's download labels follow the screen for revealed people.
    labels = {v["name"] for v in admin_grid["model_export_labels"].values()}
    assert f"Annotator: {w['plain'].name}" in labels
    assert f"Annotator: {w['foreign'].name}" not in labels

    _shown(
        w,
        _labels(await _grid(async_test_client, w, w["superadmin"])),
        "plain", "lms", "foreign", "outside",
    )
    # Graders and group admins are not org admins: nothing changes.
    for viewer in ("grader", "gadmin"):
        body = await _grid(async_test_client, w, w[viewer])
        _shown(w, _labels(body))
        assert body["real_name_columns"] == []
        _csv_shown(w, await _csv(async_test_client, w, w[viewer]))
    # Students never reach the grid.
    await _grid(async_test_client, w, w["plain"], expect=403)


async def _group_roster(client, w, viewer):
    with _as_user(viewer):
        response = await client.get(
            f"/api/organizations/{w['uni'].id}/groups/{w['kurs'].id}/members"
        )
    assert response.status_code == 200, response.text
    return {row["user_id"]: row for row in response.json()}


async def _org_members(client, w, viewer):
    with _as_user(viewer):
        response = await client.get(f"/api/organizations/{w['uni'].id}/members")
    assert response.status_code == 200, response.text
    return {row["user_id"]: row for row in response.json()}


@pytest.mark.asyncio
async def test_group_switch_reveals_group_members_to_group_admins_everywhere(
    async_test_client, async_test_db
):
    w = await _world(async_test_db)
    roster_before = await _group_roster(async_test_client, w, w["gadmin"])
    assert roster_before[w["lms"].id]["is_pseudonymized"] is True

    await _switch_group(async_test_client, w, w["gadmin"], True)

    # Group members: by name; the other org's LMS account and the
    # submitter outside the group stay pseudonymous.
    _shown(w, _labels(await _grid(async_test_client, w, w["gadmin"])), "plain", "lms")
    _csv_shown(w, await _csv(async_test_client, w, w["gadmin"]), "plain", "lms")

    # The group member list and the org member list, outside any project.
    roster = await _group_roster(async_test_client, w, w["gadmin"])
    assert roster[w["lms"].id]["user_name"] == w["lms"].name
    assert roster[w["lms"].id]["user_email"] == w["lms"].email
    assert roster[w["lms"].id]["real_name_via_admin_setting"] is True
    assert roster[w["foreign"].id]["is_pseudonymized"] is True
    members = await _org_members(async_test_client, w, w["gadmin"])
    assert members[w["lms"].id]["user_name"] == w["lms"].name
    assert members[w["lms"].id]["real_name_via_admin_setting"] is True
    assert members[w["foreign"].id]["is_pseudonymized"] is True

    # A project of the org that is not attached to the group.
    from services.member_privacy import real_name_access

    other_exam, tasks = await _setup_project(
        async_test_db, w["admin"], w["uni"], num_tasks=1
    )
    await _make_annotation(async_test_db, tasks[0], other_exam, w["plain"].id)
    await async_test_db.commit()
    access = await real_name_access(
        async_test_db,
        w["gadmin"],
        [w["plain"].id, w["outside"].id],
        project_id=other_exam.id,
    )
    assert access.revealed == {w["plain"].id}

    # The org admin is no group admin here, the grader no admin at all.
    for viewer in ("admin", "grader"):
        _shown(w, _labels(await _grid(async_test_client, w, w[viewer])))
    grader_roster = await _org_members(async_test_client, w, w["grader"])
    assert grader_roster[w["lms"].id]["is_pseudonymized"] is True


@pytest.mark.asyncio
async def test_switch_off_again_restores_pseudonyms(async_test_client, async_test_db):
    w = await _world(async_test_db)
    await _switch_org(async_test_client, w, w["admin"], True)
    await _switch_group(async_test_client, w, w["gadmin"], True)
    await _switch_org(async_test_client, w, w["admin"], False)
    await _switch_group(async_test_client, w, w["gadmin"], False)
    for viewer in ("admin", "gadmin", "superadmin"):
        _shown(w, _labels(await _grid(async_test_client, w, w[viewer])))


@pytest.mark.asyncio
async def test_a_member_added_to_the_group_is_revealed_at_once(
    async_test_client, async_test_db
):
    """Accepted consequence of the group scope: a group admin who adds an
    org member to the group sees that member's real name."""
    w = await _world(async_test_db)
    await _switch_group(async_test_client, w, w["gadmin"], True)
    # Not in the group yet: pseudonymous, also in the grid.
    _shown(w, _labels(await _grid(async_test_client, w, w["gadmin"])), "plain", "lms")

    with _as_user(w["gadmin"]):
        response = await async_test_client.post(
            f"/api/organizations/{w['uni'].id}/groups/{w['kurs'].id}/members",
            json={"user_id": w["outside"].id, "role": "ANNOTATOR"},
        )
    assert response.status_code in (200, 201), response.text

    _shown(
        w,
        _labels(await _grid(async_test_client, w, w["gadmin"])),
        "plain", "lms", "outside",
    )
    # A member who never handed anything in counts too.
    from services.member_privacy import real_name_access

    access = await real_name_access(
        async_test_db, w["gadmin"], [w["idle"].id], organization_ids=[w["uni"].id]
    )
    assert access.revealed == {w["idle"].id}


@pytest.mark.asyncio
async def test_d8_group_scope_holds_while_the_group_switch_is_off(
    async_test_client, async_test_db
):
    """D8: a group admin who is not an org admin does not see an LMS student
    of the org-wide connection just by adding them to the group. Only the
    group switch, while it is on, reveals them; off again, they are masked."""
    w = await _world(async_test_db)
    student = await _person(async_test_db, "Sina Student", pseudonym="Flinke Wolke")
    from tests.integration.test_member_privacy import _join

    await _join(async_test_db, w["uni"], student, OrganizationRole.ANNOTATOR)
    await _link(async_test_db, await _registration(async_test_db, w["uni"]), student)
    await async_test_db.commit()

    with _as_user(w["gadmin"]):
        response = await async_test_client.post(
            f"/api/organizations/{w['uni'].id}/groups/{w['kurs'].id}/members",
            json={"user_id": student.id, "role": "ANNOTATOR"},
        )
    assert response.status_code in (200, 201), response.text

    def assert_masked(row):
        assert row["is_pseudonymized"] is True, row
        assert row["user_name"] != student.name, row
        assert not row.get("user_email"), row
        assert not row.get("real_name_via_admin_setting"), row

    def assert_revealed(row):
        assert row["user_name"] == student.name, row
        assert row["user_email"] == student.email, row
        assert row["real_name_via_admin_setting"] is True, row

    assert_masked((await _group_roster(async_test_client, w, w["gadmin"]))[student.id])
    assert_masked((await _org_members(async_test_client, w, w["gadmin"]))[student.id])

    await _switch_group(async_test_client, w, w["gadmin"], True)
    assert_revealed((await _group_roster(async_test_client, w, w["gadmin"]))[student.id])
    assert_revealed((await _org_members(async_test_client, w, w["gadmin"]))[student.id])

    await _switch_group(async_test_client, w, w["gadmin"], False)
    assert_masked((await _group_roster(async_test_client, w, w["gadmin"]))[student.id])
    assert_masked((await _org_members(async_test_client, w, w["gadmin"]))[student.id])


@pytest.mark.asyncio
async def test_switch_of_another_org_reveals_nothing_here(async_test_client, async_test_db):
    """A switch counts only on its own org's projects."""
    w = await _world(async_test_db)
    w["other"].admins_see_real_names = True
    await async_test_db.commit()
    from services.member_privacy import real_name_access

    other_admin = await _person(async_test_db, "Other Admin")
    from tests.integration.test_member_privacy import _join

    await _join(async_test_db, w["other"], other_admin, OrganizationRole.ORG_ADMIN)
    await async_test_db.commit()
    access = await real_name_access(
        async_test_db, other_admin, [w["foreign"].id], project_id=w["exam"].id
    )
    assert not access


# --------------------------------------------------------------------------- #
# Project lists (members, annotators) and the full project export
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_project_member_list_marks_switch_names(async_test_client, async_test_db):
    w = await _world(async_test_db)

    async def members(viewer):
        with _as_user(viewer):
            response = await async_test_client.get(f"/api/projects/{w['exam'].id}/members")
        assert response.status_code == 200, response.text
        return {row["user_id"]: row for row in response.json()}

    before = await members(w["admin"])
    assert before[w["lms"].id]["is_pseudonymized"] is True
    assert before[w["lms"].id]["name"] == w["lms"].pseudonym

    await _switch_org(async_test_client, w, w["admin"], True)
    after = await members(w["admin"])
    assert after[w["lms"].id]["name"] == w["lms"].name
    assert after[w["lms"].id]["email"] == w["lms"].email
    assert after[w["lms"].id]["real_name_via_admin_setting"] is True
    assert after[w["foreign"].id]["is_pseudonymized"] is True
    assert after[w["foreign"].id]["real_name_via_admin_setting"] is False
    # Shown by name before already (not an LMS account): no marker.
    assert after[w["plain"].id]["real_name_via_admin_setting"] is False

    grader_view = await members(w["grader"])
    assert grader_view[w["lms"].id]["is_pseudonymized"] is True


@pytest.mark.asyncio
async def test_annotator_list_per_role(async_test_client, async_test_db):
    w = await _world(async_test_db)
    await _switch_org(async_test_client, w, w["admin"], True)
    await _switch_group(async_test_client, w, w["gadmin"], True)

    async def annotators(viewer):
        with _as_user(viewer):
            response = await async_test_client.get(
                f"/api/projects/{w['exam'].id}/annotators"
            )
        assert response.status_code == 200, response.text
        return {row["id"]: row for row in response.json()["annotators"]}

    admin_rows = await annotators(w["admin"])
    assert admin_rows[w["plain"].id]["name"] == w["plain"].name
    assert admin_rows[w["plain"].id]["real_name_via_admin_setting"] is True
    assert admin_rows[w["foreign"].id]["name"] == w["foreign"].pseudonym
    # A student of the group sees pseudonyms whatever the switches say.
    for viewer in ("plain", "grader"):
        rows = await annotators(w[viewer])
        for key in ("lms", "foreign", "outside"):
            assert rows[w[key].id]["name"] == w[key].pseudonym, (viewer, key)
            assert rows[w[key].id]["real_name_via_admin_setting"] is False


@pytest.mark.asyncio
async def test_project_export_stays_pseudonymous(async_test_db):
    """The full project export is a round-trip file imported elsewhere: it
    names nobody, whatever the switches say."""
    from stream_io.serialization import serialize_user_rows

    w = await _world(async_test_db)
    w["uni"].admins_see_real_names = True
    await async_test_db.commit()
    people = [w[k] for k in ("plain", "lms", "foreign")]
    rows = serialize_user_rows(None, people, project_id=w["exam"].id, viewer=w["admin"])
    for person, row in zip(people, rows):
        assert row["name"] == person.pseudonym
        assert row["email"] is None


# --------------------------------------------------------------------------- #
# Evaluation metadata views: evaluated models and statistics
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_evaluated_models_and_statistics_labels(async_test_client, async_test_db):
    w = await _world(async_test_db)

    async def evaluated(viewer):
        with _as_user(viewer):
            response = await async_test_client.get(
                f"{BASE}/projects/{w['exam'].id}/evaluated-models"
            )
        assert response.status_code == 200, response.text
        return {
            row["user_id"]: row for row in response.json() if row.get("user_id")
        }

    async def statistics(viewer):
        with _as_user(viewer):
            response = await async_test_client.post(
                f"{BASE}/projects/{w['exam'].id}/statistics",
                json={"metrics": ["score"], "aggregation": "model"},
            )
        assert response.status_code == 200, response.text
        return {
            key: row["model_name"] for key, row in response.json()["by_model"].items()
        }

    before = await evaluated(w["admin"])
    assert before[w["plain"].id]["model_name"] == f"Annotator: {w['plain'].pseudonym}"
    assert "real_name_via_admin_setting" not in before[w["plain"].id]

    await _switch_org(async_test_client, w, w["admin"], True)
    after = await evaluated(w["admin"])
    assert after[w["plain"].id]["model_name"] == f"Annotator: {w['plain'].name}"
    assert after[w["plain"].id]["real_name_via_admin_setting"] is True
    # The id stays the pseudonym-based key the runs store.
    assert after[w["plain"].id]["model_id"] == f"annotator:{w['plain'].pseudonym}"
    assert after[w["foreign"].id]["model_name"] == f"Annotator: {w['foreign'].pseudonym}"
    grader_rows = await evaluated(w["grader"])
    assert grader_rows[w["plain"].id]["model_name"] == f"Annotator: {w['plain'].pseudonym}"

    admin_stats = await statistics(w["admin"])
    key = f"annotator:{w['plain'].pseudonym}"
    assert admin_stats[key] == f"Annotator: {w['plain'].name}"
    foreign_key = f"annotator:{w['foreign'].pseudonym}"
    assert admin_stats[foreign_key] == foreign_key
    assert (await statistics(w["grader"]))[key] == key
