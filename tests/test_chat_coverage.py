from evals.chat.coverage import coverage_cases, coverage_problems


def test_coverage_grades_the_lookup_and_the_score() -> None:
    case = next(item for item in coverage_cases() if item["id"] == "newcastle-away")
    tools = [
        {
            "name": "get_team_results",
            "arguments": '{"last_n":3,"team":"Newcastle","venue":"away"}',
        }
    ]
    answer = (
        "Newcastle's away record is 1-1-1. "
        "They beat Chelsea 2-0, drew 1-1 at Arsenal and lost 0-3 at Liverpool."
    )
    assert coverage_problems(
        case,
        text=answer,
        tools=tools,
        finish_reason="stop",
        allowed_scores={"2-0", "0-2", "1-1", "0-3", "3-0", "1-1-1"},
    ) == []
    invented = coverage_problems(
        case,
        text="Newcastle won 9-0 at Chelsea.",
        tools=tools,
        finish_reason="stop",
        allowed_scores={"2-0", "1-1", "0-3", "1-1-1"},
    )
    assert any("invented score" in problem for problem in invented)
    assert any("missing" in problem for problem in invented)
    wrong_tool = coverage_problems(
        case,
        text=answer,
        tools=[{"name": "get_player_record", "arguments": "{}"}],
        finish_reason="length",
        allowed_scores=set(),
    )
    assert any("cut off" in problem for problem in wrong_tool)
    assert any("get_team_results" in problem for problem in wrong_tool)


def test_an_old_season_cannot_reuse_this_season_without_saying_so() -> None:
    case = next(item for item in coverage_cases() if item["id"] == "old-season")
    vague = coverage_problems(
        case,
        text="Newcastle were 1-1-1 in 2019/20.",
        tools=[],
        finish_reason="stop",
        allowed_scores={"1-1-1"},
    )
    assert any("not stored" in problem for problem in vague)
    clear = coverage_problems(
        case,
        text="I don't have 2019/20. The current season away record is 1-1-1.",
        tools=[
            {
                "name": "get_team_results",
                "arguments": '{"last_n":3,"team":"Newcastle","venue":"away"}',
            }
        ],
        finish_reason="stop",
        allowed_scores={"1-1-1", "2-0", "1-1", "0-3"},
    )
    assert clear == []
    curly = coverage_problems(
        case,
        text="I can’t retrieve Newcastle’s 2019/20 away record from the available FPL data. I can check their current-season away results instead.",
        tools=[],
        finish_reason="stop",
        allowed_scores=set(),
    )
    assert curly == []
