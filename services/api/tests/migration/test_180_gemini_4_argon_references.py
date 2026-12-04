"""Migration 180: saved gemini-4-argon references move to gemini-4-carbon.

The 2026-12-04 catalog refresh marks gemini-4-argon inactive, and inactive
models are refused, so saved configs naming it would stop working. 180 runs
162's walker with its own mapping: model keys anywhere in the saved JSON, the
per-model settings, judges and their display names, the organization's OCR
model and the project's OCR column. Other strings stay. Every test runs
inside the ``test_db`` transaction, which rolls back.
"""

from __future__ import annotations

import importlib.util
import os
import uuid
from datetime import datetime, timezone
from unittest.mock import patch

import pytest

from seeds.llm_models_loader import load_catalog

VERSIONS = os.path.normpath(
    os.path.join(os.path.dirname(__file__), "..", "..", "alembic", "versions")
)


def _load(name):
    spec = importlib.util.spec_from_file_location(f"mig_{name}", os.path.join(VERSIONS, name))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def migration():
    return _load("180_gemini_4_argon_references.py")


def _uid() -> str:
    return str(uuid.uuid4())


@pytest.mark.integration
class TestMigration180:
    def test_revision_chains_after_179(self, migration):
        assert migration.revision == "180_gemini_4_argon_references"
        assert migration.down_revision == "179_llm_model_catalog_api"

    def test_mapping_matches_the_catalog(self, migration):
        """Every retired id is inactive in the catalog and its replacement active."""
        by_id = {m["id"]: m for m in load_catalog().models}
        for retired, replacement in migration.REPLACEMENTS.items():
            assert by_id[retired]["is_active"] is False
            assert by_id[replacement]["is_active"] is True
            assert replacement in by_id[retired]["description"]

    def test_saved_references_move_to_carbon(self, test_db, migration, capsys):
        from models import Organization, User
        from project_models import Project, ProjectWizardDraft

        user = User(
            id=_uid(),
            username=f"mig180-{_uid()[:8]}",
            email=f"mig180-{_uid()[:8]}@example.com",
            name="Mig 180",
            is_superadmin=False,
            is_active=True,
            email_verified=True,
            created_at=datetime.now(timezone.utc),
        )
        test_db.add(user)
        test_db.flush()
        org = Organization(
            id=_uid(),
            name="Org",
            display_name="Org",
            slug=f"org-{_uid()[:8]}",
            settings={"handwriting_ocr_model": "gemini-4-argon", "note": "gemini-4-argon"},
        )
        project = Project(
            id=_uid(),
            title="gemini-4-argon",
            created_by=user.id,
            llm_model_ids=["gemini-4-argon", "gemini-4-carbon"],
            handwriting_ocr_model="gemini-4-argon",
            generation_config={
                "selected_configuration": {
                    "models": ["gemini-4-argon"],
                    "model_configs": {"gemini-4-argon": {"max_tokens": 4000}},
                },
                "prompt_structures": {"s": {"name": "gemini-4-argon"}},
            },
            evaluation_config={
                "evaluation_configs": [
                    {
                        "id": "j",
                        "metric": "llm_judge_classic",
                        "display_name": "Judge (gemini-4-argon)",
                        "metric_parameters": {"judge_model": "gemini-4-argon"},
                    }
                ]
            },
        )
        test_db.add_all([org, project])
        test_db.flush()
        draft = ProjectWizardDraft(
            project_id=project.id,
            created_by=user.id,
            client_key=_uid()[:16],
            state={"selectedModelIds": ["gemini-4-argon"]},
        )
        test_db.add(draft)
        test_db.commit()

        with patch.object(migration.op, "get_bind", return_value=test_db.connection()):
            migration.upgrade()
            test_db.commit()
            test_db.expire_all()

            assert project.llm_model_ids == ["gemini-4-carbon"]
            assert project.handwriting_ocr_model == "gemini-4-carbon"
            selected = project.generation_config["selected_configuration"]
            assert selected["models"] == ["gemini-4-carbon"]
            assert selected["model_configs"] == {"gemini-4-carbon": {"max_tokens": 4000}}
            # A name that is not a model key stays.
            assert project.generation_config["prompt_structures"]["s"]["name"] == "gemini-4-argon"
            assert project.title == "gemini-4-argon"
            judge = project.evaluation_config["evaluation_configs"][0]
            assert judge["metric_parameters"]["judge_model"] == "gemini-4-carbon"
            assert judge["display_name"] == "Judge (gemini-4-carbon)"
            assert org.settings["handwriting_ocr_model"] == "gemini-4-carbon"
            assert org.settings["note"] == "gemini-4-argon"
            assert draft.state["selectedModelIds"] == ["gemini-4-carbon"]
            assert "180: rewrote gemini-4-argon references" in capsys.readouterr().out

            # Idempotent: a second run changes nothing.
            before = (project.generation_config, project.evaluation_config, org.settings)
            migration.upgrade()
            test_db.commit()
            test_db.expire_all()
            assert (project.generation_config, project.evaluation_config, org.settings) == before
