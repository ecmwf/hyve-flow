#! /usr/bin/env python3

# SPDX-FileCopyrightText: 2026 European Centre for Medium-Range Weather Forecasts (ECMWF)
# SPDX-License-Identifier: Apache-2.0

# /// script
# requires-python = ">=3.11"
# dependencies = [
#   "annotated-types",
#   "conflator",
#   "dask",
#   "earthkit-time==0.1.8",
#   "netCDF4",
#   "pydantic",
#   "xarray",
# ]
# ///
import concurrent.futures as cf
import logging
import os
import shutil
import subprocess as sp
import sys
import tarfile
from collections.abc import Iterator
from datetime import date, datetime
from typing import Any, Literal

import xarray as xr
from annotated_types import Annotated
from conflator import CLIArg, ConfigModel, Conflator
from earthkit.time import Sequence
from pydantic import AfterValidator, Field

logger = logging.getLogger("reforecast_retriever")


def parse_ensemble_range(entry: Any) -> list[int]:
    if entry is None:
        return []
    try:
        number_int = int(entry)
        return list(range(number_int + 1))
    except (ValueError, TypeError):
        if "-" in entry:
            start, end = map(int, entry.split("-"))
            return list(range(start, end + 1))
        elif "," in entry:
            return [int(num.strip()) for num in entry.split(",")]
        else:
            raise ValueError(
                "Invalid format for number. Use an integer, a range (e.g., '0-10'), "
                "or a comma-separated list (e.g., '0,1,2')."
            )


def get_reference_dates(sequence: Sequence, base_date: date, bracket_size: int) -> list[date]:
    """Return the sequence dates surrounding ``base_date``."""
    return sequence.bracket(base_date, bracket_size, strict=False)


def parse_isodate(entry: str | None) -> date | None:
    if entry is None:
        return None
    try:
        return date.fromisoformat(entry)
    except ValueError:
        try:
            return datetime.strptime(entry, "%Y-%m-%d").date()
        except ValueError:
            try:
                return datetime.strptime(entry, "%Y%m%d").date()
            except ValueError:
                raise ValueError(
                    "Invalid date format. Use 'YYYY-MM-DD' or 'YYYYMMDD', or check date.fromisoformat and "
                    f"python={sys.version_info}."
                )


def parse_remapping(entry: str | dict | None) -> dict:
    if entry is None:
        return {}
    elif isinstance(entry, dict):
        return entry
    elif isinstance(entry, str):
        remaps = {}
        for pair in entry.split(","):
            try:
                original, new = pair.split(":")
                remaps[original.strip()] = new.strip()
            except ValueError:
                raise ValueError(f"Invalid remapping pair '{pair}'. Use 'original:new' format.")
        return remaps
    else:
        raise ValueError("Remapping must be a string or a dictionary.")


