"""CSPP SDR install: sign in to SSEC with the user's email, stream the files into their S3, check SHA-1."""

from __future__ import annotations

import argparse
import hashlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from strands_orbits import cli, cspp, managed_demod

FILES = {
    "CSPP_SDR_V4.1.tar.gz": b"base software" * 1000,
    "CSPP_SDR_V4.1_static_luts_j01.tar.gz": b"luts j01" * 500,
    "CSPP_SDR_V4.1_static_tiles.tar.gz": b"tiles" * 2000,
    "CSPP_SDR_V4.1.1_patch.tar.gz": b"patch",
    "CSPP_SDR_V4.1_static_luts_j02.tar.gz": b"other satellite",
    "CSPP_SDR_V4.1_stray_light_luts_j01.tar.gz": b"stray j01" * 300,
    "CSPP_SDR_V4.1_stray_light_luts_j02.tar.gz": b"stray other satellite",
}
SHA1 = {k: hashlib.sha1(v, usedforsecurity=False).hexdigest() for k, v in FILES.items()}
# As the real page does (2026-12-23): the files live on SSEC's file server, bin.ssec.wisc.edu
ROW = (
    '<tr><td><a href="https://bin.ssec.wisc.edu/pub/CSPP/hidden/SDR/v4.1/{0}">{0}</a> '
    '(<a href="https://bin.ssec.wisc.edu/pub/CSPP/hidden/SDR/v4.1/{0}.sha1">sha1</a>)</td></tr>'
)
PAGE = (
    "<html><body><h2>CSPP Sensor Data Record (SDR) Software</h2><table>"
    + "".join(ROW.format(n) for n in FILES)
    + '<a href="https://evil.example.com/CSPP_SDR_V4.1.tar.gz">mirror</a>'
    + '<a href="https://ssec.wisc.edu.evil.example/CSPP_SDR_V4.1.tar.gz">lookalike</a>'
    + '<a href="http://bin.ssec.wisc.edu/x/CSPP_SDR_V4.1.tar.gz">plain http</a></table></body></html>'
)
LOGIN_PAGE = '<form name="loginform" id="loginform" action="/cspp/download/index.php" method="post">Login</form>'
B, P = "my-bucket", "managed-demod/software/cspp-sdr/"
BASE = [
    "CSPP_SDR_V4.1.tar.gz",
    "CSPP_SDR_V4.1_static_luts_j01.tar.gz",
    "CSPP_SDR_V4.1_static_tiles.tar.gz",
    "CSPP_SDR_V4.1.1_patch.tar.gz",
]
STRAY = "CSPP_SDR_V4.1_stray_light_luts_j01.tar.gz"
NEEDED = BASE + [STRAY]  # CSPP 4.1's calibration step needs the stray light tables for every band


class FakeHttp:
    """Plays SSEC: the file list only after a POST with a registered email."""

    def __init__(self, registered="ann@example.com", sha1=None, page=PAGE):
        self.registered, self.sha1, self.page = registered, dict(sha1 or SHA1), page
        self.signed_in, self.calls = False, []

    def open(self, url, data=None):
        self.calls.append(url)
        if not url.startswith(("https://cimss.ssec.wisc.edu/", "https://bin.ssec.wisc.edu/")):
            raise AssertionError(f"left SSEC: {url}")
        if data is not None:
            self.signed_in = f"email={self.registered.replace('@', '%40')}".encode() in data
            return io.BytesIO((self.page if self.signed_in else LOGIN_PAGE).encode())
        name = url.rsplit("/", 1)[1]
        if url.endswith("/cspp/download/") or not self.signed_in:
            return io.BytesIO((self.page if self.signed_in else LOGIN_PAGE).encode())
        if name.endswith(".sha1"):
            return io.BytesIO(f"{self.sha1[name[:-5]]}  {name[:-5]}\n".encode())
        return io.BytesIO(FILES[name])


class FakeS3:
    def __init__(self):
        self.objects, self.deleted, self.extra = {}, [], None

    def head_object(self, Bucket, Key):  # noqa: N803 - boto3's names
        if (Bucket, Key) not in self.objects:
            raise KeyError("404")
        return {"Metadata": self.objects[(Bucket, Key)][1]}

    def upload_fileobj(self, Fileobj, Bucket, Key, ExtraArgs=None):  # noqa: N803
        data = b""
        while chunk := Fileobj.read(7):
            data += chunk
        self.objects[(Bucket, Key)] = (data, dict((ExtraArgs or {}).get("Metadata", {})))
        self.extra = ExtraArgs

    def delete_object(self, Bucket, Key):  # noqa: N803
        self.deleted.append(Key)
        self.objects.pop((Bucket, Key), None)


