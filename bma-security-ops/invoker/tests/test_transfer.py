import pytest

from conftest import git
from secreview.transfer import RunUrls, make_bundle, upload_and_presign


class FakeS3:
    def __init__(self):
        self.uploaded = []
        self.presigned = []
        self.expires = []

    def upload_file(self, Filename, Bucket, Key):
        self.uploaded.append((Bucket, Key))

    def generate_presigned_url(self, ClientMethod, Params, ExpiresIn):
        self.presigned.append((ClientMethod, Params["Key"]))
        self.expires.append(ExpiresIn)
        return f"https://{Params['Bucket']}.example/{Params['Key']}?sig={ClientMethod}"


@pytest.fixture
def fake_s3():
    return FakeS3()


@pytest.fixture
def bundle(tmp_path):
    path = tmp_path / "source.bundle"
    path.write_bytes(b"bundle")
    return path


def test_bundle_restores_both_revisions(tmp_repo, tmp_path):
    out = make_bundle(tmp_repo.path, tmp_repo.base, tmp_repo.head, tmp_path / "s.bundle")

    clone = tmp_path / "clone"
    git("init", "-q", clone)
    git("-C", clone, "fetch", "-q", out, "refs/secreview/*:refs/secreview/*")
    assert git("-C", clone, "rev-parse", "refs/secreview/head") == tmp_repo.head
    assert git("-C", clone, "rev-parse", "refs/secreview/base") == tmp_repo.base


def test_bundle_leaves_no_temporary_refs(tmp_repo, tmp_path):
    make_bundle(tmp_repo.path, tmp_repo.base, tmp_repo.head, tmp_path / "s.bundle")

    assert git("-C", tmp_repo.path, "for-each-ref", "refs/secreview") == ""


def test_bundle_of_unknown_revision_fails_and_leaves_no_refs(tmp_repo, tmp_path):
    with pytest.raises(Exception):
        make_bundle(tmp_repo.path, tmp_repo.base, "0" * 40, tmp_path / "s.bundle")

    assert git("-C", tmp_repo.path, "for-each-ref", "refs/secreview") == ""


def test_upload_and_presign_uses_the_run_prefix(fake_s3, bundle):
    urls = upload_and_presign(fake_s3, "b", "123-1", bundle)

    assert fake_s3.uploaded == [("b", "runs/123-1/source.bundle")]
    assert fake_s3.presigned == [
        ("get_object", "runs/123-1/source.bundle"),
        ("put_object", "runs/123-1/results.tar.gz"),
        ("put_object", "runs/123-1/status.json"),
    ]
    assert urls == RunUrls(
        run_id="123-1",
        source_get="https://b.example/runs/123-1/source.bundle?sig=get_object",
        results_put="https://b.example/runs/123-1/results.tar.gz?sig=put_object",
        status_put="https://b.example/runs/123-1/status.json?sig=put_object",
    )
    assert fake_s3.expires == [3600, 3600, 3600]


@pytest.mark.parametrize("run_id", ["../x", "a/b", "", "x" * 65, "a b"])
def test_unsafe_run_id_is_rejected_before_any_upload(fake_s3, bundle, run_id):
    with pytest.raises(ValueError):
        upload_and_presign(fake_s3, "b", run_id, bundle)

    assert fake_s3.uploaded == []
