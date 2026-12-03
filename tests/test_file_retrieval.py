# SPDX-FileCopyrightText: 2026 European Centre for Medium-Range Weather Forecasts (ECMWF)
# SPDX-License-Identifier: Apache-2.0

"""Unit tests for ``hyve_flow/scripts/file_retrieval.py``.

The script is a standalone task script with its own dependencies (the ``scripts``
dependency group). Without them these tests skip instead of failing.
"""

import concurrent.futures as cf
import functools
import importlib
import logging
import multiprocessing
import os
import shutil
import subprocess as sp
import sys
import tarfile
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

for _dependency in ("annotated_types", "conflator", "dask", "earthkit.time", "netCDF4", "numpy", "pydantic", "xarray"):
    pytest.importorskip(_dependency, reason="the `scripts` dependency group is not installed")

np = importlib.import_module("numpy")
xr = importlib.import_module("xarray")
rd = importlib.import_module("hyve_flow.scripts.file_retrieval")


@pytest.fixture(autouse=True)
def _run_in_tmp_path(monkeypatch, tmp_path):
    """Member files are downloaded relative to the working directory; keep them out of the repo."""
    monkeypatch.chdir(tmp_path)


class TestReferenceDates:
    @pytest.mark.parametrize("bracket_size", [0, 1, 2, 4, 10])
    def test_uses_configured_bracket_size(self, bracket_size):
        sequence = Mock()
        sequence.bracket.return_value = [date(2023, 1, 1)]

        result = rd.get_reference_dates(sequence, date(2023, 1, 2), bracket_size)

        assert result == [date(2023, 1, 1)]
        sequence.bracket.assert_called_once_with(date(2023, 1, 2), bracket_size, strict=False)


class TestReforecastData:
    def test_uses_bracket_size_field(self):
        config = SimpleNamespace(
            target_file="data/{number}.tar",
            sequence_key="test",
            hindcast_years=1,
            data_source="ecfs",
            number=[0],
            output_dir="output",
            base_date=date(2023, 1, 1),
            bracket_size=4,
            overwrite=False,
            remapping={},
        )

        retriever = rd.ReforecastData(config)

        assert retriever.bracket_size == 4
        assert not hasattr(retriever, "date_bracket_size")

    def test_existing_output_is_skipped_without_overwrite(self, monkeypatch, tmp_path):
        output = tmp_path / "output" / "20230101" / "20220101.nc"
        output.parent.mkdir(parents=True)
        output.touch()
        config = SimpleNamespace(
            target_file="data/{number}.tar",
            sequence_key="test",
            hindcast_years=1,
            data_source="ecfs",
            number=[0],
            output_dir=str(tmp_path / "output"),
            base_date=date(2023, 1, 1),
            bracket_size=4,
            overwrite=False,
            remapping={},
        )
        retriever = rd.ReforecastData(config)
        executor = _ImmediateExecutor()
        monkeypatch.setattr(rd.Sequence, "from_resource", lambda _: _Sequence())
        monkeypatch.setattr(rd.cf, "ProcessPoolExecutor", lambda **_: executor)
        monkeypatch.setattr(rd.cf, "as_completed", lambda futures: futures)
        process_one = Mock()
        monkeypatch.setattr(rd, "_process_one", process_one)

        retriever.download()

        process_one.assert_not_called()

    def test_existing_output_is_submitted_with_overwrite(self, monkeypatch, tmp_path):
        output = tmp_path / "output" / "20230101" / "20220101.nc"
        output.parent.mkdir(parents=True)
        output.touch()
        config = SimpleNamespace(
            target_file="data/{number}.tar",
            sequence_key="test",
            hindcast_years=1,
            data_source="ecfs",
            number=[0],
            output_dir=str(tmp_path / "output"),
            base_date=date(2023, 1, 1),
            bracket_size=4,
            overwrite=True,
            remapping={},
        )
        retriever = rd.ReforecastData(config)
        executor = _ImmediateExecutor()
        monkeypatch.setattr(rd.Sequence, "from_resource", lambda _: _Sequence())
        monkeypatch.setattr(rd.cf, "ProcessPoolExecutor", lambda **_: executor)
        monkeypatch.setattr(rd.cf, "as_completed", lambda futures: futures)
        monkeypatch.setattr(rd, "_process_one", Mock())

        retriever.download()

        assert len(executor.submitted) == 1

    def test_failed_retrieval_raises_after_all_dates(self, monkeypatch, tmp_path):
        config = SimpleNamespace(
            target_file="data/{number}.tar",
            sequence_key="test",
            hindcast_years=2,
            data_source="ecfs",
            number=[0],
            output_dir=str(tmp_path / "output"),
            base_date=date(2023, 1, 1),
            bracket_size=4,
            overwrite=False,
            remapping={},
        )
        retriever = rd.ReforecastData(config)
        executor = _ImmediateExecutor(error=FileNotFoundError("missing tar"))
        monkeypatch.setattr(rd.Sequence, "from_resource", lambda _: _Sequence())
        monkeypatch.setattr(rd.cf, "ProcessPoolExecutor", lambda **_: executor)
        monkeypatch.setattr(rd.cf, "as_completed", lambda futures: futures)

        with pytest.raises(RuntimeError, match="2 reforecast dates.*20210101"):
            retriever.download()

        assert len(executor.submitted) == 2


