# AK820 Linux Driver

Userspace Linux controller for the Ajazz / Evision AK820 keyboard (`320f:505b`).
It talks to the keyboard over `hidraw` HID reports, so no kernel module is
needed.

The first supported surface is RGB mode control: mode, RGB color, brightness,
speed, direction, rainbow flag, and LED sleep timeout.

## Quick start

```bash
cd ~/Projects/ak820-linux-driver
./bin/ak820ctl devices
sudo ./bin/ak820ctl mode static --color '#00aaff' --brightness 5
sudo ./bin/ak820ctl mode spectrum --speed 4 --rainbow
sudo ./bin/ak820ctl sleep 5m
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
./bin/ak820ctl devices
./bin/ak820ctl input-devices
./bin/ak820ctl dump-descriptor
sudo ./bin/ak820ctl mode breath --color 255,80,20 --brightness 3 --speed 2
sudo ./bin/ak820ctl off
sudo ./bin/ak820ctl sleep 30m
./bin/ak820ctl replay-pcap ~/capture.pcapng
./bin/ak820ctl paint-index 12 '#ff0000'
./bin/ak820ctl paint-key esc '#ff0000' --base white
./bin/ak820ctl keymap --all
./bin/ak820ctl scan-index --start 0 --end 20 --color '#00ff00'
./bin/ak820ctl scan-keys --delay 2
sudo ./bin/ak820ctl listen-keys --pressed
sudo ./bin/ak820ctl studio
sudo ./bin/ak820ctl animate wave --fps 2 --duration 20
```

Use `--hidraw /dev/hidrawN` when multiple compatible interfaces are present and
you want to force a specific device. Use `--transport feature` or
`--transport output` while probing protocol differences between AK820 variants.

`replay-pcap` can replay 64-byte `report_id=04` packets captured from the
official Windows tool through USBPcap. This is currently the confirmed path for
the non-Pro `320f:505b` AK820 revision.

The custom RGB table is 128 RGB slots at keyboard memory offset `0x0400`.
`paint-index` writes a generated full table; `scan-index` helps map slot numbers
to physical keys. `scan-keys` walks only known mapped keys and prints the key
name while lighting it, which is useful for verification.

`listen-keys` reads Linux evdev input events from every AK820 non-mouse event
interface without grabbing the device, so normal typing continues. Use
`--release` to also show key releases, `--hold` for autorepeat events, and
`--event /dev/input/eventN` to force one interface while debugging.
`input-devices` prints the event nodes and marks AK820 devices.

`studio` opens an interactive terminal editor with a centered keyboard layout
and a clickable color palette. Click a key with the mouse or press its character
to select it, press Enter or Space to paint it with the current brush, use arrow
keys/Tab to move selection, and use uppercase `A`, `S`, `W`, `O`, `H`, `Q` for
the animation menu, sync, fill white, fill off, custom hex brush, and quit.

`animate` can either stream generated per-key frames (`rainbow`, `wave`,
`ripple`, `scanner`, `pulse`, `letters`, `qwerty`) or switch to built-in keyboard effects
(`wave`, `cloud`, `vortex`, `mix-color`, `breath`, `static`, `reaction`, `stone`,
`traverse`, `stars`, `firework`, `roll`, `wave-bar`, `cartoon`, `rain`, `scan`,
`zzcc`, `speed`, `smooth-wave`). Built-in effects are hardware-driven and
do not flicker. By default `wave` uses the hardware effect; use
`--engine software` to force the generated per-key wave. Software per-key effects
update the custom RGB table; if a keyboard revision needs the old behavior, use
`--stream full`.

Named hardware presets such as `aurora`, `cyberpunk`, `matrix`, `ember`,
`ocean`, `ice-scan`, `violet-stars`, and `sunset-roll` combine a firmware effect
with a chosen color, brightness, and speed. They are still hardware-driven, so
they avoid the custom-table flicker.

`letters` lights alphabet keys in `a..z` order with a short trail. `qwerty` does
the same in keyboard row order. These are custom per-key software animations, so
they can still flicker on this keyboard when the table is rewritten.

Known mapping from the first scan pass:

```text
0 esc
1 grave
2 tab
3 caps-lock
4 left-shift
5 left-ctrl
6 unknown
7 unknown
8 f1
9 1
10 q
11 a
12 unknown
13 left-win
14 unknown
15 unknown
16 f2
17 2
18 w
19 s
20 z
21 left-alt
22 unknown
23 unknown
24 f3
25 3
26 e
27 d
28 x
29 unknown
30 unknown
31 unknown
32 f4
33 4
34 r
35 f
36 c
37 unknown
38 unknown
39 unknown
40 f5
41 5
42 t
43 g
44 v
45 space
46 unknown
47 unknown
48 f6
49 6
50 y
51 h
52 b
53 unknown
54 unknown
55 unknown
56 f7
57 7
58 u
59 j
60 n
61 unknown
62 unknown
63 unknown
64 f8
65 8
66 i
67 k
68 m
69 unknown
70 unknown
71 unknown
72 f9
73 9
74 o
75 l
76 comma
77 right-alt
78 unknown
79 unknown
80 f10
81 0
82 p
83 semicolon
84 dot
85 fn
86 unknown
87 unknown
88 f11
89 minus
90 left-bracket
91 apostrophe
92 slash
93 right-ctrl
94 unknown
95 unknown
96 f12
97 equals
98 right-bracket
99 unknown
100 unknown
101 unknown
102 unknown
103 unknown
104 unknown
105 backspace
106 backslash
107 enter
108 right-shift
109 left-arrow
110 unknown
111 unknown
112 unknown
113 unknown
114 delete
115 page-down
116 up-arrow
117 down-arrow
118 unknown
119 unknown
120 unknown
121 home
122 page-up
123 end
124 unknown
125 right-arrow
126 unknown
127 unknown
```

## Protocol status

The RGB packet layout is based on reverse-engineered AK820 Pro HID traffic. Your
keyboard reports as `Evision AK820` with VID/PID `320f:505b`; the command shape
is compatible enough for custom per-key RGB writes. Macro programming and
LCD/image upload are not implemented yet.
