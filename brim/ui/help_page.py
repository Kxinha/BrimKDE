"""Help: what each source is, what it costs you, and how Brim behaves.

Every community source section (COPR, AUR, Launchpad PPA, Debian Extrepo) is
deliberately plain and honest. Community repositories are genuinely useful and
genuinely outside official distribution review, and a good package manager
never hides that from the user.
"""

from __future__ import annotations

from PySide6.QtWidgets import (
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from ..core.platform import distro_info
from ..version import __version__
from . import theme


def _palette_css() -> str:
    warn = theme.state_color("upgradable").name()
    good = theme.state_color("installed").name()
    return f"""
    <style>
      h2 {{ margin-top: 22px; margin-bottom: 4px; }}
      h3 {{ margin-top: 16px; margin-bottom: 2px; }}
      p, li {{ line-height: 145%; }}
      code {{ background: rgba(127,127,127,0.18); padding: 1px 4px; border-radius: 3px; }}
      .warn {{ color: {warn}; font-weight: 600; }}
      .good {{ color: {good}; font-weight: 600; }}
      .muted {{ opacity: 0.75; }}
      table {{ border-collapse: collapse; margin: 8px 0; }}
      td, th {{ padding: 5px 16px 5px 0; text-align: left; vertical-align: top; }}
    </style>
    """


def _source_color(source: str) -> str:
    return theme.source_color(source).name()


def build_html(backends) -> str:
    info = distro_info()
    dnf = _source_color("dnf")
    apt = _source_color("apt")
    pacman = _source_color("pacman")
    fedora_extra = _source_color("fedora_extra")
    flatpak = _source_color("flatpak")
    copr = _source_color("copr")
    aur = _source_color("aur")
    ppa = _source_color("ppa")
    extrepo = _source_color("extrepo")
    upstream = _source_color("upstream")
    appimage = _source_color("appimage")

    native = ""
    if "dnf" in backends:
        native = f"""
<h3 style="color:{dnf};">DNF5 (Official &amp; configured repositories)</h3>
<p>Every repository already enabled on your system: Fedora itself, RPM Fusion,
Terra, any COPR you have turned on, and vendor repos such as Google Chrome.
Deep search also finds packages by shipped commands, provided libraries and descriptions.</p>

<h3 style="color:{fedora_extra};">Fusion &amp; Terra <span class="warn">extra Fedora repositories</span></h3>
<p>Stock Fedora ships without <b>RPM Fusion</b> (Steam, VLC, ffmpeg codecs, unrar, NVIDIA
drivers) or <b>Terra by Fyra Labs</b> (Zed, Ghostty, Vesktop, CoolerControl, Starship and
hundreds of modern native RPMs). Brim searches both catalogs before you enable them, and
enables the chosen repository automatically when you install a package from it.</p>

<h3 style="color:{copr};">COPR <span class="warn">community builds</span></h3>
<p>COPR is Fedora's community build service. Anyone with a Fedora account can
publish a repository there. Brim searches <b>all of COPR</b> (prioritising projects that
build for your Fedora release, or direct <code>owner/project</code> lookups), and enables
the chosen project automatically when you install.</p>

<table>
  <tr>
    <th class="good">What it gives you</th>
    <th class="warn">What you take on</th>
  </tr>
  <tr>
    <td>
      Software Fedora cannot or will not ship<br>
      Newer versions than the official repos<br>
      Niche and hardware-specific tools
    </td>
    <td>
      <b>No review by Fedora.</b> Nobody audits the code or the spec<br>
      <b>Updates depend on the owner</b> and projects can go stale<br>
      <b>Full root at install time</b>, like any RPM
    </td>
  </tr>
</table>
<p class="muted">Rule of thumb: prefer Fedora, then RPM Fusion, then Flatpak, then COPR.</p>
"""
    elif "apt" in backends:
        native = f"""
<h3 style="color:{apt};">APT (Official &amp; configured repositories)</h3>
<p>Browse packages from your installed APT indexes and preview dependencies
before applying changes. Open <b>Sources</b> and select <b>Refresh APT indexes</b>
to check configured repositories for new versions. Brim uses <code>apt-get</code>
with <code>--no-remove</code> for safe installs and upgrades.</p>
"""
        if "ppa" in backends:
            native += f"""
<h3 style="color:{ppa};">Launchpad PPA <span class="warn">community repositories</span></h3>
<p>Personal Package Archives (PPAs) let Ubuntu maintainers and developers publish
newer software outside official Ubuntu archives. Brim searches public Launchpad
PPAs (you can also search directly by <code>ppa:owner/name</code>) and lets you
add or remove PPAs from <b>Sources</b>.</p>

<table>
  <tr>
    <th class="good">What it gives you</th>
    <th class="warn">What you take on</th>
  </tr>
  <tr>
    <td>
      Up-to-date apps such as OBS, browsers, drivers and tools<br>
      Automatic updates through APT once enabled
    </td>
    <td>
      <b>Not reviewed by Ubuntu.</b> Check the Launchpad page first<br>
      <b>Full root at install time</b>, like any DEB<br>
      <b>Release upgrades</b> may disable old PPAs automatically
    </td>
  </tr>
</table>
<p class="muted">Rule of thumb: prefer official Ubuntu repositories, then Flatpak, then trusted PPAs.</p>
"""
        elif "extrepo" in backends:
            native += f"""
<h3 style="color:{extrepo};">Debian Extrepo <span class="warn">curated external repositories</span></h3>
<p>Extrepo is Debian's official manager for curated third-party APT repositories
(such as Brave, VSCodium, LibreWolf, Docker, WineHQ and 300+ others). Brim
searches the catalog and enables the repository with verified GPG keys via
<code>extrepo</code>, then refreshes APT so its packages appear in Browse.</p>

<table>
  <tr>
    <th class="good">What it gives you</th>
    <th class="warn">What you take on</th>
  </tr>
  <tr>
    <td>
      Verified signing keys and clean deb822 repository files<br>
      Automatic updates through APT once enabled
    </td>
    <td>
      <b>Third-party software</b> built outside Debian's archive<br>
      <b>Some entries are non-free</b> (clearly marked in the catalog)<br>
      <b>Full root at install time</b>, like any DEB
    </td>
  </tr>
</table>
"""
    elif "pacman" in backends:
        native = f"""
<h3 style="color:{pacman};">Pacman (Official Arch repositories)</h3>
<p>Browse every package in your configured sync databases and packages installed
locally. Installing or upgrading runs a full system upgrade with
<code>pacman -Syu</code> to avoid partial upgrades, and removals preview
affected packages first. You can also run a full upgrade or check orphan packages
from <b>Sources</b>.</p>
"""
        if "aur" in backends:
            native += f"""
<h3 style="color:{aur};">AUR <span class="warn">Arch User Repository</span></h3>
<p>The AUR is Arch's community catalog of build scripts (<code>PKGBUILD</code>s).
Brim searches AUR live via the official RPC v5 API, displays votes, popularity,
maintainer and out-of-date flags, and links directly to the <code>PKGBUILD</code>
so you can inspect what will be built. Installs use <code>paru</code> or
<code>yay</code> when present, or Arch's built-in <code>git</code> +
<code>makepkg</code> with <code>pkexec</code>.</p>

<table>
  <tr>
    <th class="good">What it gives you</th>
    <th class="warn">What you take on</th>
  </tr>
  <tr>
    <td>
      Almost any Linux software packaged for Arch<br>
      Transparent build scripts you can read before running
    </td>
    <td>
      <b>Unreviewed community scripts.</b> Always check votes and the PKGBUILD<br>
      <b>Packages build locally</b> (needs <code>base-devel</code> and <code>git</code>)<br>
      <b>Full root at install time</b> when pacman installs the built package
    </td>
  </tr>
</table>
<p class="muted">Rule of thumb: prefer official Arch repos, then Flatpak, then well-maintained AUR packages.</p>
"""
    else:
        native = "<p>Native package management is unavailable on this system.</p>"

    return f"""{_palette_css()}
<h1>Brim {__version__}</h1>
<p class="muted">Detected system: <b>{info.pretty_name}</b> &middot; Desktop: <b>{info.desktop}</b></p>

<h2>How Brim works (no mysteries)</h2>
<ul>
  <li><b>One search box + Options:</b> searches official repos, extra &amp; community sources, live Flathub, direct Upstream releases (<code>owner/repo</code>) and AppImageHub at once. Use the <b>Options</b> button to toggle descriptions, deep binary/library search, exact match, or hide <code>-devel</code>/<code>i686</code> noise.</li>
  <li><b>External &amp; sideloaded apps:</b> open the <b>External</b> filter to see apps installed outside distro repos (<code>.rpm</code>, <code>.deb</code>, local <code>.pkg</code>, unmanaged AppImages) plus downloaded installers waiting in <code>~/Downloads</code>. Brim checks upstream releases (GitHub, GitLab, Codeberg, AUR) and verifies updates before installing.</li>
  <li><b>Resizable &amp; sortable columns:</b> drag any column divider freely and click any column header to sort — clicking <b>Size</b> puts the largest packages first.</li>
  <li><b>No black box:</b> before anything touches your system, Brim shows the dependencies and the <b>exact command</b> that will run.</li>
  <li><b>Inspect installed files:</b> select any installed package (or right-click a row) and open <b>Files</b> to see every binary and path on disk.</li>
  <li><b>Local package files:</b> use <b>Install file…</b> in the toolbar (or the <b>External</b> tab) to install a downloaded <code>.rpm</code>, <code>.deb</code>, <code>.pkg.tar.zst</code> or <code>.AppImage</code>.</li>
</ul>

<h2>Software sources</h2>
{native}
<h3 style="color:{flatpak};">Flatpak &amp; live Flathub search</h3>
<p>Sandboxed applications from Flathub and any other remote you add. Brim searches
Flathub directly via its live API even if Flathub is not configured yet, and adds the
Flathub remote automatically when you install a Flathub app.</p>

<h3 style="color:{upstream};">Upstream <span class="warn">direct releases</span></h3>
<p>Official <code>.rpm</code>, <code>.deb</code>, <code>.pkg.tar.zst</code> and
<code>.AppImage</code> builds published directly by projects on GitHub, GitLab or Codeberg
(including typing <code>owner/repo</code> straight into Browse). Brim verifies native
packages before installing and tracks future releases automatically.</p>

<h3 style="color:{appimage};">AppImage</h3>
<p>Single-file applications from the community AppImageHub catalog, plus automatic
detection of unmanaged <code>.AppImage</code> files in <code>~/Applications</code> and
<code>~/.local/bin</code>.</p>

<h2>Keyboard</h2>
<table>
  <tr><td><code>Ctrl+F</code></td><td>Focus the search box</td></tr>
  <tr><td><code>Ctrl+L</code></td><td>Clear the search</td></tr>
  <tr><td><code>F5</code></td><td>Reload every source</td></tr>
  <tr><td><code>F1</code></td><td>Open this guide</td></tr>
</table>
"""


class HelpPage(QWidget):
    def __init__(self, catalog, parent=None) -> None:
        super().__init__(parent)
        self.catalog = catalog
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        self.view = QTextBrowser()
        self.view.setOpenExternalLinks(True)
        self.view.setFrameShape(QTextBrowser.Shape.NoFrame)
        self.view.document().setDocumentMargin(22)
        layout.addWidget(self.view)
        self.refresh()

    def refresh(self) -> None:
        """Rebuilt on show so the colours follow the current palette."""
        self.view.setHtml(build_html(self.catalog.backends))
