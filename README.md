# Brim

Brim is a Linux package manager for GNOME and KDE Plasma. It reads
`/etc/os-release` and uses the installed distribution's native package manager.
Browse, install, remove and update packages from the same Qt interface.

| System | Native + Community & Extra backends | Brim package |
| --- | --- | --- |
| Fedora 44 with DNF5 | DNF5 + **Fusion & Terra** + **COPR** + **Upstream** | `.rpm` |
| Ubuntu 26.04 / Pop!_OS / Mint | APT + **Launchpad PPA** + **Upstream** | `.deb` |
| Debian 13 (Trixie) | APT + **Debian Extrepo** + **Upstream** | `.deb` |
| Arch Linux / EndeavourOS / CachyOS / Manjaro | Pacman + **AUR** (`paru`/`yay`/built-in `makepkg`) + **Upstream** | `.pkg.tar.zst` |
| Any supported family on x86-64 | Same native + community backends | `.AppImage` |

Flatpak and AppImageHub are additional sources. Brim uses the desktop's Qt
style, adapts icons automatically for both **KDE Plasma (Breeze)** and
**GNOME (Adwaita)**, reacts to live light/dark theme switches, and works
without a tray extension on GNOME.

![Brim browsing packages](docs/screenshots/browse-dark.png)

<details>
<summary>The same window in Breeze Light</summary>

![Brim in Breeze Light](docs/screenshots/browse-light.png)

</details>

### See what a transaction will actually do

On DNF5, Brim resolves the transaction first and lists the packages involved,
their sizes and why they are included.

![Transaction preview](docs/screenshots/preview-dark.png)

### Every source in one place

![Sources](docs/screenshots/sources-dark.png)

### Honest about what community sources cost you

![Help](docs/screenshots/help-dark.png)

<details>
<summary>More screenshots</summary>

**Updates, from every source at once**

![Updates](docs/screenshots/updates-dark.png)

**Settings**

![Settings](docs/screenshots/settings-dark.png)

**Breeze Light**

| | |
| --- | --- |
| ![Sources light](docs/screenshots/sources-light.png) | ![Help light](docs/screenshots/help-light.png) |
| ![Preview light](docs/screenshots/preview-light.png) | ![Settings light](docs/screenshots/settings-light.png) |

</details>

## Install

