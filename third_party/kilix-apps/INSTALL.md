# GUI provider host setup

Both bundled SDKs use the same host installation. The commands below use the
Batty repository root as their working directory.

Managed GUI applications require a 64-bit Linux system with cgroup v2 and
`cgroup.kill` (Linux 5.14 or later), systemd 252 or later as PID 1, a system
bus and polkit. Run applications as the logged-in, unprivileged user.
On Debian, install `dbus-daemon`, `python3-dbus` and `polkitd` alongside
`xvfb`, `xauth`, `ffmpeg`, `python3-xlib` and `python3-pil`. Desktop bus
bridges use `python3-gi` and the Gio typelib. Install `openbox` for managed
windows and dialogs.

Inspect the host payload as an ordinary user with this command.

```sh
/usr/bin/python3 -I third_party/kilix-apps/scripts/install-private-bus-supervisor.py --plan
```

During host provisioning, an administrator can install the payload from a
verified, administrator-controlled copy of the package.

```sh
/usr/bin/python3 -I third_party/kilix-apps/scripts/install-private-bus-supervisor.py --install
```

The installer places four versioned modules under
`/usr/libexec/kilix-private-bus-supervisor/`, installs the fixed systemd
template and own-account polkit rule, and reloads the system manager. The
template starts on demand for each launch. Its version must match the SDK
used by the provider. Coordinate upgrades with other Kilix installations
that use the same template. The desktop package includes an identical
installer under `third_party/kilix-desktop/src/scripts/`.

After provisioning, launch a GUI application with `./kilix run -- xterm`.
