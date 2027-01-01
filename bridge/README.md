# seamripper-bridge

A small web service on bobbin (the Raspberry Pi 4 next to the cutter, Ubuntu Server) that sends
cut files to a Brother ScanNCut SDX125e and scans mats from it over USB. seamripper on the Mac
talks to it over the home network; the contract both sides follow is
[`contract/bridge-v1.yaml`](../contract/bridge-v1.yaml). The Mac does all the converting; the
bridge only moves files and images.

## Safety

- The bridge can make exactly these USB requests: the identify and ready reads, `FCMDOWNLOAD`
  (send a cut file), `PCSCAN` (scan a mat) and `@BCCL ACK`. Nothing passes other bytes or
  commands through. It never sends `FIRMUPDATE` or firmware data: the one function that writes
  to the cutter refuses it. Don't add a way to.
- Each cutter command (`identify`, `ready`, `send`, `scan`) is **off** until the owner switches
  it on in `/etc/seamripper-bridge/config.toml`, after saying yes to its first run. A command
  that's off answers `not_enabled`.
- **Send stays off.** The first send on the real machine happens only after FCM export exists
  and the owner says so (checklist step 10 below).
- Before every send or scan the bridge reads the ready byte and goes ahead only on a value in
  `ready_values` (today `1`, the Home screen).
- One job at a time across all laptops; a new scan waits 30 s after the last one finished; the
  same cut file sent again within 10 minutes is refused as `already_sent` unless forced.

## Install on bobbin

Every step here is run by the owner, by hand, on bobbin. Copy and paste them one at a time.

Already done on bobbin (2026-12-31): the udev rule `/etc/udev/rules.d/70-scanncut.rules` gives
group `scanncut` access to the cutter (`04f9:210f`, mode 0660). Check it's still there:

```sh
cat /etc/udev/rules.d/70-scanncut.rules
```

1. Install what Python needs to make a virtual environment, and libusb (usually already there):

   ```sh
   sudo apt install python3-venv libusb-1.0-0
   ```

2. Make the service user and put it in group `scanncut`, so it can open the cutter:

   ```sh
   sudo useradd --system --user-group --no-create-home --shell /usr/sbin/nologin seamripper-bridge
   sudo usermod -aG scanncut seamripper-bridge
   id seamripper-bridge
   ```

   `id` should list `scanncut`.

3. Get the code. Clone it as yourself with `gh` (no `sudo`; `gh` runs under your own login):

   ```sh
   gh repo clone ryansch/seamripper ~/seamripper
   ```

   The `sudo` steps below only read from this clone. The service doesn't use it once it's
   installed, because the virtual environment, config and unit are copies.

4. Make the virtual environment and install the bridge into it:

   ```sh
   sudo python3 -m venv /opt/seamripper-bridge
   sudo /opt/seamripper-bridge/bin/pip install ~/seamripper/bridge
   ```

   If `python3 -m venv` says `ensurepip is not available`, step 1 was skipped.

5. Make the config directory, owned by the service user, and copy the example config in. The
   example switches on `identify`, `ready` and `scan`; `send` stays off.

   ```sh
   sudo install -d -m 0750 -o seamripper-bridge -g seamripper-bridge /etc/seamripper-bridge
   sudo install -m 0644 ~/seamripper/bridge/deploy/config.example.toml /etc/seamripper-bridge/config.toml
   ```

   The tokens file is made by `add-laptop` (step 8). Run under sudo, the first `tokens.toml` it
   writes takes this directory's owner, so the service can read it. If you'd rather make it now,
   make it empty, owned by the service user, readable by nobody else:

   ```sh
   sudo install -m 0600 -o seamripper-bridge -g seamripper-bridge /dev/null /etc/seamripper-bridge/tokens.toml
   ```

6. Make the state directory (systemd also makes it at start, owned the same way):

   ```sh
   sudo install -d -m 0750 -o seamripper-bridge -g seamripper-bridge /var/lib/seamripper-bridge
   ```

7. Install the service and start it:

   ```sh
   sudo install -m 0644 ~/seamripper/bridge/deploy/seamripper-bridge.service /etc/systemd/system/seamripper-bridge.service
   sudo systemctl daemon-reload
   sudo systemctl enable --now seamripper-bridge
   systemctl status seamripper-bridge
   ```

   Its log: `journalctl -u seamripper-bridge -f`. It should say `Listening on http://0.0.0.0:8125`.

8. Make a token for each laptop. Names are lowercase letters, digits and dashes:

   ```sh
   sudo /opt/seamripper-bridge/bin/seamripper-bridge add-laptop ryan
   ```

   It shows the token once. On that Mac, run `seamripper cutter setup` and paste it in.
   `list-laptops` shows the names; `remove-laptop <name>` takes a token away. Token changes
   apply at once, with no restart.

### Switching a command on

