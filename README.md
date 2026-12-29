# seamripper

Rips cut-ready pieces out of PDF sewing patterns.

The output is meant for Brother ScanNCut cutters.

## Status

Status: milestone 0, calibration only. The tool writes a 100 mm calibration square so you can
check that cuts come out at true physical scale.

## Setup and usage

`flox activate` is the only setup step. It provides Python and uv and syncs the project's
virtual environment.

```sh
flox activate
seamripper calibrate --out calibrate.svg
```

Cut `calibrate.svg` and measure it: each side should be exactly 100 mm.

Pattern PDFs are purchased, copyrighted files and are never committed. `.gitignore` excludes
`*.pdf`.
