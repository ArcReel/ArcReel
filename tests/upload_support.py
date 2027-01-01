from io import BytesIO

from fastapi import UploadFile


class TrackingUploadFile(UploadFile):
    def __init__(self, filename: str, payload: bytes) -> None:
        self.bytes_read = 0
        super().__init__(file=BytesIO(payload), filename=filename)

    async def read(self, size: int = -1) -> bytes:
        chunk = await super().read(size)
        self.bytes_read += len(chunk)
        return chunk


def translate_upload(key: str, **kwargs: object) -> str:
    if kwargs:
        parts = ",".join(f"{k}={v}" for k, v in sorted(kwargs.items()))
        return f"{key}:{parts}"
    return key