class TestFetchRemote:
    def test_ecfs_copies_with_ecp_into_target_dir(self, monkeypatch, tmp_path):
        def ecp(cmd, check):
            assert cmd[0] == "ecp" and check
            open(cmd[2], "wb").close()

        monkeypatch.setattr(rd.sp, "run", ecp)

        result = rd._fetch_remote("ecfs", "archive/data.tar", str(tmp_path))

        assert result == str(tmp_path / "data.tar")

    def test_missing_source_output_raises(self, monkeypatch, tmp_path):
        monkeypatch.setattr(rd.sp, "run", Mock())

        with pytest.raises(FileNotFoundError, match="expected file"):
            rd._fetch_remote("ecfs", "archive/data.tar", str(tmp_path))

    def test_failed_ecp_is_raised(self, monkeypatch, tmp_path):
        failure = rd.sp.CalledProcessError(1, "ecp")
        monkeypatch.setattr(rd.sp, "run", Mock(side_effect=failure))

        with pytest.raises(rd.sp.CalledProcessError):
            rd._fetch_remote("ecfs", "archive/data.tar", str(tmp_path))


class TestCli:
    def test_conflator_cli_retrieves_with_mocked_ecp(self, monkeypatch, tmp_path):
        target = tmp_path / "downloaded.tar"

        def ecp(cmd, check):
            with open(cmd[2], "wb") as file:
                file.write(b"archive")

        run = Mock(side_effect=ecp)
        monkeypatch.setattr(rd.sp, "run", run)

        class Retriever:
            def __init__(self, config):
                self.config = config

            def download(self, n_workers):
                assert n_workers == 2
                assert rd._fetch_remote(self.config.data_source, "remote/archive.tar", target) == str(target)

        monkeypatch.setattr(rd, "ReforecastData", Retriever)
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "retrieve_data.py",
                "--target-file",
                "remote/{number}.tar",
                "--output",
                str(tmp_path),
                "--data-source",
                "ecfs",
                "--ncpus",
                "2",
            ],
        )

        rd.main()

        run.assert_called_once_with(["ecp", "remote/archive.tar", str(target)], check=True)
        assert target.read_bytes() == b"archive"


class _Sequence:
    def bracket(self, *_args, **_kwargs):
        return [date(2023, 1, 1)]


class _ImmediateExecutor:
    def __init__(self, error=None):
        self.submitted = []
        self.error = error

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def submit(self, *_args, **_kwargs):
        future = _CompletedFuture(self.error)
        self.submitted.append(future)
        return future


class _CompletedFuture:
    def __init__(self, error=None):
        self.error = error

    def result(self):
        if self.error:
            raise self.error
        return []


