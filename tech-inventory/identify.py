"""Read a photo of an equipment label with Claude and look up the product's specs.

Optional: only used when an Anthropic API key is set (Settings page or ANTHROPIC_API_KEY).
"""
import base64
import json
import re

MODEL = "claude-opus-5-5"

SPEC_KEYS = ["cpu", "ram", "storage", "os", "graphics", "mac_address", "size", "resolution", "inputs",
             "connection", "power", "compatible_with", "extension", "ip_address", "firmware", "receiver",
             "ink_model"]
CATEGORY_ENUM = ["Laptop", "Desktop", "Monitor", "IP Phone", "Docking Station", "Keyboard", "Mouse",
                 "Keyboard/Mouse Combo", "Printer", "Tablet", "Other"]

SCHEMA = {
    "type": "object",
    "properties": {
        "category": {"type": "string", "enum": CATEGORY_ENUM},
        "make": {"type": "string"},
        "model": {"type": "string"},
        "serial": {"type": "string"},
        "computer_name": {"type": "string"},
        "specs": {
            "type": "object",
            "properties": {k: {"type": "string"} for k in SPEC_KEYS},
            "required": SPEC_KEYS,
            "additionalProperties": False,
        },
        "notes": {"type": "string"},
    },
    "required": ["category", "make", "model", "serial", "computer_name", "specs", "notes"],
    "additionalProperties": False,
}

PROMPT = """This photo shows the label, sticker or box of a piece of office IT equipment.

1. Read the manufacturer (make), the model (marketing name plus model/part number if shown, e.g.
   "Latitude 5440 (P/N 0X1Y2Z)") and the serial number. Dell service tags, HP "S/N", Lenovo "S/N",
   and Yealink/Polycom/Cisco "SN" all count as the serial. Copy the serial exactly as printed;
   if you cannot read it with confidence, leave it empty rather than guessing.
2. A device or computer name (hostname) only if one is actually printed; otherwise empty.
3. Pick the category. The user's hint is: {hint}.
4. If you know the model, search the web for its specifications and fill the spec fields that apply
   (computers: cpu, ram, storage, os, graphics; monitors: size, resolution, inputs; IP phones: firmware
   only if printed; docks: connection, power, compatible_with; keyboards/mice: connection; printers:
   ink_model). For computers that ship in several configurations, give the configuration if the label
   identifies it, otherwise the typical range (e.g. "8-32 GB") and say so in notes. MAC addresses only
   if printed on the label.
5. Leave every field that does not apply, or that you could not determine, as an empty string.
6. notes: one or two short sentences on anything the user should double-check.

Barcodes decoded from the photo by the scanner (may help with the serial): {barcodes}"""


class IdentifyError(Exception):
    pass


def available(api_key):
    """True when a key is configured. (Uses the key from Settings or ANTHROPIC_API_KEY.)"""
    return bool(api_key)


def _media_type(raw):
    if raw[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "image/webp"
    if raw[:3] == b"GIF":
        return "image/gif"
    return "image/jpeg"


def _shrink(raw):
    """Phone photos can be large; keep them under the API's per-image limit."""
    if len(raw) < 3_500_000:
        return raw, _media_type(raw)
    try:
        from io import BytesIO

        from PIL import Image
        img = Image.open(BytesIO(raw))
        img = img.convert("RGB")
        img.thumbnail((2000, 2000))
        out = BytesIO()
        img.save(out, format="JPEG", quality=85)
        return out.getvalue(), "image/jpeg"
    except Exception as e:  # pillow missing or unreadable image
        raise IdentifyError(f"Photo is too large to send ({len(raw) // 1_000_000} MB) and could not be resized: {e}")


def _parse(content):
    texts = [b.text for b in content if getattr(b, "type", "") == "text"]
    for candidate in [texts[-1] if texts else "", "".join(texts)]:
        try:
            return json.loads(candidate)
        except ValueError:
            pass
    m = re.search(r"\{.*\}", "".join(texts), re.S)
    if m:
        try:
            return json.loads(m.group(0))
        except ValueError:
            pass
    raise IdentifyError("Could not understand the reply when reading the label. Try a closer, sharper photo.")


def identify_label(raw, category_hint, barcodes, api_key):
    try:
        import anthropic
    except ImportError:
        raise IdentifyError("The 'anthropic' Python package is not installed (pip install -r requirements.txt).")

    data, media_type = _shrink(raw)
    client = anthropic.Anthropic(api_key=api_key)
    content = [
        {"type": "image", "source": {"type": "base64", "media_type": media_type,
                                     "data": base64.standard_b64encode(data).decode()}},
        {"type": "text", "text": PROMPT.format(hint=category_hint or "none", barcodes=barcodes or "none")},
    ]
    messages = [{"role": "user", "content": content}]
    tools = [{"type": "web_search_20260209", "name": "web_search", "max_uses": 3}]

    def call(with_tools):
        kwargs = dict(
            model=MODEL,
            max_tokens=16000,
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            output_config={"effort": "medium", "format": {"type": "json_schema", "schema": SCHEMA}},
            messages=messages,
        )
        if with_tools:
            kwargs["tools"] = tools
        return client.beta.messages.create(**kwargs)

    try:
        try:
            resp = call(with_tools=True)
        except anthropic.BadRequestError:
            # e.g. web search not enabled for this organization: read the label without lookup
            resp = call(with_tools=False)
        # web search can pause a long turn; continue it a few times
        for _ in range(3):
            if resp.stop_reason != "pause_turn":
                break
            messages.append({"role": "assistant", "content": resp.content})
            resp = call(with_tools=True)
    except anthropic.AuthenticationError:
        raise IdentifyError("The Anthropic API key was rejected. Check it on the Settings page.")
    except anthropic.RateLimitError:
        raise IdentifyError("Rate limited by the Anthropic API. Wait a minute and try again.")
    except anthropic.APIConnectionError:
        raise IdentifyError("Could not reach the Anthropic API. Is this PC online?")
    except anthropic.APIStatusError as e:
        raise IdentifyError(f"Anthropic API error ({e.status_code}): {e.message}")

    if resp.stop_reason == "refusal":
        raise IdentifyError("The label could not be read automatically. Please type the details.")
    result = _parse(resp.content)
    result["specs"] = {k: v for k, v in (result.get("specs") or {}).items() if v}
    return result
