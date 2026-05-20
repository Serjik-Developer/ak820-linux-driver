# AK820 Linux Driver

Userspace Linux controller for the Ajazz / Evision AK820 keyboard (`320f:505b`).
It talks to the keyboard over `hidraw` feature reports, so no kernel module is
needed.

The first supported surface is RGB mode control: mode, RGB color, brightness,
speed, direction, rainbow flag, and LED sleep timeout.

## Quick start

```bash
cd ~/Projects/ak820-linux-driver
python3 -m ak820_driver.cli devices
sudo python3 -m ak820_driver.cli mode static --color '#00aaff' --brightness 5
sudo python3 -m ak820_driver.cli mode spectrum --speed 4 --rainbow
sudo python3 -m ak820_driver.cli sleep 5m
```

Without udev rules, Fedora exposes `/dev/hidraw*` as `root:root 0600`, so write
commands need `sudo`. Install the included rule to use the tool as your regular
user:

```bash
sudo install -m 0644 packaging/60-ak820.rules /etc/udev/rules.d/60-ak820.rules
sudo udevadm control --reload-rules
sudo udevadm trigger -s hidraw
```

Unplug and reconnect the keyboard after installing the rule if permissions do
not update immediately.

## Commands

```bash
python3 -m ak820_driver.cli devices
python3 -m ak820_driver.cli dump-descriptor
sudo python3 -m ak820_driver.cli mode breath --color 255,80,20 --brightness 3 --speed 2
sudo python3 -m ak820_driver.cli off
sudo python3 -m ak820_driver.cli sleep 30m
```

Use `--hidraw /dev/hidrawN` when multiple compatible interfaces are present and
you want to force a specific device.

## Protocol status

The RGB packet layout is based on reverse-engineered AK820 Pro HID traffic. Your
keyboard reports as `Evision AK820` with VID/PID `320f:505b`; the command shape
is compatible enough to try, but this project intentionally keeps all commands
small and scoped. Per-key RGB, macro programming, and LCD/image upload are not
implemented yet.
