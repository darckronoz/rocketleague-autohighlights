"""Turn the AutoHighlights plugin's POV log into the POV timeline the metadata job picks the thumbnail's moment from."""

from video_log import read_log, video_csv

# The timeline is saved next to the render as <ballchasing_id><POV_SUFFIX>.
POV_SUFFIX = ".pov.csv"


def video_pov_csv(log: str, stopped_at: float) -> str:
    """The plugin's POV log timed on the video: the followed car, the ball and the camera on every frame the game drew,
    with the plugin's columns.

    The log is in unix time. Its times are written counted back from `stopped_at`, the unix time OBS was asked to stop
    recording: the video ends on that moment.
    """
    header, samples = read_log(log)
    return video_csv(header[1:], range(1, len(header)), samples, stopped_at)
