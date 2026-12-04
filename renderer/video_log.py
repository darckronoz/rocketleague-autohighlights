"""Time the AutoHighlights plugin's logs on the video they were recorded with."""

import csv
import io
from collections.abc import Iterable, Sequence

# The first column of a log timed on the video.
SECONDS_TO_END = "seconds_to_end"


def read_log(log: str) -> tuple[list[str], list[list[str]]]:
    """The plugin's log as its header and its samples. Each sample starts with its unix time."""
    header, *samples = csv.reader(io.StringIO(log))
    return header, samples


def video_csv(names: Sequence[str], columns: Iterable[int], samples: Iterable[list[str]], stopped_at: float) -> str:
    """The samples as CSV: their time counted back from `stopped_at`, then their `columns`, which the header calls
    `names`.

    `stopped_at` is the unix time OBS was asked to stop recording: the video ends on that moment. Its start is not
    used, because OBS reports it late, by the encoder's delay.
    """
    columns = list(columns)
    timeline = io.StringIO()
    writer = csv.writer(timeline, lineterminator="\n")
    writer.writerow([SECONDS_TO_END, *names])
    for sample in samples:
        writer.writerow([f"{float(sample[0]) - stopped_at:.4f}", *(sample[column] for column in columns)])
    return timeline.getvalue()
