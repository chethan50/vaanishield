"""Clearly labelled local fixtures; never government-card replicas."""

import io
import json

from PIL import Image, PngImagePlugin

from services import account_application_service as applications
from services.kyc_document_validation import synthetic_pdf, synthetic_payload


def document_bytes(principal, reference, category, media_type="application/pdf", *, overrides=None):
    fields = applications.get_application(principal, reference)["fields"]
    if media_type == "application/pdf":
        return synthetic_pdf(category, fields, overrides=overrides)
    data = synthetic_payload(category, fields)
    data.update(overrides or {})
    payload = json.dumps(data, ensure_ascii=True)
    output = io.BytesIO()
    image = Image.new("RGB", (160, 60), "white")
    if media_type == "image/png":
        metadata = PngImagePlugin.PngInfo()
        metadata.add_text("vaanishield_kyc_v1", payload)
        image.save(output, format="PNG", pnginfo=metadata)
    else:
        metadata = Image.Exif()
        metadata[0x9286] = b"ASCII\x00\x00\x00" + payload.encode("ascii")
        image.save(output, format="JPEG", exif=metadata)
    return output.getvalue()
