# RDP Launcher

A GNOME GTK4 / Libadwaita launcher for Azure Virtual Desktop (AVD) connections using FreeRDP with Azure AD (Entra ID) browser-based authentication.

## Prerequisites

RDP Launcher invokes the `com.freerdp.FreeRDP` Flatpak on the host:

```bash
flatpak install flathub com.freerdp.FreeRDP
```

## Install via Flatpak (GHCR OCI)

Add the Flatpak OCI remote (index hosted on GitHub Pages, OCI images served from GHCR):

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