Edit the config, then restart (the config is read at start; a bad one stops the service with
one sentence in the log saying what's wrong):

```sh
sudo nano /etc/seamripper-bridge/config.toml
sudo systemctl restart seamripper-bridge
```

### Updating

```sh
cd ~/seamripper && gh repo sync
sudo /opt/seamripper-bridge/bin/pip install --force-reinstall --no-deps ~/seamripper/bridge
sudo systemctl restart seamripper-bridge
```

A stop or restart waits for a running send or scan to finish first (up to 6 minutes; a
400 dpi 12x24 scan takes over a minute). Jobs still queued behind it are dropped.
To quit at once anyway, send a second stop: when running `serve` in a terminal, press Ctrl-C
again (the log says so); under systemd, `sudo systemctl kill seamripper-bridge`. Quitting
mid-send means the cutter may have received the mat: check its screen before sending again.

## Trying it with no cutter

`serve --fake-cutter` runs the real server with a pretend cutter, so the Mac side can be tried
with no machine. It prints `Using a fake cutter: nothing is sent over USB.` On the Mac, from the
repository root, with a config of your own (the default path doesn't exist there, which means
every command is off):

```sh
cat > /tmp/bridge.toml <<'TOML'
state_dir = "/tmp/bridge-state"
tokens = "/tmp/bridge-tokens.toml"
enabled = ["identify", "ready", "send", "scan"]
TOML
flox activate -- env PYTHONPATH=bridge/src python -m seamripper_bridge.cli add-laptop --config /tmp/bridge.toml mac
flox activate -- env PYTHONPATH=bridge/src python -m seamripper_bridge.cli serve --config /tmp/bridge.toml --fake-cutter --host 127.0.0.1
```

`serve` also takes `--port N` (default the config's `port`, 8125). It stops on Ctrl-C or
SIGTERM, after any running job; a second Ctrl-C quits at once.

## Tests

On the Mac, from the repository root:

```sh
flox activate -- pytest bridge/tests -q
```

No test opens real USB: they all use the fake cutter.

## Manual hardware checklist

Nothing below runs without the owner's yes before its first run. Do the steps in order, one at
a time, with the owner at the cutter. Write down what each one shows.

**Before any scan or send, the cutter must be on its Home screen.** The ready byte reads `1`
on other screens too, so the bridge can't tell; the cutter refuses instead, and that comes back
as `cutter_not_ready` ("Go to the Home screen on the cutter and try again").

1. **Health.** From the Mac: `curl http://bobbin.local:8125/v1/health`. Expect
   `{"server_version": "...", "contract": "1"}`.
2. **No kernel driver on the cutter.** On bobbin, with the cutter on: `lsusb -tv`. The
   cutter's interface (`ID 04f9:210f`) shows no driver: `Driver=[none]`, or `Driver=` with
   nothing after it on older versions of lsusb. If a driver is bound, stop and
   find out why before going on.
3. **Cutter status.** From the Mac: `seamripper cutter` (or `curl -H "Authorization: Bearer
   <token>" http://bobbin.local:8125/v1/cutter`). Expect connected, ready, model and serial.
4. **Cutter switched off.** Switch the cutter off, then ask for its status with the `curl`
   form of step 3: expect `"connected": false`. Switch it on, wait for the Home screen, ask
   again: `"connected": true`.
5. **Power-cycle while idle (stale USB handle).** With the service running and idle (after step
   3 has opened the cutter), switch the cutter off and on, wait for the Home screen, then run
   `seamripper cutter` (or the `curl` form of step 3). Expect connected and ready, with no
   restart of the service. If it says
   the cutter stopped answering, note it: the bridge should find the cutter again by itself.
6. **12x12 at 200 dpi.** Load the 12x12 mat, Home screen:
   `seamripper scan --mat 12x12 --dpi 200 --out scan-12x12-200.png`. Expect 2336 x 2353 (or a
   few more rows), grid edge to edge.
7. **The 30 s pause after a scan.** Straight after step 6 finishes, run the same scan again.
   Expect at once "The cutter needs a moment after a scan. Try again in N seconds." and nothing
   moving: the bridge refuses before touching the cutter. (Back-to-back scans on the cutter
   itself once left it stuck until power-cycled; this pause is what prevents that.)
8. **12x24 at 300 dpi.** Load the 12x24 mat, Home screen, more than 30 s after the last scan:
   `seamripper scan --mat 12x24 --dpi 300 --out scan-12x24-300.png`. Expect 3504 x 7130 (or a
   few more rows), grid edge to edge including the far corner.
9. **12x24 at 400 dpi: read speed on the Pi.** Same mat, Home screen, more than 30 s later:
   `time seamripper scan --mat 12x24 --dpi 400 --out scan-12x24-400.png`. This is 133 MB,
   read in 4096-byte USB reads. On the record (2026-12-31, a laptop's own test) the cutter
   answered after 59 s and the data was done by 66 s. Note the total time, and the bridge's
   peak memory from `systemctl status seamripper-bridge` (it holds the image once, about
   133 MB). Expect 4672 x 9507.
10. **The first send.** Only after FCM export exists **and the owner says yes**. Add `"send"`
    to `enabled`, restart the service, Home screen, paper on the mat. Send the 100 mm
    calibration square: `seamripper send calibrate.fcm`. Record the cutter's reply: the job's
    `cutter_reply` (`curl -H "Authorization: Bearer <token>"
    http://bobbin.local:8125/v1/sends/<job id>`) holds the reply line as text, or the error
    says what went wrong. The bridge doesn't log the raw reply bytes; if they're needed byte
    for byte, that takes a USB capture on bobbin (for example usbmon), with its own yes.
    Then send it again: expect it refused as already sent ("That mat was already sent to the
    cutter ..."). Only with the owner's yes, `--force` it and confirm the cutter shows a second
    object.
