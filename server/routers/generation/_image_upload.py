"""生成路由的图片上传读取。"""

from fastapi import UploadFile

from server.services.currency.upload_finalize import UploadTooLargeError


async def read_image_upload(file: UploadFile, max_bytes: int) -> bytes:
    """以实际读取字节数复核大小，即使上传没有声明长度也受限。"""
    content = await file.read(max_bytes + 1)
    if len(content) > max_bytes:
        raise UploadTooLargeError(max_bytes)
    return content
