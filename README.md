# RDP Launcher

A self-contained GNOME GTK4 / Libadwaita Flatpak launcher for Azure Virtual Desktop (AVD) with:

- **AVD Sign-In & Workspace Enumeration**: Authenticate via Entra ID (Azure US Government & Commercial) and automatically list your AVD workspaces, desktops, and RemoteApps.
- **OS Keyring Token Storage**: Per-account OAuth2 access & refresh tokens are stored securely via `libsecret` (GNOME Keyring / XDG Secret Portal) and reused for AVD gateway connections.
- **Multi-Account Switcher**: Switch between multiple AVD accounts from the header bar to view each account's machine list, plus open local `.rdpw`/`.rdp` files.
- **Bundled FreeRDP 3 (SDL3 / Wayland)**: Includes FreeRDP 3.34.2, smartcard/PCSC/OpenSC/PKCS#11/Kerberos, audio, webcam, and native `ms-appx-web://` AAD redirect handling with zero external app prerequisites.

## Install via Flatpak (GHCR OCI)

```bash
flatpak remote-add --user --if-not-exists rdp-launcher \
  https://beckadd.github.io/rdp-launcher/rdp-launcher.flatpakrepo

flatpak install --user rdp-launcher io.github.beckadd.RdpLauncher
```

To update later:

```bash
flatpak update --user io.github.beckadd.RdpLauncher
```

## Development

```bash
PYTHONPATH=src python3 -m rdp_launcher
```

Run unit tests:

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

## Releasing (SemVer)

Pushes to `main` run tests and build CI artifacts without publishing a Flatpak update. To publish a new release to GHCR, GitHub Pages, and GitHub Releases:

1. Bump the version in `pyproject.toml`, `src/rdp_launcher/__init__.py`, and `data/io.github.beckadd.RdpLauncher.metainfo.xml`.
2. Tag and push:

```bash
git tag -s v0.2.1 -m "Release v0.2.1"
git push origin v0.2.1
```