class TestParseEnsembleRange:
    def test_none_is_empty(self):
        assert rd.parse_ensemble_range(None) == []

    def test_single_int_string_is_inclusive_range_from_zero(self):
        assert rd.parse_ensemble_range("3") == [0, 1, 2, 3]

    def test_single_int_is_inclusive_range_from_zero(self):
        assert rd.parse_ensemble_range(3) == [0, 1, 2, 3]

    def test_hyphenated_range_is_inclusive(self):
        assert rd.parse_ensemble_range("2-5") == [2, 3, 4, 5]

    def test_comma_separated_list(self):
        assert rd.parse_ensemble_range("0,2,4") == [0, 2, 4]

    def test_comma_separated_list_tolerates_whitespace(self):
        assert rd.parse_ensemble_range("0, 2, 4") == [0, 2, 4]

    def test_invalid_input_raises(self):
        with pytest.raises(ValueError):
            rd.parse_ensemble_range("abc")


class TestParseIsodate:
    @pytest.mark.parametrize("value", ["2023-01-01", "20230101"])
    def test_supported_formats(self, value):
        assert rd.parse_isodate(value) == date(2023, 1, 1)

    def test_invalid_date_raises(self):
        with pytest.raises(ValueError):
            rd.parse_isodate("not-a-date")


class TestParseRemapping:
    def test_none_returns_empty_dict(self):
        assert rd.parse_remapping(None) == {}

    def test_dict_is_returned_unchanged(self):
        mapping = {"dis": "discharge"}
        assert rd.parse_remapping(mapping) == mapping

    def test_string_pairs_are_parsed(self):
        assert rd.parse_remapping("a:b,c:d") == {"a": "b", "c": "d"}

    def test_string_pairs_are_stripped(self):
        assert rd.parse_remapping(" a : b ") == {"a": "b"}

    def test_invalid_pair_raises(self):
        with pytest.raises(ValueError):
            rd.parse_remapping("no-colon-here")

    def test_invalid_type_raises(self):
        with pytest.raises(ValueError):
            rd.parse_remapping(42)


class TestFetchRemoteLocal:
    def test_copies_file_to_target(self, tmp_path):
        source = tmp_path / "source.nc"
        source.write_text("data")
        target = tmp_path / "downloaded" / "member.nc"
        target.parent.mkdir()

        result = rd._fetch_remote("local", str(source), str(target))

        assert target.read_text() == "data"
        assert result == os.path.realpath(str(target))

    def test_missing_source_raises(self, tmp_path):
        target = tmp_path / "member.nc"
        with pytest.raises(sp.CalledProcessError):
            rd._fetch_remote("local", str(tmp_path / "missing.nc"), str(target))

    def test_unsupported_source_raises(self, tmp_path):
        with pytest.raises(ValueError):
            rd._fetch_remote("bogus", "some/path", str(tmp_path / "out"))


class TestDownloadAndExtractLocal:
    def test_direct_netcdf_files_are_yielded_per_member(self, tmp_path):
        source_dir = tmp_path / "source"
        source_dir.mkdir()
        for number in range(3):
            (source_dir / f"p{number:02d}").mkdir()
            (source_dir / f"p{number:02d}" / "dis.nc").write_text(f"member-{number}")

        template = str(source_dir / "p{number:02d}" / "dis.nc")
        output_dir = tmp_path / "20060705"

        files = list(rd._download_and_extract(str(output_dir), template, "local", members=[0, 1, 2]))

        assert len(files) == 3
        contents = {Path(f).read_text() for f in files}
        assert contents == {"member-0", "member-1", "member-2"}
        for f in files:
            assert os.path.dirname(f) == str(output_dir)

    def test_tarball_is_still_extracted(self, tmp_path):
        source_dir = tmp_path / "source"
        source_dir.mkdir()
        member_file = source_dir / "dis_stations.nc"
        member_file.write_text("tar-content")
        tar_path = source_dir / "EGR20260705_2006070500_dis.tar"
        with tarfile.open(tar_path, "w") as tar:
            tar.add(member_file, arcname="dis_stations.nc")

        output_dir = tmp_path / "20060705"
        files = list(rd._download_and_extract(str(output_dir), str(tar_path), "local"))

        assert len(files) == 1
        assert Path(files[0]).read_text() == "tar-content"
        # the downloaded copy of the tarball itself is cleaned up after extraction
        assert not os.path.exists(output_dir / tar_path.name)


