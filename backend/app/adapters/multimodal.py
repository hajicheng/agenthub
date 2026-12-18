from __future__ import annotations

import base64
from pathlib import Path

from app.adapters.types import AdapterAttachment
from app.services.attachment_service import get_attachment, get_attachment_absolute_path

VISION_SAFE_MIMES = frozenset({"image/png", "image/jpeg", "image/gif", "image/webp"})
MAX_IMAGES_PER_TURN = 5
MAX_IMAGE_BYTES_FOR_LLM = 5 * 1024 * 1024


def load_attachments(conversation_id: str, ids: list[str]) -> list[AdapterAttachment]:
    result = []
    for key in dict.fromkeys(ids):
        row = get_attachment(key)
        if not row or row["conversationId"] != conversation_id:
            continue
        path = get_attachment_absolute_path(key)
        if path:
            result.append(AdapterAttachment(key, row["fileName"], row["mimeType"], row["kind"], path))
    return result


def encode_image(item: AdapterAttachment) -> str | None:
    if item.kind != "image" or item.mime_type not in VISION_SAFE_MIMES or item.file_name.lower().endswith(".svg"):
        return None
    path = get_attachment_absolute_path(item.id)
    if not path or path != item.abs_path:
        return None
    try:
        with Path(path).open("rb") as stream:
            data = stream.read(MAX_IMAGE_BYTES_FOR_LLM + 1)
    except OSError:
        return None
    if not data or len(data) > MAX_IMAGE_BYTES_FOR_LLM:
        return None
    return base64.b64encode(data).decode("ascii")


def prepare_images(prompt: str, attachments: list[AdapterAttachment], supports_vision: bool) -> tuple[str, list[tuple[AdapterAttachment, str]]]:
    images: list[tuple[AdapterAttachment, str]] = []
    if any(a.kind == "image" for a in attachments) and not prompt.strip():
        prompt = "请查看我上传的图片。"
    for item in attachments:
        if supports_vision and len(images) < MAX_IMAGES_PER_TURN and (data := encode_image(item)):
            images.append((item, data))
        elif item.kind == "image":
            prompt += f"\n[附件 {item.file_name} (attachmentId={item.id}) 未直传，请使用 read_attachment 或开启识图。]"
        elif item.id not in prompt:
            prompt += f"\n[文件 {item.file_name} (attachmentId={item.id}) 请使用 read_attachment 读取。]"
    return prompt, images


def build_openai_user_content(prompt: str, images: list[AdapterAttachment], *, supports_vision: bool) -> str | list[dict]:
    text, encoded = prepare_images(prompt, images, supports_vision)
    if not encoded:
        return text
    return [{"type": "text", "text": text}, *[
        {"type": "image_url", "image_url": {"url": f"data:{item.mime_type};base64,{data}"}}
        for item, data in encoded
    ]]
