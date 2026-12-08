# PanSim – Spatial Assignment

This repository contains the scripts and supplementary datasets
used for the national-scale spatial assignment pipeline developed
as part of my MSc thesis, "Building a national-scale population
for an agent-based model".

The pipeline includes GHSL-based residential assignment,
point-of-interest processing, workplace assignment,
commuting calibration and the preparation of location links
for PanSim.

## Data availability

Due to their file sizes, the larger input datasets are
distributed separately through GitHub Releases.

Download the required archives from:

https://github.com/Tomo404/Pansim_spatial_assignment/releases/tag/v1.0

The following archives are available:

- `raw_agents.zip`
- `raw_boundaries.zip`
- `raw_ghsl.zip`
- `ghsl_cells_county.zip`

Additional reference files and scripts are available
directly in the repository.

## Required directory structure

Before running the scripts, organize the downloaded files
according to the following directory structure:

```text
pansim_ghsl_residence_assignment/
|
|-- data/
|   |-- raw_agents/
|   |-- raw_boundaries/
|   |-- raw_ghsl/
|   |-- reference/
|   |-- zora_reference/
|   |
|   |-- pansim_reference/
|       |-- config/
|       |-- examples/
|       |-- format_specs/
|
|-- outputs/
|   |-- ghsl_cells_baranya/
|   |-- ghsl_cells_bacs_kiskun/
|   |-- ghsl_cells_bekes/
|   |-- ghsl_cells_budapest/
|   |-- ...
|
|-- scripts/
```

## Setup instructions

1. Download or clone this repository.
2. Download the supplementary archives from the v1.0 release.
3. Create the `data` and `outputs` directories.
4. Extract `raw_agents.zip`, `raw_boundaries.zip` and
   `raw_ghsl.zip` into their corresponding directories
   under `data/`.
5. Move the `reference` directory into `data/`.
6. Extract `zora_reference.zip` into `data/zora_reference/`.
7. Create the `data/pansim_reference/` directory and move
   the `config`, `examples` and `format_specs` directories
   into it.
8. Extract any compressed JSON example files inside
   `data/pansim_reference/examples/`.
9. Extract `ghsl_cells_county.zip` into `outputs/` so that
   the individual county directories are located directly
   inside `outputs/`.
10. Keep the `scripts` directory in the project root.

Avoid creating additional nested directories during extraction.

## Directory descriptions

| Directory | Description |
|---|---|
| `data/raw_agents/` | National synthetic agent population |
| `data/raw_boundaries/` | Previously generated household and agent datasets |
| `data/raw_ghsl/` | GHSL raster and OpenStreetMap datasets |
| `data/reference/` | Supplementary reference datasets |
| `data/zora_reference/` | Reference materials from the previous work of Vass Zóra |
| `data/pansim_reference/` | Original PanSim configurations, examples and format specifications |
| `outputs/` | Processed GHSL cells and generated pipeline outputs |
| `scripts/` | Python scripts used throughout the spatial assignment pipeline |

## Notes

The scripts represent successive development, processing,
validation and optimization stages of the research project.

Some scripts correspond to earlier experimental approaches
and are retained for documentation purposes.

Not all intermediate outputs are included in this repository
due to their file sizes.

The final location-link datasets are intended for further
integration into PanSim rather than direct execution as
a complete epidemic simulation.