class AppConfig(ConfigModel):
    target_file: Annotated[
        str,
        CLIArg("--target-file"),
        Field(
            description=(
                "Target file for EFAS data to retrieve. Can contain "
                "template strings using common dataset keys in the name."
            ),
            examples=[
                "HS{reference_date:%Y%m%d}/{valid_date:%Y%m%d}.{number:%d}.dis_stations.nc",
                "/data/{reference_date:%Y%m%d}/{valid_date:%Y%m%d}/p{number:02d}/results/dis.nc",
            ],
        ),
    ]
    data_source: Annotated[
        Literal["ecfs", "local"],
        CLIArg("--data-source"),
        Field(
            description=(
                "Which data source to retrieve data from. 'ecfs' retrieves "
                "tarballs from ECFS with 'ecp'; 'local' copies files "
                "(tarballs or direct netCDF files) from the local filesystem."
            )
        ),
    ] = "ecfs"
    base_date: Annotated[
        str | None,
        CLIArg("--base-date"),
        Field(
            description="base date for the reforecast reference dates to retrieve.",
            examples=[
                "2023-01-01",
                "20230101",
            ],
        ),
        AfterValidator(parse_isodate),
    ] = None
    sequence_key: Annotated[
        str,
        CLIArg("--earthkit-sequence"),
        Field(description="Key to use to retrieve day sequence from earthkit"),
    ] = "ecmwf-4days"
    number: Annotated[
        str | int | None,
        CLIArg("--number"),
        Field(
            description="Number of ensemble members to retrieve",
            examples=[
                "10",
                "0-10",
                "0,1,2,3,4,5,6,7,8,9,10",
            ],
        ),
        AfterValidator(parse_ensemble_range),
    ] = 10
    hindcast_years: Annotated[
        int,
        CLIArg("--hindcast-years"),
        Field(description="How many years of data to retrieve"),
    ] = 20
    bracket_size: Annotated[
        int,
        CLIArg("--bracket-size"),
        Field(
            description=(
                "Size of the bracket, in days, to use to retrieve reference dates, before and after <base-date>."
            )
        ),
    ] = 4
    overwrite: Annotated[
        bool,
        CLIArg("--overwrite"),
        Field(description="Whether to overwrite existing files or not"),
    ] = False
    remapping: Annotated[
        str | dict | None,
        CLIArg("--remapping"),
        Field(
            description=(
                "Remapping to apply to the data. Can be a string with comma separated remaps pairs,"
                "predefined remapping, or a dictionary with the remapping parameters. "
                "Left-hand side name must exist in the original dataset."
            )
        ),
        AfterValidator(parse_remapping),
    ] = None
    output_dir: Annotated[
        str,
        CLIArg("--output"),
        Field(description="Where to store the output of this data download"),
    ]
    ncpus: Annotated[
        int,
        CLIArg("--ncpus"),
        Field(description="Number of CPUs to use for parallel processing"),
    ] = 1
    log_level: Annotated[
        Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"],
        CLIArg("--log-level"),
        Field(description=("Logging level to use. Can be one of 'DEBUG', 'INFO', 'WARNING', 'ERROR', or 'CRITICAL'.")),
    ] = "INFO"


def _fetch_remote(data_source: str, path: str, target: str = ".") -> str:
    if data_source not in ("ecfs", "local"):
        raise ValueError(f"Unsupported data source: {data_source}")

    try:
        target_path = os.path.realpath(target)
        if os.path.isdir(target_path) or target in ("", "."):
            output = os.path.join(target_path, os.path.basename(path))
        else:
            output = target_path
        if data_source == "ecfs":
            sp.run(["ecp", path, output], check=True)
        else:
            sp.run(["cp", "-r", path, output], check=True)
    except Exception as exc:
        logger.error(f"Failed to retrieve data from {data_source} for path {path} with error: {exc}")
        raise

    output = os.path.realpath(output)
    if not os.path.isfile(output):
        raise FileNotFoundError(f"Data source did not create expected file: {output}")
    return output


