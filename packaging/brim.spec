%global appname brim
%global appdir  %{_prefix}/lib/%{appname}

Name:           brim
Version:        1.2.1
Release:        1%{?dist}
Summary:        Graphical package manager for Linux desktops

License:        GPL-3.0-or-later
URL:            https://github.com/Kxinha/BrimKDE
Source0:        %{name}-%{version}.tar.gz

BuildArch:      noarch
BuildRequires:  desktop-file-utils

Requires:       python3 >= 3.10
Requires:       python3-pyside6
Requires:       qt6-qtsvg
Requires:       python3-libdnf5 >= 5.4.0
Requires:       hicolor-icon-theme

Recommends:     flatpak
Requires:       polkit
Requires:       dnf5
Recommends:     qt6-qtwayland
Recommends:     breeze-icon-theme

%description
Browse, install and update packages from the native package manager, community
repositories (COPR, AUR, Launchpad PPA, Debian Extrepo), Flatpak and AppImage
on GNOME and KDE Plasma.

%prep
%autosetup -n %{name}-%{version}

%build
# Pure Python, nothing to compile.

%install
./packaging/stage.sh "%{buildroot}"

%check
desktop-file-validate %{buildroot}%{_datadir}/applications/%{appname}.desktop
/usr/bin/python3 -m compileall -q %{buildroot}%{appdir}/brim

%files
%license LICENSE
%doc README.md
%{appdir}
%{_bindir}/%{appname}
%{_datadir}/applications/%{appname}.desktop
%{_datadir}/icons/hicolor/scalable/apps/%{appname}.svg

%changelog
* Tue Dec 08 2026 Kxinha <kxinha@users.noreply.github.com> - 1.2.1-1
- Fix SIGSEGV crash (use-after-free in QTreeWidgetItem::setData) when toggling
  a repository checkbox on the Sources page (reported on Nobara / Fedora 44)
- Protect libdnf5 Base access with an RLock and read repository state fresh on
  the Sources page so toggled repos update immediately without thread races

* Tue Dec 08 2026 Kxinha <kxinha@users.noreply.github.com> - 1.2.0-1
- Universal out-of-supply-chain package detection across Fedora (.rpm), Ubuntu
  and Debian (.deb), Arch (.pkg.tar.zst / AUR), and unmanaged AppImages, plus
  automatic scanning of downloaded installers in ~/Downloads and verified
  upstream updates (GitHub with rate-limit-free fallback, GitLab, Codeberg)
- Richer Fedora and universal search: searchable RPM Fusion & Terra (Fyra Labs)
  before enabling, improved Fedora-chroot-aware COPR search, live Flathub API v2
  search, direct Upstream release search (including owner/repo), multi-word
  matching, and a Search Options filter popover
- Freely resizable table columns, click-to-sort on Size (largest first) and
  every column header, and real package sizes loaded for all Pacman packages

* Mon Nov 30 2026 Kxinha <kxinha@users.noreply.github.com> - 1.1.0-1
- Universal multi-distro support: DNF5+COPR (Fedora), APT+PPA (Ubuntu),
  APT+Extrepo (Debian), Pacman+AUR (Arch), plus Flatpak and AppImage
- Full GNOME (Adwaita) and KDE Plasma (Breeze) desktop, Wayland, SVG, and live
  light/dark theme integration
- Zero-mystery UX: exact command preview, installed files inspector, local
  package file installer, trust badges, and distro-aware maintenance actions

* Sun Sep 20 2026 kxinha <gabriel17166@gmail.com> - 1.0.6-1
- Installing the RPM clears a leftover user level AppImage launcher, which
  otherwise shadows the system menu entry and can point at a deleted file
- Brim removes its own launcher on startup when the target no longer exists
- The installer verifies the launcher it just wrote actually runs
- Installing an AppImage downloads before clearing the previous one

* Sun Sep 20 2026 kxinha <gabriel17166@gmail.com> - 1.0.5-1
- Point every URL at the renamed GitHub repository, so the installer and the
  self updater stop relying on a redirect

* Sun Sep 20 2026 kxinha <gabriel17166@gmail.com> - 1.0.4-1
- Show a progress bar and a per source report while searching, so it is
  obvious which sources were reached and when the search finished
- Source chips now count what is on screen rather than the catalogue, and
  say "off" instead of zero when a source is not being searched
- Status filters carry their own counts
- Table columns are resizable, movable and can be hidden from a right click
  on the header, and the layout is remembered
- Switching a source back on reloads it instead of sitting at zero
- Sources page lists every source, groups COPR projects under COPR, and
  explains that searching COPR needs no setup

* Sat Sep 19 2026 kxinha <gabriel17166@gmail.com> - 1.0.3-1
- Show the resolved dependency list, sizes and reasons before a transaction
- Package detail now carries build date, install date, packager, source RPM,
  requirements and recent changelog
- Check hand installed RPMs against their upstream releases, verifying each
  one locally before installing and never touching kernel modules or
  anything held back by excludepkgs
- Fix two crashes on exit caused by workers outliving the application

* Sat Sep 19 2026 kxinha <gabriel17166@gmail.com> - 1.0.2-1
- AppImage self update lands under the new version's file name and follows
  the launcher symlink and desktop entry over to it

* Sat Sep 19 2026 kxinha <gabriel17166@gmail.com> - 1.0.1-1
- Installer escalates with pkexec when run without a terminal, which is how
  the documented one line install actually runs

* Sat Sep 19 2026 kxinha <gabriel17166@gmail.com> - 1.0.0-1
- First release: DNF, Flatpak, COPR and AppImage in one window
- Universal search across names, shipped commands, provides and descriptions
- Self update from the project release page, manual or scheduled