class TestProcessOneOutput:
    """A merge only ever leaves a complete file under the final name."""

    @staticmethod
    def _config():
        return SimpleNamespace(
            target_file="data/{number}.nc",
            data_source="local",
            number=[0],
            remapping={},
        )

    @pytest.fixture
    def member(self, monkeypatch, tmp_path):
        member = tmp_path / "member.nc"
        member.write_text("member")
        monkeypatch.setattr(rd, "_download_and_extract", lambda *args, **kwargs: iter([str(member)]))
        monkeypatch.setattr(rd.shutil, "which", lambda name: "/usr/bin/ncecat")
        return member

    def test_successful_merge_is_moved_to_the_final_name(self, monkeypatch, tmp_path, member):
        outname = str(tmp_path / "20130405.nc")
        written = []

        def merge(files, target, remapping):
            written.append(target)
            with open(target, "w") as f:
                f.write("merged")

        monkeypatch.setattr(rd, "_merge_with_nco", merge)

        rd._process_one("20130405", self._config(), None, None, outname)

        assert written == [outname + ".tmp"]
        assert Path(outname).read_text() == "merged"
        assert not os.path.exists(outname + ".tmp")

    def test_killed_merge_leaves_no_file_under_the_final_name(self, monkeypatch, tmp_path, member):
        outname = str(tmp_path / "20130405.nc")

        def killed_merge(files, target, remapping):
            with open(target, "w") as f:
                f.write("header only")
            raise sp.CalledProcessError(-9, "ncecat")

        monkeypatch.setattr(rd, "_merge_with_nco", killed_merge)

        with pytest.raises(sp.CalledProcessError):
            rd._process_one("20130405", self._config(), None, None, outname)

        assert not os.path.exists(outname)
        assert not os.path.exists(outname + ".tmp")
        assert not member.exists()


class _InlineExecutor:
    """Run each submitted job at once in this process, so ``_process_one`` itself is exercised."""

    def __init__(self):
        self.submitted = []

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def submit(self, fn, *args, **kwargs):
        future = cf.Future()
        self.submitted.append(args)
        try:
            future.set_result(fn(*args, **kwargs))
        except Exception as exc:  # noqa: BLE001 - mirrors a real future, which stores any failure
            future.set_exception(exc)
        return future


def _two_valid_dates_config(output_dir, target_file="data/{number}.tar"):
    """Reference date 20230101 with two hindcast years: valid dates 20210101 and 20220101."""
    return SimpleNamespace(
        target_file=target_file,
        sequence_key="test",
        hindcast_years=2,
        data_source="local",
        number=[],
        output_dir=str(output_dir),
        base_date=date(2023, 1, 1),
        bracket_size=4,
        overwrite=False,
        remapping={},
    )


def _patch_download(monkeypatch, executor):
    monkeypatch.setattr(rd.Sequence, "from_resource", lambda _: _Sequence())
    monkeypatch.setattr(rd.cf, "ProcessPoolExecutor", lambda **_: executor)


class TestUnextractableTarMember:
    @staticmethod
    def _make_tar(path, member_name):
        member_file = path.parent / member_name
        member_file.write_text("content")
        with tarfile.open(path, "w") as tar:
            tar.add(member_file, arcname=member_name)

    @staticmethod
    def _extractfile_returns_none_for(monkeypatch, member_name):
        original = tarfile.TarFile.extractfile

        def extractfile(self, member):
            name = member if isinstance(member, str) else member.name
            return None if name == member_name else original(self, member)

        monkeypatch.setattr(rd.tarfile.TarFile, "extractfile", extractfile)

    def test_member_without_a_file_object_raises_a_clear_error(self, monkeypatch, tmp_path):
        tar_path = tmp_path / "source" / "20210101.tar"
        tar_path.parent.mkdir()
        self._make_tar(tar_path, "broken.nc")
        self._extractfile_returns_none_for(monkeypatch, "broken.nc")

        with pytest.raises(RuntimeError, match=r"broken\.nc.*20210101\.tar"):
            list(rd._download_and_extract("20210101", str(tar_path), "local"))

    def test_download_lists_the_valid_date_in_the_final_error(self, monkeypatch, tmp_path, caplog):
        source = tmp_path / "source"
        source.mkdir()
        self._make_tar(source / "20210101.tar", "broken.nc")
        self._make_tar(source / "20220101.tar", "good.nc")
        self._extractfile_returns_none_for(monkeypatch, "broken.nc")
        merged = []

        def merge(files, target, remapping):
            merged.append(target)
            with open(target, "w") as f:
                f.write("merged")

        monkeypatch.setattr(rd.shutil, "which", lambda name: None)
        monkeypatch.setattr(rd, "_merge_with_xarray", merge)
        executor = _InlineExecutor()
        _patch_download(monkeypatch, executor)
        config = _two_valid_dates_config(tmp_path / "output", str(source / "{valid_date:%Y%m%d}.tar"))

        with (
            caplog.at_level(logging.ERROR, logger="reforecast_retriever"),
            pytest.raises(RuntimeError, match=r"1 reforecast dates: 20210101$"),
        ):
            rd.ReforecastData(config).download()

        assert any("broken.nc" in record.getMessage() for record in caplog.records)
        assert len(executor.submitted) == 2
        assert merged == [str(tmp_path / "output" / "20230101" / "20220101.nc.tmp")]
        assert (tmp_path / "output" / "20230101" / "20220101.nc").read_text() == "merged"
        assert not (tmp_path / "output" / "20230101" / "20210101.nc").exists()


