import pytest


@pytest.fixture(autouse=True)
def _disable_secure_cookies_in_tests(settings):
    settings.SESSION_COOKIE_SECURE = False
    settings.CSRF_COOKIE_SECURE = False


@pytest.fixture
def make_user(db):
    from django.contrib.auth import get_user_model

    User = get_user_model()
    counter = {"n": 0}

    def _create(**overrides):
        counter["n"] += 1
        idx = counter["n"]
        password = overrides.pop("password", "StrongPass!2026")
        username = overrides.pop("username", f"user_{idx}")
        is_superuser = overrides.pop("is_superuser", False)
        if is_superuser:
            user = User.objects.create_superuser(
                username=username,
                email=overrides.pop("email", f"{username}@example.com"),
                password=password,
                **overrides,
            )
            return user
        return User.objects.create_user(
            username=username,
            email=overrides.pop("email", f"{username}@example.com"),
            password=password,
            **overrides,
        )

    return _create


@pytest.fixture
def trainee_user(make_user):
    return make_user(username="trainee_public", is_approved_by_club=False)


@pytest.fixture
def approved_trainee_user(make_user):
    return make_user(username="trainee_club", is_approved_by_club=True)


@pytest.fixture
def club_admin_user(make_user):
    return make_user(username="club_lead", is_staff=True, is_approved_by_club=True)


@pytest.fixture
def superadmin_user(make_user):
    return make_user(username="owner_super", is_superuser=True)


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
