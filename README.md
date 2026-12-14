# PrusaLink

PrusaLink connects the 8-bit Prusa 3D printers (MK2.5, MK2.5S, MK3, MK3S and
MK3S+) to [Prusa Connect](https://connect.prusa3d.com/), so you can control
and monitor your printer from anywhere. It runs on a Raspberry Pi attached to
the printer, or on any Linux computer connected to it over USB.

PrusaLink also has a local web interface,
[Prusa-Link-Web](https://github.com/prusa3d/Prusa-Link-Web), for printing and
managing files without Prusa Connect.

## Supported printers and the MMU

PrusaLink needs the printer firmware 3.14.0 or newer.

The printer firmware talks only to the one MMU firmware version it was
released with, so update both together:

| Printer firmware | MMU firmware |
|------------------|--------------|
| 3.14.0           | 3.0.2        |
| 3.14.1           | 3.0.3        |

The MMU firmware 3.0.4 is meant for the Buddy printers and does not work with
these. The MMU firmware 1.0.6 does not work with them either. With any other
version the printer shows an error and leaves the MMU off; PrusaLink then sees
the printer without the MMU.

Turn the MMU on in the printer menu; PrusaLink then reports it to Prusa
Connect with its firmware version and five slots, and passes on the active
slot, what the MMU is doing and its errors. PrusaLink notices the MMU turned
on or off within half a minute, without a restart.

The MMU firmware 3 runs on the MMU3 and the MMU2S. Prusa supports the MMU3
with the MK3S and MK3S+ officially; the MMU2S with the MK3S or MK2.5S should
work as well. The firmware of the MK2.5 and MK3 reports an MMU too, so
PrusaLink handles it the same way, but these setups are not officially
supported.

## Setup

The easiest way is the ready-made SD card image for the Raspberry Pi; follow
the [setup guide](https://help.prusa3d.com/guide/prusalink-and-prusa-connect-mk3-s-_221744).

### Login

To log into the console of the image, use the default credentials (unless
you changed them):

```
username: jo
password: raspberry
```

The image asks you to change this password at the first login, unless you
set your own in Raspberry Pi Imager. `sudo` asks for the password of the
user, the image does not allow it without one.

### Configuring PrusaLink on the SD card

To configure PrusaLink on an SD card made from our image, put your
`prusalink.ini` or `prusa_printer_settings.ini` into the boot partition of the
card (the only one Windows and macOS show). They are copied to their default
locations on the next boot.

## Installing on your own system

### Hardware

Follow the setup guide above to prepare the printer. The Raspberry Pi pins
work on regular (non-Zero) Pis too, through Dupont jumper cables; just make
sure they make proper contact with the Einsy board. A USB connection works
as well, which makes PrusaLink usable on almost any Linux system. The
Raspberry Pi is the reference platform, so the instructions below are for
Debian based systems.

On a Pi, prepare the micro SD card the usual way, a Lite image is enough
(here is a [video guide](https://www.youtube.com/watch?v=ntaXWS8Lk34)).

### UART over the GPIO pins

On some Raspberry Pis the main UART is used for Bluetooth, which would leave
the printer to the mini UART, and that does not work. To disable Bluetooth,
add these lines to `config.txt` in the boot partition of the Pi:

```ini
[all]
enable_uart=1
dtoverlay=disable-bt
```

### Installation

PrusaLink needs the libcap headers to name its OS threads. Git and pip are
needed for the installation, pigpio only for the Raspberry Pi GPIO pins.

```bash
sudo apt install git python3-pip pigpio libcap-dev libmagic1 libturbojpeg0 libatlas-base-dev python3-numpy libffi-dev libopenblas0

# On other distributions (e.g. Ubuntu) the library is called libturbojpeg
# instead of libturbojpeg0

# For the Raspberry Pi camera module; pre-installed on Raspberry Pi OS
# images since September 2022
sudo apt install -y python3-libcamera --no-install-recommends

pip install PrusaLink

# Or install the development version from GitHub
pip install git+https://github.com/prusa3d/gcode-metadata.git
pip install git+https://github.com/prusa3d/Prusa-Link.git
```

### Permission denied

The user running PrusaLink has to be a member of the **dialout** group to
access the serial port. Add it with

```bash
sudo usermod -a -G dialout <username>
```

then log out and in again.

## Configuration

PrusaLink is configured by command line arguments and configuration files.
The default configuration file is `/etc/prusalink/prusalink.ini`; it is not
created automatically. All the options are documented in
[`prusa/link/data/prusalink.ini`](prusa/link/data/prusalink.ini), the
arguments in `prusalink --help` (see [Usage](#usage)).

The `prusa_printer_settings.ini` file is created by the PrusaLink setup
wizard. You can also download it from the printer settings in Prusa Connect
once your printer is registered.

### Access on port 80

To serve the web interface on the default port 80, either start PrusaLink as
root and configure the user it switches to once the web server is up, or run
it as a normal user on port 8080 (or any other) and redirect port 80 to it:

```bash
# use -i to limit the rule to one interface
iptables -t nat -A PREROUTING -p tcp --dport 80 -j REDIRECT --to-port 8080
```

PrusaLink advertises itself on the local network, so PrusaSlicer finds it
under Physical Printers -> Browse. To advertise port 80, the instance has to
reach itself on it, so add a similar redirect on the loopback interface:

```bash
iptables -t nat -I OUTPUT -p tcp -o <loopback device name> -d localhost --dport 80 -j REDIRECT --to-ports 8080
```

### Running behind a reverse proxy

If your proxy changes the URI path, set the `X-Forwarded-Prefix` header.
PrusaLink uses it to build the correct URLs of the web interface.

### Multiple printers

To connect more printers to a single Raspberry Pi, see
[MULTIINSTANCE.md](MULTIINSTANCE.md).

## Usage

The `prusalink` executable controls the daemon: by default it starts the
daemon in the background and exits. Use `-f` to run PrusaLink in the
foreground of your terminal instead. `prusalink --help` shows all the
options:

```
usage: prusalink [-h] [-f] [-c <file>] [-p <FILE>] [-a <ADDRESS>] [-t <PORT>]
                 [-I] [-s <PORT>] [-n PRINTER_NUMBER] [-i] [-d]
                 [-l MODULE_LOG_LEVEL] [--profile] [--version]
                 [command]

PrusaLink daemon.

positional arguments:
  command               daemon action (start|stop|restart|status) (default:
                        start)

options:
  -h, --help            show this help message and exit
  -f, --foreground      run as script on foreground
  -c <file>, --config <file>
                        path to config file (default:
                        /etc/prusalink/prusalink.ini)
  -p <FILE>, --pidfile <FILE>
                        path to pid file
  -a <ADDRESS>, --address <ADDRESS>
                        IP listening address (host or IP)
  -t <PORT>, --tcp-port <PORT>
                        TCP/IP listening port
  -I, --link-info       /link-info debug page
  -s <PORT>, --serial-port <PORT>
                        Serial (printer's) port or 'auto'
  -n PRINTER_NUMBER, --printer-number PRINTER_NUMBER
                        Multi-instance printer number to show in wizard
  -i, --info            more verbose logging level INFO is set
  -d, --debug           DEBUG logging level is set
  -l MODULE_LOG_LEVEL, --module-log-level MODULE_LOG_LEVEL
                        sets the log level of any submodule(s). use
                        <module_path>=<log_level>
  --profile             Use cProfile for profiling application.
  --version             Print out version info and exit
```

## Power panic recovery

When PrusaLink prints a file itself (not from the printer's SD card), it
keeps the position of the print in the `power_panic` file in its data
directory (the home directory by default, see `power_panic_file` in
`prusalink.ini`). After a power loss, the printer offers to continue the print
from there. The file is deleted when the print ends. An empty or damaged file,
which a power loss can leave behind, is ignored and deleted when PrusaLink
starts, so it never prevents PrusaLink from starting.

## Messages on the printer display

PrusaLink shows its state on the printer display: "PrusaLink OK." and the
IP address of its web interface when everything works, otherwise the most
important problem followed by "see <IP address>". The web interface explains
the problem in more detail. The network messages are:

| Message             | Meaning |
|---------------------|---------|
| No network hardware | There is no Ethernet or Wi-Fi device. |
| No usable NIC       | The network device is not connected to a network. |
| No LAN access       | The device has no IP address. |
| Connect unreachable | Prusa Connect cannot be reached, usually because DNS does not work or there is no connection to the Internet. |
| Connect no response | The connection to Prusa Connect fails, Prusa Connect does not answer in time, or it answers with a server error (5xx). |
| Error bad token     | The printer is not registered in Prusa Connect, or its token is not valid anymore. |
| Connect error 4xx   | Prusa Connect refuses the requests of the printer. |

Short network outages are not shown, a network message appears only after
the problem lasts for 20 seconds. It does not beep unless you turn on
`network_error_chime` in the `[printer]` section of
`prusa_printer_settings.ini`.

If the network messages keep coming and going on a Raspberry Pi Zero, the
Wi-Fi is the usual cause. The Pi Zero supports only 2.4 GHz Wi-Fi, so a
router that uses the same network name for 2.4 GHz and 5 GHz and tries to move
the clients to 5 GHz (band steering) keeps disconnecting it. Use a 2.4 GHz
only network, or tell NetworkManager to stay on 2.4 GHz:

```bash
sudo nmcli connection modify "<your Wi-Fi name>" 802-11-wireless.band bg
```

## Development

How to run PrusaLink from the source, run the tests and send changes is
described in [CONTRIBUTING.md](CONTRIBUTING.md). The changes between the
versions are in the [ChangeLog](ChangeLog).

## License

PrusaLink is licensed under the GNU General Public License, version 3 only
(`GPL-3.0-only`); see [LICENSE](LICENSE).
