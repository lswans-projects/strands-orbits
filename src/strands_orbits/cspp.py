"""Install CSPP SDR (SSEC's VIIRS calibration and geolocation software) into the user's own S3 bucket.

The processing pipeline's Phase 3 turns the pass's own RDRs into SDRs with CSPP SDR. SSEC hands the software
out for free (GPL) to anyone who registers an email address at https://cimss.ssec.wisc.edu/cspp/download/.
This module signs in with that email, finds the five files the pipeline needs, and streams each one straight
into ``s3://<bucket>/<prefix>``: nothing is kept on this machine and strands-orbits ships none of it.

Each file is checked against the SHA-1 that SSEC publishes next to it; a mismatch deletes the upload. A file
already in S3 with the right SHA-1 is skipped, so a second run only fetches what is missing.

Fallback: ``install_from_dir`` uploads files the user downloaded by hand (same checks, SHA-1 recorded).

HTTP and S3 are passed in, so tests use fakes and nothing here reaches the network on import.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urljoin, urlparse

from .errors import OrbitsError

SITE = "https://cimss.ssec.wisc.edu"
SSEC_DOMAIN = "ssec.wisc.edu"  # download page on cimss.ssec.wisc.edu, files on bin.ssec.wisc.edu
DOWNLOAD_PAGE = SITE + "/cspp/download/"
LOGIN_URL = SITE + "/cspp/download/index.php"
VERSION = "V4.1"
PATCH = "CSPP_SDR_V4.1.1_patch.tar.gz"
SATELLITES = {"j01": "NOAA-20", "j02": "NOAA-21", "npp": "Suomi NPP"}
EMAIL = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,190}\.[A-Za-z]{2,}$")
SHA1_RE = re.compile(r"\b([0-9a-f]{40})\b")
CHUNK = 8 * 1024 * 1024
DEFAULT_PREFIX = "managed-demod/software/cspp-sdr/"  # where the jpss1 pipeline's Phase 3 looks


class CsppError(OrbitsError):
    """CSPP SDR could not be installed."""


STRAY_RE = re.compile(rf"^CSPP_SDR_{re.escape(VERSION)}_stray_?light_luts?(?:_([a-z0-9]+))?\.tar\.gz$", re.I)


def stray_light_name(available: Any, satellite: str = "j01") -> str | None:
    """The stray light tables' file name among ``available``: the satellite's own, or one for all satellites.

    CSPP 4.1's calibration step (ProSdrViirsCal) refuses to make ANY band without them, not just the Day/Night
    Band, so they are required. Matched by pattern because SSEC's exact spelling is not fixed in the docs."""
    hits = [(m.group(1) or "", n) for n in available if (m := STRAY_RE.match(n))]
    own = [n for sat, n in hits if sat.lower() == satellite]
    found: str | None = (own or [n for sat, n in hits if not sat] or [None])[0]
    return found


def needed_files(satellite: str = "j01") -> list[str]:
    """Software, the satellite's calibration tables, terrain tiles, and the 4.1.1 patch; not the test data.
    The stray light tables are needed too; their name comes from ``stray_light_name``."""
    if satellite not in SATELLITES:
        raise CsppError(f"satellite must be one of {', '.join(SATELLITES)}, got {satellite!r}")
    return [
        f"CSPP_SDR_{VERSION}.tar.gz",
        f"CSPP_SDR_{VERSION}_static_luts_{satellite}.tar.gz",
        f"CSPP_SDR_{VERSION}_static_tiles.tar.gz",
        PATCH,
    ]


class _Links(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.hrefs: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "a":
            href = dict(attrs).get("href")
            if href:
                self.hrefs.append(href)


def _links(page: str, base: str) -> dict[str, str]:
    """basename -> absolute URL, for links on SSEC's own site only."""
    p = _Links()
    p.feed(page)
    out: dict[str, str] = {}
    for href in p.hrefs:
        url = urljoin(base, href)
        u = urlparse(url)
        host = u.hostname or ""
        if u.scheme != "https" or not (host == SSEC_DOMAIN or host.endswith("." + SSEC_DOMAIN)):
            continue  # never follow a link off SSEC (the page is on cimss., the files on bin.)
        out.setdefault(u.path.rsplit("/", 1)[-1], url)
    return out


def _check_args(bucket: str, prefix: str) -> None:
    if not re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]", bucket or ""):
        raise CsppError(f"bad bucket name {bucket!r}")
    if not prefix or not prefix.endswith("/") or prefix.startswith("/") or ".." in prefix:
        raise CsppError(f"prefix must be a folder ending in '/', got {prefix!r}")


def _already(s3: Any, bucket: str, key: str, sha1: str | None) -> bool:
    try:
        meta = s3.head_object(Bucket=bucket, Key=key).get("Metadata") or {}
    except Exception:
        return False
    return bool(meta.get("sha1")) and (sha1 is None or meta["sha1"] == sha1)


class _Hashing:
    """File-like reader that hashes what passes through, so the upload and the check need one read."""

    def __init__(self, raw: Any) -> None:
        # SHA-1 because that is the checksum SSEC publishes; it checks the download, it guards no secret
        self.raw, self.sha1, self.size = raw, hashlib.sha1(usedforsecurity=False), 0

    def read(self, n: int = -1) -> bytes:
        data = bytes(self.raw.read(CHUNK if n is None or n < 0 else n))
        self.sha1.update(data)
        self.size += len(data)
        return data


