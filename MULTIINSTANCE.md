# PrusaLink multi-instance

In the multi-instance mode, PrusaLink starts a separate instance for every
printer connected to a USB port of the host, so a single Raspberry Pi can
serve several printers.

## Setup

The multi-instance image is set up the same way as the regular one, with
these differences:

1. The manager does not connect to printers on the GPIO pins: it finds the
   printers by the udev device detection of Linux, which does not see them.
2. Cameras connect to the first instance only. To use a camera with each
   printer, move their configuration by hand (see [Cameras](#cameras)).
3. The instance manager, its web interface and the instances run under the
   user account. Root only prepares the directories at boot.

Each printer is recognized by its serial number and reached through its
`/dev/serial/by-id/` link, which keeps pointing to it after a reconnect.

Each instance has its own configuration file
`/var/lib/prusalink/prusalink<N>.ini` and its own data directory `/home/<username>/PrusaLink<N>`, where `<N>` is the
number of the printer. The data directory holds the printer settings
(`prusa_printer_settings.ini`) and the working files of the instance, such as
its PID file and the power panic file.

### Cameras

Assigning cameras to instances is a manual process for now:

1. Connect all the cameras you want to use and let them connect to the first
   instance.
2. Open the web interface of the first instance and save every camera under
   Cameras. This creates a configuration section for each camera in
   `prusa_printer_settings.ini` of the first instance.
3. Over SSH, open `/var/lib/prusalink/prusalink1.ini`.
4. Turn off the camera auto-detection of the first instance by adding this
   section to the file:
    ```ini
    [cameras]
    auto_detect = False
    ```
5. Open `/home/<username>/PrusaLink1/prusa_printer_settings.ini`.
6. Move the section of each camera to `prusa_printer_settings.ini` of the
   instance that should use it. The camera sections are named by hashes, their
   order is in the `[camera_order]` section.
7. Move the camera order entry of each camera as well. A `[camera_order]`
   section with a single camera looks like this:
    ```ini
    [camera_order]
    1 = asdfghjkl
    ```
8. After a reboot, the cameras are connected to the right instances.

## Running the manager

To run PrusaLink in the multi-instance mode, run `prusalink-manager start` as
the user that runs the instances and stores their data. The directories
`/run/prusalink` and `/var/lib/prusalink` have to exist and belong to that
user; the image makes them at boot. Without the image, make them as root
(again after every reboot for `/run/prusalink`):

```sh
install -d -o <username> -g <group> -m 755 /run/prusalink /var/lib/prusalink
```

The manager starts the instances by running `prusalink` from `PATH`, or from
the directory given by `-p`, such as `-p /home/<username>/.local/bin/`.

The manager of the images before 1.0.0 ran as root and kept its configuration
in `/etc/prusalink`. It is copied to `/var/lib/prusalink` on the first start,
the old files stay where they were.

The help output of `prusalink-manager --help`:

```
usage: prusalink-manager [-h] [-i] [-d] [-u USERNAME]
                         [-p PREPEND_EXECUTABLES_WITH]
                         {start,stop,clean,rescan} ...

Multi-instance suite for PrusaLink

positional arguments:
  {start,stop,clean,rescan}
                        Available commands
    start               Start the instance managing daemon
    stop                Stop any manager daemon running
    clean               Danger! cleans all PrusaLink multi-instance
                        configuration
    rescan              Notify the daemon a printer has been connected

options:
  -h, --help            show this help message and exit
  -i, --info            include log messages up to the INFO level
  -d, --debug           include log messages up to the INFO level
  -u USERNAME, --username USERNAME
                        Which users to use for running and storing everything
  -p PREPEND_EXECUTABLES_WITH, --prepend-executables-with PREPEND_EXECUTABLES_WITH
                        Environment variables and path to the executables
                        directory
```