class TestMainExitsNonZeroOnPartialFailure:
    def test_other_dates_still_run_and_main_raises(self, monkeypatch, tmp_path):
        calls = []

        def process_one(name, config, ref_date, valid_date, outname):
            calls.append(valid_date)
            if valid_date.year == 2021:
                raise FileNotFoundError("missing tar")
            with open(outname, "w") as f:
                f.write("merged")
            return []

        monkeypatch.setattr(rd, "_process_one", process_one)
        executor = _InlineExecutor()
        _patch_download(monkeypatch, executor)
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "retrieve_data.py",
                "--target-file",
                "remote/{number}.tar",
                "--output",
                str(tmp_path / "output"),
                "--base-date",
                "20230101",
                "--hindcast-years",
                "2",
            ],
        )

        with pytest.raises(RuntimeError, match=r"1 reforecast dates: 20210101$"):
            rd.main()

        assert sorted(calls) == [date(2021, 1, 1), date(2022, 1, 1)]
        assert (tmp_path / "output" / "20230101" / "20220101.nc").read_text() == "merged"
        assert not (tmp_path / "output" / "20230101" / "20210101.nc").exists()


class TestDownloadLogging:
    def test_names_valid_dates_as_valid_dates(self, monkeypatch, tmp_path, caplog):
        def process_one(name, config, ref_date, valid_date, outname):
            if valid_date.year == 2021:
                raise FileNotFoundError("missing tar")
            return []

        monkeypatch.setattr(rd, "_process_one", process_one)
        _patch_download(monkeypatch, _InlineExecutor())
        config = _two_valid_dates_config(tmp_path / "output")

        with caplog.at_level(logging.INFO, logger="reforecast_retriever"), pytest.raises(RuntimeError):
            rd.ReforecastData(config).download()

        messages = [record.getMessage() for record in caplog.records]
        assert "Successfully processed valid date 20220101 (reference date 20230101)." in messages
        assert "Error processing valid date 20210101 (reference date 20230101): missing tar" in messages
        assert not any("processed reference date" in message for message in messages)


