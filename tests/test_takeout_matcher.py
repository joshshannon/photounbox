"""Unit tests for Google Takeout JSON sidecar matching and metadata parsing."""

from __future__ import annotations

import json
from pathlib import Path

from photounbox.takeout_matcher import (
    detect_edited,
    find_sidecar_json,
    parse_edit_lineage,
    parse_takeout_json,
)

from conftest import make_takeout_json


def _write_json(path: Path, payload: dict) -> Path:
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_standard_and_supplemental_metadata_suffixes(tmp_path: Path) -> None:
    img1 = tmp_path / "IMG_1001.jpg"
    img1.write_bytes(b"a")
    j1 = _write_json(tmp_path / "IMG_1001.jpg.json", make_takeout_json(title="IMG_1001.jpg", taken_ts=1700000000))
    assert find_sidecar_json(img1) == j1

    img2 = tmp_path / "IMG_1002.jpg"
    img2.write_bytes(b"b")
    j2 = _write_json(
        tmp_path / "IMG_1002.jpg.supplemental-metadata.json",
        make_takeout_json(title="IMG_1002.jpg", taken_ts=1700000001),
    )
    assert find_sidecar_json(img2) == j2


def test_truncated_46_char_filenames_and_supplemental_suffix(tmp_path: Path) -> None:
    # 1. Medium filename whose `.supplemental-metadata` suffix gets truncated at 46 chars
    name1 = "PXL_20240615_183022123.PORTRAIT.jpg"  # 35 chars -> + ".supplemental-metadata" = 57 -> cut to 46
    img1 = tmp_path / name1
    img1.write_bytes(b"x")
    trunc_json_name1 = f"{name1}.supplemental-metadata"[:46] + ".json"
    j1 = _write_json(tmp_path / trunc_json_name1, make_takeout_json(title=name1, taken_ts=1718476222))
    assert find_sidecar_json(img1) == j1

    # 2. Filename itself longer than 46 characters -> truncated to 46 chars + .json
    name2 = "very_long_google_photos_shared_filename_that_exceeds_46_chars.jpg"
    img2 = tmp_path / name2
    img2.write_bytes(b"y")
    j2 = _write_json(tmp_path / f"{name2[:46]}.json", make_takeout_json(title=name2, taken_ts=1718476300))
    assert find_sidecar_json(img2) == j2


def test_duplicate_counter_flip_patterns(tmp_path: Path) -> None:
    # Pattern A: IMG_1234(1).jpg -> IMG_1234.jpg.supplemental-metadata(1).json
    d1 = tmp_path / "case_a"
    d1.mkdir()
    img_a = d1 / "IMG_1234(1).jpg"
    img_a.write_bytes(b"1")
    j_a = _write_json(
        d1 / "IMG_1234.jpg.supplemental-metadata(1).json",
        make_takeout_json(title="IMG_1234.jpg", taken_ts=1710000001),
    )
    assert find_sidecar_json(img_a) == j_a

    # Pattern B: IMG_1234(1).jpg -> IMG_1234.jpg.json(1)
    d2 = tmp_path / "case_b"
    d2.mkdir()
    img_b = d2 / "IMG_1234(1).jpg"
    img_b.write_bytes(b"2")
    j_b = _write_json(
        d2 / "IMG_1234.jpg.json(1)",
        make_takeout_json(title="IMG_1234.jpg", taken_ts=1710000002),
    )
    assert find_sidecar_json(img_b) == j_b

    # Pattern C: IMG_1234(1).jpg -> IMG_1234.jpg(1).json
    d3 = tmp_path / "case_c"
    d3.mkdir()
    img_c = d3 / "IMG_1234(1).jpg"
    img_c.write_bytes(b"3")
    j_c = _write_json(
        d3 / "IMG_1234.jpg(1).json",
        make_takeout_json(title="IMG_1234.jpg", taken_ts=1710000003),
    )
    assert find_sidecar_json(img_c) == j_c


def test_edited_detection_and_original_json_fallback(tmp_path: Path) -> None:
    assert detect_edited("IMG_5555-edited.jpg") == (True, "IMG_5555")
    assert detect_edited("IMG_5555-EDITED(1).jpg") == (True, "IMG_5555(1)")
    assert detect_edited("IMG_5555.jpg") == (False, "IMG_5555")

    # Edited .jpg lacking its own JSON falls back to original .HEIC's JSON!
    edited = tmp_path / "IMG_5555-edited.jpg"
    edited.write_bytes(b"edited")
    orig_json = _write_json(
        tmp_path / "IMG_5555.HEIC.supplemental-metadata.json",
        make_takeout_json(
            title="IMG_5555.HEIC",
            taken_ts=1715000000,
            geo=(37.7749, -122.4194, 15.0),
        ),
    )
    matched = find_sidecar_json(edited)
    assert matched == orig_json
    meta = parse_takeout_json(matched)
    assert meta.taken_timestamp == 1715000000
    assert meta.gps is not None
    assert round(meta.gps.latitude, 4) == 37.7749


