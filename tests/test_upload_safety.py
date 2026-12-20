from io import BytesIO

import pytest
from PIL import Image
from werkzeug.datastructures import FileStorage

from utils import uploads


def image(kind):
    stream = BytesIO()
    Image.new("RGB", (8, 8)).save(stream, format=kind)
    stream.seek(0)
    return FileStorage(stream, filename="example.png")


def test_renamed_unsupported_format():
    assert uploads.validate_image_upload(image("GIF"))


@pytest.mark.parametrize("kind", ["JPEG", "PNG", "WEBP"])
def test_approved_image_decodes(kind, tmp_path, monkeypatch):
    monkeypatch.setattr(uploads, "ASSET_IMAGE_DIR", str(tmp_path))
    path, error = uploads.save_asset_image(image(kind), "DEMO")
    assert path and not error
    with Image.open(tmp_path / path.split("/")[-1]) as result:
        assert result.format == "PNG"


def test_failed_encoder_does_not_publish_original(tmp_path, monkeypatch):
    monkeypatch.setattr(uploads, "ASSET_IMAGE_DIR", str(tmp_path))
    file = image("PNG")

    def fail(*args, **kwargs):
        raise OSError("storage unavailable")

    monkeypatch.setattr(Image.Image, "save", fail)
    path, error = uploads.save_asset_image(file, "DEMO")
    assert not path and error
    assert not list(tmp_path.iterdir())
