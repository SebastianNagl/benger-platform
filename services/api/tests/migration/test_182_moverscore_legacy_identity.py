"""Historical score identity changes without recomputation or value changes."""

import importlib.util
from pathlib import Path
from unittest.mock import patch

import sqlalchemy as sa


def load_migration():
    path = (
        Path(__file__).parents[2] / "alembic/versions/182_moverscore_legacy_identity.py"
    )
    spec = importlib.util.spec_from_file_location("moverscore_identity_migration", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    return migration


def test_relabel_preserves_scores_and_config_ids():
    migration = load_migration()
    old = {
        "evaluation_configs": [
            {
                "id": "moverscore-original-config",
                "metric": "moverscore",
                "display_name": "MoverScore",
                "metric_parameters": {"n_gram": 1},
            }
        ],
        "scores": {"field|moverscore": 0.71345, "bleu": 0.12},
        "sample": {
            "moverscore": {
                "value": 0.71345,
                "method": "moverscore",
                "details": {"words": 34},
            }
        },
        "evaluation_type_ids": ["moverscore", "bleu"],
    }
    new = migration.relabel(old)
    config = new["evaluation_configs"][0]
    assert config["id"] == "moverscore-original-config"
    assert config["metric"] == "word_mover_legacy"
    assert config["display_name"] == "Word-level mover distance (legacy)"
    assert new["scores"] == {"field|word_mover_legacy": 0.71345, "bleu": 0.12}
    assert new["sample"] == {
        "word_mover_legacy": {
            "value": 0.71345,
            "method": "word_mover_legacy",
            "details": {"words": 34},
        }
    }
    assert new["evaluation_type_ids"] == ["word_mover_legacy", "bleu"]
    assert migration.relabel(new) == new
    assert old["sample"]["moverscore"]["value"] == 0.71345


def test_upgrade_rewrites_postgres_json_and_preserves_input(test_db):
    check_upgrade(test_db, with_mirror=False)


def test_upgrade_uses_metric_key_mirror(test_db):
    check_upgrade(test_db, with_mirror=True)


def check_upgrade(test_db, *, with_mirror):
    """The real migration runs against a tiny isolated schema in a transaction."""
    migration = load_migration()
    connection = test_db.connection()
    # SET LOCAL applies only to this test's rolled-back transaction. Minimal
    # tables exercise JSON, JSONB, FK users and both historical score shapes.
    connection.execute(sa.text("CREATE SCHEMA moverscore_migration_contract"))
    connection.execute(
        sa.text("SET LOCAL search_path TO moverscore_migration_contract")
    )
    connection.execute(
        sa.text(
            """CREATE TABLE evaluation_types (
        id text PRIMARY KEY, name text, description text, category text,
        higher_is_better boolean, value_range json, applicable_project_types json, is_active boolean)"""
        )
    )
    connection.execute(
        sa.text(
            "INSERT INTO evaluation_types VALUES ('moverscore','MoverScore','old','semantic',true,'[0,1]','[]',true)"
        )
    )
    connection.execute(
        sa.text(
            "CREATE TABLE evaluation_run_metrics (id text PRIMARY KEY, evaluation_type_id text REFERENCES evaluation_types(id), value float)"
        )
    )
    connection.execute(
        sa.text("INSERT INTO evaluation_run_metrics VALUES ('r','moverscore',0.71)")
    )
    connection.execute(
        sa.text(
            "CREATE TABLE task_evaluations (id text PRIMARY KEY, metrics jsonb, ground_truth json, passed boolean NOT NULL)"
        )
    )
    connection.execute(
        sa.text(
            """INSERT INTO task_evaluations VALUES
        ('cell','{"moverscore":{"value": 0.71,"method":"moverscore"}}','"moverscore"', true)"""
        )
    )
    if with_mirror:
        connection.execute(
            sa.text(
                "CREATE TABLE task_evaluation_metric_keys (task_evaluation_id text PRIMARY KEY, metric_keys jsonb)"
            )
        )
        connection.execute(
            sa.text(
                "INSERT INTO task_evaluation_metric_keys VALUES ('cell','[\"moverscore\"]')"
            )
        )
    connection.execute(
        sa.text(
            "CREATE TABLE evaluation_runs (id text PRIMARY KEY, metrics json, eval_metadata json, evaluation_type_ids json)"
        )
    )
    connection.execute(
        sa.text(
            """INSERT INTO evaluation_runs VALUES
        ('run','{"answer|moverscore": 0.71}','{"config":{"id":"stable","metric":"moverscore","display_name":"MoverScore"}}','["moverscore"]')"""
        )
    )
    connection.execute(
        sa.text(
            "CREATE TABLE llm_leaderboard_scores (id text PRIMARY KEY, metric text, score float)"
        )
    )
    connection.execute(
        sa.text(
            "INSERT INTO llm_leaderboard_scores VALUES ('lb','moverscore',0.71),('bleu','bleu',0.2)"
        )
    )
    connection.execute(
        sa.text("CREATE TABLE project_reports (id text PRIMARY KEY, content jsonb)")
    )
    connection.execute(
        sa.text(
            """INSERT INTO project_reports VALUES
        ('report','{"methods":[{"id":"moverscore","name":"MoverScore","scale":"0-1"}],"title":"Report"}')"""
        )
    )
    with patch.object(migration.op, "get_bind", return_value=connection):
        migration.upgrade()
    assert connection.execute(
        sa.text("SELECT metrics FROM task_evaluations")
    ).scalar() == {"word_mover_legacy": {"value": 0.71, "method": "word_mover_legacy"}}
    assert (
        connection.execute(
            sa.text("SELECT ground_truth FROM task_evaluations")
        ).scalar()
        == "moverscore"
    )
    assert connection.execute(
        sa.text("SELECT metrics FROM evaluation_runs")
    ).scalar() == {"answer|word_mover_legacy": 0.71}
    assert connection.execute(
        sa.text("SELECT evaluation_type_id, value FROM evaluation_run_metrics")
    ).one() == ("word_mover_legacy", 0.71)
    assert (
        connection.execute(
            sa.text("SELECT name FROM evaluation_types WHERE id='word_mover_legacy'")
        ).scalar()
        == migration.LEGACY_NAME
    )
    assert (
        connection.execute(
            sa.text("SELECT value_range FROM evaluation_types WHERE id='moverscore'")
        ).scalar()
        is None
    )
    # Contextual MoverScore rows have no pass rule and store passed NULL.
    connection.execute(
        sa.text(
            "INSERT INTO task_evaluations (id, metrics, passed) VALUES ('new', '{}', NULL)"
        )
    )
    # Precomputed MoverScore leaderboard rows go; the next recompute rebuilds
    # the legacy rows. Report numbers keep their value under the legacy id.
    assert dict(
        connection.execute(
            sa.text("SELECT id, metric FROM llm_leaderboard_scores")
        ).all()
    ) == {"bleu": "bleu"}
    assert connection.execute(
        sa.text("SELECT content FROM project_reports")
    ).scalar() == {
        "methods": [
            {"id": "word_mover_legacy", "name": migration.LEGACY_NAME, "scale": "0-1"}
        ],
        "title": "Report",
    }
    connection.execute(sa.text("SET LOCAL search_path TO public"))