class TestNoneGuards:
    def test_number_null_means_no_members(self):
        assert rd.parse_ensemble_range(None) == []
        assert rd.AppConfig(target_file="a", output_dir="o", number=None).number == []

    def test_number_absent_uses_default_of_eleven_members(self):
        assert rd.AppConfig(target_file="a", output_dir="o").number == list(range(11))

    @pytest.mark.parametrize("members", [None, []])
    def test_download_and_extract_without_members_fetches_the_path_once(self, tmp_path, members):
        source = tmp_path / "source.nc"
        source.write_text("data")

        files = list(rd._download_and_extract(str(tmp_path / "20060705"), str(source), "local", members=members))

        assert files == [str(tmp_path / "20060705" / "source.nc")]

    def test_base_date_null_is_none(self):
        assert rd.AppConfig(target_file="a", output_dir="o", base_date=None).base_date is None

    def test_base_date_absent_is_none(self):
        assert rd.AppConfig(target_file="a", output_dir="o").base_date is None

    @pytest.mark.parametrize("extra", [{}, {"base_date": None}], ids=["absent", "null"])
    def test_download_without_base_date_uses_today(self, monkeypatch, tmp_path, extra):
        class _Today(date):
            @classmethod
            def today(cls):
                return cls(2023, 1, 1)

        seen = []

        class RecordingSequence:
            def bracket(self, base_date, *_args, **_kwargs):
                seen.append(base_date)
                return []

        config = rd.AppConfig(target_file="a", output_dir=str(tmp_path / "output"), **extra)
        monkeypatch.setattr(rd, "date", _Today)
        monkeypatch.setattr(rd.Sequence, "from_resource", lambda _: RecordingSequence())

        rd.ReforecastData(config).download()

        assert seen == [date(2023, 1, 1)]
        assert (tmp_path / "output" / "20230101").is_dir()


# --- End-to-end runs of ``main()`` on tiny real netCDF files -----------------------------------------------------
#
# Fake archives are written under ``tmp_path`` in the layouts seen for EFAS (one ECFS tar per member) and GloFAS v5
# (local ``p<NN>/results/dis.nc`` files). Everything the script does is real: ``main()`` with a config file and CLI
# options, the earthkit-time sequence, the process pool, ``cp``, tar extraction and the merge with NCO or xarray.
# Only the ``ecp`` binary is a stand-in: a shell script on ``PATH`` that copies from a directory standing in for ECFS,
# so the ``sp.run(["ecp", ...])`` call itself is exercised, in the pool's child processes too.

STEPS = 4
EXPECTED_OUTPUT_FILES = [
    "20180101.nc",
    "20180105.nc",
    "20180109.nc",
    "20190101.nc",
    "20190105.nc",
    "20190109.nc",
]
# ref date 20200105 with bracket_size=1 on ecmwf-4days gives these reference dates; valid years are 2018 and 2019
REFERENCE_DATES = [date(2020, 1, 1), date(2020, 1, 5), date(2020, 1, 9)]
VALID_YEARS = [2018, 2019]
EFAS_DIMS = {"ObsID": np.array(["A", "B", "C"])}
GLOFAS_DIMS = {"lat": np.array([50.0, 49.9]), "lon": np.array([8.0, 8.1, 8.2])}

HAS_NCECAT = shutil.which("ncecat") is not None
MERGE_TOOLS = [
    "xarray",
    pytest.param("nco", marks=pytest.mark.skipif(not HAS_NCECAT, reason="NCO `ncecat` is not on PATH")),
]

FAKE_ECP = """#!/bin/sh
# Stand-in for ecp: ec:/<path> is read from $FAKE_ECFS_ROOT/<path>.
echo "$1" >> "$FAKE_ECFS_ROOT/ecp-calls.log"
src="$1"
case "$src" in
ec:/*) src="$FAKE_ECFS_ROOT/${src#ec:/}" ;;
esac
exec cp "$src" "$2"
"""


def _expected_values(valid, member, shape):
    """Every (valid date, member, step, point) gets its own value: ``DDYYMSSP`` read as a sum of weighted parts."""
    steps = np.arange(STEPS).reshape((STEPS,) + (1,) * len(shape))
    points = np.arange(int(np.prod(shape))).reshape(shape)
    return valid.day * 100000 + (valid.year - 2000) * 10000 + member * 1000 + steps * 10 + points


def _write_member_file(path, valid, member, dims):
    """One member's ``dis(time, <dims>)``: ``STEPS`` six-hourly steps from the valid date."""
    path.parent.mkdir(parents=True, exist_ok=True)
    shape = tuple(len(values) for values in dims.values())
    times = (np.datetime64(valid) + np.arange(STEPS) * np.timedelta64(6, "h")).astype("datetime64[ns]")
    xr.Dataset(
        {"dis": (("time", *dims), _expected_values(valid, member, shape))},
        coords={"time": times, **dims},
    ).to_netcdf(path)