Use the artifact for your distribution from the [release page](https://github.com/Kxinha/BrimKDE/releases)
or build it locally into `dist/`. Run these examples from the directory
containing the downloaded artifact.

| Format | Install |
| --- | --- |
| RPM | `pkexec dnf5 install ./brim-VERSION-RELEASE.noarch.rpm` |
| DEB | `pkexec apt-get install ./brim_VERSION-1_all.deb` |
| Pacman | `pkexec pacman -U ./brim-VERSION-1-any.pkg.tar.zst` |
| AppImage | `chmod +x Brim-VERSION-x86_64.AppImage` and run it |

The release installer selects the native package automatically. After
downloading `get-brim.sh` from this repository, run `bash get-brim.sh`,
add `--method appimage` to choose the AppImage, or use `--uninstall` to remove
Brim. For a local checkout, use `./install.sh` and `./uninstall.sh`.

The AppImage uses the system Python, PySide6 and native package-manager
bindings. You can start it without elevation once those dependencies are
present. Native package transactions request polkit authentication.

| System | AppImage or source requirements |
| --- | --- |
| Fedora | `python3`, `python3-pyside6`, `qt6-qtsvg`, `python3-libdnf5` (5.4 or later), `dnf5` |
| Debian / Ubuntu | `python3`, `python3-pyside6.qtwidgets`, `qt6-svg-plugins`, `python3-apt`, `apt` |
| Arch | `python`, `pyside6`, `qt6-svg`, `pacman` |

Install `flatpak` to use its source. The supported native families are
identified from `ID` and `ID_LIKE`. Operation on derivatives depends on the
availability and compatibility of the corresponding native manager and Qt
packages. OSTree systems use deployment tools such as rpm-ostree and have
no writable native backend in Brim.

## Package operations

- **External & out-of-supply-chain package detection**: Brim automatically
  detects apps installed outside distro repositories across **Fedora** (`.rpm`),
  **Ubuntu & Debian** (`.deb`), **Arch** (foreign `.pkg.tar.zst` / AUR), and
  unmanaged `.AppImage` files in `~/Applications` and `~/.local/bin`, plus
  downloaded installers in `~/Downloads`. Open the **External** filter to
  inspect, track upstream releases (GitHub, GitLab, Codeberg, AUR, or direct
  vendor redirects), and install verified updates with one click.
- **Powerful search & Fedora extras**: multi-word normalized search, Search
  Options popover (descriptions, deep binaries/libraries, exact name, hide
  `-devel`/`-dev`/`-doc` and 32-bit `i686` noise), live **Flathub API v2**
  search (auto-adds Flathub on install), **Upstream** direct releases
  (including `owner/repo` lookup), and on Fedora searchable **RPM Fusion** and
  **Terra (Fyra Labs)** catalogs plus Fedora-release-aware **COPR** ranking.
- **Sortable & freely resizable columns**: drag every column divider smoothly
  (layout remembered across sessions) and click any column header to sort —
  clicking **Size** sorts largest packages first, with real package sizes
  loaded for DNF, APT, Pacman, Flatpak and AppImage.
- **Zero-mystery transparency**: Brim displays the detected distro/desktop,
  source trust badges (Official vs Community vs Sandboxed vs External),
  dependency previews, the **exact CLI command** before running any
  transaction, an **Installed Files** inspector (`Files` button / right-click
  menu), and a universal **Install file…** tool for downloaded `.rpm`, `.deb`,
  `.pkg.tar.zst`, and `.AppImage` files.
- **Fedora (DNF5 + Fusion & Terra + COPR)**: resolves dependencies before
  transactions, searches RPM Fusion & Terra before enabling, ranks active
  Fedora-compatible COPR builds, offers RPM Fusion, Terra and `autoremove`,
  and checks hand-installed RPMs against upstream releases.
- **Ubuntu (APT + Launchpad PPA)** and **Debian (APT + Extrepo)**: read local
  APT indexes, list deb822/`.list` repositories, resolve dependency previews,
  detect sideloaded `.deb` packages and verify `.deb` updates with
  `apt-get --simulate --no-remove`, and search community PPAs (Ubuntu) or
  Debian's 300+ curated Extrepo external repositories (Debian). Includes deep
  description search, index refresh and `autoremove`.
- **Arch (Pacman + AUR)**: reads configured sync databases (with real installed
  and download sizes) and `/etc/pacman.conf` repositories, searches the **AUR**
  live with votes, maintainer, out-of-date status and direct PKGBUILD links,
  batch-checks installed foreign/AUR packages for updates, and builds with
  `paru`, `yay`, or built-in `git` + `makepkg` (escalating via `pkexec`).
  Removals preview affected packages, orphan cleanup lists exact orphans first,
  and installs/upgrades run `pacman -Syu` after confirmation to prevent partial
  upgrades. [Arch Linux system maintenance](https://wiki.archlinux.org/title/System_maintenance#Partial_upgrades_are_unsupported)
- **Flatpak, Upstream and AppImage**: live Flathub search with automatic remote
  setup, direct upstream `.rpm`/`.deb`/`.pkg`/`.AppImage` installs, and
  AppImageHub plus unmanaged AppImage discovery and menu integration.

Brim's own update checker uses the matching release artifact for the format
it was installed with. Checkouts follow their configured Git upstream.

## Build

```sh
./packaging/build-rpm.sh
./packaging/build-deb.sh
./packaging/build-pacman.sh
APPIMAGETOOL=/path/to/appimagetool ./packaging/build-appimage.sh
```

Run the RPM builder with RPM build tools and the Pacman builder as an
unprivileged user with Arch's `makepkg`. The DEB build uses `dpkg-deb`.
The generated packages are written to `dist/`.
