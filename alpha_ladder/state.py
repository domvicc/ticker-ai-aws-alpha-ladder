"""Where the files that must outlive a run are kept: the order record, the forward log and the library of past signals.

They are in S3, so that a container and a computer share one record of which shares belong to this project.
"""

import os
from pathlib import Path

DEFAULT = "s3://ticker-ai-alpha-raw/_models/alpha-ladder"
CHANGED = ("PreconditionFailed", "ConditionalRequestConflict")


class Conflict(RuntimeError):
    """Another run saved the file after this one read it."""


def connect(place, profile=None, region=None):
    """`place` is s3://bucket/folder, or a folder on this computer."""
    return S3Folder(place, profile, region) if place.startswith("s3://") else Folder(place)


class Folder:
    def __init__(self, path):
        self.path = Path(path)

    def __str__(self):
        return str(self.path)

    def read(self, name):
        """The content as bytes, or None if there is no such file."""
        path = self.path / name
        return path.read_bytes() if path.is_file() else None

    def write(self, name, content):
        """Replace a file in one step, so that a crash cannot leave half of it."""
        self.path.mkdir(parents=True, exist_ok=True)
        draft = self.path / f"{name}.tmp"
        draft.write_bytes(content)
        os.replace(draft, self.path / name)


class S3Folder:
    """Replaces a file only if it is still the one this run read. So of two runs at once, one stops before it can order."""

    def __init__(self, place, profile=None, region=None, client=None):
        self.place = place.rstrip("/")
        self.bucket, _, self.folder = self.place.removeprefix("s3://").partition("/")
        if client is None:
            import boto3

            client = boto3.Session(profile_name=profile or None, region_name=region).client("s3")
        self.client, self.versions = client, {}

    def __str__(self):
        return self.place

    def _key(self, name):
        return f"{self.folder}/{name}" if self.folder else name

    def read(self, name):
        try:
            reply = self.client.get_object(Bucket=self.bucket, Key=self._key(name))
        except self.client.exceptions.NoSuchKey:
            self.versions[name] = None
            return None
        content = reply["Body"].read()
        self.versions[name] = reply["ETag"]
        return content

    def write(self, name, content):
        from botocore.exceptions import ClientError

        if name not in self.versions:
            raise RuntimeError(f"{name} must be read before it is replaced")
        version = self.versions[name]
        condition = {"IfMatch": version} if version else {"IfNoneMatch": "*"}
        try:
            reply = self.client.put_object(Bucket=self.bucket, Key=self._key(name), Body=content, **condition)
        except ClientError as error:
            if error.response["Error"]["Code"] in CHANGED:
                raise Conflict(f"{name} in {self} was changed by another run. Run this again when that one has finished.") from None
            raise
        self.versions[name] = reply["ETag"]
