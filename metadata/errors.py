"""The failure that is the video's own fault. See README.md "Failures"."""


class MetadataFailed(Exception):
    """The video cannot get a thumbnail or a title, and is not tried again. The message says why."""
