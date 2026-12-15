import pytest


@pytest.fixture
def make_source_problem(db):
    from trainer.models import SourceProblem

    counter = {"n": 0}

    def _create(**overrides):
        counter["n"] += 1
        idx = counter["n"]
        defaults = {
            "external_id": f"cf:1900{idx}",
            "platform": SourceProblem.Platform.CODEFORCES,
            "title": f"Sample Problem {idx}",
            "url": f"https://codeforces.com/problemset/problem/1900/{idx}",
            "statement": f"There are N cakes and {idx} guests at a party. Find the minimum cost.",
            "constraints_text": "1 <= N <= 2e5, Time limit: 2s",
            "sample_tests": [
                {"input": "3\n2 5 1", "output": "6"},
                {"input": "2\n4 4", "output": "4"},
            ],
            "sample_note": "In Sample 1, picking items 1 and 3 minimizes cost while covering the guests.",
            "reference_solution": "Sort cakes by size and use greedy matching in O(N log N).",
            "raw_difficulty": 1400,
            "normalized_difficulty": 1400,
            "topics": ["dp", "greedy"],
            "is_eligible": True,
        }
        defaults.update(overrides)
        return SourceProblem.objects.create(**defaults)

    return _create
