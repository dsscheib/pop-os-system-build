#!/usr/bin/env python3
"""Download and install the latest Antigravity CLI from Google's updater manifest.

Used on a fresh machine (or if the active binary is missing/broken). Once
installed, Antigravity's built-in updater (`agy update`) keeps it current.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.parse
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parent))
import st_assets  # noqa: E402

MANIFEST_URL = (
    'https://antigravity-cli-auto-updater-974169037036.us-central1.run.app/manifests/linux_amd64.json'
)
USER_AGENT = 'pop-os-system-build-antigravity-install'
TIMEOUT = 60
_VERSION_RE = re.compile(r'^[0-9]+(?:\.[0-9]+)+(?:[A-Za-z0-9._+-]*)?$')
_SHA512_RE = re.compile(r'^[0-9a-f]{128}$')


def _require_https(url):
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != 'https' or not parsed.netloc:
        raise ValueError(f'Refusing non-HTTPS URL: {url}')
    return url


class _HttpsOnlyRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Block redirects to non-HTTPS URLs before opening them."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urllib.parse.urljoin(req.full_url, newurl)
        _require_https(target)
        return super().redirect_request(req, fp, code, msg, headers, target)


_OPENER = urllib.request.build_opener(_HttpsOnlyRedirectHandler)


def _request(url):
    _require_https(url)
    return urllib.request.Request(url, headers={'User-Agent': USER_AGENT})


def fetch_manifest(url=MANIFEST_URL, opener=_OPENER):
    """Fetch and validate the Antigravity CLI manifest over HTTPS."""
    with opener.open(_request(url), timeout=TIMEOUT) as response:
        _require_https(response.geturl())
        data = json.loads(response.read().decode('utf-8', 'replace'))
    if not isinstance(data, dict):
        raise RuntimeError('Antigravity manifest is not a JSON object')
    version = str(data.get('version') or '').strip()
    archive_url = str(data.get('url') or '').strip()
    sha512 = str(data.get('sha512') or '').strip().lower()
    if not version or not _VERSION_RE.fullmatch(version):
        raise RuntimeError(f'Invalid Antigravity manifest version: {version!r}')
    _require_https(archive_url)
    if not _SHA512_RE.fullmatch(sha512):
        raise RuntimeError(f'Invalid Antigravity manifest sha512: {sha512!r}')
    return {'version': version, 'url': archive_url, 'sha512': sha512}


def download_and_verify(url, destination, expected_sha512, opener=_OPENER):
    """Stream url over HTTPS to destination and verify its SHA-512 digest."""
    digest = hashlib.sha512()
    with opener.open(_request(url), timeout=TIMEOUT) as response:
        _require_https(response.geturl())
        with open(destination, 'wb') as out:
            for chunk in iter(lambda: response.read(1 << 20), b''):
                digest.update(chunk)
                out.write(chunk)
    actual = digest.hexdigest()
    if actual != expected_sha512:
        raise RuntimeError(
            f'SHA-512 mismatch for {url}: manifest publishes {expected_sha512}, downloaded {actual}'
        )


def _atomic_symlink(target, link):
    link = Path(link)
    link.parent.mkdir(parents=True, exist_ok=True)
    tmp_link = link.parent / f'.{link.name}.tmp.{os.getpid()}'
    if tmp_link.exists() or tmp_link.is_symlink():
        tmp_link.unlink()
    os.symlink(str(target), tmp_link)
    try:
        os.replace(tmp_link, link)
    except OSError:
        if tmp_link.is_symlink() or tmp_link.exists():
            tmp_link.unlink()
        raise


def install_latest(versions_dir, link, manifest_url=MANIFEST_URL, opener=_OPENER):
    """Fetch, verify, extract, validate, and activate the latest Antigravity CLI."""
    versions_dir = Path(versions_dir)
    versions_dir.mkdir(parents=True, exist_ok=True)
    manifest = fetch_manifest(manifest_url, opener=opener)
    version = manifest['version']
    target_dir = versions_dir / version

    tmpdir = Path(tempfile.mkdtemp(prefix='.tmp-pop-agy-', dir=str(versions_dir)))
    try:
        archive = tmpdir / 'antigravity-cli.tar.gz'
        download_and_verify(manifest['url'], archive, manifest['sha512'], opener=opener)

        extracted = tmpdir / 'extracted'
        with tarfile.open(archive) as tar:
            st_assets.extract_tar(tar, extracted)

        binary = extracted / 'antigravity'
        if not binary.is_file():
            raise RuntimeError(f'Antigravity archive did not contain executable {binary.name}')
        check = subprocess.run([str(binary), '--version'], capture_output=True, text=True, check=False)
        if check.returncode != 0:
            detail = (check.stderr or check.stdout).strip()
            raise RuntimeError(f'Extracted Antigravity CLI failed --version (rc={check.returncode}): {detail}')

        if target_dir.is_symlink():
            target_dir.unlink()
        elif target_dir.exists():
            shutil.rmtree(target_dir)
        os.rename(extracted, target_dir)
        _atomic_symlink(target_dir, link)
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
    return version


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--versions-dir', required=True, help='Directory holding versioned Antigravity releases')
    parser.add_argument('--link', required=True, help='Symlink pointing to the active Antigravity directory')
    parser.add_argument('--manifest-url', default=MANIFEST_URL, help='Override the HTTPS manifest URL')
    args = parser.parse_args(argv)
    version = install_latest(args.versions_dir, args.link, manifest_url=args.manifest_url)
    print(f'Installed Antigravity CLI {version}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
