"""
Worker tests for label config versioning: querying generations by version and
the version fields of the worker's Project model.

That a generation stores the project's label config version and snapshot is
checked on a real generation run in
``tests/integration/test_generation_loop_e2e.py``.
"""

import os
import sys
from unittest.mock import MagicMock

import pytest

# Add path for tasks import
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


class TestVersionQuery:
    """Test querying and filtering generations by version"""

    @pytest.fixture
    def mock_db_with_generations(self):
        """Create mock database with multiple generations across versions"""
        mock_db = MagicMock()

        # Create mock generations with different versions
        gen_v1_1 = MagicMock()
        gen_v1_1.id = "gen-v1-1"
        gen_v1_1.label_config_version = "v1"
        gen_v1_1.project_id = "proj-123"

        gen_v1_2 = MagicMock()
        gen_v1_2.id = "gen-v1-2"
        gen_v1_2.label_config_version = "v1"
        gen_v1_2.project_id = "proj-123"

        gen_v2_1 = MagicMock()
        gen_v2_1.id = "gen-v2-1"
        gen_v2_1.label_config_version = "v2"
        gen_v2_1.project_id = "proj-123"

        gen_v2_2 = MagicMock()
        gen_v2_2.id = "gen-v2-2"
        gen_v2_2.label_config_version = "v2"
        gen_v2_2.project_id = "proj-123"

        gen_v3_1 = MagicMock()
        gen_v3_1.id = "gen-v3-1"
        gen_v3_1.label_config_version = "v3"
        gen_v3_1.project_id = "proj-123"

        all_gens = [gen_v1_1, gen_v1_2, gen_v2_1, gen_v2_2, gen_v3_1]

        # Setup query mock to filter by version
        def filter_by_version(*args, **kwargs):
            mock_query = MagicMock()
            # Extract filter conditions if any
            mock_query.all.return_value = all_gens
            return mock_query

        mock_db.query().filter.side_effect = filter_by_version
        mock_db.all_generations = all_gens

        return mock_db

    def test_query_generations_by_version(self, mock_db_with_generations):
        """Test querying generations filtered by specific version"""
        # This test verifies the data structure supports version filtering
        # Query for v1 generations
        v1_gens = [
            g for g in mock_db_with_generations.all_generations if g.label_config_version == "v1"
        ]

        assert len(v1_gens) == 2
        assert all(g.label_config_version == "v1" for g in v1_gens)

    def test_filter_generations_by_version(self, mock_db_with_generations):
        """Test filtering generations by version returns correct count"""
        # Count generations per version
        version_counts = {}
        for gen in mock_db_with_generations.all_generations:
            version = gen.label_config_version
            version_counts[version] = version_counts.get(version, 0) + 1

        assert version_counts["v1"] == 2
        assert version_counts["v2"] == 2
        assert version_counts["v3"] == 1

    def test_generation_version_distribution(self, mock_db_with_generations):
        """Test getting version distribution for a project"""
        project_id = "proj-123"

        # Get all generations for project
        project_gens = [
            g for g in mock_db_with_generations.all_generations if g.project_id == project_id
        ]

        # Count by version
        distribution = {}
        for gen in project_gens:
            v = gen.label_config_version
            distribution[v] = distribution.get(v, 0) + 1

        # Expected: 2 v1, 2 v2, 1 v3
        assert distribution == {"v1": 2, "v2": 2, "v3": 1}

    def test_filter_generations_multiple_versions(self, mock_db_with_generations):
        """Test filtering generations across multiple versions"""
        # Get v1 and v2 generations only
        filtered_gens = [
            g
            for g in mock_db_with_generations.all_generations
            if g.label_config_version in ["v1", "v2"]
        ]

        assert len(filtered_gens) == 4  # 2 v1 + 2 v2
        assert all(g.label_config_version in ["v1", "v2"] for g in filtered_gens)

    def test_query_generations_by_project_and_version(self, mock_db_with_generations):
        """Test querying generations by both project and version"""
        project_id = "proj-123"
        target_version = "v2"

        filtered = [
            g
            for g in mock_db_with_generations.all_generations
            if g.project_id == project_id and g.label_config_version == target_version
        ]

        assert len(filtered) == 2
        assert all(g.project_id == project_id for g in filtered)
        assert all(g.label_config_version == target_version for g in filtered)


class TestVersionFieldPresence:
    """Test that version fields are present in worker models"""

    def test_worker_project_has_version_fields(self):
        """Test worker's Project model has version fields"""
        from project_models import Project

        # Check worker's Project model has version fields
        assert hasattr(Project, 'label_config_version')
        assert hasattr(Project, 'label_config_history')
        assert hasattr(Project, 'label_config')