def quiet(_message):
    return None


def run(http=None, s3=None, **kw):
    return cspp.install(
        **{
            "email": "ann@example.com",
            "s3": s3 or FakeS3(),
            "bucket": B,
            "prefix": P,
            "http": http or FakeHttp(),
            "out": quiet,
            **kw,
        }
    )


class InstallTest(unittest.TestCase):
    def test_needed_files_for_each_satellite(self):
        self.assertEqual(cspp.needed_files("j01"), BASE)
        self.assertIn("CSPP_SDR_V4.1_static_luts_npp.tar.gz", cspp.needed_files("npp"))
        self.assertFalse(any("TEST" in f for f in cspp.needed_files("j01")))

    def test_stray_light_tables_are_found_by_name_pattern(self):
        names = ["CSPP_SDR_V4.1.tar.gz", "CSPP_SDR_V4.1_stray_light_luts_j02.tar.gz", STRAY]
        self.assertEqual(cspp.stray_light_name(names, "j01"), STRAY)
        real = [
            "CSPP_SDR_V4.1_straylight_luts_j02.tar.gz",
            "CSPP_SDR_V4.1_straylight_luts_j01.tar.gz",
        ]  # SSEC, 2026-12-23
        self.assertEqual(cspp.stray_light_name(real, "j01"), real[1])
        self.assertEqual(
            cspp.stray_light_name(["CSPP_SDR_V4.1_StrayLight_LUTs.tar.gz"], "j01"),
            "CSPP_SDR_V4.1_StrayLight_LUTs.tar.gz",
        )  # one file for all satellites
        self.assertIsNone(cspp.stray_light_name(["CSPP_SDR_V4.1_stray_light_luts_j02.tar.gz"], "j01"))
        self.assertIsNone(cspp.stray_light_name(["CSPP_SDR_V4.1_stray_light_luts_j01.tar.gz.sha1"], "j01"))

    def test_missing_stray_light_tables_fail_clearly(self):
        with self.assertRaisesRegex(cspp.CsppError, "stray light"):
            run(FakeHttp(page=PAGE.replace("stray_light", "X")))
        with self.assertRaises(cspp.CsppError):
            cspp.needed_files("goes16")

    def test_streams_only_the_needed_files_into_s3_and_checks_sha1(self):
        http, s3 = FakeHttp(), FakeS3()
        self.assertEqual(run(http, s3), dict.fromkeys(NEEDED, "uploaded"))
        self.assertEqual(sorted(k for (_, k) in s3.objects), sorted(P + n for n in NEEDED))
        for n in NEEDED:
            data, meta = s3.objects[(B, P + n)]
            self.assertEqual((data, meta["sha1"]), (FILES[n], SHA1[n]))
        self.assertEqual(s3.extra["ServerSideEncryption"], "AES256")
        self.assertFalse(any("evil" in c for c in http.calls))  # only SSEC's own links are followed
        self.assertFalse(any("j02" in c for c in http.calls))

    def test_second_run_skips_files_already_there(self):
        s3 = FakeS3()
        run(FakeHttp(), s3)
        http2 = FakeHttp()
        self.assertEqual(set(run(http2, s3).values()), {"already there"})
        self.assertFalse(any(c.endswith(".tar.gz") for c in http2.calls))

    def test_bad_checksum_removes_the_upload_and_fails(self):
        tiles = "CSPP_SDR_V4.1_static_tiles.tar.gz"
        s3 = FakeS3()
        with self.assertRaisesRegex(cspp.CsppError, "SHA-1"):
            run(FakeHttp(sha1=dict(SHA1, **{tiles: "0" * 40})), s3)
        self.assertIn(P + tiles, s3.deleted)
        self.assertNotIn((B, P + tiles), s3.objects)

    def test_unregistered_email_says_to_register(self):
        with self.assertRaisesRegex(cspp.CsppError, "(?i)register"):
            run(email="bob@example.com")

    def test_page_without_the_files_fails_clearly(self):
        with self.assertRaisesRegex(cspp.CsppError, "static_tiles"):
            run(FakeHttp(page=PAGE.replace("CSPP_SDR_V4.1_static_tiles", "X")))

    def test_bad_inputs(self):
        for email in ("", "not-an-email", "a@b", "x" * 300 + "@example.com"):
            with self.assertRaises(cspp.CsppError, msg=email):
                run(email=email)
        with self.assertRaises(cspp.CsppError):
            run(prefix="no-slash")

    def test_dry_run_downloads_nothing(self):
        http, s3 = FakeHttp(), FakeS3()
        self.assertEqual(run(http, s3, dry_run=True), dict.fromkeys(NEEDED, "found"))
        self.assertEqual(s3.objects, {})
        self.assertFalse(any(c.endswith(".tar.gz") for c in http.calls))

    def test_from_local_folder_is_the_fallback(self):
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td)
            for n in NEEDED:
                (folder / n).write_bytes(FILES[n])
            s3 = FakeS3()
            done = cspp.install_from_dir(folder, s3=s3, bucket=B, prefix=P, out=quiet)
            self.assertEqual(done, dict.fromkeys(NEEDED, "uploaded"))
            self.assertEqual(s3.objects[(B, P + NEEDED[0])][1]["sha1"], SHA1[NEEDED[0]])
            (folder / STRAY).unlink()
            with self.assertRaisesRegex(cspp.CsppError, "stray light"):
                cspp.install_from_dir(folder, s3=FakeS3(), bucket=B, prefix=P, out=quiet)
            (folder / STRAY).write_bytes(FILES[STRAY])
            (folder / NEEDED[2]).unlink()
            with self.assertRaisesRegex(cspp.CsppError, "static_tiles"):
                cspp.install_from_dir(folder, s3=FakeS3(), bucket=B, prefix=P, out=quiet)


