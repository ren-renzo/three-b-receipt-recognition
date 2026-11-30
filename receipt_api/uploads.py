"""Bounded multipart streaming into private scratch and decoded-image validation."""
from hashlib import sha256
import json
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
import warnings

from anyio import fail_after, to_thread
from PIL import Image, UnidentifiedImageError
from python_multipart import MultipartParser
from python_multipart.exceptions import MultipartParseError
from python_multipart.multipart import parse_options_header
from starlette.requests import ClientDisconnect

from receipt_io import reject_constant
from supplier_code_extractor import load_supplier_profiles

from .config import FORMATS, ServiceError


def check_length(request, limit):
    length = request.headers.get("content-length")
    if length is not None:
        if not re.fullmatch(r"[0-9]{1,16}", length):
            raise ServiceError(400, "invalid_content_length")
        if int(length) > limit:
            raise ServiceError(413, "body_too_large")


def validate_image(path, settings):
    if "HEIF" in settings.formats:
        try:
            from pillow_heif import register_heif_opener
        except ImportError:
            pass
        else:
            register_heif_opener(thumbnails=False, decode_threads=1)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(path) as image:
                width, height = image.size
                image_format = image.format
                if image_format not in settings.formats:
                    raise ServiceError(415, "unsupported_image_format")
                if (max(width, height) > settings.max_dimension or width * height > settings.max_pixels):
                    raise ServiceError(413, "decoded_image_too_large")
                if getattr(image, "n_frames", 1) != 1:
                    raise ServiceError(415, "multi_frame_image_unsupported")
                image.verify()
            with Image.open(path) as image:
                image.load()
    except (Image.DecompressionBombError, Image.DecompressionBombWarning) as error:
        raise ServiceError(413, "decoded_image_too_large") from error
    except UnidentifiedImageError as error:
        with path.open("rb") as source:
            signature = source.read(16)
        if signature.startswith((b"\xff\xd8", b"\x89PNG")) or signature[4:8] == b"ftyp":
            raise ServiceError(422, "invalid_or_truncated_image") from error
        raise ServiceError(415, "unsupported_image_format") from error
    except (OSError, ValueError, SyntaxError, EOFError, RuntimeError) as error:
        raise ServiceError(422, "invalid_or_truncated_image") from error
    return {"width": width, "height": height, "format": image_format, "extension": FORMATS[image_format]}


class Parts:
    def __init__(self, output, limit):
        self.output, self.limit = output, limit
        self.sha = sha256()
        self.size = 0
        self.fields = {}
        self.seen = set()
        self.complete = False

    def on_part_begin(self):
        self.field = bytearray()
        self.value = bytearray()
        self.headers = {}
        self.header_size = 0
        self.name = None
        self.data = bytearray()

    def header(self, target, content, start, end):
        self.header_size += end - start
        if self.header_size > 8192:
            raise ServiceError(413, "multipart_headers_too_large")
        target.extend(content[start:end])

    def on_header_field(self, content, start, end):
        self.header(self.field, content, start, end)

    def on_header_value(self, content, start, end):
        self.header(self.value, content, start, end)

    def on_header_end(self):
        key = bytes(self.field).lower()
        if key in self.headers or len(self.headers) >= 8:
            raise ServiceError(422, "invalid_multipart_headers")
        self.headers[key] = bytes(self.value)
        self.field.clear()
        self.value.clear()

    def on_headers_finished(self):
        disposition, params = parse_options_header(self.headers.get(b"content-disposition", b""))
        name = params.get(b"name")
        if (disposition != b"form-data" or name not in {b"file", b"options", b"expected_catalog_version"}
                or name in self.seen or ((b"filename" in params) != (name == b"file"))):
            raise ServiceError(422, "invalid_multipart_fields")
        self.seen.add(name)
        self.name = name

    def on_part_data(self, content, start, end):
        data = content[start:end]
        if self.name == b"file":
            self.size += len(data)
            if self.size > self.limit:
                raise ServiceError(413, "upload_too_large")
            self.sha.update(data)
            self.output.write(data)
        else:
            if len(self.data) + len(data) > 4096:
                raise ServiceError(413, "multipart_field_too_large")
            self.data.extend(data)

    def on_part_end(self):
        if self.name != b"file":
            self.fields[self.name.decode("ascii")] = bytes(self.data).decode("utf-8")

    def on_end(self):
        self.complete = True


def parse_options(fields, settings):
    overrides = json.loads(fields.get("options", "{}"), parse_constant=reject_constant)
    if not isinstance(overrides, dict) or not overrides.keys() <= settings.defaults.keys():
        raise ServiceError(422, "invalid_recognition_options")
    options = settings.defaults | overrides
    if any(type(options[key]) is not bool for key in ("deskew", "description_recovery", "financial_recovery")):
        raise ServiceError(422, "invalid_recognition_options")
    profile = options["supplier_profile"]
    if profile is not None and (not isinstance(profile, str) or profile not in load_supplier_profiles()):
        raise ServiceError(422, "unknown_supplier_profile")
    expected = fields.get("expected_catalog_version")
    if expected is not None and not re.fullmatch(r"[a-f0-9]{64}", expected):
        raise ServiceError(422, "invalid_catalog_version")
    return options, expected


async def receive_image(request, store):
    settings = store.settings
    limit = settings.max_upload + 32 * 1024
    check_length(request, limit)
    media, params = parse_options_header(request.headers.get("content-type", ""))
    boundary = params.get(b"boundary", b"")
    if media != b"multipart/form-data":
        raise ServiceError(415, "multipart_required")
    if not re.fullmatch(rb"[!-~]{1,70}", boundary):
        raise ServiceError(422, "invalid_multipart_boundary")
    path = None
    accepted = False
    try:
        with NamedTemporaryFile(prefix="upload-", dir=store.path("incoming"), delete=False) as output:
            path = Path(output.name)
            parts = Parts(output, settings.max_upload)
            callbacks = {name: getattr(parts, name) for name in dir(Parts) if name.startswith("on_")}
            parser = MultipartParser(boundary, callbacks)
            total = 0
            with fail_after(30):
                async for chunk in request.stream():
                    total += len(chunk)
                    if total > limit:
                        raise ServiceError(413, "body_too_large")
                    parser.write(chunk)
            parser.finalize()
            if not parts.complete or not parts.size:
                raise ServiceError(422, "incomplete_or_empty_upload")
            options, expected = parse_options(parts.fields, settings)
        info = await to_thread.run_sync(validate_image, path, settings)
        accepted = True
        return info | {"path": path, "size": parts.size, "sha256": parts.sha.hexdigest()}, options, expected
    except (MultipartParseError, UnicodeError, ValueError, ClientDisconnect, RecursionError) as error:
        raise ServiceError(422, "malformed_upload") from error
    except TimeoutError as error:
        raise ServiceError(408, "upload_timeout") from error
    finally:
        if path is not None and not accepted:
            path.unlink(missing_ok=True)