def _write_efas_archive(tmp_path, members):
    """``HS<ref>.<year>.<member>.dis_stations.tar``, each holding ``HS<ref>/<year>/<member>/dis_stations.nc``."""
    for ref in REFERENCE_DATES:
        for year in VALID_YEARS:
            for member in range(members):
                inner = f"HS{ref:%Y%m%d}/{year}/{member}/dis_stations.nc"
                built = tmp_path / "build" / inner
                _write_member_file(built, date(year, ref.month, ref.day), member, EFAS_DIMS)
                tar_path = (
                    tmp_path / "ecfs" / "emos" / "efas" / "efhc" / f"{ref:%Y/%m/%d}"
                    / f"HS{ref:%Y%m%d}.{year}.{member}.dis_stations.tar"
                )  # fmt: skip
                tar_path.parent.mkdir(parents=True, exist_ok=True)
                with tarfile.open(tar_path, "w") as tar:
                    tar.add(built, arcname=inner)


def _efas_config(tmp_path, members):
    _write_efas_archive(tmp_path, members)
    return f"""\
data_source: ecfs
target_file: "ec:/emos/efas/efhc/{{reference_date:%Y/%m/%d}}/HS{{reference_date:%Y%m%d}}.{{valid_date:%Y}}.{{number:d}}.dis_stations.tar"
sequence_key: ecmwf-4days
number: {members - 1}
steps: 46
hindcast_years: 2
bracket_size: 1
remapping:
  ObsID: station
"""  # noqa: E501


def _glofas_v5_config(tmp_path, members):
    root = tmp_path / "glofas_reforecast_5.0" / "workdir"
    for ref in REFERENCE_DATES:
        for year in VALID_YEARS:
            valid = date(year, ref.month, ref.day)
            for member in range(members):
                member_dir = root / f"{ref:%Y%m%d}" / f"{valid:%Y%m%d}" / f"EGR{ref:%Y%m%d}_{valid:%Y%m%d}00"
                _write_member_file(member_dir / f"p{member:02d}" / "results" / "dis.nc", valid, member, GLOFAS_DIMS)
    return f"""\
data_source: local
target_file: "{root}/{{reference_date:%Y%m%d}}/{{valid_date:%Y%m%d}}/EGR{{reference_date:%Y%m%d}}_{{valid_date:%Y%m%d}}00/p{{number:02d}}/results/dis.nc"
sequence_key: ecmwf-4days
number: {members - 1}
steps: 46
hindcast_years: 2
bracket_size: 1
remapping:
"""  # noqa: E501


def _use_tools(monkeypatch, tmp_path, merge):
    """Put the fake ``ecp`` on ``PATH``; with ``merge="xarray"`` the PATH holds nothing else but ``cp``, so no ncecat."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    ecp = bin_dir / "ecp"
    ecp.write_text(FAKE_ECP)
    ecp.chmod(0o755)
    real_path = os.environ["PATH"]
    cp = shutil.which("cp", path=real_path)
    assert cp is not None
    (bin_dir / "cp").symlink_to(cp)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{real_path}" if merge == "nco" else str(bin_dir))
    assert (shutil.which("ncecat") is not None) == (merge == "nco")
    monkeypatch.setenv("FAKE_ECFS_ROOT", str(tmp_path / "ecfs"))
    (tmp_path / "ecfs").mkdir(exist_ok=True)
    # Child processes must see the PATH set above whatever the platform's default start method is.
    monkeypatch.setattr(
        rd.cf,
        "ProcessPoolExecutor",
        functools.partial(cf.ProcessPoolExecutor, mp_context=multiprocessing.get_context("fork")),
    )
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    return work


def _run_main(monkeypatch, tmp_path, config_text):
    config = tmp_path / "config.yaml"
    config.write_text(config_text)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "file_retrieval.py",
            "-f",
            str(config),
            "--base-date",
            "20200105",
            "--output",
            str(tmp_path / "output"),
            "--ncpus",
            "2",
        ],
    )
    rd.main()
    return tmp_path / "output"


def _assert_merged_files(output, dims, members, renamed=None):
    """The output holds exactly the expected files, with each member's values at its ``ensemble`` position."""
    assert sorted(os.listdir(output)) == ["20200105"]
    merged_dir = output / "20200105"
    assert sorted(os.listdir(merged_dir)) == EXPECTED_OUTPUT_FILES  # no .tmp or *_remapped.nc beside them

    dim_names = [(renamed or {}).get(name, name) for name in dims]
    shape = tuple(len(values) for values in dims.values())
    for name in EXPECTED_OUTPUT_FILES:
        valid = datetime.strptime(name, "%Y%m%d.nc").date()
        with xr.open_dataset(merged_dir / name) as ds:
            ds.load()
        assert set(ds.data_vars) == {"dis"}
        assert ds["dis"].dims == ("ensemble", "time", *dim_names)
        assert ds.sizes["ensemble"] == members
        assert ds.sizes["time"] == STEPS
        for original, new in (renamed or {}).items():
            assert original not in ds.dims and original not in ds.variables
            assert new in ds.dims
        for dim_name, values in zip(dim_names, dims.values()):
            np.testing.assert_array_equal(ds[dim_name].values, values)
        expected_times = (np.datetime64(valid) + np.arange(STEPS) * np.timedelta64(6, "h")).astype("datetime64[ns]")
        np.testing.assert_array_equal(ds["time"].values, expected_times)
        for member in range(members):
            np.testing.assert_array_equal(
                ds["dis"].isel(ensemble=member).values,
                _expected_values(valid, member, shape),
                err_msg=f"{name} {member}",
            )


