import re
import subprocess
import sys

import pytest

from autohighlights_common.highlights import (
    FrameTimeStatus,
    GoalCapture,
    GoalScore,
    ReplayEvent,
    ScorerMatch,
    ShortLayout,
    ShortPick,
    ShortPlay,
    ShotSurface,
    SkipReason,
    short_key,
)

GOAL = ReplayEvent(1, 300, "tom", "blue", ScorerMatch.NOT_FOUND, None, False, FrameTimeStatus.OK, -40.0)
PLAY = ShortPlay(1, 10.0, 22.0, 25.0)


def test_a_goal_capture_with_a_problem_has_no_goals():
    with pytest.raises(ValueError, match="A goal capture with a problem has no goals"):
        GoalCapture("a" * 32, 1, (GOAL,), "The frames log has no samples.")


@pytest.mark.parametrize("values", [(float("nan"), 0, 1), (float("inf"), 0, 1), (17.0, -1, 1), (17.0, 0, 0)])
def test_a_goal_s_score_is_never_one_the_db_would_refuse(values):
    with pytest.raises(ValueError, match="Not a goal's score"):
        GoalScore(ShotSurface.AIR, *values)


@pytest.mark.parametrize("pick", [
    {},
    {"plays": (PLAY,)},
    {"layout": ShortLayout.BLURRED_BACKGROUND},
    {"plays": (PLAY,), "layout": ShortLayout.BLURRED_BACKGROUND, "skip_reason": SkipReason.UNDER_MIN_LENGTH},
    {"layout": ShortLayout.BLURRED_BACKGROUND, "skip_reason": SkipReason.NO_ELIGIBLE_GOALS},
])
def test_a_pick_has_plays_and_a_layout_or_only_the_reason_it_gives_no_short(pick):
    with pytest.raises(ValueError, match="A pick has plays and a layout, or only the reason it gives no short"):
        ShortPick(**pick)


def test_a_short_s_key_names_its_video_and_match_and_differs_each_time():
    keys = {short_key(42, 7) for _ in range(20)}

    assert len(keys) == 20
    assert all(re.fullmatch(r"v42-m7-[0-9a-f]{8}", key) for key in keys)


def test_the_repositories_need_no_pydantic_which_the_cleaner_and_the_downloader_lack():
    code = ("import sys; sys.modules['pydantic'] = None; "
            "import autohighlights_common.repository, autohighlights_common.highlights")

    subprocess.run([sys.executable, "-c", code], check=True)
