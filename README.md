# seamripper

Rips cut-ready pieces out of PDF sewing patterns.

The output is meant for Brother ScanNCut cutters.

## Status

Status: step 2. seamripper reads vector pattern PDFs, whose pieces are drawn as lines and
need no tracing. It checks every page's test square, and saves each piece true size to a
library. It lays the pieces you choose out on a 12x12 or 12x24 mat and writes the cut files.
Cut files are SVG for now; FCM export comes later.
Nothing here needs the cutter attached.

## Setup and usage

`flox activate` is the only setup step. It provides Python and uv and syncs the project's
virtual environment.

### Check the scale first

```sh
seamripper calibrate --out calibrate.svg
```

Cut `calibrate.svg` and measure it: each side should be exactly 100 mm.

### Import a pattern

```sh
seamripper import "Letter Goose Pattern.pdf"
```

This checks every page's test square, lists the pieces and the smallest mat each fits, and
saves them. If a test square is the wrong size (for example the PDF was printed "fit to page"
and saved again), import stops and saves nothing. The pattern's name comes from the file name
(`letter-goose-pattern`); pass `--name goose` to choose a shorter one.

### Look at and adjust pieces

```sh
seamripper pieces                      # everything in the library
seamripper pieces 15in                 # only the 15in pieces
seamripper allowance 15in/1-body --mm 5
seamripper allowance 15in/1-body --mm 0   # back to "included" (cut on the printed line)
seamripper mode leg --set cut          # cut the leg instead of tracing it by hand
```

A piece is chosen by any part of its id, such as `goose/15in/1-body`, `15in/2a` or `beak`. Every
matching piece is used.

### Cut

```sh
seamripper cut 15in/1-body 15in/2a --mat 12x24 --out goose.svg
```

This lays out every copy ("cut 2" gives one copy as printed and one mirrored), skips pieces
marked "trace by hand", and never rescales. If the pieces need more than one mat, it writes
`goose-1.svg`, `goose-2.svg` and so on, and says which pieces are on each. Cut the files at 100%.

### Sending to the cutter

The cutter stays plugged into bobbin, a small computer that runs the cutter bridge
(`seamripper-bridge`). bobbin must be switched on and on the Wi-Fi for these commands.

Once per Mac, get a token on bobbin with `seamripper-bridge add-laptop`, then:

```sh
seamripper cutter setup
```

It asks for the bridge address (`http://bobbin.local:8125` unless yours differs) and the token,
saves them in `~/Library/Application Support/seamripper/config.toml`, and checks the bridge.

```sh
seamripper cutter                                  # connected? ready? which machine
seamripper send goose-1.fcm                        # then press Start on the machine
seamripper scan --mat 12x12 --out mat.png          # --dpi 300 by default
```

seamripper doesn't write `.fcm` files yet (FCM export is the next milestone), so `send` needs
one made elsewhere for now.

`send` refuses a mat sent in the last 10 minutes; it asks before sending again, or pass
`--force`. Each command takes `--bridge URL` to use another bridge for one run.

### The library

Pieces are kept in `~/Documents/seamripper/Library`. Every command except `calibrate` takes
`--library PATH` to use another folder. Re-importing a pattern keeps each piece's allowance and mode.

Pattern PDFs are purchased, copyrighted files and are never committed. `.gitignore` excludes
`*.pdf`. The library and cut files are never committed either.
