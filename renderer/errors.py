"""The kinds of failure the renderer tells apart. Each one is handled differently, see README.md "Failures"."""


class SetupError(Exception):
    """Rocket League, BakkesMod or OBS is not running or not set up as the renderer needs. The match is not at fault."""


class ReplayFailed(Exception):
    """The replay did not render, possibly because of the replay itself. The match is tried again a few times."""


class ReplayRejected(Exception):
    """The replay can never be rendered. The match is not tried again."""