def _download_and_extract(
    name: str, template: str, data_source: str, members: list[int] | None = None, **kwargs: Any
) -> Iterator[str]:
    members = [] if members is None else members
    to_process: list[int | None]
    if len(members) == 0:
        to_process = [None]
    else:
        to_process = list(members)
    os.makedirs(name, exist_ok=True)
    previous = ""
    for number in to_process:
        path = template.format(number=number, **kwargs)
        if path == previous:
            logger.debug(f"Path {path} is the same as previous path, skipping download for number={number}.")
            break
        previous = path
        # Per-member suffix keeps the local download name unique even when the
        # source template reuses the same basename for every ensemble member
        # (e.g. a fixed "dis.nc" filename disambiguated only by its parent dir).
        suffix = "" if number is None else f".{number:02d}"
        output_file = os.path.join(name, os.path.basename(path) + suffix)
        if not os.path.exists(output_file):
            logger.info(f"Retrieving data from {data_source} for path {path} and saving to {output_file}...")
            _fetch_remote(data_source, path, output_file)
        else:
            logger.info(f"File {output_file} already exists, skipping retrieval.")

        if tarfile.is_tarfile(output_file):
            # Opens the file and checks if the number of files is expected (EFAS=1, GLOFAS=11)
            with tarfile.open(output_file) as tar:
                files = [m for m in tar.getmembers() if m.isfile()]
                assert len(files) in [1, len(members)], (
                    f"Expected 1 or {len(members)} files in the tar, but found {len(files)}."
                )
                logger.info(f"Extracting {len(files)} files from {output_file}...")
                for file in files:
                    output_reforecast_file = os.path.join(name, file.name)
                    dname = os.path.dirname(os.path.realpath(output_reforecast_file))
                    os.makedirs(dname, exist_ok=True)
                    # If all is expected, extracts the files in the same directory as it was downloaded
                    extracted = tar.extractfile(file)
                    if extracted is None:
                        raise RuntimeError(f"Cannot extract member '{file.name}' from tar {output_file}.")
                    with open(output_reforecast_file, "wb") as f:
                        f.write(extracted.read())
                    logger.debug(f"Created file {output_reforecast_file}")
                    yield output_reforecast_file
            os.remove(output_file)
        else:
            logger.debug(f"{output_file} is not a tarball, using it directly as an ensemble member file.")
            yield output_file


def _process_one(name: str, config: Any, ref_date: date, valid_date: date, outname: str) -> list[str]:
    ensemble_files = [
        ens_file
        for ens_file in _download_and_extract(
            name,
            config.target_file,
            config.data_source,
            config.number,
            reference_date=ref_date,
            valid_date=valid_date,
        )
    ]
    # A killed merge must not leave a file under outname: the next run would
    # skip it as already retrieved. The suffix keeps it out of `*.nc` globs.
    tmp_outname = outname + ".tmp"
    try:
        if shutil.which("ncecat") is not None:
            logger.info("using NCO it to merge the ensemble files.")
            _merge_with_nco(ensemble_files, tmp_outname, config.remapping)
        else:
            logger.info("Using xarray to merge the ensemble files.")
            _merge_with_xarray(ensemble_files, tmp_outname, config.remapping)
        os.replace(tmp_outname, outname)
    except Exception as e:
        logger.error(f"Error merging ensemble files for valid date {valid_date}: {e}")
        if os.path.exists(tmp_outname):
            os.remove(tmp_outname)
        for file in ensemble_files:
            logger.debug(f"Removing temporary file {file}...")
            os.remove(file)
        raise
    return ensemble_files


def _merge_with_nco(ensemble_files: list[str], outname: str, remapping: dict) -> None:
    cmd = f"ncecat -O --cnk_csh 1000000000 --no_tmp_fl -h -u ensemble -o {outname} " + " ".join(ensemble_files)
    logger.debug(f"Running NCO command: \n{cmd}")
    try:
        sp.run(
            cmd,
            shell=True,
            check=True,
            timeout=3600,
            stdout=sp.PIPE,
            stderr=sp.STDOUT,
        )
    except sp.CalledProcessError as e:
        logger.error(f"NCO command failed with return code {e.returncode} and output:\n{e.output.decode()}")
        raise
    except sp.TimeoutExpired as e:
        logger.error(f"NCO command timed out after {e.timeout} seconds with output:\n{e.output.decode()}")
        raise
    logger.info("NCO command succeeded")
    if remapping:
        with xr.open_dataset(outname, mode="r") as ds:
            ds = ds.rename(remapping)
            ds.chunk({"time": 1, "ensemble": 1}).to_netcdf(outname.replace(".nc", "_remapped.nc"))
        shutil.move(outname.replace(".nc", "_remapped.nc"), outname)


