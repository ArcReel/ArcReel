"""生成路由的图片上传读取。"""

from fastapi import UploadFile

from server.services.currency.upload_finalize import UploadTooLargeError

_READ_CHUNK_SIZE = 64 * 1024


async def read_image_upload(file: UploadFile, max_bytes: int) -> bytes:
    """以实际读取字节数复核大小，已知超限先拒，未知长度按块读取并在超限时立即中止。"""
    if file.size is not None and file.size > max_bytes:
        raise UploadTooLargeError(max_bytes)
    chunks: list[bytes] = []
    total = 0
    while True:
        remaining = max_bytes + 1 - total
        chunk = await file.read(min(_READ_CHUNK_SIZE, remaining))
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            chunks.clear()
            raise UploadTooLargeError(max_bytes)
        chunks.append(chunk)
    if len(chunks) == 1:
        return chunks[0]
    return b"".join(chunks)
