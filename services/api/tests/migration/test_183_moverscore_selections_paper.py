"""Saved MoverScore selections move to the paper metric; results stay legacy."""

import importlib.util
from pathlib import Path
from unittest.mock import patch

import pytest
import sqlalchemy as sa


def load_migration():
    path = (
        Path(__file__).parents[2]
        / "alembic/versions/183_moverscore_selections_paper.py"
    )
    spec = importlib.util.spec_from_file_location(
        "moverscore_selections_migration", path
    )
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    return migration


def _shared_move(value):
    from metric_filters import move_legacy_selection

    return move_legacy_selection(value)


def _migration_move(value):
    return load_migration().move_selection(value)


# A project evaluation_config as migration 182 left it (shape of a real
# benchmark project): one legacy config next to others, cached metric lists.
LEGACY_PROJECT_CONFIG = {
    "selected_methods": {"loesung": {"automated": ["bleu", "word_mover_legacy"]}},
    "available_methods": {
        "loesung": {
            "type": "long_text",
            "available_metrics": ["bleu", "bertscore", "word_mover_legacy"],
            "enabled_metrics": ["word_mover_legacy"],
        }
    },
    "evaluation_configs": [
        {
            "id": "bleu-1",
            "metric": "bleu",
            "display_name": "BLEU",
            "prediction_fields": ["__all_model__"],
            "reference_fields": ["musterlösung"],
        },
        {
            "id": "moverscore-moskc04j-un4h",
            "metric": "word_mover_legacy",
            "enabled": True,
            "created_at": "2026-05-05T11:46:31.459Z",
            "display_name": "Word-level mover distance (legacy)",
            "reference_fields": ["musterlösung"],
            "metric_parameters": {"n_gram": 1},
            "prediction_fields": ["__all_model__", "human:loesung"],
        },
    ],
    "label_config_version": "v3",
}


@pytest.mark.parametrize("move", [_migration_move, _shared_move])
def test_move_selection_moves_configs_and_lists(move):
    new = move(LEGACY_PROJECT_CONFIG)
    moved = new["evaluation_configs"][1]
    # A new id, so the legacy rows under the old id are not its results.
    assert moved == {
        "id": "moverscore-moskc04j-un4h-zhao2019",
        "metric": "moverscore",
        "enabled": True,
        "created_at": "2026-05-05T11:46:31.459Z",
        "display_name": "MoverScore (Zhao et al., 2019)",
        "reference_fields": ["musterlösung"],
        "metric_parameters": {"n_gram": 1},
        "prediction_fields": ["__all_model__", "human:loesung"],
    }
    assert (
        new["evaluation_configs"][0] == LEGACY_PROJECT_CONFIG["evaluation_configs"][0]
    )
    assert new["selected_methods"] == {"loesung": {"automated": ["bleu", "moverscore"]}}
    assert new["available_methods"]["loesung"]["available_metrics"] == [
        "bleu",
        "bertscore",
        "moverscore",
    ]
    assert new["available_methods"]["loesung"]["enabled_metrics"] == ["moverscore"]
    assert new["label_config_version"] == "v3"
    assert move(new) == new
    migration = load_migration()
    assert migration.moved_config_count(LEGACY_PROJECT_CONFIG) == 1
    assert migration.moved_config_count(new) == 0


def test_move_selection_keeps_a_chosen_name():
    migration = load_migration()
    config = {"id": "c", "metric": "word_mover_legacy", "display_name": "Mover (ours)"}
    assert migration.move_selection(config) == {
        "id": "c-zhao2019",
        "metric": "moverscore",
        "display_name": "Mover (ours)",
    }


