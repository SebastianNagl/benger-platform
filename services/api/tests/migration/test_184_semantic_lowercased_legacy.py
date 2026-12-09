"""Lowercased BERTScore and Semantic Similarity results get their own identity;
saved selections keep the fixed metric under a new config id."""

import importlib.util
import logging
from pathlib import Path
from unittest.mock import patch

import sqlalchemy as sa


def load_migration():
    path = (
        Path(__file__).parents[2] / "alembic/versions/184_semantic_lowercased_legacy.py"
    )
    spec = importlib.util.spec_from_file_location("semantic_lowercased_migration", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    return migration


def test_records_move_to_the_legacy_ids_and_keep_numbers_and_config_ids():
    migration = load_migration()
    old = {
        "evaluation_configs": [
            {
                "id": "bertscore-abc",
                "metric": "bertscore",
                "display_name": "BERTScore",
                "metric_parameters": {},
            },
            # A config id may equal a metric name; it must not change.
            {"id": "semantic_similarity", "metric": "semantic_similarity"},
            {"id": "bleu-1", "metric": "bleu", "display_name": "BLEU"},
        ],
        "scores": {"answer|bertscore": 0.41, "answer|semantic_similarity": 0.8, "bleu": 0.1},
        "sample": {
            "bertscore": {"value": 0.41, "method": "bertscore", "details": {"lang": "de"}},
            "semantic_similarity": {"value": 0.8, "method": "semantic_similarity"},
        },
        "evaluation_type_ids": ["bertscore", "semantic_similarity", "bleu"],
        "methods": [{"id": "bertscore", "name": "BERTScore", "category": "semantic", "scale": "0-1"}],
    }
    new = migration.relabel_record(old)
    bert, semsim, bleu = new["evaluation_configs"]
    assert bert["id"] == "bertscore-abc"
    assert bert["metric"] == "bertscore_lowercased_legacy"
    assert bert["display_name"] == "BERTScore on lowercased text (legacy)"
    assert semsim["id"] == "semantic_similarity"
    assert semsim["metric"] == "semantic_similarity_lowercased_legacy"
    assert bleu == {"id": "bleu-1", "metric": "bleu", "display_name": "BLEU"}
    assert new["scores"] == {
        "answer|bertscore_lowercased_legacy": 0.41,
        "answer|semantic_similarity_lowercased_legacy": 0.8,
        "bleu": 0.1,
    }
    assert new["sample"] == {
        "bertscore_lowercased_legacy": {
            "value": 0.41,
            "method": "bertscore_lowercased_legacy",
            "details": {"lang": "de"},
        },
        "semantic_similarity_lowercased_legacy": {
            "value": 0.8,
            "method": "semantic_similarity_lowercased_legacy",
        },
    }
    assert new["evaluation_type_ids"] == [
        "bertscore_lowercased_legacy",
        "semantic_similarity_lowercased_legacy",
        "bleu",
    ]
    assert new["methods"] == [
        {
            "id": "bertscore_lowercased_legacy",
            "name": "BERTScore on lowercased text (legacy)",
            "category": "semantic",
            "scale": "0-1",
        }
    ]
    assert migration.relabel_record(new) == new
    assert old["sample"]["bertscore"]["value"] == 0.41


def test_saved_selections_keep_the_fixed_metric_under_a_new_id():
    migration = load_migration()
    saved = {
        "evaluation_configs": [
            {"id": "bertscore-abc", "metric": "bertscore", "display_name": "BERTScore"},
            {"id": "semantic_similarity-x", "metric": "semantic_similarity"},
            {"id": "factcc-1", "metric": "factcc"},
            {"id": "bleu-1", "metric": "bleu"},
        ],
        "selected_methods": {"answer": {"automated": ["bertscore", "bleu"]}},
    }
    moved = migration.move_selection(saved)
    assert [c["id"] for c in moved["evaluation_configs"]] == [
        "bertscore-abc-cased",
        "semantic_similarity-x-cased",
        "factcc-1",
        "bleu-1",
    ]
    assert [c["metric"] for c in moved["evaluation_configs"]] == [
        "bertscore",
        "semantic_similarity",
        "factcc",
        "bleu",
    ]
    assert moved["evaluation_configs"][0]["display_name"] == "BERTScore"
    assert moved["selected_methods"] == saved["selected_methods"]
    assert migration.move_selection(moved) == moved
    assert migration.moved_config_count(saved) == 2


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
    run("CREATE SCHEMA semantic_lowercased_contract")
    run("SET LOCAL search_path TO semantic_lowercased_contract")
    run(
        """CREATE TABLE evaluation_types (
        id text PRIMARY KEY, name text, description text, category text,
        higher_is_better boolean, value_range json, applicable_project_types json, is_active boolean)"""
    )
    run(
        """INSERT INTO evaluation_types VALUES
        ('bertscore','BERTScore','old','semantic',true,'{"min":0,"max":1}','[]',true),
        ('semantic_similarity','Semantic Similarity','old','similarity',true,'{"min":0,"max":1}','[]',true),
        ('factcc','FactCC','old','factuality',true,'{"min":0,"max":1}','[]',true),
        ('bleu','BLEU','old','lexical',true,'{"min":0,"max":1}','[]',true)"""
    )
    run(
        "CREATE TABLE evaluation_run_metrics (id text PRIMARY KEY, "
        "evaluation_type_id text REFERENCES evaluation_types(id), value float)"
    )
    run("INSERT INTO evaluation_run_metrics VALUES ('r1','bertscore',0.41),('r2','bleu',0.1)")
    run(
        "CREATE TABLE task_evaluations (id text PRIMARY KEY, metrics jsonb, "
        "ground_truth json, evaluation_config_id text, evaluation_id text)"
    )
    run(
        """INSERT INTO task_evaluations VALUES
        ('cell','{"bertscore":{"value":0.41,"method":"bertscore"},"semantic_similarity":{"value":0.8,"method":"semantic_similarity"},"bleu":0.1}','"Der Käufer"','bertscore-abc','run'),
        ('judge','{"llm_judge_classic":{"value":0.5}}','"bertscore"','judge-1','run'),
        ('other','{"bertscore":{"value":0.2,"method":"bertscore"}}','"V"','bert-q','run-q')"""
    )
    if with_mirror:
        run(
            "CREATE TABLE task_evaluation_metric_keys "
            "(task_evaluation_id text PRIMARY KEY, metric_keys jsonb)"
        )
        run(
            """INSERT INTO task_evaluation_metric_keys VALUES
            ('cell','["bertscore","semantic_similarity","bleu"]'),
            ('judge','["llm_judge_classic"]'),
            ('other','["bertscore"]')"""
        )
    run(
        "CREATE TABLE evaluation_runs (id text PRIMARY KEY, metrics json, "
        "eval_metadata json, evaluation_type_ids json, project_id text)"
    )
    run(
        """INSERT INTO evaluation_runs VALUES
        ('run','{"answer|bertscore": 0.41, "cfg-1|__all_model__|task.ref|semantic_similarity": 0.8}',
         '{"evaluation_configs":[{"id":"bertscore-abc","metric":"bertscore","display_name":"BERTScore"}]}',
         '["bertscore"]','p'),
        ('run-q','{"answer|bertscore": 0.2}','{}','[]','q')"""
    )
    run("CREATE TABLE projects (id text PRIMARY KEY, evaluation_config json)")
    run(
        """INSERT INTO projects VALUES
        ('p','{"evaluation_configs":[{"id":"bertscore-abc","metric":"bertscore","display_name":"BERTScore"},{"id":"coh","metric":"coherence"}]}')"""
    )
    run("CREATE TABLE llm_leaderboard_scores (id text PRIMARY KEY, metric text, score float)")
    run(
        """INSERT INTO llm_leaderboard_scores VALUES
        ('a','bertscore',0.4),('b','semantic_similarity',0.8),('c','coherence',0.3),('d','bleu',0.2)"""
    )
    run("CREATE TABLE project_reports (id text PRIMARY KEY, content jsonb, project_id text)")
    run(
        """INSERT INTO project_reports VALUES
        ('report','{"methods":[{"id":"bertscore","name":"BERTScore","scale":"0-1"}],"title":"Report"}','p')"""
    )

    with patch.object(migration.op, "get_bind", return_value=connection):
        migration.upgrade()

    def one(sql):
        return connection.execute(sa.text(sql)).scalar()

    assert one("SELECT metrics FROM task_evaluations WHERE id='cell'") == {
        "bertscore_lowercased_legacy": {"value": 0.41, "method": "bertscore_lowercased_legacy"},
        "semantic_similarity_lowercased_legacy": {
            "value": 0.8,
            "method": "semantic_similarity_lowercased_legacy",
        },
        "bleu": 0.1,
    }
    assert one("SELECT evaluation_config_id FROM task_evaluations WHERE id='cell'") == "bertscore-abc"
    # Inputs and other results are untouched.
    assert one("SELECT ground_truth FROM task_evaluations WHERE id='judge'") == "bertscore"
    assert one("SELECT metrics FROM task_evaluations WHERE id='judge'") == {
        "llm_judge_classic": {"value": 0.5}
    }
    # Run keys "<config>|<prediction>|<reference>|<metric>" move by their last part.
    assert one("SELECT metrics FROM task_evaluations WHERE id='other'") == {
        "bertscore_lowercased_legacy": {"value": 0.2, "method": "bertscore_lowercased_legacy"}
    }
    assert one("SELECT metrics FROM evaluation_runs WHERE id='run'") == {
        "answer|bertscore_lowercased_legacy": 0.41,
        "cfg-1|__all_model__|task.ref|semantic_similarity_lowercased_legacy": 0.8,
    }
    assert one("SELECT evaluation_type_ids FROM evaluation_runs WHERE id='run'") == ["bertscore_lowercased_legacy"]
    assert one("SELECT eval_metadata FROM evaluation_runs WHERE id='run'") == {
        "evaluation_configs": [
            {
                "id": "bertscore-abc",
                "metric": "bertscore_lowercased_legacy",
                "display_name": "BERTScore on lowercased text (legacy)",
            }
        ]
    }
    assert connection.execute(
        sa.text("SELECT id, evaluation_type_id FROM evaluation_run_metrics ORDER BY id")
    ).all() == [("r1", "bertscore_lowercased_legacy"), ("r2", "bleu")]
    types = {
        row.id: row
        for row in connection.execute(
            sa.text("SELECT id, name, value_range, is_active FROM evaluation_types")
        )
    }
    assert types["bertscore_lowercased_legacy"].name == migration.LEGACY_NAMES["bertscore_lowercased_legacy"]
    assert types["bertscore_lowercased_legacy"].is_active is False
    assert types["semantic_similarity_lowercased_legacy"].is_active is False
    assert types["bertscore"].name == "BERTScore (Zhang et al., 2020)"
    assert types["bertscore"].value_range is None
    assert types["semantic_similarity"].value_range == {"min": -1, "max": 1}
    # Other metrics, the factuality metrics included, stay listed.
    assert types["factcc"].is_active is True
    assert types["bleu"].is_active is True
    # The saved selection keeps the fixed metric under a new id; other configs
    # stay as they are.
    assert one("SELECT evaluation_config FROM projects") == {
        "evaluation_configs": [
            {"id": "bertscore-abc-cased", "metric": "bertscore", "display_name": "BERTScore"},
            {"id": "coh", "metric": "coherence"},
        ]
    }
    assert dict(
        connection.execute(sa.text("SELECT id, metric FROM llm_leaderboard_scores")).all()
    ) == {"c": "coherence", "d": "bleu"}
    assert one("SELECT content FROM project_reports") == {
        "methods": [
            {
                "id": "bertscore_lowercased_legacy",
                "name": migration.LEGACY_NAMES["bertscore_lowercased_legacy"],
                "scale": "0-1",
            }
        ],
        "title": "Report",
    }
    # Every step reports its counts per project, and a total.
    logged = {r.getMessage() for r in caplog.records}
    moved_bert = "184: task_evaluations.metrics: bertscore result(s) moved to bertscore_lowercased_legacy"
    moved_sem = (
        "184: task_evaluations.metrics: semantic_similarity result(s) moved to "
        "semantic_similarity_lowercased_legacy"
    )
    assert {
        f"{moved_bert}: project p: 1",
        f"{moved_bert}: project q: 1",
        f"{moved_bert}: 2 in total",
        f"{moved_sem}: project p: 1",
        f"{moved_sem}: 1 in total",
        "184: evaluation_runs.metrics: row(s) rewritten: project p: 1",
        "184: evaluation_runs.metrics: row(s) rewritten: project q: 1",
        "184: evaluation_runs.metrics: row(s) rewritten: 2 in total",
        "184: project_reports.content: row(s) rewritten: project p: 1",
        "184: projects.evaluation_config: evaluation config(s) moved to a new id: project p: 1",
        "184: llm_leaderboard_scores: 2 cross-project row(s) deleted",
    } <= logged
    assert f"{moved_sem}: project q: 1" not in logged

    # Idempotent: a second run changes nothing.
    with patch.object(migration.op, "get_bind", return_value=connection):
        migration.upgrade()
    assert one("SELECT evaluation_config FROM projects")["evaluation_configs"][0]["id"] == (
        "bertscore-abc-cased"
    )
    run("SET LOCAL search_path TO public")
