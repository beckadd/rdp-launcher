# RDP Launcher

A self-contained GNOME GTK4 / Libadwaita Flatpak launcher for Azure Virtual Desktop (AVD) connections with bundled FreeRDP 3, smartcard/audio/camera support, and native Azure AD (`ms-appx-web://`) browser authentication.

## Install via Flatpak (GHCR OCI)

No external FreeRDP installation is required — FreeRDP 3 and the `ms-appx-web://` AAD redirect handler are bundled inside the Flatpak, and the `org.gnome.Platform` runtime is installed automatically from Flathub.

```bash
flatpak remote-add --user --if-not-exists rdp-launcher \
  https://beckadd.github.io/rdp-launcher/rdp-launcher.flatpakrepo

flatpak install --user rdp-launcher io.github.beckadd.RdpLauncher
```

To update later:

```bash
flatpak update --user io.github.beckadd.RdpLauncher
```

## Run Locally (Development)

```bash
./rdp-launcher.py
```

Run tests:

```bash
python3 -m unittest discover -v
```