def _assert_nothing_left_over(work):
    """Downloaded tars, extracted members and merge temporaries are removed (empty directories stay: known)."""
    assert [str(p.relative_to(work)) for p in work.rglob("*") if p.is_file()] == []


def _assert_merge_log(capfd, merge):
    out = capfd.readouterr().out
    assert ("Using xarray to merge" in out) == (merge == "xarray")
    assert ("using NCO it to merge" in out) == (merge == "nco")


class TestEndToEnd:
    @pytest.mark.parametrize("merge", MERGE_TOOLS)
    def test_efas_ecfs_tars_one_per_member(self, monkeypatch, tmp_path, capfd, merge):
        config = _efas_config(tmp_path, members=3)
        work = _use_tools(monkeypatch, tmp_path, merge)

        output = _run_main(monkeypatch, tmp_path, config)

        _assert_merged_files(output, EFAS_DIMS, members=3, renamed={"ObsID": "station"})
        # spot check against literal numbers: 20190105, member 2, step 3, second station
        with xr.open_dataset(output / "20200105" / "20190105.nc") as ds:
            assert ds["dis"].isel(ensemble=2, time=3, station=1).item() == 692031
        calls = (tmp_path / "ecfs" / "ecp-calls.log").read_text().split()
        assert len(calls) == 18  # 3 reference dates x 2 years x 3 members
        assert "ec:/emos/efas/efhc/2020/01/05/HS20200105.2019.2.dis_stations.tar" in calls
        _assert_nothing_left_over(work)
        _assert_merge_log(capfd, merge)

    @pytest.mark.parametrize("merge", MERGE_TOOLS)
    def test_glofas_v5_local_files_one_per_member(self, monkeypatch, tmp_path, capfd, merge):
        config = _glofas_v5_config(tmp_path, members=3)
        work = _use_tools(monkeypatch, tmp_path, merge)

        output = _run_main(monkeypatch, tmp_path, config)

        _assert_merged_files(output, GLOFAS_DIMS, members=3)
        with xr.open_dataset(output / "20200105" / "20190105.nc") as ds:
            assert ds["dis"].isel(ensemble=2, time=3, lat=1, lon=2).item() == 692035
        assert not (tmp_path / "ecfs" / "ecp-calls.log").exists()  # local source: ecp is never called
        _assert_nothing_left_over(work)
        _assert_merge_log(capfd, merge)

    @pytest.mark.parametrize("merge", MERGE_TOOLS)
    def test_efas_eleven_members_keep_their_ensemble_position(self, monkeypatch, tmp_path, merge):
        """The suite's default is ``number: 10``, that is members 0 to 10, where string order differs from numeric."""
        config = _efas_config(tmp_path, members=11)
        _use_tools(monkeypatch, tmp_path, merge)

        output = _run_main(monkeypatch, tmp_path, config)

        _assert_merged_files(output, EFAS_DIMS, members=11, renamed={"ObsID": "station"})
