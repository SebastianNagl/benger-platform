"""``GET /api/judge-prompts/rubric-requirements`` (core 2.133): the rubric
judge's per-requirement prompts, served by the platform from the same file
the judge reads, for any signed-in user and for access keys with
``evaluations:read``."""

from rubric_judge_prompts import requirement_judge_prompts

PATH = "/api/judge-prompts/rubric-requirements"


def test_a_signed_in_user_gets_the_judge_prompts(client, auth_headers):
    response = client.get(PATH, headers=auth_headers["annotator"])
    assert response.status_code == 200
    body = response.json()
    assert body == requirement_judge_prompts()
    assert {"binary", "bullet"} <= set(body["units"])
    for unit in body["units"].values():
        assert unit["system_prompt"].strip()


def test_the_route_needs_a_login(client):
    assert client.get(PATH).status_code == 401


def test_access_keys_read_it_with_evaluations_read():
    from app.core.key_routes import resolve_rule

    rule = resolve_rule("platform", "GET", PATH)
    assert rule is not None
    assert rule.scopes == ("evaluations:read",)
    assert rule.neutral is True
