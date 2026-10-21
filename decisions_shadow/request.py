"""Dựng request đúng hình dạng đã ghi trong tài liệu /v1/decisions (kế hoạch mục 3.2): model, input, questions."""

import base64
import hashlib

import cv2


def encode_png(image_bgr, upscale=1):
    """PNG không mất dữ liệu; upscale > 1 phóng to bằng INTER_CUBIC (chỉ dùng khi file duyệt cho phép biến thể đó)."""
    if upscale > 1:
        h, w = image_bgr.shape[:2]
        image_bgr = cv2.resize(image_bgr, (w * upscale, h * upscale), interpolation=cv2.INTER_CUBIC)
    ok, data = cv2.imencode(".png", image_bgr)
    if not ok:
        raise ValueError("Không mã hóa được crop thành PNG.")
    return data.tobytes()


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def data_url(png):
    return "data:image/png;base64," + base64.b64encode(png).decode("ascii")


def build_request(png, schema, config):
    """Request gửi lên API. Không bao giờ có prompt_cache_key; các trường tùy chọn chỉ có khi cấu hình bật."""
    image = {"type": "input_image", "image_url": data_url(png)}
    detail = config["crop"]["detail"]
    if detail is not None:
        image["detail"] = detail
    request = {
        "model": config["model"],
        "input": [{"role": "user", "content": [{"type": "input_text", "text": schema.intro_text}, image]}],
        "questions": [dict(q) for q in schema.questions],
    }
    if config["prompt_cache_options"] is not None:
        request["prompt_cache_options"] = dict(config["prompt_cache_options"])
    if config["safety_identifier"] is not None:
        request["safety_identifier"] = config["safety_identifier"]
    return request


def redacted(request):
    """Bản request để ghi log: thay ảnh base64 bằng độ dài của nó."""
    copy = dict(request)
    content = []
    for part in request["input"][0]["content"]:
        part = dict(part)
        if part.get("type") == "input_image":
            part["image_url"] = f"<data url, {len(part['image_url'])} ký tự>"
        content.append(part)
    copy["input"] = [{"role": "user", "content": content}]
    return copy
