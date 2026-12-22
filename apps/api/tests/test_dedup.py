"""Tests for entity deduplication module."""

import math

import pytest

from sibyl_core.retrieval.dedup import (
    DedupConfig,
    cosine_similarity,
    jaccard_similarity,
)


class TestCosineSimilarity:
    """Tests for cosine similarity calculation."""

    def test_identical_vectors(self) -> None:
        """Identical vectors have similarity 1.0."""
        vec = [1.0, 2.0, 3.0]
        assert cosine_similarity(vec, vec) == pytest.approx(1.0)

    def test_orthogonal_vectors(self) -> None:
        """Orthogonal vectors have similarity 0.0."""
        vec1 = [1.0, 0.0, 0.0]
        vec2 = [0.0, 1.0, 0.0]
        assert cosine_similarity(vec1, vec2) == pytest.approx(0.0)

    def test_opposite_vectors(self) -> None:
        """Opposite vectors have similarity -1.0."""
        vec1 = [1.0, 0.0, 0.0]
        vec2 = [-1.0, 0.0, 0.0]
        assert cosine_similarity(vec1, vec2) == pytest.approx(-1.0)

    def test_similar_vectors(self) -> None:
        """Similar vectors have high similarity."""
        vec1 = [1.0, 2.0, 3.0]
        vec2 = [1.1, 2.1, 3.1]  # Slightly different
        sim = cosine_similarity(vec1, vec2)
        assert sim > 0.99

    def test_different_lengths(self) -> None:
        """Different length vectors return 0.0."""
        vec1 = [1.0, 2.0]
        vec2 = [1.0, 2.0, 3.0]
        assert cosine_similarity(vec1, vec2) == 0.0

    def test_empty_vectors(self) -> None:
        """Empty vectors return 0.0."""
        assert cosine_similarity([], []) == 0.0

    def test_zero_vector(self) -> None:
        """Zero vector returns 0.0."""
        vec1 = [0.0, 0.0, 0.0]
        vec2 = [1.0, 2.0, 3.0]
        assert cosine_similarity(vec1, vec2) == 0.0

    def test_normalized_vectors(self) -> None:
        """Test with normalized vectors."""
        # Create unit vectors
        vec1 = [1.0 / math.sqrt(2), 1.0 / math.sqrt(2), 0.0]
        vec2 = [1.0 / math.sqrt(2), 0.0, 1.0 / math.sqrt(2)]
        # Dot product of these should be 0.5
        assert cosine_similarity(vec1, vec2) == pytest.approx(0.5)


class TestJaccardSimilarity:
    """Tests for Jaccard similarity calculation."""

    def test_identical_strings(self) -> None:
        """Identical strings have similarity 1.0."""
        assert jaccard_similarity("hello world", "hello world") == 1.0

    def test_completely_different(self) -> None:
        """Completely different strings have similarity 0.0."""
        assert jaccard_similarity("hello world", "foo bar") == 0.0

    def test_partial_overlap(self) -> None:
        """Partial overlap gives expected similarity."""
        # "hello" overlaps, "world" and "there" differ
        # Jaccard = 1 / 3 = 0.333...
        sim = jaccard_similarity("hello world", "hello there")
        assert sim == pytest.approx(1.0 / 3.0)

    def test_case_insensitive(self) -> None:
        """Comparison is case-insensitive."""
        assert jaccard_similarity("Hello World", "hello world") == 1.0

    def test_empty_strings(self) -> None:
        """Empty strings have similarity 1.0."""
        assert jaccard_similarity("", "") == 1.0

    def test_one_empty(self) -> None:
        """One empty string has similarity 0.0."""
        assert jaccard_similarity("hello", "") == 0.0
        assert jaccard_similarity("", "world") == 0.0


class TestDedupConfig:
    """Tests for DedupConfig dataclass."""

    def test_default_values(self) -> None:
        """Test default configuration values."""
        config = DedupConfig()

        assert config.similarity_threshold == 0.95
        assert config.batch_size == 100
        assert config.same_type_only is True
        assert config.min_name_overlap == 0.3

    def test_custom_values(self) -> None:
        """Test custom configuration values."""
        config = DedupConfig(
            similarity_threshold=0.98,
            batch_size=50,
            same_type_only=False,
            min_name_overlap=0.0,
        )

        assert config.similarity_threshold == 0.98
        assert config.batch_size == 50
        assert config.same_type_only is False
        assert config.min_name_overlap == 0.0
