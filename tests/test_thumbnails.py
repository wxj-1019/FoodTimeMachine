"""Local fixed-variant thumbnail generation, authorization, and cache tests."""
import io
import os
from pathlib import Path

from PIL import Image

from backend import helpers
from tests.conftest import register_user


def _jpeg_bytes(size=(1200, 600), color=(180, 40, 30), orientation=None):
    image = Image.new('RGB', size, color)
    output = io.BytesIO()
    save_args = {'format': 'JPEG', 'quality': 95}
    if orientation is not None:
        exif = Image.Exif()
        exif[274] = orientation
        save_args['exif'] = exif
    image.save(output, **save_args)
    output.seek(0)
    return output


def _create_record(client, headers, filename):
    response = client.post('/api/records', json={
        'mode': 'food',
        'title': '缩略图测试',
        'images': [f'/uploads/{filename}'],
    }, headers=headers)
    assert response.status_code == 201, response.data
    return response.get_json()


def _write_legacy_image(client, headers, filename, size=(1000, 500), color=(180, 40, 30), orientation=None):
    path = Path(helpers.UPLOAD_FOLDER) / filename
    path.write_bytes(_jpeg_bytes(size=size, color=color, orientation=orientation).getvalue())
    _create_record(client, headers, filename)
    return path


def _cache_path(filename):
    return Path(helpers.UPLOAD_FOLDER) / '.thumbnails' / f'{filename}.webp'


def _assert_webp(response, expected_size):
    assert response.status_code == 200, response.data
    assert response.mimetype == 'image/webp'
    with Image.open(io.BytesIO(response.data)) as image:
        assert image.format == 'WEBP'
        assert image.size == expected_size


def _upload(client, headers, filename='new-upload.jpg', size=(1200, 600)):
    response = client.post('/api/upload', data={
        'file': (_jpeg_bytes(size=size), filename),
    }, content_type='multipart/form-data', headers=headers)
    assert response.status_code == 200, response.data
    return response.get_json()


def test_new_upload_supports_original_and_fixed_webp_thumbnail(client, auth_header):
    uploaded = _upload(client, auth_header)
    filename = uploaded['filename']
    original_path = Path(helpers.UPLOAD_FOLDER) / filename

    # 无 variant 与显式 full 都必须逐字节保持原图行为。
    for suffix in ('', '?variant=full'):
        response = client.get(f"{uploaded['url']}{suffix}", headers=auth_header)
        assert response.status_code == 200
        assert response.data == original_path.read_bytes()

    response = client.get(f"{uploaded['url']}?variant=thumb", headers=auth_header)
    _assert_webp(response, (640, 320))
    assert _cache_path(filename).is_file()
    # 固定变体不接受调用方指定的任意尺寸。
    sized = client.get(f"{uploaded['url']}?variant=thumb&size=32", headers=auth_header)
    _assert_webp(sized, (640, 320))


def test_legacy_image_cache_is_reused_and_refreshed_by_mtime(client, auth_header, monkeypatch):
    original = _write_legacy_image(client, auth_header, 'legacy-cache.jpg')
    cache = _cache_path(original.name)
    url = f'/uploads/{original.name}?variant=thumb'

    _assert_webp(client.get(url, headers=auth_header), (640, 320))
    assert cache.is_file()

    real_open = helpers.Image.open
    open_calls = []

    def tracked_open(*args, **kwargs):
        open_calls.append(args)
        return real_open(*args, **kwargs)

    monkeypatch.setattr(helpers.Image, 'open', tracked_open)
    cached_response = client.get(url, headers=auth_header)
    assert open_calls == []  # 新鲜缓存不再解码原图
    _assert_webp(cached_response, (640, 320))
    open_calls.clear()  # 忽略测试自身解析响应 WebP 的调用

    # 替换原图并显式推进 mtime，必须重建同名缓存而不是继续提供旧图。
    original.write_bytes(_jpeg_bytes(size=(500, 1000), color=(20, 40, 200)).getvalue())
    refreshed_mtime = max(original.stat().st_mtime_ns + 1_000_000,
                          cache.stat().st_mtime_ns + 1_000_000)
    os.utime(original, ns=(refreshed_mtime, refreshed_mtime))
    response = client.get(url, headers=auth_header)
    assert len(open_calls) == 1
    _assert_webp(response, (320, 640))


def test_thumbnail_applies_exif_orientation_and_never_upscales(client, auth_header):
    oriented = _write_legacy_image(
        client, auth_header, 'legacy-oriented.jpg', size=(1000, 500), orientation=6,
    )
    _assert_webp(
        client.get(f'/uploads/{oriented.name}?variant=thumb', headers=auth_header),
        (320, 640),
    )

    small = _write_legacy_image(client, auth_header, 'legacy-small.jpg', size=(120, 80))
    _assert_webp(
        client.get(f'/uploads/{small.name}?variant=thumb', headers=auth_header),
        (120, 80),
    )


def test_unauthorized_unknown_and_traversal_requests_do_not_generate_cache(client, auth_header):
    uploaded = _upload(client, auth_header, filename='protected.jpg')
    filename = uploaded['filename']
    cache = _cache_path(filename)
    url = f'/uploads/{filename}?variant=thumb'

    assert client.get(url).status_code == 401
    other_headers = register_user(client, 'thumbnail_stranger')
    assert client.get(url, headers=other_headers).status_code == 403
    assert not cache.exists()

    unknown = client.get(f'/uploads/{filename}?variant=large', headers=auth_header)
    assert unknown.status_code == 400
    assert not cache.exists()

    # basename 恰好属于该用户也不能让带目录的请求生成派生文件。
    traversal = client.get(f'/uploads/..%2F{filename}?variant=thumb', headers=auth_header)
    assert traversal.status_code == 404
    assert not cache.exists()


def test_invalid_image_returns_error_instead_of_original(client, auth_header):
    original = Path(helpers.UPLOAD_FOLDER) / 'broken.jpg'
    original.write_bytes(b'not an image')
    _create_record(client, auth_header, original.name)

    response = client.get(f'/uploads/{original.name}?variant=thumb', headers=auth_header)
    assert response.status_code == 422
    assert response.data != original.read_bytes()
    assert not _cache_path(original.name).exists()