def _upload(s3: Any, raw: Any, bucket: str, key: str, expected: str | None) -> str:
    src = _Hashing(raw)
    s3.upload_fileobj(
        src, bucket, key, ExtraArgs={"ServerSideEncryption": "AES256", "Metadata": {"sha1": expected or "pending"}}
    )
    got = src.sha1.hexdigest()
    if expected and got != expected:
        s3.delete_object(Bucket=bucket, Key=key)
        raise CsppError(
            f"{key.rsplit('/', 1)[-1]} failed its SHA-1 check (got {got}, SSEC lists {expected}); "
            "the upload was removed. Run the install again."
        )
    return got


def default_http() -> Any:
    """A cookie-keeping HTTPS opener (SSEC remembers the sign-in in a session cookie)."""
    import http.cookiejar
    import urllib.request

    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    opener.addheaders = [("User-Agent", "strands-orbits CSPP installer (https://cimss.ssec.wisc.edu/cspp/)")]
    return opener


def _read(resp: Any) -> str:
    return str(resp.read().decode("utf-8", "replace"))


def install(
    *,
    email: str,
    s3: Any,
    bucket: str,
    prefix: str,
    http: Any | None = None,
    satellite: str = "j01",
    out: Callable[[str], None] = print,
    dry_run: bool = False,
) -> dict[str, str]:
    """Returns {file: uploaded | already there | found}. Raises CsppError with what to do next."""
    if not isinstance(email, str) or not EMAIL.match(email.strip()) or len(email) > 254:
        raise CsppError("enter the email address you registered with at SSEC")
    _check_args(bucket, prefix)
    names = needed_files(satellite)
    http = http or default_http()
    page = _read(
        http.open(
            LOGIN_URL,
            urlencode({"email": email.strip(), "remember": "yes", "login": "Login to download CSPP Software"}).encode(),
        )
    )
    links = _links(page, LOGIN_URL)
    if not any(n in links for n in names):
        page = _read(http.open(DOWNLOAD_PAGE))
        links = _links(page, DOWNLOAD_PAGE)
    if "loginform" in page and not any(n in links for n in names):
        raise CsppError(
            f"SSEC did not accept {email.strip()}. Register it (free) at {DOWNLOAD_PAGE}, "
            "then run this again with the same email."
        )
    missing = [n for n in names if n not in links]
    stray = stray_light_name(links, satellite)
    if stray:
        names.append(stray)
    else:
        missing.append(f"the stray light tables for {satellite} (CSPP_SDR_{VERSION}_stray_light_luts*)")
    if missing:
        raise CsppError(
            f"SSEC's download page no longer lists {', '.join(missing)}. Download them by hand from "
            f"{DOWNLOAD_PAGE} and run: strands-orbits cspp install --from-dir <folder>"
        )
    done: dict[str, str] = {}
    for n in names:
        sha = None
        if n + ".sha1" in links:
            m = SHA1_RE.search(_read(http.open(links[n + ".sha1"])))
            sha = m.group(1) if m else None
        key = prefix + n
        if _already(s3, bucket, key, sha):
            done[n] = "already there"
            out(f"{n}: already in s3://{bucket}/{key}")
            continue
        if dry_run:
            done[n] = "found"
            out(f"{n}: found at SSEC" + (f" (sha1 {sha[:12]}...)" if sha else ""))
            continue
        out(f"{n}: streaming from SSEC into s3://{bucket}/{key} ...")
        _upload(s3, http.open(links[n]), bucket, key, sha)
        done[n] = "uploaded"
        out(f"{n}: uploaded" + (" and SHA-1 checked" if sha else " (SSEC listed no SHA-1)"))
    return done


def install_from_dir(
    folder: Path, *, s3: Any, bucket: str, prefix: str, satellite: str = "j01", out: Callable[[str], None] = print
) -> dict[str, str]:
    """Fallback: upload the files the user downloaded by hand from SSEC."""
    _check_args(bucket, prefix)
    names = needed_files(satellite)
    folder = Path(folder).expanduser()
    missing = [n for n in names if not (folder / n).is_file()]
    stray = stray_light_name(
        sorted(f.name for f in folder.iterdir() if f.is_file()) if folder.is_dir() else [], satellite
    )
    if stray:
        names.append(stray)
    else:
        missing.append(f"the stray light tables for {satellite} (CSPP_SDR_{VERSION}_stray_light_luts*)")
    if missing:
        raise CsppError(f"{folder} is missing {', '.join(missing)}. Download them from {DOWNLOAD_PAGE}.")
    done: dict[str, str] = {}
    for n in names:
        h = hashlib.sha1(usedforsecurity=False)  # SSEC's published checksum type
        with (folder / n).open("rb") as f:
            while chunk := f.read(CHUNK):
                h.update(chunk)
        sha, key = h.hexdigest(), prefix + n
        if _already(s3, bucket, key, sha):
            done[n] = "already there"
            continue
        with (folder / n).open("rb") as f:
            _upload(s3, f, bucket, key, sha)
        done[n] = "uploaded"
        out(f"{n}: uploaded to s3://{bucket}/{key}")
    return done