def test_geodata_fallback_and_zero_filtering(tmp_path: Path) -> None:
    # 1. geoData is (0.0, 0.0), geoDataExif has real coordinates -> uses geoDataExif
    j1 = _write_json(
        tmp_path / "g1.json",
        make_takeout_json(
            title="g1.jpg",
            taken_ts=None,
            creation_ts=1705000000,
            geo=(0.0, 0.0, 0.0),
            geo_exif=(40.7128, -74.0060, 12.5),
            description="  NYC skyline  ",
        ),
    )
    m1 = parse_takeout_json(j1)
    assert m1.taken_timestamp == 1705000000  # fell back to creationTime
    assert m1.gps is not None
    assert m1.gps.latitude == 40.7128
    assert m1.gps.longitude == -74.0060
    assert m1.gps.altitude == 12.5
    assert m1.description == "NYC skyline"

    # 2. Both geoData and geoDataExif are (0.0, 0.0) -> gps is None
    j2 = _write_json(
        tmp_path / "g2.json",
        make_takeout_json(
            title="g2.jpg",
            taken_ts=1705000001,
            geo=(0.0, 0.0, 0.0),
            geo_exif=(0.0, 0.0, 0.0),
            description="   ",
        ),
    )
    m2 = parse_takeout_json(j2)
    assert m2.gps is None
    assert m2.description is None


def test_parse_edit_lineage_save_copy_cloud_edits_and_pixel_portraits(tmp_path: Path) -> None:
    orig = parse_edit_lineage("PXL_20220513_232128071.jpg")
    cloud_ed = parse_edit_lineage("PXL_20220513_232128071-edited.jpg")
    legacy_ed = parse_edit_lineage("PXL_20220513_232128071-EDIT.jpg")
    copy2 = parse_edit_lineage("PXL_20220513_232128071~2.jpg")
    copy2_ed = parse_edit_lineage("PXL_20220513_232128071~2-edited.jpg")
    copy3 = parse_edit_lineage("PXL_20220513_232128071~3.jpg")

    assert orig.base_stem == "pxl_20220513_232128071"
    assert cloud_ed.base_stem == orig.base_stem
    assert legacy_ed.base_stem == orig.base_stem
    assert copy2.base_stem == orig.base_stem
    assert copy2_ed.base_stem == orig.base_stem
    assert copy3.base_stem == orig.base_stem
    assert orig.edit_rank == 0
    assert orig.edit_rank < cloud_ed.edit_rank < copy2.edit_rank < copy2_ed.edit_rank < copy3.edit_rank
    assert legacy_ed.edit_rank == cloud_ed.edit_rank

    # ~1 is NOT treated as a Google Photos save-copy revision (avoids short-name artifacts)
    short_name = parse_edit_lineage("PROGRA~1.jpg")
    assert short_name.edit_rank == 0
    assert short_name.is_edited is False

    # Modern Pixel Portrait lineage
    p_orig = parse_edit_lineage("PXL_20240615_183022123.PORTRAIT.ORIGINAL.jpg")
    p_orig2 = parse_edit_lineage("PXL_20240615_183022123.PORTRAIT-02.ORIGINAL.jpg")
    p_ren = parse_edit_lineage("PXL_20240615_183022123.PORTRAIT.jpg")
    p_cov = parse_edit_lineage("PXL_20240615_183022123.PORTRAIT-01.COVER.jpg")
    p_ed = parse_edit_lineage("PXL_20240615_183022123.PORTRAIT-edited.jpg")
    p_copy = parse_edit_lineage("PXL_20240615_183022123.PORTRAIT~2.jpg")
    p_orig_copy = parse_edit_lineage("PXL_20240615_183022123.PORTRAIT.ORIGINAL~2.jpg")

    assert len({p_orig.base_stem, p_orig2.base_stem, p_ren.base_stem, p_cov.base_stem, p_ed.base_stem, p_copy.base_stem, p_orig_copy.base_stem}) == 1
    assert p_orig.edit_rank == 0 and p_orig2.edit_rank == 0
    assert p_ren.edit_rank == 1 and p_cov.edit_rank == 1
    assert p_orig.edit_rank < p_ren.edit_rank < p_ed.edit_rank < p_orig_copy.edit_rank < p_copy.edit_rank

    # Legacy Pixel burst Portrait lineage
    leg_orig = parse_edit_lineage("00000IMG_00000_BURST20190810153000123_COVER.jpg")
    leg_ren = parse_edit_lineage("00100dPORTRAIT_00100_BURST20190810153000123_COVER.jpg")
    leg_copy = parse_edit_lineage("00100dPORTRAIT_00100_BURST20190810153000123_COVER~2.jpg")
    assert leg_orig.base_stem == leg_ren.base_stem == leg_copy.base_stem == "burst20190810153000123"
    assert leg_orig.edit_rank == 0 < leg_ren.edit_rank < leg_copy.edit_rank

    # Camera RAW negative never gets Portrait lineage treatment
    raw_dng = parse_edit_lineage("PXL_20240615_183022123.RAW-02.ORIGINAL.dng")
    assert raw_dng.edit_rank == 0
    assert raw_dng.is_edited is False

    # Sidecar fallback for ~2 and .PORTRAIT when their own JSON is absent
    tilde_file = tmp_path / "PXL_20220513_232128071~2.jpg"
    tilde_file.write_bytes(b"edited")
    orig_json = _write_json(
        tmp_path / "PXL_20220513_232128071.jpg.supplemental-metadata.json",
        make_takeout_json(title="PXL_20220513_232128071.jpg", taken_ts=1652484088),
    )
    assert find_sidecar_json(tilde_file) == orig_json

    port_file = tmp_path / "PXL_20240615_183022123.PORTRAIT.jpg"
    port_file.write_bytes(b"portrait")
    port_orig_json = _write_json(
        tmp_path / "PXL_20240615_183022123.PORTRAIT.ORIGINAL.jpg.json",
        make_takeout_json(title="PXL_20240615_183022123.PORTRAIT.ORIGINAL.jpg", taken_ts=1718476222),
    )
    assert find_sidecar_json(port_file) == port_orig_json
