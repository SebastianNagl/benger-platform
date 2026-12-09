"""FactCC, QAGS and Coherence results of the earlier implementations get their
own identity; saved selections keep the fixed metric under a new config id."""

import importlib.util
import logging
from pathlib import Path
from unittest.mock import patch

import sqlalchemy as sa


def load_migration():
    path = Path(__file__).parents[2] / "alembic/versions/185_factuality_legacy.py"
    spec = importlib.util.spec_from_file_location("factuality_legacy_migration", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    return migration


def test_records_move_to_the_legacy_ids_and_keep_numbers_and_config_ids():
    migration = load_migration()
    old = {
        "evaluation_configs": [
            {
                "id": "factcc-abc",
                "metric": "factcc",
                "display_name": "FactCC",
                "metric_parameters": {"method": "summac"},
            },
            # A config id may equal a metric name; it must not change.
            {"id": "coherence", "metric": "coherence"},
            {"id": "bleu-1", "metric": "bleu", "display_name": "BLEU"},
        ],
        "scores": {"answer|factcc": 0.19, "answer|qags": 1.0, "cfg|m|task.ref|coherence": 0.33},
        "sample": {
            "qags": {"value": 1.0, "method": "qags", "details": {"min_answer_overlap": 0.5}},
            "summac_zs": {"value": 0.9, "method": "summac_zs"},
        },
        "evaluation_type_ids": ["factcc", "qags", "coherence", "bleu"],
        "methods": [{"id": "qags", "name": "QAGS", "category": "factuality", "scale": "0-1"}],
    }
    new = migration.relabel_record(old)
    factcc, coherence, bleu = new["evaluation_configs"]
    assert factcc["id"] == "factcc-abc"
    assert factcc["metric"] == "factcc_legacy"
    assert factcc["display_name"] == "FactCC, earlier implementation (legacy)"
    # A record keeps the parameters it was computed with.
    assert factcc["metric_parameters"] == {"method": "summac"}
    assert coherence["id"] == "coherence"
    assert coherence["metric"] == "coherence_legacy"
    assert bleu == {"id": "bleu-1", "metric": "bleu", "display_name": "BLEU"}
    assert new["scores"] == {
        "answer|factcc_legacy": 0.19,
        "answer|qags_legacy": 1.0,
        "cfg|m|task.ref|coherence_legacy": 0.33,
    }
    # SummaC-ZS is a new metric and never relabelled.
    assert new["sample"] == {
        "qags_legacy": {
            "value": 1.0,
            "method": "qags_legacy",
            "details": {"min_answer_overlap": 0.5},
        },
        "summac_zs": {"value": 0.9, "method": "summac_zs"},
    }
    assert new["evaluation_type_ids"] == ["factcc_legacy", "qags_legacy", "coherence_legacy", "bleu"]
    assert new["methods"] == [
        {
            "id": "qags_legacy",
            "name": "QAGS, earlier implementation (legacy)",
            "category": "factuality",
            "scale": "0-1",
        }
    ]
    assert migration.relabel_record(new) == new


def test_saved_selections_keep_the_fixed_metric_under_a_new_id():
    migration = load_migration()
    saved = {
        "evaluation_configs": [
            {
                "id": "factcc-abc",
                "metric": "factcc",
                "display_name": "FactCC",
                "metric_parameters": {"method": "summac", "keep": 1},
            },
            {"id": "qags-x", "metric": "qags"},
            {"id": "coh", "metric": "coherence", "reference_fields": ["task.ref"]},
            {"id": "bertscore-1-cased", "metric": "bertscore"},
            {"id": "bleu-1", "metric": "bleu"},
        ],
        "selected_methods": {"answer": {"automated": ["factcc", "bleu"]}},
    }
    moved = migration.move_selection(saved)
    assert [c["id"] for c in moved["evaluation_configs"]] == [
        "factcc-abc-kryscinski2020",
        "qags-x-wang2020",
        "coh-entitygraph",
        "bertscore-1-cased",
        "bleu-1",
    ]
    assert [c["metric"] for c in moved["evaluation_configs"]] == [
        "factcc",
        "qags",
        "coherence",
        "bertscore",
        "bleu",
    ]
    # The method parameter chose the SummaC variant; FactCC has none now.
    assert moved["evaluation_configs"][0]["metric_parameters"] == {"keep": 1}
    assert moved["evaluation_configs"][0]["display_name"] == "FactCC"
    assert moved["evaluation_configs"][2]["reference_fields"] == ["task.ref"]
    assert moved["selected_methods"] == saved["selected_methods"]
    assert migration.move_selection(moved) == moved
    assert migration.moved_config_count(saved) == 3


def test_upgrade_rewrites_postgres_json_and_preserves_input(test_db, caplog):
    check_upgrade(test_db, caplog, with_mirror=False)


def test_upgrade_uses_metric_key_mirror(test_db, caplog):
    check_upgrade(test_db, caplog, with_mirror=True)


def check_upgrade(test_db, caplog, *, with_mirror):
    """The real migration runs against a tiny isolated schema in a transaction."""
    caplog.set_level(logging.INFO, logger="alembic.runtime.migration")
    migration = load_migration()
    connection = test_db.connection()

    def run(sql):
        # Raw driver SQL: the JSON literals hold ":0"-like text that
        # sa.text would read as bind parameters.
        connection.exec_driver_sql(sql)

    # SET LOCAL applies only to this test's rolled-back transaction.
    run("CREATE SCHEMA factuality_legacy_contract")
    run("SET LOCAL search_path TO factuality_legacy_contract")
    run(
        """CREATE TABLE evaluation_types (
        id text PRIMARY KEY, name text, description text, category text,
        higher_is_better boolean, value_range json, applicable_project_types json, is_active boolean)"""
    )
    run(
        """INSERT INTO evaluation_types VALUES
        ('factcc','FactCC','old','factuality',true,'{"min":0,"max":1}','[]',true),
        ('coherence','Coherence','old','factuality',true,'{"min":0,"max":1}','[]',true),
        ('bleu','BLEU','old','lexical',true,'{"min":0,"max":1}','[]',true)"""
    )
    run(
        "CREATE TABLE evaluation_run_metrics (id text PRIMARY KEY, "
        "evaluation_type_id text REFERENCES evaluation_types(id), value float)"
    )
    run("INSERT INTO evaluation_run_metrics VALUES ('r1','coherence',0.33),('r2','bleu',0.1)")
    run(
        "CREATE TABLE task_evaluations (id text PRIMARY KEY, metrics jsonb, "
        "ground_truth json, evaluation_config_id text, evaluation_id text)"
    )
    run(
        """INSERT INTO task_evaluations VALUES
        ('cell','{"factcc":{"value":0.19,"method":"factcc"},"coherence":{"value":0.33,"method":"coherence"},"bleu":0.1}','"Der Käufer"','factcc-abc','run'),
        ('judge','{"llm_judge_classic":{"value":0.5}}','"qags"','judge-1','run'),
        ('other','{"qags":{"value":1.0,"method":"qags"}}','"V"','qags-q','run-q')"""
    )
    if with_mirror:
        run(
            "CREATE TABLE task_evaluation_metric_keys "
            "(task_evaluation_id text PRIMARY KEY, metric_keys jsonb)"
        )
        run(
            """INSERT INTO task_evaluation_metric_keys VALUES
            ('cell','["factcc","coherence","bleu"]'),
            ('judge','["llm_judge_classic"]'),
            ('other','["qags"]')"""
        )
    run(
        "CREATE TABLE evaluation_runs (id text PRIMARY KEY, metrics json, "
        "eval_metadata json, evaluation_type_ids json, project_id text)"
    )
    run(
        """INSERT INTO evaluation_runs VALUES
        ('run','{"answer|factcc": 0.19, "cfg-1|__all_model__|task.ref|coherence": 0.33}',
         '{"evaluation_configs":[{"id":"factcc-abc","metric":"factcc","display_name":"FactCC","metric_parameters":{"method":"summac"}}]}',
         '["factcc"]','p'),
        ('run-q','{"answer|qags": 1.0}','{}','[]','q')"""
    )
    run("CREATE TABLE projects (id text PRIMARY KEY, evaluation_config json)")
    run(
        """INSERT INTO projects VALUES
        ('p','{"evaluation_configs":[{"id":"factcc-abc","metric":"factcc","metric_parameters":{"method":"summac"}},{"id":"bert","metric":"bertscore"}]}')"""
    )
    run("CREATE TABLE llm_leaderboard_scores (id text PRIMARY KEY, metric text, score float)")
    run(
        """INSERT INTO llm_leaderboard_scores VALUES
        ('a','factcc',0.4),('b','qags',0.8),('c','coherence',0.3),('d','bleu',0.2)"""
    )
    run("CREATE TABLE project_reports (id text PRIMARY KEY, content jsonb, project_id text)")
    run(
        """INSERT INTO project_reports VALUES
        ('report','{"methods":[{"id":"coherence","name":"Coherence","scale":"0-1"}],"title":"Report"}','p')"""
    )

    with patch.object(migration.op, "get_bind", return_value=connection):
        migration.upgrade()

    def one(sql):
        return connection.execute(sa.text(sql)).scalar()

    assert one("SELECT metrics FROM task_evaluations WHERE id='cell'") == {
        "factcc_legacy": {"value": 0.19, "method": "factcc_legacy"},
        "coherence_legacy": {"value": 0.33, "method": "coherence_legacy"},
        "bleu": 0.1,
    }
    assert one("SELECT evaluation_config_id FROM task_evaluations WHERE id='cell'") == "factcc-abc"
    # Inputs and other results are untouched.
    assert one("SELECT ground_truth FROM task_evaluations WHERE id='judge'") == "qags"
    assert one("SELECT metrics FROM task_evaluations WHERE id='judge'") == {
        "llm_judge_classic": {"value": 0.5}
    }
    assert one("SELECT metrics FROM task_evaluations WHERE id='other'") == {
        "qags_legacy": {"value": 1.0, "method": "qags_legacy"}
    }
    # Run keys "<config>|<prediction>|<reference>|<metric>" move by their last part.
    assert one("SELECT metrics FROM evaluation_runs WHERE id='run'") == {
        "answer|factcc_legacy": 0.19,
        "cfg-1|__all_model__|task.ref|coherence_legacy": 0.33,
    }
    assert one("SELECT evaluation_type_ids FROM evaluation_runs WHERE id='run'") == ["factcc_legacy"]
    assert one("SELECT eval_metadata FROM evaluation_runs WHERE id='run'") == {
        "evaluation_configs": [
            {
                "id": "factcc-abc",
                "metric": "factcc_legacy",
                "display_name": "FactCC, earlier implementation (legacy)",
                "metric_parameters": {"method": "summac"},
            }
        ]
    }
    assert connection.execute(
        sa.text("SELECT id, evaluation_type_id FROM evaluation_run_metrics ORDER BY id")
    ).all() == [("r1", "coherence_legacy"), ("r2", "bleu")]
    types = {
        row.id: row
        for row in connection.execute(
            sa.text("SELECT id, name, value_range, is_active FROM evaluation_types")
        )
    }
    assert types["factcc_legacy"].name == migration.LEGACY_NAMES["factcc_legacy"]
    assert types["factcc_legacy"].is_active is False
    assert types["coherence_legacy"].is_active is False
    # QAGS had no catalog row, so neither has its legacy id.
    assert "qags_legacy" not in types
    assert types["factcc"].name == "FactCC (Kryściński et al., 2020)"
    assert types["factcc"].value_range == {"min": 0, "max": 1}
    assert types["coherence"].name == "Coherence (entity graph, Guinaudeau and Strube, 2013)"
    assert types["coherence"].value_range is None
    assert types["bleu"].is_active is True
    # The saved selection keeps the fixed metric under a new id, without the
    # SummaC method; other configs stay as they are.
    assert one("SELECT evaluation_config FROM projects") == {
        "evaluation_configs": [
            {"id": "factcc-abc-kryscinski2020", "metric": "factcc", "metric_parameters": {}},
            {"id": "bert", "metric": "bertscore"},
        ]
    }
    assert dict(
        connection.execute(sa.text("SELECT id, metric FROM llm_leaderboard_scores")).all()
    ) == {"d": "bleu"}
    assert one("SELECT content FROM project_reports") == {
        "methods": [
            {
                "id": "coherence_legacy",
                "name": migration.LEGACY_NAMES["coherence_legacy"],
                "scale": "0-1",
            }
        ],
        "title": "Report",
    }
    # Every step reports its counts per project, and a total.
    logged = {r.getMessage() for r in caplog.records}
    moved_factcc = "185: task_evaluations.metrics: factcc result(s) moved to factcc_legacy"
    moved_qags = "185: task_evaluations.metrics: qags result(s) moved to qags_legacy"
    moved_coherence = "185: task_evaluations.metrics: coherence result(s) moved to coherence_legacy"
    assert {
        f"{moved_factcc}: project p: 1",
        f"{moved_factcc}: 1 in total",
        f"{moved_qags}: project q: 1",
        f"{moved_qags}: 1 in total",
        f"{moved_coherence}: project p: 1",
        f"{moved_coherence}: 1 in total",
        "185: evaluation_runs.metrics: row(s) rewritten: project p: 1",
        "185: evaluation_runs.metrics: row(s) rewritten: project q: 1",
        "185: evaluation_runs.metrics: row(s) rewritten: 2 in total",
        "185: project_reports.content: row(s) rewritten: project p: 1",
        "185: projects.evaluation_config: evaluation config(s) moved to a new id: project p: 1",
        "185: llm_leaderboard_scores: 3 cross-project row(s) deleted",
    } <= logged

    # Idempotent: a second run changes nothing.
    with patch.object(migration.op, "get_bind", return_value=connection):
        migration.upgrade()
    assert one("SELECT evaluation_config FROM projects")["evaluation_configs"][0]["id"] == (
        "factcc-abc-kryscinski2020"
    )
    run("SET LOCAL search_path TO public")
