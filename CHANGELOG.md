<!--
SPDX-FileCopyrightText: 2026 European Centre for Medium-Range Weather Forecasts (ECMWF)
SPDX-License-Identifier: Apache-2.0
-->

# Changelog

All notable changes to this project are recorded in this file. Versions follow
Semantic Versioning (`MAJOR.MINOR.MICRO`).

## [0.1.0] - 2026-12-03

### Added

- Data source extension point in `hyve_flow.models`: subclass `DataSource` to build the
  init and main families of a reforecast suite, register it with `register_data_source`,
  and look it up by name with `get_data_source` or list all with
  `get_registered_data_sources` (#22).
- Tests for the data source registry (#26).
- REUSE compliance: `REUSE.toml`, `LICENSES/Apache-2.0.txt`, `NOTICE` and SPDX headers on
  every file that can carry one, checked by the `reuse` pre-commit hook (#24).
- `file_retrieval.py` tests: the 36 cases of the hyve-suites reforecast retrieval, plus
  end-to-end runs on small EFAS and GloFAS v5 shaped files for both the NCO and the xarray
  merge. They skip without the `scripts` dependency group, and the NCO ones without
  `ncecat` (#32).

### Changed

- `file_retrieval.py` now matches the hyve-suites reforecast retrieval
  (`scripts/retrieve_reforecast_data.py`), so a suite can switch to hyve-flow by changing
  only the script path. The command line options, config keys and output files are the
  same, with parallel workers, ECFS and local sources, an NCO or xarray merge, and a
  failure at the end that lists the failed dates (#32, closes #28).
- `file_retrieval.py` log lines now call valid dates "valid dates" (#32).
- The `scripts` dependency group gains `netCDF4` and `dask`, which the retrieval script
  needs for the xarray merge (#32).
- Licence metadata in `pyproject.toml` is an SPDX expression (`Apache-2.0`) with the
  licence files listed in `license-files`, which needs `setuptools>=77` to build (#24).
- The README says `--all-groups`, not `--all-extras`, because `dev`, `test` and `scripts`
  are dependency groups (#32).
- `.github/CODEOWNERS` makes the maintainers the owners of `.github/` and of `CODEOWNERS`
  itself (#30).
- Locked dependencies updated by dependabot: `certifi` 2026.10.18, `filelock` 4.2.1,
  `gitpython` 3.2.1, `python-discovery` 1.6.7, `urllib3` 2.8.0 and `virtualenv` 21.15.1
  (#25, #27).

### Fixed

- `file_retrieval.py` raises a clear error when a tar member cannot be extracted (#32).
- `file_retrieval.py` keeps the member order in the xarray merge. Sorting the file names put
  EFAS member 10 in ensemble position 2 (#32).
- `@register_data_source("name")` registers the class under the name it is given and
  rejects classes that are not `DataSource` subclasses with a `TypeError`. Before, the
  name was ignored (#26).
- Removed an unused import and a `noqa` from the retrieval tests, and annotated the
  org-managed `CODEOWNERS` file in `REUSE.toml`, so lint and `reuse lint` pass (#37).

## [0.0.1] - 2026-08-25

First node prototypes for reforecast: reusable pyflow building blocks taken from
hyve-suites (the reanalysis family and the `combine_files.py` and `file_retrieval.py` task
scripts), packaged as `hyve-flow` with CI workflows (#21).