def test_upgrade_moves_selections_and_leaves_results(test_db):
    """The real migration on a tiny isolated schema, in a rolled-back
    transaction: selections move, everything that records a result stays."""
    migration = load_migration()
    connection = test_db.connection()
    connection.execute(sa.text("CREATE SCHEMA moverscore_selections_contract"))
    connection.execute(
        sa.text("SET LOCAL search_path TO moverscore_selections_contract")
    )
    connection.execute(
        sa.text("CREATE TABLE projects (id text PRIMARY KEY, evaluation_config json)")
    )
    connection.execute(
        sa.text(
            "INSERT INTO projects VALUES ('p', :cfg), ('other', :other)"
        ).bindparams(
            sa.bindparam("cfg", type_=sa.JSON), sa.bindparam("other", type_=sa.JSON)
        ),
        {"cfg": LEGACY_PROJECT_CONFIG, "other": {"evaluation_configs": []}},
    )
    connection.execute(
        sa.text("CREATE TABLE organizations (id text PRIMARY KEY, settings json)")
    )
    connection.execute(
        sa.text(
            """INSERT INTO organizations VALUES
        ('org', '{"evaluation_defaults": [{"id": "d", "metric": "word_mover_legacy"}]}')"""
        )
    )
    connection.execute(
        sa.text("CREATE TABLE project_wizard_drafts (id text PRIMARY KEY, state jsonb)")
    )
    connection.execute(
        sa.text(
            """INSERT INTO project_wizard_drafts VALUES
        ('draft', '{"evaluation_configs": [{"id": "w", "metric": "word_mover_legacy"}]}')"""
        )
    )
    connection.execute(
        sa.text("CREATE TABLE task_evaluations (id text PRIMARY KEY, metrics jsonb)")
    )
    connection.execute(
        sa.text(
            """INSERT INTO task_evaluations VALUES
        ('cell', '{"word_mover_legacy": {"value": 0.71, "method": "word_mover_legacy"}}')"""
        )
    )
    connection.execute(
        sa.text(
            "CREATE TABLE evaluation_runs (id text PRIMARY KEY, eval_metadata json, evaluation_type_ids json)"
        )
    )
    connection.execute(
        sa.text(
            """INSERT INTO evaluation_runs VALUES
        ('run', '{"config": {"id": "m", "metric": "word_mover_legacy"}}', '["word_mover_legacy"]')"""
        )
    )
    connection.execute(
        sa.text(
            "CREATE TABLE evaluation_types (id text PRIMARY KEY, name text, is_active boolean)"
        )
    )
    connection.execute(sa.text("""INSERT INTO evaluation_types VALUES
        ('word_mover_legacy', 'Word-level mover distance (legacy)', true),
        ('moverscore', 'MoverScore (Zhao et al., 2019)', true)"""))

    with patch.object(migration.op, "get_bind", return_value=connection):
        migration.upgrade()

    configs = dict(
        connection.execute(sa.text("SELECT id, evaluation_config FROM projects")).all()
    )
    assert configs["p"] == migration.move_selection(LEGACY_PROJECT_CONFIG)
    assert configs["other"] == {"evaluation_configs": []}
    assert connection.execute(
        sa.text("SELECT settings FROM organizations")
    ).scalar() == {
        "evaluation_defaults": [{"id": "d-zhao2019", "metric": "moverscore"}]
    }
    assert connection.execute(
        sa.text("SELECT state FROM project_wizard_drafts")
    ).scalar() == {"evaluation_configs": [{"id": "w-zhao2019", "metric": "moverscore"}]}
    # What was computed keeps its legacy label.
    assert connection.execute(
        sa.text("SELECT metrics FROM task_evaluations")
    ).scalar() == {"word_mover_legacy": {"value": 0.71, "method": "word_mover_legacy"}}
    assert connection.execute(
        sa.text("SELECT eval_metadata, evaluation_type_ids FROM evaluation_runs")
    ).one() == (
        {"config": {"id": "m", "metric": "word_mover_legacy"}},
        ["word_mover_legacy"],
    )
    assert dict(
        connection.execute(sa.text("SELECT id, is_active FROM evaluation_types")).all()
    ) == {"word_mover_legacy": False, "moverscore": True}
    connection.execute(sa.text("SET LOCAL search_path TO public"))


# A project that kept its legacy config and, after the 2026-12-07 release,
# also added a paper MoverScore on the same fields.
DUPLICATE_PROJECT_CONFIG = {
    "selected_methods": {
        "loesung": {"automated": ["bleu", "moverscore", "word_mover_legacy"]}
    },
    "available_methods": {
        "loesung": {
            "available_metrics": ["bleu", "moverscore", "word_mover_legacy"],
            "enabled_metrics": ["word_mover_legacy", "moverscore"],
        }
    },
    "evaluation_configs": [
        {
            "id": "legacy",
            "metric": "word_mover_legacy",
            "display_name": "Word-level mover distance (legacy)",
            "prediction_fields": ["__all_model__"],
            "reference_fields": ["musterlösung"],
        },
        {
            "id": "paper",
            "metric": "moverscore",
            "prediction_fields": ["__all_model__"],
            "reference_fields": ["musterlösung"],
        },
        {
            "id": "legacy-other-fields",
            "metric": "word_mover_legacy",
            "prediction_fields": ["human:loesung"],
            "reference_fields": ["musterlösung"],
        },
    ],
}


@pytest.mark.parametrize("move", [_migration_move, _shared_move])
def test_move_selection_keeps_one_moverscore_per_fields(move):
    new = move(DUPLICATE_PROJECT_CONFIG)
    assert new == {
        "selected_methods": {"loesung": {"automated": ["bleu", "moverscore"]}},
        "available_methods": {
            "loesung": {
                "available_metrics": ["bleu", "moverscore"],
                "enabled_metrics": ["moverscore"],
            }
        },
        "evaluation_configs": [
            {
                "id": "paper",
                "metric": "moverscore",
                "prediction_fields": ["__all_model__"],
                "reference_fields": ["musterlösung"],
            },
            {
                "id": "legacy-other-fields-zhao2019",
                "metric": "moverscore",
                "prediction_fields": ["human:loesung"],
                "reference_fields": ["musterlösung"],
            },
        ],
    }
    assert move(new) == new


@pytest.mark.parametrize("move", [_migration_move, _shared_move])
def test_move_selection_leaves_a_document_without_legacy(move):
    config = {"evaluation_configs": [], "x": ["moverscore", "moverscore"]}
    assert move(config) == {
        "evaluation_configs": [],
        "x": ["moverscore", "moverscore"],
    }