class CliTest(unittest.TestCase):
    def setUp(self):
        self.config = managed_demod.ManagedDemodConfig(bucket="demod-bucket")
        patches = [
            mock.patch.object(managed_demod, "load_config", lambda: self.config),
            mock.patch.object(cli, "_cspp_s3", lambda region: "S3"),
            mock.patch.object(cli, "_first_run", lambda out: None),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def test_install_uses_the_managed_demod_bucket(self):
        seen = {}
        with (
            mock.patch.object(cspp, "install", lambda **kw: seen.update(kw) or {}),
            mock.patch("sys.stdout", new_callable=io.StringIO) as out,
        ):
            self.assertEqual(cli.main(["cspp", "install", "--email", "ann@example.com"]), 0)
        self.assertEqual(
            (seen["email"], seen["bucket"], seen["prefix"], seen["satellite"], seen["s3"]),
            ("ann@example.com", "demod-bucket", cspp.DEFAULT_PREFIX, "j01", "S3"),
        )
        self.assertIn("CSPP SDR ready", out.getvalue())

    def test_install_from_a_folder_and_the_failure_hint(self):
        got = {}
        with (
            tempfile.TemporaryDirectory() as td,
            mock.patch.object(cspp, "install_from_dir", lambda folder, **kw: got.update(folder=folder) or {}),
            mock.patch("sys.stdout", new_callable=io.StringIO),
        ):
            self.assertEqual(cli.main(["cspp", "install", "--from-dir", td]), 0)
            self.assertEqual(got["folder"], Path(td))

        def boom(**kw):
            raise cspp.CsppError("SSEC did not accept x")

        with mock.patch.object(cspp, "install", boom), mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            self.assertEqual(cli.main(["cspp", "install", "--email", "ann@example.com"]), 2)
        self.assertIn("--from-dir", out.getvalue())  # the manual fallback is offered

    def test_needs_a_bucket(self):
        self.config = managed_demod.ManagedDemodConfig(bucket="")
        with mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            self.assertEqual(cli.main(["cspp", "install", "--email", "ann@example.com"]), 2)
        self.assertIn("managed-demod deploy", out.getvalue())


class SetupStepTest(unittest.TestCase):
    def test_asks_for_the_email_then_offers_the_folder(self):
        calls, answers, out = [], iter(["ann@example.com", "/home/ann/cspp-files"]), io.StringIO()
        with (
            mock.patch.object(cli, "_ask_text", lambda q, default="", **kw: next(answers)),
            mock.patch.object(cli, "_run_cspp_install", lambda **kw: calls.append(kw) or (2 if kw.get("email") else 0)),
        ):
            cli._setup_cspp(argparse.Namespace(cspp_email=None, cspp_dir=None), True, out)
        self.assertEqual(calls[0]["email"], "ann@example.com")
        self.assertEqual(calls[1]["from_dir"], Path("/home/ann/cspp-files"))
        self.assertIn("SSEC", out.getvalue())

    def test_without_input_it_never_blocks_setup(self):
        out = io.StringIO()
        with mock.patch.object(cli, "_run_cspp_install", side_effect=AssertionError("must not install")):
            cli._setup_cspp(argparse.Namespace(cspp_email=None, cspp_dir=None), False, out)
        self.assertIn("strands-orbits cspp install --email", out.getvalue())


if __name__ == "__main__":
    unittest.main()
