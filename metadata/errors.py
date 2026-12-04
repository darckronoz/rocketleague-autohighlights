"""The failure that is the match's own fault. See README.md "Failures"."""


class MetadataFailed(Exception):
    """The match cannot get a thumbnail or a title, and is not tried again. The message says why."""
