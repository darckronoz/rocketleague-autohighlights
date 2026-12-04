import csv
import io

from pov import video_pov_csv

LOG = (
    "unix_seconds,car_x,car_on_ground,ball_x,camera_fov\n"
    "1700000000.0000,0.0000,1,0.0000,110.0000\n"
    "1700000000.0042,,,12.5000,110.0000\n"
    "1700000001.5000,-30.2500,0,,109.5000\n"
)
STOPPED_AT = 1700000001.25


def rows(timeline: str) -> list[list[str]]:
    return list(csv.reader(io.StringIO(timeline)))


def test_keeps_the_plugin_columns_after_the_time():
    header, *samples = rows(video_pov_csv(LOG, STOPPED_AT))

    assert header == ["seconds_to_end", "car_x", "car_on_ground", "ball_x", "camera_fov"]
    assert [sample[1:] for sample in samples] == [
        ["0.0000", "1", "0.0000", "110.0000"],
        ["", "", "12.5000", "110.0000"],
        ["-30.2500", "0", "", "109.5000"],
    ]


def test_counts_the_times_back_from_the_end_of_the_video():
    samples = rows(video_pov_csv(LOG, STOPPED_AT))[1:]

    assert [sample[0] for sample in samples] == ["-1.2500", "-1.2458", "0.2500"]
