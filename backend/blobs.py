"""Private object storage for quotation PDFs, extracted text and reports."""

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import quote


class BlobMissing(Exception):
    pass


class LocalBlobStore:
    def __init__(self, root: str | Path):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, key: str) -> Path:
        candidate = (self.root / key).resolve()
        if self.root not in candidate.parents and candidate != self.root:
            raise ValueError("invalid storage key")
        return candidate

    def put_bytes(self, key: str, data: bytes, content_type: str = "application/octet-stream") -> None:
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def get_bytes(self, key: str) -> bytes:
        path = self._path(key)
        if not path.is_file():
            raise BlobMissing(key)
        return path.read_bytes()

    def presigned_put(self, key: str, content_type: str = "application/pdf", expires: int = 300) -> dict:
        return {
            "url": "/api/local-uploads/" + quote(key, safe="/"),
            "method": "PUT",
            "headers": {"Content-Type": content_type},
            "expiresIn": expires,
        }

    def presigned_get(self, key: str, filename: str, expires: int = 300) -> str:
        return "/api/files/" + quote(key, safe="/") + "?download=" + quote(filename)


class S3BlobStore:
    def __init__(self, bucket: str, region: str | None = None, client=None):
        import boto3

        kwargs = {"region_name": region} if region else {}
        self.bucket = bucket
        self.client = client or boto3.client("s3", **kwargs)

    def put_bytes(self, key: str, data: bytes, content_type: str = "application/octet-stream") -> None:
        self.client.put_object(Bucket=self.bucket, Key=key, Body=data, ContentType=content_type)

    def get_bytes(self, key: str) -> bytes:
        from botocore.exceptions import ClientError

        try:
            response = self.client.get_object(Bucket=self.bucket, Key=key)
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "")
            if code in ("NoSuchKey", "404", "NotFound"):
                raise BlobMissing(key) from exc
            raise
        return response["Body"].read()

    def presigned_put(self, key: str, content_type: str = "application/pdf", expires: int = 300) -> dict:
        url = self.client.generate_presigned_url(
            "put_object",
            Params={"Bucket": self.bucket, "Key": key, "ContentType": content_type},
            ExpiresIn=expires,
            HttpMethod="PUT",
        )
        return {"url": url, "method": "PUT", "headers": {"Content-Type": content_type}, "expiresIn": expires}

    def presigned_get(self, key: str, filename: str, expires: int = 300) -> str:
        safe = re.sub(r"[^A-Za-z0-9._-]", "_", filename) or "biddesk-report.pdf"
        return self.client.generate_presigned_url(
            "get_object",
            Params={
                "Bucket": self.bucket,
                "Key": key,
                "ResponseContentDisposition": f'attachment; filename="{safe}"',
            },
            ExpiresIn=expires,
            HttpMethod="GET",
        )