def _merge_with_xarray(ensemble_files: list[str], outname: str, remapping: dict) -> None:
    all_ds = []
    # Keep the order members were fetched in, as the NCO path does: sorting the names as
    # strings puts EFAS member 10 (".../10/dis_stations.nc") before member 2.
    for i, fname in enumerate(ensemble_files):
        all_ds.append(xr.open_dataset(fname, chunks={"time": 1}).expand_dims(ensemble=[i]).rename(remapping))
    outds = xr.concat(
        all_ds,
        dim="ensemble",
        combine_attrs="override",
        compat="override",
        coords="all",
    )
    outds.chunk({"time": 1, "ensemble": 1}).to_netcdf(outname)


class ReforecastData:
    def __init__(self, config: AppConfig):
        self.target_file = config.target_file
        self.sequence_key = config.sequence_key
        self.hindcast = config.hindcast_years
        self.data_source = config.data_source
        self.number = config.number
        self.output_dir = config.output_dir
        self.base_date = config.base_date
        self.bracket_size = config.bracket_size
        self.overwrite = config.overwrite
        self.remapping = config.remapping

    def download(self, n_workers: int = 1) -> None:
        sequence = Sequence.from_resource(self.sequence_key)
        if not self.base_date:
            base_date = date.today()
        else:
            base_date = self.base_date
        reference_dates = get_reference_dates(sequence, base_date, self.bracket_size)

        # Loops over each year to retrieve the reforecast for each year
        merged_output = f"{self.output_dir}/{base_date:%Y%m%d}"
        os.makedirs(merged_output, exist_ok=True)
        failed = []
        for ref_date in reference_dates:
            years = range(ref_date.year - self.hindcast, ref_date.year)
            with cf.ProcessPoolExecutor(max_workers=n_workers) as executor:
                fut2date = {}
                for year in years:
                    valid_date = date(year, ref_date.month, ref_date.day)
                    outname = f"{merged_output}/{valid_date:%Y%m%d}.nc"
                    if os.path.exists(outname) and not self.overwrite:
                        logger.info(f"File {outname} already exists, skipping download.")
                        continue
                    fut2date[
                        executor.submit(
                            _process_one,
                            valid_date.strftime("%Y%m%d"),
                            self,
                            ref_date,
                            valid_date,
                            outname,
                        )
                    ] = valid_date
                for future in cf.as_completed(fut2date.keys()):
                    done = fut2date[future]
                    ensemble_files = []
                    try:
                        ensemble_files = future.result()
                        logger.info(
                            f"Successfully processed valid date {done:%Y%m%d} (reference date {ref_date:%Y%m%d})."
                        )
                    except Exception as e:  # noqa: BLE001 - any failure is recorded and raised after the other dates
                        logger.error(
                            f"Error processing valid date {done:%Y%m%d} (reference date {ref_date:%Y%m%d}): {e}"
                        )
                        failed.append(done)
                    finally:
                        for file in ensemble_files:
                            logger.debug(f"Removing temporary file {file}...")
                            if os.path.exists(file):
                                os.remove(file)
        # Keep retrieving the other dates first, so a rerun only fetches the failures.
        if failed:
            raise RuntimeError(
                f"Failed to retrieve {len(failed)} reforecast dates: "
                + ", ".join(f"{d:%Y%m%d}" for d in sorted(failed))
            )


def main() -> None:
    config = Conflator(app_name="retrieve_reforecast_data", model=AppConfig).load()
    logging.basicConfig(
        level=config.log_level,
        format="%(name)s@%(asctime)s:%(processName)s [%(levelname)s] %(message)s",
        datefmt="%H:%M:%S",
        handlers=[logging.StreamHandler(sys.stdout)],
        force=True,
    )
    logger.info("Starting reforecast data retrieval with configuration:")
    logger.info(config)
    reforecast = ReforecastData(config)
    reforecast.download(n_workers=config.ncpus)


if __name__ == "__main__":
    main()
