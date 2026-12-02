import io
import os
import tarfile

import pytest

from edge_release_lab.bundle import (
    MAX_BUNDLE,
    _archive,
    build_bundle,
    generate_keys,
    load_private,
    verify_bundle,
)
from edge_release_lab.common import LabError, canonical, parse_json


def entries(path):
    with tarfile.open(path, "r:") as archive:
        return {item.name: archive.extractfile(item).read() for item in archive}


def test_reproducible_despite_source_mtime_and_permissions(lab):
    first = lab["build"]().read_bytes()
    for file in lab["source"].iterdir():
        os.utime(file, (12345, 67890))
        file.chmod(0o755)
    assert lab["build"]().read_bytes() == first


def test_correct_public_key_verifies(lab):
    release = verify_bundle(lab["build"](), lab["keys"] / "release.pub")
    assert release.manifest["sequence"] == 1
    assert "health.py" in release.files


@pytest.mark.parametrize("entry", ["manifest.json", "manifest.sig", "payload/app.py"])
def test_tampered_contents_rejected(lab, entry):
    path = lab["build"]()
    content = entries(path)
    content[entry] = content[entry][:-1] + bytes([content[entry][-1] ^ 1])
    path.write_bytes(_archive(content))
    with pytest.raises(LabError):
        verify_bundle(path, lab["keys"] / "release.pub")


def test_wrong_trust_anchor_rejected(lab):
    generate_keys(lab["root"] / "other")
    with pytest.raises(LabError, match="signature"):
        verify_bundle(lab["build"](), lab["root"] / "other/release.pub")


@pytest.mark.parametrize(
    "name",
    [
        "../outside",
        "/tmp/outside",
        "payload/../outside",
        "payload//double",
        "payload/./dot",
        "payload/back\\slash",
    ],
)
def test_path_traversal_rejected_without_extracting(lab, name):
    path = lab["build"]()
    path.write_bytes(_archive({**entries(path), name: b"untrusted"}))
    with pytest.raises(LabError):
        verify_bundle(path, lab["keys"] / "release.pub")
    assert not (lab["root"] / "outside").exists()


@pytest.mark.parametrize(
    "kind", [tarfile.SYMTYPE, tarfile.LNKTYPE, tarfile.CHRTYPE, tarfile.FIFOTYPE, tarfile.DIRTYPE]
)
def test_special_archive_members_rejected(lab, kind):
    path = lab["build"]()
    with tarfile.open(path, "a") as archive:
        member = tarfile.TarInfo("payload/evil")
        member.type = kind
        member.linkname = "../../outside"
        archive.addfile(member)
    with pytest.raises(LabError, match="archive entry"):
        verify_bundle(path, lab["keys"] / "release.pub")


def test_duplicate_archive_entry_rejected(lab):
    path = lab["build"]()
    with tarfile.open(path, "a") as archive:
        member = tarfile.TarInfo("manifest.json")
        member.size = 2
        archive.addfile(member, io.BytesIO(b"{}"))
    with pytest.raises(LabError, match="duplicate"):
        verify_bundle(path, lab["keys"] / "release.pub")


@pytest.mark.parametrize("mode", ["missing", "extra"])
def test_exact_signed_inventory_required(lab, mode):
    path = lab["build"]()
    content = entries(path)
    if mode == "missing":
        del content["payload/app.py"]
    else:
        content["payload/extra.py"] = b"print('extra')"
    path.write_bytes(_archive(content))
    with pytest.raises(LabError, match="inventory"):
        verify_bundle(path, lab["keys"] / "release.pub")


@pytest.mark.parametrize(
    "update",
    [
        {"sequence": True},
        {"sequence": 0},
        {"version": "../../escape"},
        {"schema": 99},
        {"product": "other-product"},
        {"compatibility": []},
        {"files": []},
        {"key_id": "0" * 64},
    ],
)
def test_signed_but_invalid_manifest_rejected(lab, update):
    path = lab["build"]()
    content = entries(path)
    manifest = parse_json(content["manifest.json"])
    manifest.update(update)
    content["manifest.json"] = canonical(manifest)
    content["manifest.sig"] = load_private(lab["keys"] / "signing.key").sign(
        content["manifest.json"]
    )
    path.write_bytes(_archive(content))
    with pytest.raises(LabError):
        verify_bundle(path, lab["keys"] / "release.pub")


def test_bounded_read(lab):
    path = lab["root"] / "huge.bundle"
    with path.open("wb") as handle:
        handle.truncate(MAX_BUNDLE + 1)
    with pytest.raises(LabError, match="size limit"):
        verify_bundle(path, lab["keys"] / "release.pub")


def test_input_symlink_rejected(lab):
    (lab["source"] / "link").symlink_to("app.py")
    with pytest.raises(LabError, match="symlinks"):
        lab["build"]()


def test_private_key_permissions_and_no_overwrite(lab):
    assert (lab["keys"] / "signing.key").stat().st_mode & 0o777 == 0o600
    with pytest.raises(LabError, match="overwrite"):
        generate_keys(lab["keys"])


def test_duplicate_json_key_rejected():
    with pytest.raises(LabError, match="duplicate"):
        parse_json(b'{"sequence":1,"sequence":2}')


def test_nonfinite_json_rejected():
    with pytest.raises(LabError, match="JSON constant"):
        parse_json(b'{"sequence": NaN}')


def test_case_insensitive_path_collision_rejected(lab):
    path = lab["build"]()
    content = entries(path)
    manifest = parse_json(content["manifest.json"])
    manifest["files"]["App.py"] = dict(manifest["files"]["app.py"])
    content["manifest.json"] = canonical(manifest)
    content["manifest.sig"] = load_private(lab["keys"] / "signing.key").sign(
        content["manifest.json"]
    )
    path.write_bytes(_archive(content))
    with pytest.raises(LabError, match="case-insensitive"):
        verify_bundle(path, lab["keys"] / "release.pub")


def test_overlong_filename_is_operator_error(lab):
    (lab["source"] / ("n" * 180)).write_text("x")
    with pytest.raises(LabError, match="USTAR"):
        lab["build"]()


def test_missing_health_contract_rejected(lab):
    (lab["source"] / "health.py").unlink()
    with pytest.raises(LabError, match="health.py"):
        build_bundle(
            lab["source"], lab["root"] / "missing.bundle", lab["keys"] / "signing.key", "1.0.0", 1
        )
