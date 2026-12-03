<!--
SPDX-FileCopyrightText: 2026 European Centre for Medium-Range Weather Forecasts (ECMWF)
SPDX-License-Identifier: Apache-2.0
-->

# Hyve Flow

Reusable [pyflow](https://github.com/ecmwf/pyflow) suite-building components for
hydrological verification workflows. The package is consumed as a library by suite
repositories such as `hyve-suites`, which import `hyve_flow` at suite-build time to
assemble ecFlow nodes and tasks.

## Installation

hyve-flow needs Python 3.11 or later and is published on PyPI as `hyve-flow`; the import
name is `hyve_flow`:

```shell
pip install hyve-flow
pip install hyve-flow==0.1.0     # pin a release
```

To install a release, branch or commit straight from GitHub instead:

```shell
pip install git+https://github.com/ecmwf/hyve-flow@0.1.0
```

`pyflow` needs the `ecflow` Python bindings, which are not distributed on PyPI. At ECMWF
they come from the ecflow module (`module load ecflow`); elsewhere, install ecFlow
separately and make its Python bindings importable.

The dependencies of the task scripts are a `uv` dependency group (`scripts`), not a package
extra, so `pip install hyve-flow[scripts]` does not work. To get them for local work, clone
the repository and run `uv sync --group scripts` (see Development below).

## Development

The project uses [uv](https://docs.astral.sh/uv/) for dependency management. The
interpreter is pinned by `.python-version` and the resolved dependency set is committed
in `uv.lock`, so an environment can be reproduced with:

```shell
uv sync                 # core dependencies only
uv sync --all-groups    # plus the dev, test and scripts dependency groups
```

Run anything inside that environment with `uv run`:

```shell
uv run python -c "import hyve_flow; print(hyve_flow.__version__)"
uv run pytest
```

`uv lock` regenerates the lock file after changing dependencies in `pyproject.toml`.

### Running the tests

`pyflow` needs the `ecflow` Python bindings, which are not distributed on PyPI. Tests
that build pyflow nodes skip when the bindings are unavailable. At ECMWF they come from
the ecflow module, which sets `ECFLOW_DIR` for pyflow to discover:

```shell
module load ecflow
uv run pytest
```

### Installing without uv

For environments that already provide their own interpreter and dependencies (CI images,
conda environments), the standard editable install works too:

```shell
pip install -e .
```

## Dependencies and the task environment

The package declares two separate sets of dependencies, because two separate environments
are involved:

- **Required dependencies** (`pyflow-workflow-generator`, `pyflow-wellies`) are what
  `import hyve_flow` needs — the environment in which a suite definition is *built*.
- **The `scripts` dependency group** mirrors what the task scripts under
  `hyve_flow/scripts/` import (`xarray`, `netCDF4`, `dask`, `earthkit-*`, `conflator`,
  `pydantic`, `hydro-verification`). It exists for working on those scripts locally;
  building a suite does not need it.

Those task scripts are deployed as files and run on the execution host, inside an
environment provisioned separately by the wellies tool store. `hyve_flow` is deliberately
*not* part of that environment, and so declares no console entry points — the scripts are
located as package data via `importlib.resources.files("hyve_flow.scripts")` rather than
installed as commands.

## Task scripts

### file_retrieval.py

Fetches EFAS or GloFAS reforecast ensemble members, either from ECFS with `ecp` or from
local paths. Tarballs are unpacked, and the members are merged into one netCDF file per
valid date along an `ensemble` dimension. The merge uses NCO `ncecat` if it is on `PATH`
and xarray otherwise. Dimensions and variables can optionally be renamed with `remapping`.

The suite-style call is:

```shell
file_retrieval.py -f config.yaml --base-date YYYYMMDD --ncpus N --output DIR
```

The config file takes the same keys as the command line options: `target_file`,
`data_source` (`ecfs` or `local`), `base_date`, `sequence_key`, `number`, `hindcast_years`,
`bracket_size`, `overwrite`, `remapping`, `output_dir`, `ncpus` and `log_level`. The
`target_file` template can use `{reference_date}`, `{valid_date}` and `{number}`.

Output is written to `{output}/{base:%Y%m%d}/{valid:%Y%m%d}.nc`. Existing files are
skipped unless `overwrite` is set. Every valid date is tried, and the script exits with a
non-zero status if any of them failed, listing the failed dates.

At run time the script needs the packages in the PEP 723 block at the top of the file
(the `scripts` group has them), `ecp` for the `ecfs` source, and optionally `ncecat`
(`module load nco`). Its tests skip without the `scripts` group, and the NCO tests also
skip without `ncecat`.

## Licence

hyve-flow is licensed under the Apache Licence, Version 2.0; see [LICENSE](LICENSE) and
[NOTICE](NOTICE), which also carry ECMWF's intergovernmental notice. Every file declares its
copyright and licence with [SPDX](https://spdx.dev) tags following the
[REUSE](https://reuse.software) specification, which `reuse lint` checks in pre-commit.
