"""Optional operator export of one verified artifact to an S3-compatible bucket."""

import hashlib
import os
from urllib.parse import urlsplit
from uuid import UUID

from .db import files
from .store import row
from .tools import ToolError


class S3Archive:
    def __init__(self, client, bucket: str):
        self.client = client
        self.bucket = bucket

    @classmethod
    def from_env(cls):
        import boto3
        from botocore.config import Config

        bucket = os.getenv("RELAY_ARCHIVE_BUCKET")
        endpoint = os.getenv("RELAY_ARCHIVE_ENDPOINT") or None
        if not bucket or (
            endpoint
            and (
                urlsplit(endpoint).scheme != "https"
                or not urlsplit(endpoint).hostname
                or urlsplit(endpoint).username is not None
            )
        ):
            raise ToolError("A bucket and a trusted HTTPS endpoint are required")
        return cls(
            boto3.client(
                "s3",
                endpoint_url=endpoint,
                config=Config(connect_timeout=5, read_timeout=15, retries={"total_max_attempts": 1}),
            ),
            bucket,
        )

    def export(self, engine, owner: str, identifier: str):
        with engine.connect() as conn:
            artifact = row(conn, files, owner, identifier)
        if not artifact:
            raise ToolError("No validated artifact in this workspace")
        data = bytes(artifact.payload)
        if hashlib.sha256(data).hexdigest() != artifact.sha256:
            raise ToolError("File integrity check failed")
        key = f"relay/{UUID(owner)}/{UUID(identifier)}/v{artifact.version}"
        args = dict(Bucket=self.bucket, Key=key)
        self.client.put_object(
            **args,
            Body=data,
            IfNoneMatch="*",
            ServerSideEncryption="AES256",
            Metadata={"sha256": artifact.sha256},
        )
        result = self.client.get_object(**args)
        stream = result["Body"]
        try:
            payload = stream.read(len(data) + 1)
        finally:
            stream.close()
        if data != payload:
            raise ToolError("Archive verification failed")
        return key
