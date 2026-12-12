#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
GitHub Repository Manager
Mit korrekter Remote-URL-Behandlung: Entfernt doppelte Token.
Mit Push-Ergebnis-Prüfung: Erkennt von GitHub abgelehnte oder
folgenlose Pushes, statt fälschlich "Erfolg" zu melden.
Mehrsprachig (DE/EN, erweiterbar über translations.py).
"""

import sys
import subprocess
import os
import json
import time
import datetime
import webbrowser
import re
import fnmatch
import shutil
import traceback
import urllib.parse
import urllib.request
import zipfile
import tempfile

from translations import tr, AVAILABLE_LANGUAGES, get_current_language, set_language
from version import __version__

# ----------------------------------------------------------------------
# 1. Abhängigkeiten prüfen und ggf. installieren
# ----------------------------------------------------------------------
def detect_distro():
    """Ermittelt die Linux-Distribution."""
    if os.path.exists('/etc/arch-release'):
        return 'arch'
    if os.path.exists('/etc/debian_version'):
        return 'debian'
    if os.path.exists('/etc/fedora-release'):
        return 'fedora'
    if os.path.exists('/etc/redhat-release'):
        with open('/etc/redhat-release') as f:
            content = f.read().lower()
            if 'centos' in content:
                return 'centos'
            if 'fedora' in content:
                return 'fedora'
            return 'rhel'
    if os.path.exists('/etc/SuSE-release') or os.path.exists('/etc/os-release'):
        try:
            with open('/etc/os-release') as f:
                for line in f:
                    if 'opensuse' in line.lower():
                        return 'opensuse'
        except:
            pass
    try:
        output = subprocess.check_output(['lsb_release', '-i'], stderr=subprocess.DEVNULL)
        if b'Ubuntu' in output or b'Debian' in output:
            return 'debian'
        if b'Fedora' in output:
            return 'fedora'
    except:
        pass
    return 'unknown'

def install_packages(distro, missing_modules):
    system_cmd = None
    if distro == 'arch':
        system_cmd = ['sudo', 'pacman', '-S', '--noconfirm', 'python-pygithub', 'python-pyqt6', 'python-gitpython']
    elif distro in ('debian', 'ubuntu'):
        system_cmd = ['sudo', 'apt-get', 'install', '-y', 'python3-pygithub', 'python3-pyqt6', 'python3-git']
    elif distro in ('fedora', 'rhel', 'centos'):
        system_cmd = ['sudo', 'dnf', 'install', '-y', 'python3-pygithub', 'python3-pyqt6', 'python3-gitpython']
    elif distro == 'opensuse':
        system_cmd = ['sudo', 'zypper', 'install', '-y', 'python3-pygithub', 'python3-pyqt6', 'python3-gitpython']
    pip_cmd = [sys.executable, '-m', 'pip', 'install', '--user', 'PyQt6', 'PyGithub', 'GitPython']

    if system_cmd:
        print(tr("deps_try_system_pkg", cmd=' '.join(system_cmd)))
        try:
            subprocess.check_call(system_cmd)
            print(tr("deps_system_success"))
            return True
        except (subprocess.CalledProcessError, FileNotFoundError):
            print(tr("deps_system_failed_try_pip"))
    else:
        print(tr("deps_no_system_mgr"))

    print(tr("deps_running", cmd=' '.join(pip_cmd)))
    try:
        subprocess.check_call(pip_cmd)
        print(tr("deps_pip_success"))
        return True
    except subprocess.CalledProcessError:
        print(tr("deps_pip_failed"))
        return False

def check_and_install_dependencies():
    missing = []
    try:
        import PyQt6
    except ImportError:
        missing.append('PyQt6')
    try:
        import github
    except ImportError:
        missing.append('PyGithub')
    try:
        import git
    except ImportError:
        missing.append('GitPython')

    if not missing:
        return

    print("\n" + "="*60)
    print("  " + tr("deps_header"))
    print("="*60)
    print(tr("deps_needed", modules=', '.join(missing)))
    distro = detect_distro()
    print(tr("deps_distro", distro=distro))

    answer = input(tr("deps_prompt")).strip().lower()
    if answer not in ('j', 'ja', 'y', 'yes'):
        print(tr("deps_declined"))
        sys.exit(1)

    success = install_packages(distro, missing)
    if success:
        print(tr("deps_install_done_restart"))
        time.sleep(1)
        os.execv(sys.executable, [sys.executable] + sys.argv)
    else:
        print(tr("deps_install_failed_manual"))
        sys.exit(1)

check_and_install_dependencies()

# ----------------------------------------------------------------------
# 2. Module importieren
# ----------------------------------------------------------------------
from PyQt6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QLabel, QLineEdit, QPushButton, QListWidget, QListWidgetItem,
    QMessageBox, QDialog, QDialogButtonBox, QFormLayout, QTextEdit,
    QCheckBox, QStatusBar, QGroupBox, QFileDialog, QInputDialog,
    QScrollArea, QTabWidget, QStackedWidget, QComboBox, QStyle,
    QGridLayout
)
from PyQt6.QtCore import Qt, QEvent, QThread, QTimer, QUrl, pyqtSignal, qInstallMessageHandler
from PyQt6.QtGui import QAction, QActionGroup, QIcon, QDesktopServices
from github import Github, Auth, GithubException
from github.Repository import Repository
import git
from git import Repo, InvalidGitRepositoryError, GitCommandError

# ----------------------------------------------------------------------
# 3. Konfigurationsverwaltung
# ----------------------------------------------------------------------
CONFIG_DIR = os.path.expanduser("~/.config/github_manager")
CONFIG_FILE = os.path.join(CONFIG_DIR, "config.json")
SETTINGS_FILE = os.path.join(CONFIG_DIR, "settings.json")

# Regex für die relevanten PKGBUILD-Felder (einfache Skalarwerte,
# keine Bash-Arrays - deckt den weit überwiegenden Regelfall ab)
PKGNAME_RE = re.compile(r'^pkgname=(.*)$', re.MULTILINE)
PKGVER_RE = re.compile(r'^pkgver=(.*)$', re.MULTILINE)
PKGREL_RE = re.compile(r'^pkgrel=(.*)$', re.MULTILINE)

# Erkennt eine gängige "X.Y.Z"-Versionsnummer, optional mit führendem 'v'
# und einem beliebigen Suffix (z.B. '-beta', '.1'). Wird vom
# Versions-Assistenten benutzt, um Patch/Minor/Major automatisch
# hochzuzählen; alles, was nicht passt, muss manuell eingegeben werden.
SEMVER_RE = re.compile(r'^(v)?(\d+)\.(\d+)\.(\d+)(.*)$')


def parse_semver(text):
    """Zerlegt 'v1.2.3-beta' in (hat_v_prefix, major, minor, patch, suffix).
    Gibt None zurück, wenn der Text nicht diesem einfachen Schema folgt."""
    if not text:
        return None
    m = SEMVER_RE.match(text.strip())
    if not m:
        return None
    has_v, major, minor, patch, suffix = m.groups()
    return (bool(has_v), int(major), int(minor), int(patch), suffix)


def bump_semver(text, part):
    """Erhöht 'part' ('major', 'minor' oder 'patch') einer erkannten
    Versionsnummer und setzt niedrigere Stellen auf 0 zurück. Ein
    eventuelles Suffix (z.B. '-beta') wird dabei verworfen, da es sich
    i.d.R. nicht auf die neue Version übertragen lässt. Gibt None zurück,
    wenn 'text' nicht als X.Y.Z erkannt wurde."""
    parsed = parse_semver(text)
    if not parsed:
        return None
    has_v, major, minor, patch, _suffix = parsed
    if part == "major":
        major, minor, patch = major + 1, 0, 0
    elif part == "minor":
        minor, patch = minor + 1, 0
    elif part == "patch":
        patch += 1
    prefix = "v" if has_v else ""
    return f"{prefix}{major}.{minor}.{patch}"


def version_as_tag(version):
    """Formt eine Versionsnummer als GitHub-Tag (mit führendem 'v'), z.B.
    '1.2.3' -> 'v1.2.3'. Ein bereits vorhandenes 'v' bleibt erhalten."""
    version = version.strip()
    if not version:
        return version
    return version if version.lower().startswith("v") else f"v{version}"


def version_as_pkgver(version):
    """Formt eine Versionsnummer für die PKGBUILD (ohne führendes 'v' und
    ohne Bindestriche, da pacman diese im pkgver nicht erlaubt), z.B.
    'v1.2.3' -> '1.2.3'."""
    version = version.strip()
    if version[:1] in ("v", "V"):
        version = version[1:]
    return version.replace("-", "_")


# Erlaubte Zeichen für einen AUR-Paketnamen (siehe AUR-Regeln): Kleinbuchstaben,
# Ziffern und @ . _ + -, muss mit einem alphanumerischen Zeichen beginnen.
AUR_PKGNAME_RE = re.compile(r'^[a-z0-9][a-z0-9@._+-]*$')


def build_pkgbuild_template(data):
    """Erzeugt ein einfaches PKGBUILD-Grundgerüst für ein neues, an ein
    GitHub-Repository gekoppeltes AUR-Paket. Quelle ist bewusst ein
    Git-Tag-Archiv (statt eines Branches), da nur so reproduzierbare,
    versionsfeste Prüfsummen möglich sind - dafür muss auf GitHub aber
    ein passender Tag/Release existieren, bevor 'updpkgsums' läuft."""
    depends = " ".join(f"'{d}'" for d in data["depends"])
    arch = " ".join(f"'{a}'" for a in data["arch"])
    return f"""# Maintainer: {data.get('maintainer', 'DEIN NAME <DEINE@EMAIL.ADRESSE>')}
pkgname={data['pkgname']}
pkgver={data['pkgver']}
pkgrel=1
pkgdesc="{data['pkgdesc']}"
arch=({arch})
url="{data['url']}"
license=('{data['license']}')
depends=({depends})
source=("$pkgname-$pkgver.tar.gz::{data['url']}/archive/refs/tags/v$pkgver.tar.gz")
sha256sums=('SKIP')

# TODO: an das jeweilige Projekt anpassen (Build-Schritt bei Bedarf ergänzen,
# Installationspfade korrigieren).
package() {{
    cd "$pkgname-$pkgver"
    install -Dm755 "$pkgname.py" "$pkgdir/usr/bin/$pkgname"
}}
"""

# Typische von makepkg/updpkgsums erzeugte Build-Artefakte, die NICHT ins
# AUR-Git-Repo gehören (nur PKGBUILD/.SRCINFO/.install-Dateien etc. sollen
# versioniert werden). Wird genutzt, um solche Dateien im 'git status'
# von echten neuen/zu committenden Dateien zu unterscheiden.
AUR_BUILD_ARTIFACT_PATTERNS = (
    "*.tar.gz", "*.tar.xz", "*.tar.zst", "*.tar.bz2", "*.tgz", "*.zip",
    "*.pkg.tar.*", "*.log", "*.sig", "*.asc",
)
AUR_BUILD_ARTIFACT_DIRS = {"pkg", "src"}

def load_config():
    if not os.path.exists(CONFIG_FILE):
        return {}
    try:
        with open(CONFIG_FILE, 'r') as f:
            data = json.load(f)
        valid_keys = ('username', 'token', 'saved_at')
        return {k: v for k, v in data.items() if k in valid_keys}
    except (json.JSONDecodeError, IOError):
        return {}

def save_config(username, token):
    os.makedirs(CONFIG_DIR, exist_ok=True)
    data = {
        'username': username,
        'token': token,
        'saved_at': datetime.datetime.now().isoformat()
    }
    with open(CONFIG_FILE, 'w') as f:
        json.dump(data, f, indent=2)
    os.chmod(CONFIG_FILE, 0o600)

def clear_config():
    if os.path.exists(CONFIG_FILE):
        os.remove(CONFIG_FILE)

# Settings für Standardordner (und Sprache, siehe translations.py)
def load_settings():
    if not os.path.exists(SETTINGS_FILE):
        return {}
    try:
        with open(SETTINGS_FILE, 'r') as f:
            return json.load(f)
    except (json.JSONDecodeError, IOError):
        return {}

def save_settings(settings):
    os.makedirs(CONFIG_DIR, exist_ok=True)
    with open(SETTINGS_FILE, 'w') as f:
        json.dump(settings, f, indent=2)

# ----------------------------------------------------------------------
# 4. GUI-Klassen
# ----------------------------------------------------------------------
class NewRepoDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(tr("dlg_newrepo_title"))
        self.setModal(True)
        self.resize(400, 300)

        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText(tr("dlg_newrepo_name_placeholder"))
        form.addRow(tr("dlg_newrepo_name_label"), self.name_edit)
        self.desc_edit = QTextEdit()
        self.desc_edit.setPlaceholderText(tr("dlg_newrepo_desc_placeholder"))
        self.desc_edit.setMaximumHeight(100)
        form.addRow(tr("dlg_newrepo_desc_label"), self.desc_edit)
        self.private_check = QCheckBox(tr("dlg_newrepo_private_checkbox"))
        form.addRow(tr("dlg_newrepo_visibility_label"), self.private_check)
        layout.addLayout(form)

        button_box = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        button_box.accepted.connect(self.accept)
        button_box.rejected.connect(self.reject)
        layout.addWidget(button_box)

    def get_repo_data(self):
        return {
            "name": self.name_edit.text().strip(),
            "description": self.desc_edit.toPlainText().strip(),
            "private": self.private_check.isChecked()
        }


# Gängige SPDX-Lizenzkennungen für das "Neues AUR-Paket"-Formular. Arch
# verlangt seit RFC 0016 SPDX-Identifier im PKGBUILD-license-Array statt der
# frueheren Kurzformen wie "GPL2"/"GPL3" - siehe
# https://rfc.archlinux.page/0016-spdx-license-identifiers/. Jeder Eintrag
# ist (Anzeigetext, SPDX-ID). Der "Benutzerdefiniert"-Eintrag (SPDX-ID None)
# wird separat über tr() ergänzt, da er wie der Rest der UI übersetzt ist.
AUR_LICENSE_CHOICES = (
    ("MIT", "MIT"),
    ("GNU General Public License v2.0 (GPL-2.0-or-later)", "GPL-2.0-or-later"),
    ("GNU General Public License v3.0 (GPL-3.0-or-later)", "GPL-3.0-or-later"),
    ("GNU Lesser GPL v2.1 (LGPL-2.1-or-later)", "LGPL-2.1-or-later"),
    ("GNU Lesser GPL v3.0 (LGPL-3.0-or-later)", "LGPL-3.0-or-later"),
    ("Apache License 2.0 (Apache-2.0)", "Apache-2.0"),
    ("BSD 3-Clause (BSD-3-Clause)", "BSD-3-Clause"),
    ("ISC License (ISC)", "ISC"),
    ("The Unlicense (Unlicense)", "Unlicense"),
)


class NewAurPackageDialog(QDialog):
    """Sammelt die Eckdaten für ein neues, noch nicht existierendes
    AUR-Paket (PKGBUILD-Grundgerüst)."""

    def __init__(self, parent=None, suggested_pkgname="", suggested_url="", suggested_desc=""):
        super().__init__(parent)
        self.setWindowTitle(tr("dlg_newaur_title"))
        self.setModal(True)
        self.resize(460, 420)

        layout = QVBoxLayout(self)

        intro = QLabel(tr("dlg_newaur_intro"))
        intro.setWordWrap(True)
        layout.addWidget(intro)

        form = QFormLayout()

        self.pkgname_edit = QLineEdit(suggested_pkgname)
        self.pkgname_edit.setPlaceholderText(tr("dlg_newaur_pkgname_placeholder"))
        form.addRow(tr("dlg_newaur_pkgname_label"), self.pkgname_edit)

        self.pkgver_edit = QLineEdit("1.0.0")
        form.addRow(tr("dlg_newaur_pkgver_label"), self.pkgver_edit)

        self.pkgdesc_edit = QLineEdit(suggested_desc)
        self.pkgdesc_edit.setPlaceholderText(tr("dlg_newaur_pkgdesc_placeholder"))
        form.addRow(tr("dlg_newaur_pkgdesc_label"), self.pkgdesc_edit)

        self.url_edit = QLineEdit(suggested_url)
        self.url_edit.setToolTip(tr("dlg_newaur_url_tooltip"))
        form.addRow(tr("dlg_newaur_url_label"), self.url_edit)

        self.license_combo = QComboBox()
        for label, spdx_id in AUR_LICENSE_CHOICES:
            self.license_combo.addItem(label, spdx_id)
        self.license_combo.addItem(tr("dlg_newaur_license_custom_option"), None)
        self.license_combo.currentIndexChanged.connect(self._on_license_choice_changed)
        form.addRow(tr("dlg_newaur_license_label"), self.license_combo)

        self.license_custom_edit = QLineEdit()
        self.license_custom_edit.setPlaceholderText(tr("dlg_newaur_license_custom_placeholder"))
        self.license_custom_edit.setEnabled(False)
        form.addRow("", self.license_custom_edit)

        self.arch_edit = QLineEdit("x86_64")
        self.arch_edit.setPlaceholderText(tr("dlg_newaur_arch_placeholder"))
        form.addRow(tr("dlg_newaur_arch_label"), self.arch_edit)

        self.depends_edit = QLineEdit()
        self.depends_edit.setPlaceholderText(tr("dlg_newaur_depends_placeholder"))
        form.addRow(tr("dlg_newaur_depends_label"), self.depends_edit)

        layout.addLayout(form)

        hint = QLabel(tr("dlg_newaur_hint"))
        hint.setWordWrap(True)
        hint.setStyleSheet("color: gray; font-style: italic;")
        layout.addWidget(hint)

        button_box = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        button_box.accepted.connect(self.accept)
        button_box.rejected.connect(self.reject)
        layout.addWidget(button_box)

    def _on_license_choice_changed(self, index):
        is_custom = self.license_combo.itemData(index) is None
        self.license_custom_edit.setEnabled(is_custom)
        if is_custom:
            self.license_custom_edit.setFocus()

    def get_package_data(self):
        depends = [d.strip() for d in self.depends_edit.text().split(",") if d.strip()]
        arch = [a.strip() for a in self.arch_edit.text().split(",") if a.strip()] or ["x86_64"]
        chosen_license = self.license_combo.currentData()
        if chosen_license is None:
            chosen_license = self.license_custom_edit.text().strip()
        return {
            "pkgname": self.pkgname_edit.text().strip(),
            "pkgver": self.pkgver_edit.text().strip(),
            "pkgdesc": self.pkgdesc_edit.text().strip(),
            "url": self.url_edit.text().strip(),
            "license": chosen_license or "MIT",
            "arch": arch,
            "depends": depends,
        }


class NewReleaseDialog(QDialog):
    def __init__(self, parent=None, suggested_tag=""):
        super().__init__(parent)
        self.setWindowTitle(tr("dlg_newrelease_title"))
        self.setModal(True)
        self.resize(420, 380)

        layout = QVBoxLayout(self)
        form = QFormLayout()

        self.tag_edit = QLineEdit()
        self.tag_edit.setPlaceholderText(tr("dlg_newrelease_tag_placeholder"))
        if suggested_tag:
            self.tag_edit.setText(suggested_tag)
        form.addRow(tr("dlg_newrelease_tag_label"), self.tag_edit)

        self.target_branch_edit = QLineEdit()
        self.target_branch_edit.setPlaceholderText(tr("dlg_newrelease_target_placeholder"))
        form.addRow(tr("dlg_newrelease_target_label"), self.target_branch_edit)

        self.title_edit = QLineEdit()
        self.title_edit.setPlaceholderText(tr("dlg_newrelease_reltitle_placeholder"))
        form.addRow(tr("dlg_newrelease_reltitle_label"), self.title_edit)

        layout.addLayout(form)

        notes_label = QLabel(tr("dlg_newrelease_notes_label"))
        layout.addWidget(notes_label)
        self.notes_edit = QTextEdit()
        self.notes_edit.setPlaceholderText(tr("dlg_newrelease_notes_placeholder"))
        layout.addWidget(self.notes_edit)

        self.prerelease_check = QCheckBox(tr("dlg_newrelease_prerelease_checkbox"))
        layout.addWidget(self.prerelease_check)

        self.draft_check = QCheckBox(tr("dlg_newrelease_draft_checkbox"))
        layout.addWidget(self.draft_check)

        button_box = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        button_box.accepted.connect(self.accept)
        button_box.rejected.connect(self.reject)
        layout.addWidget(button_box)

    def get_release_data(self):
        return {
            "tag": self.tag_edit.text().strip(),
            "target_branch": self.target_branch_edit.text().strip(),
            "title": self.title_edit.text().strip(),
            "notes": self.notes_edit.toPlainText().strip(),
            "prerelease": self.prerelease_check.isChecked(),
            "draft": self.draft_check.isChecked(),
        }


class ReleaseExistsError(Exception):
    """Für den Tag gibt es auf GitHub bereits ein Release."""
    PREFIX = "RELEASE_EXISTS"

    def __init__(self, tag, url=""):
        super().__init__(f"{self.PREFIX}|{tag}|{url}")
        self.tag = tag
        self.url = url


def parse_release_exists(error_msg):
    """Liefert (tag, url), wenn die Fehlermeldung von ReleaseExistsError
    stammt (der Worker hängt den Traceback an), sonst None."""
    if not error_msg.startswith(ReleaseExistsError.PREFIX + "|"):
        return None
    parts = error_msg.split("\n", 1)[0].split("|", 2)
    return parts[1], (parts[2] if len(parts) > 2 else "")


class GithubWorker(QThread):
    finished = pyqtSignal(object)
    error = pyqtSignal(str)

    def __init__(self, func, *args, **kwargs):
        super().__init__()
        self.func = func
        self.args = args
        self.kwargs = kwargs

    def run(self):
        try:
            result = self.func(*self.args, **self.kwargs)
            self.finished.emit(result)
        except Exception as e:
            # str(e) allein wirft den Traceback weg und macht es bei nicht
            # offensichtlichen Fehlern (z.B. AttributeError an ungewohnter
            # Stelle) fast unmöglich, die genaue Codezeile zu finden. Der
            # volle Traceback wird deshalb mitgeschickt; alle .error-Handler
            # zeigen ihn aktuell 1:1 in der Fehlermeldung an.
            self.error.emit(f"{e}\n\n{traceback.format_exc()}")


# ----------------------------------------------------------------------
# Hilfsfunktionen für die Einrichtungsphase des Update-Assistenten
# ----------------------------------------------------------------------
def git_origin_url(folder):
    """Liest die URL des Remotes 'origin' direkt aus .git/config (ohne
    GitPython - schnell genug, um viele Ordner zu durchsuchen). Gibt None
    zurück, wenn der Ordner kein Git-Repo ist oder keinen origin hat."""
    cfg = os.path.join(folder, ".git", "config")
    try:
        with open(cfg, "r", encoding="utf-8", errors="ignore") as f:
            text = f.read()
    except OSError:
        return None
    m = re.search(r'\[remote "origin"\][^\[]*?url\s*=\s*(\S+)', text)
    return m.group(1) if m else None


def url_matches_repo(url, full_name):
    """True, wenn die Remote-URL zum GitHub-Repo 'user/name' gehört
    (gleiche Logik wie MainWindow._local_repo_matches_selected)."""
    if not url or not full_name:
        return False
    if "@" in url and "://" in url:
        base = "https://" + url.split("@")[-1]
    else:
        base = url
    base = base.rstrip("/")
    if base.lower().endswith(".git"):
        base = base[:-4]
    return base.lower().endswith(full_name.lower())


def list_subfolders(base, limit=300):
    """Unterordner (eine Ebene, ohne versteckte) - begrenzt, damit ein
    riesiger Standardordner den Assistenten nicht ausbremst."""
    result = []
    try:
        for name in sorted(os.listdir(base)):
            if name.startswith("."):
                continue
            path = os.path.join(base, name)
            if os.path.isdir(path):
                result.append(path)
                if len(result) >= limit:
                    break
    except OSError:
        pass
    return result


class UpdateAssistantDialog(QDialog):
    """Geführter Assistent für den kompletten Update-Ablauf.

    Führt Schritt für Schritt durch: Commit -> Push (GitHub) -> optional
    Release erstellen -> optional AUR-Version aktualisieren -> Commit &&
    Push zum AUR. Jeder Schritt muss erledigt sein (oder erkennbar
    nichts zu tun haben), bevor "Weiter" aktiviert wird - so ist eine
    falsche Reihenfolge strukturell ausgeschlossen.

    Ruft bewusst dieselben Methoden auf, die auch die Buttons in den
    Tabs benutzen (on_commit/on_push/_open_release_dialog/
    on_aur_update_version/on_aur_commit_push), um Git-Logik nicht
    doppelt zu pflegen. Läuft modal, damit die main-window-Attribute
    'worker'/'aur_worker' währenddessen nicht durch andere Klicks
    überschrieben werden können."""

    def __init__(self, main_window, aur_only=False, github_only=False, initial_version=""):
        super().__init__(main_window)
        self.main_window = main_window
        main_window._assistant_depth = getattr(main_window, "_assistant_depth", 0) + 1
        self._assistant_counted = True
        # initial_version: Startversion eines neuen Projekts (noch kein
        # Release auf GitHub) - wird dann statt eines Patch-Bumps vorgeschlagen.
        self.initial_version = initial_version
        # aur_only: nur das AUR-Paket nachziehen (GitHub ist schon aktuell):
        # keine Verbindungs-/Repo-/Ordner-Einrichtung, kein Commit/Push/Release.
        self.aur_only = aur_only
        # github_only: nur GitHub (Commit, Push, optional Release), ohne AUR-Teil.
        self.github_only = github_only
        if aur_only:
            self.setWindowTitle(tr("wizard_aur_only_title"))
        elif github_only:
            self.setWindowTitle(tr("wizard_github_only_title"))
        else:
            self.setWindowTitle(tr("wizard_title"))
        self.setModal(True)
        self.resize(560, 480)

        self._order = []      # Reihenfolge der Schritt-Keys für diesen Lauf
        self._pos = -1        # Index in self._order, -1 = Intro-Seite
        self._done = set()    # bereits erfolgreich abgeschlossene Schritt-Keys
        self.new_version = ""  # von der Intro-Seite gewählte neue Version

        # Einrichtungsphase (vor dem eigentlichen Ablauf): Verbindung ->
        # Repository -> lokaler Ordner -> AUR-Ordner. Fehlt etwas, bietet
        # jede Seite eine Auswahl bzw. einen Lösungsvorschlag an.
        self._phase = "setup"
        if aur_only:
            self._setup_order = ["aur"]
        elif github_only:
            self._setup_order = ["connect", "repo", "folder"]
        else:
            self._setup_order = ["connect", "repo", "folder", "aur"]
        self._setup_pos = 0
        self._skip_aur = False
        self._intro_gen = 0
        self._workers = []  # Referenzen auf Worker, damit kein QThread zu früh zerstört wird

        outer = QVBoxLayout(self)

        self.progress_label = QLabel()
        self.progress_label.setWordWrap(True)
        outer.addWidget(self.progress_label)

        self.stack = QStackedWidget()
        outer.addWidget(self.stack, 1)

        nav_layout = QHBoxLayout()
        self.back_btn = QPushButton(tr("wizard_btn_back"))
        self.back_btn.clicked.connect(self._dispatch_back)
        nav_layout.addWidget(self.back_btn)
        nav_layout.addStretch(1)
        self.close_btn = QPushButton(tr("wizard_btn_close"))
        self.close_btn.clicked.connect(self.reject)
        nav_layout.addWidget(self.close_btn)
        self.next_btn = QPushButton(tr("wizard_btn_next"))
        self.next_btn.clicked.connect(self._dispatch_next)
        nav_layout.addWidget(self.next_btn)
        outer.addLayout(nav_layout)

        self.page_index = {}  # Schritt-Key -> Seiten-Widget im QStackedWidget
        self._build_setup_connect_page()
        self._build_setup_repo_page()
        self._build_setup_folder_page()
        self._build_setup_aur_page()
        self._build_commit_page()
        self._build_push_page()
        self._build_release_page()
        self._build_aur_version_page()
        self._build_aur_commit_push_page()
        self._build_summary_page()

        # Die Intro-Seite wird erst nach der Einrichtung gebaut (sie hängt
        # davon ab, was geladen wurde) - siehe _finish_setup().
        if github_only:
            # "Nur AUR"-Abkürzung ergibt im reinen GitHub-Modus keinen Sinn
            self.sc_skip_btn.setVisible(False)
            self.sr_skip_btn.setVisible(False)
        self._apply_tooltips()
        self._enter_setup(0)

    # ------------------------------------------------------------------
    # Hilfsfunktionen
    # ------------------------------------------------------------------
    def _add_page(self, key, widget):
        """Fügt eine Seite hinzu. Existiert der Key schon (Intro-Seite wird
        nach der Einrichtung neu gebaut), wird die alte Seite ersetzt. Es
        werden Widgets statt Indizes gespeichert, weil sich Indizes beim
        Entfernen einer Seite verschieben würden."""
        old = self.page_index.get(key)
        if old is not None:
            self.stack.removeWidget(old)
            old.deleteLater()
        self.stack.addWidget(widget)
        self.page_index[key] = widget
        return widget

    def _invoke_and_hook(self, method, worker_attr, on_success, on_error, *args, **kwargs):
        """Ruft 'method' (eine bestehende Aktions-Methode des Hauptfensters)
        auf und hängt sich an den dabei neu erzeugten Worker (identifiziert
        über den Attributnamen 'worker'/'aur_worker') dran. Gibt False
        zurück, wenn die Methode aus Validierungsgründen (z.B. leere
        Commit-Nachricht) gar keinen neuen Worker gestartet hat."""
        before = getattr(self.main_window, worker_attr, None)
        method(*args, **kwargs)
        after = getattr(self.main_window, worker_attr, None)
        if after is None or after is before:
            return False
        after.finished.connect(on_success)
        after.error.connect(on_error)
        return True

    def _update_progress_label(self):
        if self._phase == "setup":
            self.progress_label.setText(
                tr("wizard_setup_progress", current=self._setup_pos + 1, total=len(self._setup_order))
            )
        elif self._pos < 0:
            self.progress_label.setText(tr("wizard_progress_intro"))
        else:
            self.progress_label.setText(
                tr("wizard_progress_step", current=self._pos + 1, total=len(self._order))
            )
        if self._phase == "setup":
            step_key = "setup_" + self._setup_order[self._setup_pos]
        elif self._pos < 0:
            step_key = "intro"
        else:
            step_key = self._order[self._pos]
        self.progress_label.setToolTip(tr("tip_step_" + step_key))

    # ------------------------------------------------------------------
    # Intro-Seite: Auswahl, welche Teile der Assistent ausführen soll
    # ------------------------------------------------------------------
    def _build_intro_page(self):
        self._intro_gen += 1
        page = QWidget()
        layout = QVBoxLayout(page)

        intro_label = QLabel(tr("wizard_intro_text"))
        intro_label.setWordWrap(True)
        layout.addWidget(intro_label)

        self.wizard_has_github = (
            self.main_window.repo_obj is not None and not self.aur_only
        )
        self.wizard_has_aur = (
            self.main_window.aur_repo_obj is not None and not self.github_only
        )
        # GitHub-Version anzeigen, wenn ein Repository gewählt ist (auch im
        # reinen AUR-Modus, um die aktuelle Release-Version vorzuschlagen)
        self._show_github_version = (
            (self.wizard_has_github or self.aur_only)
            and self.main_window.selected_repo is not None
        )

        if self.aur_only:
            layout.addWidget(self._info_label(tr("wizard_intro_aur_only")))
        elif not self.wizard_has_github:
            layout.addWidget(self._info_label(tr("wizard_intro_no_github")))

        self.release_check = QCheckBox(tr("wizard_check_release"))
        release_possible = (
            self.wizard_has_github and self.main_window.selected_repo is not None
        )
        self.release_check.setEnabled(release_possible)
        # Standardmäßig aktiv (wie beim AUR-Schritt), sobald ein GitHub-
        # Repository ausgewählt ist - sonst wird das Release leicht vergessen.
        self.release_check.setChecked(release_possible)
        if self.wizard_has_github and not release_possible:
            layout.addWidget(self._info_label(tr("wizard_intro_no_release_repo")))
        if not self.aur_only:
            layout.addWidget(self.release_check)

        self.aur_check = QCheckBox(tr("wizard_check_aur"))
        self.aur_check.setEnabled(self.wizard_has_aur)
        self.aur_check.setChecked(self.wizard_has_aur and not self._skip_aur)
        if self.github_only:
            layout.addWidget(self._info_label(tr("wizard_intro_github_only")))
        else:
            if not self.wizard_has_aur:
                layout.addWidget(self._info_label(tr("wizard_intro_no_aur")))
            layout.addWidget(self.aur_check)

        # ---- Neue Version wählen (füttert Release-Tag & AUR-pkgver) ----
        self.current_github_version = None
        self.current_aur_version = (
            self.main_window.aur_version_edit.text().strip() if self.wizard_has_aur else None
        )
        version_relevant = self.wizard_has_aur or self._show_github_version
        if version_relevant:
            version_group = QGroupBox(tr("wizard_version_group_title"))
            v_layout = QVBoxLayout(version_group)

            self.github_version_label = QLabel()
            self.github_version_label.setWordWrap(True)
            if self._show_github_version:
                v_layout.addWidget(self.github_version_label)

            self.aur_version_label = QLabel()
            self.aur_version_label.setWordWrap(True)
            if self.wizard_has_aur:
                self.aur_version_label.setText(
                    tr("wizard_version_current_aur", version=self.current_aur_version)
                )
                v_layout.addWidget(self.aur_version_label)

            field_row = QHBoxLayout()
            field_row.addWidget(QLabel(tr("wizard_new_version_label")))
            self.new_version_edit = QLineEdit()
            self.new_version_edit.setPlaceholderText(tr("wizard_new_version_placeholder"))
            field_row.addWidget(self.new_version_edit)
            v_layout.addLayout(field_row)

            bump_row = QHBoxLayout()
            self.bump_patch_btn = QPushButton(tr("wizard_btn_bump_patch"))
            self.bump_patch_btn.clicked.connect(lambda: self._apply_bump("patch"))
            bump_row.addWidget(self.bump_patch_btn)
            self.bump_minor_btn = QPushButton(tr("wizard_btn_bump_minor"))
            self.bump_minor_btn.clicked.connect(lambda: self._apply_bump("minor"))
            bump_row.addWidget(self.bump_minor_btn)
            self.bump_major_btn = QPushButton(tr("wizard_btn_bump_major"))
            self.bump_major_btn.clicked.connect(lambda: self._apply_bump("major"))
            bump_row.addWidget(self.bump_major_btn)
            v_layout.addLayout(bump_row)

            self.version_hint_label = self._info_label("")
            v_layout.addWidget(self.version_hint_label)

            layout.addWidget(version_group)
        else:
            self.new_version_edit = None

        layout.addStretch(1)
        self._add_page("intro", page)
        self._apply_tooltips()

        if version_relevant:
            self._update_version_suggestion()
        if self._show_github_version:
            self._fetch_current_github_version()

    def _info_label(self, text):
        label = QLabel(text)
        label.setWordWrap(True)
        label.setStyleSheet("color: gray; font-style: italic;")
        return label

    def _fetch_current_github_version(self):
        self.github_version_label.setText(tr("wizard_version_checking"))
        gen = self._intro_gen  # Ergebnisse einer alten Intro-Seite verwerfen
        worker = GithubWorker(self._get_latest_release_tag)
        worker.finished.connect(
            lambda tag, g=gen: self._on_github_version_fetched(tag) if g == self._intro_gen else None
        )
        worker.error.connect(
            lambda _e, g=gen: self._on_github_version_fetched(None) if g == self._intro_gen else None
        )
        self._workers.append(worker)  # Referenz halten
        worker.start()

    def _get_latest_release_tag(self):
        try:
            release = self.main_window.selected_repo.get_latest_release()
            return release.tag_name
        except Exception:
            return None

    def _on_github_version_fetched(self, tag):
        self.current_github_version = tag
        if tag:
            self.github_version_label.setText(tr("wizard_version_current_github", version=tag))
        else:
            self.github_version_label.setText(tr("wizard_version_no_releases"))
        self._update_version_suggestion()

    def _version_baseline(self):
        """Die Version, von der aus Patch/Minor/Major hochgezählt wird:
        bevorzugt der letzte GitHub-Release-Tag, sonst die aktuelle
        AUR-pkgver."""
        return self.current_github_version or self.current_aur_version

    def _update_version_suggestion(self):
        if self.new_version_edit is None:
            return
        baseline = self._version_baseline()
        parseable = baseline is not None and parse_semver(baseline) is not None
        self.bump_patch_btn.setEnabled(parseable)
        self.bump_minor_btn.setEnabled(parseable)
        self.bump_major_btn.setEnabled(parseable)
        if self.aur_only and self.current_github_version:
            # GitHub ist schon aktuell: genau diese Version ins AUR bringen
            # (ohne weiter hochzuzählen), solange sie vom AUR abweicht.
            gh_ver = self.current_github_version.lstrip("vV")
            if gh_ver and gh_ver != self.current_aur_version:
                self.new_version_edit.setText(gh_ver)
                self.version_hint_label.setText(tr("wizard_aur_only_version_hint"))
                return
        if (self.initial_version and not self.current_github_version
                and self.new_version_edit.text().strip() in ("", self.initial_version)):
            self.new_version_edit.setText(self.initial_version)
            self.version_hint_label.setText(tr("wizard_initial_version_hint"))
            return
        if not self.new_version_edit.text().strip():
            if parseable:
                self.new_version_edit.setText(bump_semver(baseline, "patch"))
            elif baseline:
                self.new_version_edit.setText(baseline)
        if baseline and not parseable:
            self.version_hint_label.setText(tr("wizard_version_manual_hint"))
        else:
            self.version_hint_label.setText("")

    def _apply_bump(self, part):
        baseline = self._version_baseline()
        bumped = bump_semver(baseline, part) if baseline else None
        if bumped:
            self.new_version_edit.setText(bumped)

    def _show_intro(self):
        self._phase = "flow"
        self._pos = -1
        self.stack.setCurrentWidget(self.page_index["intro"])
        self.back_btn.setEnabled(True)  # zurück zur Einrichtung
        self.next_btn.setEnabled(self.wizard_has_github or self.wizard_has_aur)
        self.next_btn.setText(tr("wizard_btn_next"))
        self._update_progress_label()

    def _start_flow(self):
        self.new_version = self.new_version_edit.text().strip() if self.new_version_edit else ""
        needs_version = self.release_check.isChecked() or self.aur_check.isChecked()
        if needs_version and not self.new_version:
            QMessageBox.warning(self, tr("msg_error_title"), tr("msg_wizard_version_required"))
            return

        order = []
        if self.wizard_has_github:
            order.append("commit")
            order.append("push")
            if self.release_check.isChecked():
                order.append("release")
        if self.aur_check.isChecked():
            order.append("aur_version")
            order.append("aur_commit_push")
        order.append("summary")
        self._order = order
        self._pos = 0

        self.back_btn.setEnabled(True)
        self._show_step()

    # ------------------------------------------------------------------
    # Navigation zwischen den Schritten
    # ------------------------------------------------------------------
    def _show_step(self):
        key = self._order[self._pos]
        self.stack.setCurrentWidget(self.page_index[key])
        self.back_btn.setEnabled(True)
        self._update_progress_label()
        refresh = getattr(self, f"_refresh_{key}", None)
        if refresh:
            refresh()
        if key == "summary":
            self.next_btn.setText(tr("wizard_btn_finish"))
            self.next_btn.setEnabled(True)
        else:
            self.next_btn.setText(tr("wizard_btn_next"))
            self.next_btn.setEnabled(key in self._done)

    def _go_next(self):
        if self._pos == len(self._order) - 1:
            self.accept()
            return
        self._pos += 1
        self._show_step()

    def _go_back(self):
        if self._pos < 0:
            # Intro-Seite: zurück in die Einrichtung
            self._enter_setup(len(self._setup_order) - 1, direction=-1)
            return
        if self._pos == 0:
            self._show_intro()
            return
        self._pos -= 1
        self._show_step()

    def _mark_done(self, key):
        self._done.add(key)
        if self._order[self._pos] == key:
            self.next_btn.setEnabled(True)

    def done(self, result):
        if getattr(self, "_assistant_counted", False):
            self._assistant_counted = False
            mw = self.main_window
            mw._assistant_depth = max(0, getattr(mw, "_assistant_depth", 1) - 1)
        super().done(result)

    def reject(self):
        """Warnt beim Schließen, solange der Ablauf gestartet ist und noch
        Schritte offen sind - genau das Szenario, das dazu führt, dass z.B.
        die AUR-Version lokal aktualisiert, aber nie gepusht wird."""
        pending = [
            key for key in self._order
            if key != "summary" and key not in self._done
        ]
        if self._pos >= 0 and pending:
            reply = QMessageBox.question(
                self,
                tr("wizard_close_confirm_title"),
                tr("wizard_close_confirm_text"),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
        super().reject()

    # ==================================================================
    # EINRICHTUNGSPHASE: Verbindung -> Repository -> Ordner -> AUR
    # ------------------------------------------------------------------
    # Grundidee: Fehlt etwas (keine Verbindung, kein Repository, kein
    # lokaler Ordner, kein AUR-Ordner), bietet die jeweilige Seite eine
    # Auswahl an und macht - wo möglich - einen konkreten Vorschlag
    # (z.B. "Repository klonen"). Wie im restlichen Assistenten werden
    # dafür die bestehenden Methoden des Hauptfensters benutzt.
    # ==================================================================
    def _dispatch_next(self):
        if self._phase == "setup":
            self._setup_next()
        elif self._pos < 0:
            self._start_flow()
        else:
            self._go_next()

    def _dispatch_back(self):
        if self._phase == "setup":
            self._setup_back()
        else:
            self._go_back()

    def _apply_tooltips(self):
        """Setzt die Tooltips aller festen Bedienelemente. Wird nach dem
        Aufbau der Seiten und nach jedem Neubau der Intro-Seite aufgerufen."""
        pairs = (
            ("back_btn", "tip_btn_back"), ("next_btn", "tip_btn_next"),
            ("close_btn", "tip_btn_close"),
            ("sc_saved_btn", "tip_connect_saved"), ("sc_other_btn", "tip_connect_other"),
            ("sc_user_edit", "tip_connect_user"), ("sc_token_edit", "tip_connect_token"),
            ("sc_create_token_btn", "tip_connect_create_token"),
            ("sc_connect_btn", "tip_connect_btn"), ("sc_skip_btn", "tip_skip_github"),
            ("sr_filter", "tip_repo_filter"), ("sr_list", "tip_repo_list"),
            ("sr_refresh_btn", "tip_repo_refresh"), ("sr_new_btn", "tip_repo_new"),
            ("sr_skip_btn", "tip_skip_github"),
            ("sf_list", "tip_folder_list"), ("sf_default_btn", "tip_folder_default"),
            ("sa_list", "tip_aur_list"),
            ("release_check", "tip_intro_release"), ("aur_check", "tip_intro_aur"),
            ("new_version_edit", "tip_intro_version"),
            ("bump_patch_btn", "tip_bump_patch"), ("bump_minor_btn", "tip_bump_minor"),
            ("bump_major_btn", "tip_bump_major"),
            ("wizard_commit_msg_edit", "tip_commit_msg"), ("commit_run_btn", "tip_commit_run"),
            ("push_run_btn", "tip_push_run"),
            ("release_run_btn", "tip_release_run"), ("release_skip_btn", "tip_release_skip"),
            ("wizard_aur_version_edit", "tip_aur_version_edit"),
            ("aur_version_run_btn", "tip_aur_version_run"),
            ("wizard_aur_commit_msg_edit", "tip_aur_commit_msg"),
            ("aur_commit_push_run_btn", "tip_aur_commit_push_run"),
        )
        for attr, key in pairs:
            widget = getattr(self, attr, None)
            if widget is not None:
                widget.setToolTip(tr(key))

    def _setup_has_connection(self):
        return self.main_window.github is not None

    def _enter_setup(self, pos, direction=1):
        """Zeigt Einrichtungsschritt 'pos'. Die Verbindungsseite wird
        übersprungen, solange schon verbunden ist."""
        while (
            0 <= pos < len(self._setup_order)
            and self._setup_order[pos] == "connect"
            and self._setup_has_connection()
        ):
            pos += direction
        if pos < 0:
            pos = 0
        if pos >= len(self._setup_order):
            self._finish_setup()
            return
        self._phase = "setup"
        self._pos = -1
        self._setup_pos = pos
        key = self._setup_order[pos]
        self.stack.setCurrentWidget(self.page_index["setup_" + key])
        self.back_btn.setEnabled(pos > 0 and any(
            not (k == "connect" and self._setup_has_connection())
            for k in self._setup_order[:pos]
        ))
        self.next_btn.setText(tr("wizard_btn_next"))
        self.next_btn.setEnabled(False)
        self._update_progress_label()
        getattr(self, f"_setup_refresh_{key}")()

    def _setup_current_key(self):
        return self._setup_order[self._setup_pos]

    def _setup_next(self):
        key = self._setup_current_key()
        if getattr(self, f"_setup_commit_{key}")():
            self._enter_setup(self._setup_pos + 1)

    def _setup_back(self):
        # Ohne GitHub-Verbindung (nur AUR) führt "Zurück" direkt zur Verbindungsseite
        if not self._setup_has_connection():
            self._enter_setup(0)
            return
        self._enter_setup(self._setup_pos - 1, direction=-1)

    def _setup_skip_github(self):
        """Springt direkt zur AUR-Auswahl (für Nutzer, die nur das AUR-Paket pflegen)."""
        self._enter_setup(self._setup_order.index("aur"))

    def _finish_setup(self):
        self._phase = "flow"
        self._build_intro_page()
        self._show_intro()

    def _setup_set_next(self, enabled):
        self.next_btn.setEnabled(bool(enabled))

    def _setup_hook_current(self, key, fn):
        """Führt fn nur aus, wenn der Assistent noch auf dieser Setup-Seite steht."""
        if self._phase == "setup" and self._setup_current_key() == key:
            fn()

    # ------------------------------------------------------------------
    # Setup 1: Verbindung zu GitHub
    # ------------------------------------------------------------------
    def _build_setup_connect_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.addWidget(self._title_label(tr("wizard_setup_connect_title")))

        self.sc_info = QLabel()
        self.sc_info.setWordWrap(True)
        layout.addWidget(self.sc_info)

        self.sc_saved_row = QWidget()
        saved_layout = QHBoxLayout(self.sc_saved_row)
        saved_layout.setContentsMargins(0, 0, 0, 0)
        self.sc_saved_btn = QPushButton(tr("wizard_setup_connect_yes"))
        self.sc_saved_btn.clicked.connect(self._setup_connect_saved)
        saved_layout.addWidget(self.sc_saved_btn)
        self.sc_other_btn = QPushButton(tr("wizard_setup_connect_other"))
        self.sc_other_btn.clicked.connect(lambda: self.sc_manual_group.setVisible(True))
        saved_layout.addWidget(self.sc_other_btn)
        saved_layout.addStretch(1)
        layout.addWidget(self.sc_saved_row)

        self.sc_manual_group = QWidget()
        form = QFormLayout(self.sc_manual_group)
        form.setContentsMargins(0, 0, 0, 0)
        self.sc_user_edit = QLineEdit()
        form.addRow(tr("wizard_setup_connect_user"), self.sc_user_edit)
        self.sc_token_edit = QLineEdit()
        self.sc_token_edit.setEchoMode(QLineEdit.EchoMode.Password)
        form.addRow(tr("wizard_setup_connect_token"), self.sc_token_edit)
        btn_row = QHBoxLayout()
        self.sc_create_token_btn = QPushButton(tr("wizard_setup_connect_create_token"))
        self.sc_create_token_btn.clicked.connect(self.main_window.on_create_token)
        btn_row.addWidget(self.sc_create_token_btn)
        self.sc_connect_btn = QPushButton(tr("wizard_setup_connect_btn"))
        self.sc_connect_btn.clicked.connect(self._setup_connect_manual)
        btn_row.addWidget(self.sc_connect_btn)
        btn_row.addStretch(1)
        form.addRow(btn_row)
        layout.addWidget(self.sc_manual_group)

        self.sc_status = QLabel()
        self.sc_status.setWordWrap(True)
        layout.addWidget(self.sc_status)

        self.sc_skip_btn = QPushButton(tr("wizard_setup_skip_github"))
        self.sc_skip_btn.clicked.connect(self._setup_skip_github)
        skip_row = QHBoxLayout()
        skip_row.addWidget(self.sc_skip_btn)
        skip_row.addStretch(1)
        layout.addLayout(skip_row)

        layout.addStretch(1)
        self._add_page("setup_connect", page)

    def _setup_refresh_connect(self):
        cfg = load_config()
        self.sc_status.setText("")
        self._setup_connect_busy(False)
        has_saved = bool(cfg.get("username") and cfg.get("token"))
        if has_saved:
            self.sc_info.setText(tr("wizard_setup_connect_saved", username=cfg["username"]))
            self.sc_manual_group.setVisible(False)
        else:
            self.sc_info.setText(tr("wizard_setup_connect_none"))
            self.sc_manual_group.setVisible(True)
        self.sc_saved_row.setVisible(has_saved)
        self.sc_user_edit.setText(cfg.get("username", "") or self.main_window.user_edit.text())
        if not self.sc_token_edit.text():
            self.sc_token_edit.setText(cfg.get("token", ""))
        self._setup_set_next(False)

    def _setup_connect_busy(self, busy):
        for w in (self.sc_saved_btn, self.sc_other_btn, self.sc_connect_btn,
                  self.sc_create_token_btn, self.sc_skip_btn):
            w.setEnabled(not busy)

    def _setup_connect_saved(self):
        cfg = load_config()
        self._setup_do_connect(cfg.get("username", ""), cfg.get("token", ""))

    def _setup_connect_manual(self):
        self._setup_do_connect(self.sc_user_edit.text().strip(), self.sc_token_edit.text().strip())

    def _setup_do_connect(self, username, token):
        if not username or not token:
            self.sc_manual_group.setVisible(True)
            self.sc_status.setText(tr("wizard_setup_connect_missing"))
            return
        mw = self.main_window
        mw.user_edit.setText(username)
        mw.token_edit.setText(token)
        self.sc_status.setText(tr("wizard_setup_connecting"))
        self._setup_connect_busy(True)
        started = self._invoke_and_hook(
            mw.on_connect, "worker", self._on_setup_connected, self._on_setup_connect_failed
        )
        if not started:
            self._setup_connect_busy(False)
            self.sc_status.setText(tr("wizard_setup_connect_fail_other"))

    def _on_setup_connected(self, _result):
        # Das Hauptfenster hat sein finished-Signal zuerst verarbeitet:
        # github/repos sind bereits gesetzt und die Zugangsdaten gespeichert.
        def go():
            self.sc_status.setText(tr("wizard_setup_connected", username=self.main_window.current_user.login))
            self._enter_setup(self._setup_pos + 1)
        self._setup_hook_current("connect", go)

    def _on_setup_connect_failed(self, error_msg):
        def show():
            self._setup_connect_busy(False)
            self.sc_manual_group.setVisible(True)
            if "401" in error_msg or "Bad credentials" in error_msg:
                text = tr("wizard_setup_connect_fail_token")
            elif any(w in error_msg for w in ("Connection", "resolve", "timed out", "Max retries", "Network")):
                text = tr("wizard_setup_connect_fail_network")
            else:
                text = tr("wizard_setup_connect_fail_other")
            self.sc_status.setText(text)
        self._setup_hook_current("connect", show)

    def _setup_commit_connect(self):
        return self._setup_has_connection()

    # ------------------------------------------------------------------
    # Setup 2: GitHub-Repository wählen
    # ------------------------------------------------------------------
    def _build_setup_repo_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.addWidget(self._title_label(tr("wizard_setup_repo_title")))

        self.sr_filter = QLineEdit()
        self.sr_filter.setPlaceholderText(tr("wizard_setup_repo_filter_placeholder"))
        self.sr_filter.textChanged.connect(self._setup_repo_apply_filter)
        layout.addWidget(self.sr_filter)

        self.sr_list = QListWidget()
        self.sr_list.itemSelectionChanged.connect(self._setup_repo_selection_changed)
        self.sr_list.itemDoubleClicked.connect(lambda _i: self._setup_next())
        layout.addWidget(self.sr_list, 1)

        self.sr_hint = QLabel()
        self.sr_hint.setWordWrap(True)
        layout.addWidget(self.sr_hint)

        btn_row = QHBoxLayout()
        self.sr_refresh_btn = QPushButton(tr("wizard_setup_repo_refresh"))
        self.sr_refresh_btn.clicked.connect(self._setup_repo_refresh_clicked)
        btn_row.addWidget(self.sr_refresh_btn)
        self.sr_new_btn = QPushButton(tr("wizard_setup_repo_new"))
        self.sr_new_btn.clicked.connect(self._setup_repo_new_clicked)
        btn_row.addWidget(self.sr_new_btn)
        self.sr_skip_btn = QPushButton(tr("wizard_setup_skip_github"))
        self.sr_skip_btn.clicked.connect(self._setup_skip_github)
        btn_row.addWidget(self.sr_skip_btn)
        btn_row.addStretch(1)
        layout.addLayout(btn_row)
        self._add_page("setup_repo", page)

    def _setup_refresh_repo(self):
        mw = self.main_window
        preselect = mw.selected_repo.full_name if mw.selected_repo else None
        if preselect is None and mw.repo_obj is not None:
            # Ein bereits geladener lokaler Ordner verrät, welches Repo gemeint ist
            url = git_origin_url(mw.local_repo_path) if mw.local_repo_path else None
            for repo in mw.repos:
                if url_matches_repo(url, repo.full_name):
                    preselect = repo.full_name
                    break
        self.sr_filter.clear()
        self._setup_repo_fill(preselect)

    def _setup_repo_fill(self, preselect=None):
        mw = self.main_window
        if preselect is None:
            current = self.sr_list.currentItem()
            if current is not None:
                preselect = current.data(Qt.ItemDataRole.UserRole).full_name
        self.sr_list.blockSignals(True)
        self.sr_list.clear()
        select_item = None
        for repo in mw.repos:
            label = repo.name + ("  🔒" if getattr(repo, "private", False) else "")
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, repo)
            tip = repo.full_name
            if getattr(repo, "description", None):
                tip += "\n" + repo.description
            item.setToolTip(tip)
            self.sr_list.addItem(item)
            if preselect and repo.full_name == preselect:
                select_item = item
        self.sr_list.blockSignals(False)
        if select_item is not None:
            self.sr_list.setCurrentItem(select_item)
            self.sr_list.scrollToItem(select_item)
        self._setup_repo_apply_filter()
        if not mw.repos:
            self.sr_hint.setText(tr("wizard_setup_repo_empty"))
            self.sr_new_btn.setDefault(True)
        else:
            self.sr_hint.setText(tr("wizard_setup_repo_count", count=len(mw.repos)))
        self._setup_repo_selection_changed()

    def _setup_repo_apply_filter(self):
        needle = self.sr_filter.text().strip().lower()
        for i in range(self.sr_list.count()):
            item = self.sr_list.item(i)
            item.setHidden(bool(needle) and needle not in item.text().lower())

    def _setup_repo_selection_changed(self):
        self._setup_set_next(bool(self.sr_list.selectedItems()))

    def _setup_repo_busy(self, busy):
        self.sr_refresh_btn.setEnabled(not busy)
        self.sr_new_btn.setEnabled(not busy)
        self.sr_skip_btn.setEnabled(not busy)

    def _setup_repo_refresh_clicked(self, select=None):
        self._setup_repo_busy(True)
        self.sr_hint.setText(tr("wizard_setup_repo_loading"))
        keep = select if isinstance(select, str) else None
        started = self._invoke_and_hook(
            self.main_window.on_refresh, "worker",
            lambda _r: self._setup_hook_current("repo", lambda: self._after_repo_refresh(keep)),
            lambda _e: self._setup_hook_current("repo", lambda: self._after_repo_refresh(keep)),
        )
        if not started:
            self._setup_repo_busy(False)
            self._setup_repo_fill()

    def _after_repo_refresh(self, select=None):
        self._setup_repo_busy(False)
        self._setup_repo_fill(select)

    def _setup_repo_new_clicked(self):
        started = self._invoke_and_hook(
            self.main_window.on_new_repo, "worker", self._on_setup_repo_created, lambda _e: None
        )
        # started == False: Dialog abgebrochen o.ä. - nichts zu tun

    def _on_setup_repo_created(self, repo):
        # _on_create_finished des Hauptfensters hat bereits ein Refresh gestartet
        # (neuer main_window.worker) - an dessen Ende das neue Repo auswählen.
        worker = self.main_window.worker
        name = repo.full_name
        if worker is not None:
            worker.finished.connect(
                lambda _r: self._setup_hook_current("repo", lambda: self._setup_repo_fill(name))
            )

    def _setup_commit_repo(self):
        items = self.sr_list.selectedItems()
        if not items:
            self.sr_hint.setText(tr("wizard_setup_repo_pick"))
            return False
        repo = items[0].data(Qt.ItemDataRole.UserRole)
        mw = self.main_window
        # Auswahl im Hauptfenster spiegeln (löst on_repo_selected aus)
        for i in range(mw.repo_list.count()):
            it = mw.repo_list.item(i)
            if it.data(Qt.ItemDataRole.UserRole).full_name == repo.full_name:
                mw.repo_list.setCurrentItem(it)
                break
        mw.selected_repo = repo
        mw.on_repo_selected() if mw.repo_list.selectedItems() else None
        mw.selected_repo = repo
        return True

    # ------------------------------------------------------------------
    # Setup 3: lokaler Ordner
    # ------------------------------------------------------------------
    def _build_setup_folder_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        self.sf_title = self._title_label("")
        layout.addWidget(self.sf_title)
        self.sf_intro = QLabel(tr("wizard_setup_folder_intro"))
        self.sf_intro.setWordWrap(True)
        layout.addWidget(self.sf_intro)

        self.sf_list = QListWidget()
        self.sf_list.itemSelectionChanged.connect(
            lambda: self._setup_set_next(bool(self.sf_list.selectedItems()) and not self._sf_busy)
        )
        layout.addWidget(self.sf_list, 1)

        self.sf_hint = QLabel()
        self.sf_hint.setWordWrap(True)
        layout.addWidget(self.sf_hint)

        row = QHBoxLayout()
        self.sf_default_label = QLabel()
        self.sf_default_label.setWordWrap(True)
        row.addWidget(self.sf_default_label, 1)
        self.sf_default_btn = QPushButton(tr("wizard_setup_folder_change_default"))
        self.sf_default_btn.clicked.connect(self._setup_folder_change_default)
        row.addWidget(self.sf_default_btn)
        layout.addLayout(row)
        self._sf_busy = False
        self._add_page("setup_folder", page)

    def _setup_folder_change_default(self):
        self.main_window.on_change_default_folder()
        self._setup_refresh_folder()

    def _setup_find_local_copies(self, repo):
        """Sucht im Standardordner (eine Ebene tief) Ordner, deren origin
        zum gewählten GitHub-Repository gehört."""
        mw = self.main_window
        found = []
        if not mw.default_folder or not os.path.isdir(mw.default_folder):
            return found
        for path in list_subfolders(mw.default_folder):
            if url_matches_repo(git_origin_url(path), repo.full_name):
                found.append(path)
        return found

    def _setup_refresh_folder(self):
        mw = self.main_window
        repo = mw.selected_repo
        self._sf_busy = False
        self.sf_list.clear()
        self.sf_default_label.setText(
            tr("wizard_setup_folder_default_label", path=mw.default_folder or "–")
        )
        if repo is None:
            self.sf_title.setText(tr("wizard_setup_folder_title", name="–"))
            self.sf_hint.setText(tr("wizard_setup_folder_no_repo"))
            self._setup_set_next(False)
            return
        self.sf_title.setText(tr("wizard_setup_folder_title", name=repo.name))

        def add(kind, path, text, suggested=False):
            item = QListWidgetItem(text)
            item.setData(Qt.ItemDataRole.UserRole, (kind, path))
            item.setToolTip(tr("tip_folder_" + kind, path=path or "", name=repo.name))
            self.sf_list.addItem(item)
            return item

        listed = set()
        first = None
        if mw.repo_obj is not None and mw.local_repo_path and mw._local_repo_matches_selected():
            first = add("loaded", mw.local_repo_path,
                        tr("wizard_setup_folder_loaded", path=mw.local_repo_path))
            listed.add(os.path.normpath(mw.local_repo_path))
        found = [p for p in self._setup_find_local_copies(repo) if os.path.normpath(p) not in listed]
        for path in found:
            it = add("load", path, tr("wizard_setup_folder_found", path=path))
            first = first or it
            listed.add(os.path.normpath(path))

        target = os.path.join(mw.default_folder, repo.name) if mw.default_folder else None
        suggestion_item = None
        if target and os.path.normpath(target) not in listed:
            if os.path.isdir(os.path.join(target, ".git")):
                it = add("load_link", target, tr("wizard_setup_folder_unlinked", path=target))
                first = first or it
            elif not os.path.exists(target):
                suggestion_item = add("clone", target, tr("wizard_setup_folder_clone", path=target))
                if getattr(repo, "size", 0) == 0:
                    add("init", target, tr("wizard_setup_folder_init"))
        add("browse", None, tr("wizard_setup_folder_browse"))

        if first is not None:
            self.sf_list.setCurrentItem(first)
            self.sf_hint.setText("")
        elif suggestion_item is not None:
            self.sf_list.setCurrentItem(suggestion_item)
            self.sf_hint.setText(tr("wizard_setup_folder_none_hint", name=repo.name))
        else:
            if not mw.default_folder:
                self.sf_hint.setText(tr("wizard_setup_folder_no_default"))
            elif target and os.path.exists(target):
                self.sf_hint.setText(tr("wizard_setup_folder_exists_not_git", path=target))
            self.sf_list.setCurrentRow(self.sf_list.count() - 1)
        self._setup_set_next(bool(self.sf_list.selectedItems()))

    def _setup_folder_matches(self):
        mw = self.main_window
        return mw.repo_obj is not None and mw._local_repo_matches_selected()

    def _setup_folder_link_if_needed(self, path):
        """Lädt 'path' und verknüpft ihn bei Bedarf mit dem gewählten
        GitHub-Repository. Gibt True zurück, wenn danach alles passt."""
        mw = self.main_window
        repo = mw.selected_repo
        if not mw._load_repo(path):
            return False
        if mw._local_repo_matches_selected():
            return True
        if mw.repo_obj.remotes:
            reply = QMessageBox.question(
                self, tr("wizard_setup_folder_relink_title"),
                tr("wizard_setup_folder_relink_q", path=path, name=repo.name),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No
            )
            if reply != QMessageBox.StandardButton.Yes:
                return False
        mw.on_link_remote()
        return mw._local_repo_matches_selected()

    def _setup_commit_folder(self):
        mw = self.main_window
        item = self.sf_list.currentItem()
        if item is None:
            return False
        kind, path = item.data(Qt.ItemDataRole.UserRole)
        repo = mw.selected_repo

        if kind == "loaded":
            return True
        if kind == "load":
            return bool(mw._load_repo(path)) and self._setup_folder_matches()
        if kind == "load_link":
            ok = self._setup_folder_link_if_needed(path)
            if not ok:
                self.sf_hint.setText(tr("wizard_setup_folder_not_linked", name=repo.name))
            return ok
        if kind == "browse":
            start = mw.default_folder or os.path.expanduser("~")
            folder = QFileDialog.getExistingDirectory(
                self, tr("dlg_choose_local_repo_folder"), start, QFileDialog.Option.ShowDirsOnly
            )
            if not folder:
                return False
            if not os.path.isdir(os.path.join(folder, ".git")):
                reply = QMessageBox.question(
                    self, tr("wizard_setup_folder_not_git_title"),
                    tr("wizard_setup_folder_not_git_q", path=folder, name=repo.name),
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.Yes
                )
                if reply != QMessageBox.StandardButton.Yes:
                    return False
                try:
                    Repo.init(folder)
                except Exception as e:
                    QMessageBox.critical(self, tr("msg_error_title"), tr("msg_init_error", error=e))
                    return False
            ok = self._setup_folder_link_if_needed(folder)
            if not ok:
                self.sf_hint.setText(tr("wizard_setup_folder_not_linked", name=repo.name))
            return ok
        if kind == "init":
            mw.on_init_repo()  # fragt selbst nach dem Namen
            ok = self._setup_folder_matches()
            if not ok:
                self.sf_hint.setText(tr("wizard_setup_folder_failed"))
            return ok
        if kind == "clone":
            self._sf_busy = True
            self._setup_set_next(False)
            self.sf_hint.setText(tr("wizard_setup_folder_running"))
            started = self._invoke_and_hook(
                mw.on_clone_repo, "worker", self._on_setup_clone_done, self._on_setup_clone_failed
            )
            if not started:
                self._sf_busy = False
                self._setup_set_next(True)
                self.sf_hint.setText("")
            return False  # weiter geht es erst, wenn der Klon fertig ist
        return False

    def _on_setup_clone_done(self, _repo):
        def go():
            self._sf_busy = False
            if self._setup_folder_matches():
                self._enter_setup(self._setup_pos + 1)
            else:
                self._setup_refresh_folder()
                self.sf_hint.setText(tr("wizard_setup_folder_failed"))
        self._setup_hook_current("folder", go)

    def _on_setup_clone_failed(self, _error):
        def show():
            self._sf_busy = False
            self._setup_set_next(bool(self.sf_list.selectedItems()))
            self.sf_hint.setText(tr("wizard_setup_folder_failed"))
        self._setup_hook_current("folder", show)

    # ------------------------------------------------------------------
    # Setup 4: AUR-Ordner (optional)
    # ------------------------------------------------------------------
    def _build_setup_aur_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.addWidget(self._title_label(tr("wizard_setup_aur_title")))
        intro = QLabel(tr("wizard_setup_aur_intro"))
        intro.setWordWrap(True)
        layout.addWidget(intro)
        self.sa_list = QListWidget()
        layout.addWidget(self.sa_list, 1)
        self.sa_hint = QLabel()
        self.sa_hint.setWordWrap(True)
        layout.addWidget(self.sa_hint)
        self._add_page("setup_aur", page)

    def _setup_find_aur_folders(self):
        """Sucht Ordner mit PKGBUILD und einem origin auf aur.archlinux.org."""
        mw = self.main_window
        bases = []
        for b in (mw.get_aur_base_folder(), mw.aur_default_folder, mw.default_folder):
            if b and os.path.isdir(b) and b not in bases:
                bases.append(b)
        if mw.aur_default_folder and os.path.isdir(mw.aur_default_folder):
            parent = os.path.dirname(mw.aur_default_folder)
            if os.path.isdir(parent):
                bases.append(parent)
        if mw.local_repo_path:
            parent = os.path.dirname(mw.local_repo_path)
            if os.path.isdir(parent):
                bases.append(parent)
        candidates = []
        for base in bases:
            candidates.append(base)
            candidates.extend(list_subfolders(base))
        result, seen = [], set()
        for path in candidates:
            norm = os.path.normpath(path)
            if norm in seen:
                continue
            seen.add(norm)
            if not os.path.isfile(os.path.join(path, "PKGBUILD")):
                continue
            url = git_origin_url(path) or ""
            if "aur.archlinux.org" in url:
                result.append(path)
        name = mw.selected_repo.name.lower() if mw.selected_repo else ""
        result.sort(key=lambda p: (name not in os.path.basename(p).lower(), p))
        return result

    def _setup_refresh_aur(self):
        mw = self.main_window
        self.sa_list.clear()

        def add(kind, path, text):
            item = QListWidgetItem(text)
            item.setData(Qt.ItemDataRole.UserRole, (kind, path))
            item.setToolTip(tr("tip_aur_" + kind, path=path or ""))
            self.sa_list.addItem(item)
            return item

        listed = set()
        first = None
        if mw.aur_repo_obj is not None and mw.aur_folder:
            first = add("loaded", mw.aur_folder, tr("wizard_setup_aur_loaded", path=mw.aur_folder))
            listed.add(os.path.normpath(mw.aur_folder))
        found = [p for p in self._setup_find_aur_folders() if os.path.normpath(p) not in listed]
        for path in found:
            it = add("load", path, tr("wizard_setup_aur_found", path=path))
            first = first or it
        add("browse", None, tr("wizard_setup_aur_browse"))
        if mw.selected_repo is not None:
            add("new", None, tr("wizard_setup_aur_new"))
        skip = add("skip", None, tr("wizard_setup_aur_skip"))

        hints = []
        if first is None:
            hints.append(tr("wizard_setup_aur_none_hint"))
        if mw.local_repo_path and os.path.isfile(os.path.join(mw.local_repo_path, "PKGBUILD")):
            hints.append(tr("wizard_setup_aur_pkgbuild_hint"))
        self.sa_hint.setText("\n".join(hints))
        self.sa_list.setCurrentItem(first or skip)
        self._setup_set_next(True)
        self.next_btn.setText(tr("wizard_btn_next"))

    def _setup_commit_aur(self):
        mw = self.main_window
        item = self.sa_list.currentItem()
        if item is None:
            return False
        kind, path = item.data(Qt.ItemDataRole.UserRole)
        self._skip_aur = False

        if kind == "loaded":
            return True
        if kind == "skip":
            self._skip_aur = True
            return True
        if kind == "load":
            if mw._load_aur_repo(path):
                mw.aur_default_folder = path
                settings = load_settings()
                settings["aur_default_folder"] = path
                save_settings(settings)
                return True
            self.sa_hint.setText(tr("wizard_setup_folder_failed"))
            return False
        if kind == "browse":
            before = mw.aur_folder
            mw.on_aur_browse_folder()
            if mw.aur_repo_obj is not None and mw.aur_folder != before:
                return True
            return False
        if kind == "new":
            started = self._invoke_and_hook(
                lambda: mw.on_new_aur_package(prefill_repo=mw.selected_repo),
                "aur_worker", self._on_setup_aur_created, lambda _e: None
            )
            return False  # weiter geht es erst, wenn das Paket angelegt ist
        return False

    def _on_setup_aur_created(self, _data):
        self._setup_hook_current("aur", lambda: self._enter_setup(self._setup_pos + 1))


    # ------------------------------------------------------------------
    # Schritt: GitHub Commit
    # ------------------------------------------------------------------
    def _build_commit_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.addWidget(self._title_label(tr("wizard_step_commit_title")))

        self.commit_status_label = QLabel()
        self.commit_status_label.setWordWrap(True)
        layout.addWidget(self.commit_status_label)

        layout.addWidget(QLabel(tr("aur_commit_msg_label")))
        self.wizard_commit_msg_edit = QLineEdit()
        self.wizard_commit_msg_edit.setPlaceholderText(tr("local_commit_msg_placeholder"))
        layout.addWidget(self.wizard_commit_msg_edit)

        self.commit_run_btn = QPushButton(tr("wizard_btn_run_commit"))
        self.commit_run_btn.clicked.connect(self._do_commit)
        layout.addWidget(self.commit_run_btn)
        layout.addStretch(1)
        self._add_page("commit", page)

    def _refresh_commit(self):
        if not self.main_window.repo_obj:
            self.commit_status_label.setText(tr("wizard_no_local_repo"))
            self.commit_run_btn.setEnabled(False)
            return
        status_output = self.main_window.repo_obj.git.status(porcelain=True)
        dirty = len([l for l in status_output.splitlines() if l.strip()])
        if dirty == 0:
            self.commit_status_label.setText(tr("wizard_step_nothing_to_do"))
            self.commit_run_btn.setEnabled(False)
            self.wizard_commit_msg_edit.setEnabled(False)
            self._mark_done("commit")
        else:
            self.commit_status_label.setText(
                tr("wizard_commit_dirty_count", count=dirty)
            )
            self.commit_run_btn.setEnabled(True)
            self.wizard_commit_msg_edit.setEnabled(True)

    def _do_commit(self):
        msg = self.wizard_commit_msg_edit.text().strip()
        if not msg:
            QMessageBox.warning(self, tr("msg_error_title"), tr("msg_commit_msg_required"))
            return
        self.main_window.commit_msg_edit.setText(msg)
        self.commit_run_btn.setEnabled(False)
        started = self._invoke_and_hook(
            self.main_window.on_commit, "worker",
            self._on_commit_step_success, self._on_commit_step_error
        )
        if not started:
            self.commit_run_btn.setEnabled(True)

    def _on_commit_step_success(self, _result):
        self.commit_status_label.setText(tr("wizard_step_done"))
        self.wizard_commit_msg_edit.clear()
        self._mark_done("commit")

    def _on_commit_step_error(self, error_msg):
        self.commit_run_btn.setEnabled(True)
        QMessageBox.critical(self, tr("msg_error_title"), tr("msg_commit_error", error=error_msg))

    # ------------------------------------------------------------------
    # Schritt: GitHub Push
    # ------------------------------------------------------------------
    def _build_push_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.addWidget(self._title_label(tr("wizard_step_push_title")))

        self.push_status_label = QLabel()
        self.push_status_label.setWordWrap(True)
        layout.addWidget(self.push_status_label)

        self.push_run_btn = QPushButton(tr("wizard_btn_run_push"))
        self.push_run_btn.clicked.connect(self._do_push)
        layout.addWidget(self.push_run_btn)
        layout.addStretch(1)
        self._add_page("push", page)

    def _refresh_push(self):
        if not self.main_window.repo_obj:
            self.push_status_label.setText(tr("wizard_no_local_repo"))
            self.push_run_btn.setEnabled(False)
            return
        self.push_status_label.setText(tr("status_checking_repo_state"))
        self.push_run_btn.setEnabled(False)
        worker = GithubWorker(self.main_window._analyze_repo_state)
        worker.finished.connect(self._on_push_state_checked)
        worker.error.connect(lambda e: self.push_status_label.setText(tr("wizard_check_failed", error=e)))
        self._push_check_worker = worker  # Referenz halten, sonst wird der Thread evtl. zerstört
        worker.start()

    def _on_push_state_checked(self, result):
        kind = result.get("state")
        if kind == "up_to_date" or kind == "pull_needed":
            # Nichts (mehr) zu pushen. Bei 'pull_needed' fehlen zwar neuere
            # Remote-Commits lokal, das ändert aber nichts daran, was schon
            # auf GitHub liegt - für ein Release ist das unkritisch.
            self.push_status_label.setText(tr("wizard_step_nothing_to_do"))
            self.push_run_btn.setEnabled(False)
            self._mark_done("push")
        elif kind == "diverged":
            # Lokale UND entfernte Commits weichen voneinander ab - ein
            # einfacher Push würde abgelehnt. Das muss erst im GitHub-Tab
            # per Pull/Merge aufgelöst werden, bevor der Assistent sinnvoll
            # weitermachen kann.
            self.push_status_label.setText(tr("wizard_push_diverged"))
            self.push_run_btn.setEnabled(False)
        elif kind == "merge_pending":
            self.push_status_label.setText(tr("wizard_push_merge_pending"))
            self.push_run_btn.setEnabled(False)
        elif kind == "push_needed":
            self.push_status_label.setText(
                tr("wizard_push_ahead_count", ahead=result.get("ahead", 0))
            )
            self.push_run_btn.setEnabled(True)
        elif kind == "commit_needed":
            # Sollte dank der Commit-Seite eigentlich nicht mehr vorkommen -
            # zur Sicherheit trotzdem nicht stillschweigend als "fertig"
            # markieren, sondern zurück zum Commit-Schritt verweisen.
            self.push_status_label.setText(tr("wizard_push_commit_needed"))
            self.push_run_btn.setEnabled(False)
        elif kind in ("no_remote", "no_auth"):
            self.push_status_label.setText(tr("wizard_push_blocked", state=kind))
            self.push_run_btn.setEnabled(False)
        else:
            self.push_status_label.setText(tr("wizard_step_nothing_to_do"))
            self.push_run_btn.setEnabled(False)
            self._mark_done("push")

    def _do_push(self):
        self.push_run_btn.setEnabled(False)
        started = self._invoke_and_hook(
            self.main_window.on_push, "worker",
            self._on_push_step_success, self._on_push_step_error
        )
        if not started:
            # Nutzer hat z.B. den Branch-Abgleich-Dialog abgebrochen
            self.push_run_btn.setEnabled(True)

    def _on_push_step_success(self, _result):
        self.push_status_label.setText(tr("wizard_step_done"))
        self._mark_done("push")

    def _on_push_step_error(self, error_msg):
        self.push_run_btn.setEnabled(True)
        QMessageBox.critical(self, tr("msg_error_title"), self.main_window._push_error_text(error_msg))

    # ------------------------------------------------------------------
    # Schritt: GitHub Release (optional)
    # ------------------------------------------------------------------
    def _build_release_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.addWidget(self._title_label(tr("wizard_step_release_title")))

        info = QLabel(tr("wizard_release_info"))
        info.setWordWrap(True)
        layout.addWidget(info)

        self.release_run_btn = QPushButton(tr("wizard_btn_run_release"))
        self.release_run_btn.clicked.connect(self._do_release)
        layout.addWidget(self.release_run_btn)

        self.release_status_label = QLabel()
        self.release_status_label.setWordWrap(True)
        layout.addWidget(self.release_status_label)

        skip_btn = self.release_skip_btn = QPushButton(tr("wizard_btn_skip_step"))
        skip_btn.clicked.connect(lambda: self._mark_done("release"))
        layout.addWidget(skip_btn)
        layout.addStretch(1)
        self._add_page("release", page)

    def _refresh_release(self):
        self.release_status_label.setText("")
        self.release_run_btn.setEnabled(True)

    def _do_release(self):
        self.release_run_btn.setEnabled(False)
        suggested_tag = version_as_tag(self.new_version) if self.new_version else ""
        started = self._invoke_and_hook(
            self.main_window._open_release_dialog, "worker",
            self._on_release_step_success, self._on_release_step_error,
            suggested_tag=suggested_tag
        )
        if not started:
            # Dialog abgebrochen oder kein Tag angegeben
            self.release_run_btn.setEnabled(True)

    def _on_release_step_success(self, _result):
        self.release_status_label.setText(tr("wizard_step_done"))
        self._mark_done("release")

    def _on_release_step_error(self, error_msg):
        self.release_run_btn.setEnabled(True)
        exists = parse_release_exists(error_msg)
        if exists:
            tag, url = exists
            reply = QMessageBox.question(
                self, tr("msg_release_exists_title"),
                tr("msg_release_exists_wizard", tag=tag, url=url),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes
            )
            if reply == QMessageBox.StandardButton.Yes:
                self.release_status_label.setText(tr("wizard_release_exists_done", tag=tag))
                self._mark_done("release")
            return
        QMessageBox.critical(self, tr("msg_error_title"), tr("msg_release_error", error=error_msg))

    # ------------------------------------------------------------------
    # Schritt: AUR Version aktualisieren (optional)
    # ------------------------------------------------------------------
    def _build_aur_version_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.addWidget(self._title_label(tr("wizard_step_aur_version_title")))

        self.aur_version_status_label = QLabel()
        self.aur_version_status_label.setWordWrap(True)
        layout.addWidget(self.aur_version_status_label)

        layout.addWidget(QLabel(tr("aur_version_label")))
        self.wizard_aur_version_edit = QLineEdit()
        self.wizard_aur_version_edit.setPlaceholderText(tr("aur_version_placeholder"))
        layout.addWidget(self.wizard_aur_version_edit)

        self.aur_version_run_btn = QPushButton(tr("wizard_btn_run_aur_version"))
        self.aur_version_run_btn.clicked.connect(self._do_aur_version)
        layout.addWidget(self.aur_version_run_btn)
        layout.addStretch(1)
        self._add_page("aur_version", page)

    def _refresh_aur_version(self):
        if not self.main_window.aur_repo_obj:
            self.aur_version_status_label.setText(tr("wizard_no_aur_repo"))
            self.aur_version_run_btn.setEnabled(False)
            return
        current = self.main_window.aur_version_edit.text().strip()
        self.aur_version_status_label.setText(tr("wizard_aur_current_version", version=current))
        if not self.wizard_aur_version_edit.text().strip():
            suggestion = version_as_pkgver(self.new_version) if self.new_version else current
            self.wizard_aur_version_edit.setText(suggestion)

    def _do_aur_version(self):
        version = self.wizard_aur_version_edit.text().strip()
        if not version:
            QMessageBox.warning(self, tr("msg_error_title"), tr("msg_aur_version_required"))
            return
        self.main_window.aur_version_edit.setText(version)
        self.aur_version_run_btn.setEnabled(False)
        started = self._invoke_and_hook(
            self.main_window.on_aur_update_version, "aur_worker",
            self._on_aur_version_step_success, self._on_aur_version_step_error
        )
        if not started:
            self.aur_version_run_btn.setEnabled(True)

    def _on_aur_version_step_success(self, result):
        self.aur_version_status_label.setText(tr("wizard_step_done"))
        self._mark_done("aur_version")
        # Commit-Nachricht für den nächsten Schritt vorbelegen
        self.wizard_aur_commit_msg_edit.setText(
            tr("aur_commit_msg_default", version=result.get("new_version", ""))
        )

    def _on_aur_version_step_error(self, error_msg):
        self.aur_version_run_btn.setEnabled(True)
        QMessageBox.critical(self, tr("msg_error_title"), tr("msg_aur_update_error", error=error_msg))

    # ------------------------------------------------------------------
    # Schritt: AUR Commit && Push (optional)
    # ------------------------------------------------------------------
    def _build_aur_commit_push_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.addWidget(self._title_label(tr("wizard_step_aur_commit_push_title")))

        self.aur_commit_push_status_label = QLabel()
        self.aur_commit_push_status_label.setWordWrap(True)
        layout.addWidget(self.aur_commit_push_status_label)

        layout.addWidget(QLabel(tr("aur_commit_msg_label")))
        self.wizard_aur_commit_msg_edit = QLineEdit()
        self.wizard_aur_commit_msg_edit.setPlaceholderText(tr("aur_commit_msg_placeholder"))
        layout.addWidget(self.wizard_aur_commit_msg_edit)

        self.aur_commit_push_run_btn = QPushButton(tr("wizard_btn_run_aur_commit_push"))
        self.aur_commit_push_run_btn.clicked.connect(self._do_aur_commit_push)
        layout.addWidget(self.aur_commit_push_run_btn)
        layout.addStretch(1)
        self._add_page("aur_commit_push", page)

    def _refresh_aur_commit_push(self):
        if not self.main_window.aur_repo_obj:
            self.aur_commit_push_status_label.setText(tr("wizard_no_aur_repo"))
            self.aur_commit_push_run_btn.setEnabled(False)
            return
        self.aur_commit_push_status_label.setText("")

    def _do_aur_commit_push(self):
        msg = self.wizard_aur_commit_msg_edit.text().strip()
        if not msg:
            QMessageBox.warning(self, tr("msg_error_title"), tr("msg_commit_msg_required"))
            return
        self.main_window.aur_commit_msg_edit.setText(msg)
        self.aur_commit_push_run_btn.setEnabled(False)
        started = self._invoke_and_hook(
            self.main_window.on_aur_commit_push, "aur_worker",
            self._on_aur_commit_push_step_success, self._on_aur_commit_push_step_error
        )
        if not started:
            self.aur_commit_push_run_btn.setEnabled(True)

    def _on_aur_commit_push_step_success(self, _result):
        self.aur_commit_push_status_label.setText(tr("wizard_step_done"))
        self.wizard_aur_commit_msg_edit.clear()
        self._mark_done("aur_commit_push")

    def _on_aur_commit_push_step_error(self, error_msg):
        self.aur_commit_push_run_btn.setEnabled(True)
        QMessageBox.critical(self, tr("msg_error_title"), tr("msg_aur_push_error", error=error_msg))

    # ------------------------------------------------------------------
    # Abschluss-Seite
    # ------------------------------------------------------------------
    def _build_summary_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.addWidget(self._title_label(tr("wizard_step_summary_title")))
        self.summary_label = QLabel()
        self.summary_label.setWordWrap(True)
        layout.addWidget(self.summary_label)
        layout.addStretch(1)
        self._add_page("summary", page)

    def _refresh_summary(self):
        labels = {
            "commit": tr("wizard_step_commit_title"),
            "push": tr("wizard_step_push_title"),
            "release": tr("wizard_step_release_title"),
            "aur_version": tr("wizard_step_aur_version_title"),
            "aur_commit_push": tr("wizard_step_aur_commit_push_title"),
        }
        lines = []
        for key in self._order:
            if key == "summary":
                continue
            mark = "✓" if key in self._done else "–"
            lines.append(f"{mark} {labels.get(key, key)}")
        self.summary_label.setText(tr("wizard_summary_text") + "\n\n" + "\n".join(lines))
        self._mark_done("summary")

    def _title_label(self, text):
        label = QLabel(text)
        label.setStyleSheet("font-weight: bold; font-size: 13px;")
        return label


# ----------------------------------------------------------------------
# Assistent "Neues Projekt": neues GitHub-Repository und/oder neues
# AUR-Paket anlegen
# ----------------------------------------------------------------------
NEWPROJ_NAME_RE = re.compile(r'^[A-Za-z0-9._-]+$')


def _mask_secret(text, secret):
    """Ersetzt ein Geheimnis (z.B. den Token in einer Remote-URL) in einem
    Fehlertext, damit es nie in einem Dialog landet."""
    return text.replace(secret, "***") if secret else text


def _is_name_exists_error(error):
    """True, wenn GitHub das Anlegen wegen eines schon vorhandenen
    Repository-Namens abgelehnt hat (HTTP 422, 'name already exists')."""
    if isinstance(error, GithubException):
        text = str(getattr(error, "data", "")) + " " + str(error)
    else:
        text = str(error)
    return "name already exists" in text


def _find_local_only_sources(pkgbuild_text, folder, pkgname, pkgver):
    """Liefert die Einträge aus 'source=(...)' der PKGBUILD, die weder eine URL
    enthalten noch als Datei im Ordner liegen. 'updpkgsums' kann diese nicht
    herunterladen und bricht mit 'wurde nicht im build Verzeichnis gefunden und
    ist keine URL' ab."""
    missing = []
    for block in re.findall(r'^\s*source(?:_[A-Za-z0-9_]+)?=\(([^)]*)\)',
                            pkgbuild_text, re.MULTILINE):
        for m in re.finditer(r'"([^"]*)"|\'([^\']*)\'|(\S+)', block):
            entry = next((g for g in m.groups() if g is not None), "").strip()
            if not entry or entry.startswith("#") or "://" in entry:
                continue
            fname = entry.split("::", 1)[0]
            fname = (fname.replace("${pkgname}", pkgname).replace("$pkgname", pkgname)
                          .replace("${pkgver}", pkgver).replace("$pkgver", pkgver))
            if "::" in entry:
                target = entry.split("::", 1)[1]
                # Variablen (z.B. $url) können hier nicht aufgelöst werden: nicht beanstanden
                if "://" not in target and "$" not in target:
                    missing.append(entry)
            elif "::" not in entry and not os.path.exists(os.path.join(folder, fname)):
                missing.append(entry)
    return missing


def resolve_target_folder(location, name):
    """Zielordner eines neuen Projekts aus Speicherort und Projektname.

    Heisst der gewählte Speicherort schon wie das Projekt (der Benutzer hat
    im Ordnerdialog gleich den Projektordner angelegt/gewählt), wird er
    selbst verwendet - sonst entstünde Verzeichnis/Verzeichnis."""
    loc = os.path.normpath(location)
    if os.path.basename(loc).lower() == name.lower():
        return loc
    return os.path.join(loc, name)


def folder_is_free(folder):
    """True, wenn der Ordner nicht existiert oder ein leerer Ordner ist."""
    if not os.path.exists(folder):
        return True
    return os.path.isdir(folder) and not os.listdir(folder)


def _init_repo_with_branch(folder, branch):
    """Initialisiert ein Git-Repository mit festem Start-Branch. Nutzt
    'git init --initial-branch' und fällt bei älteren Git-Versionen auf
    'symbolic-ref' zurück."""
    try:
        return Repo.init(folder, initial_branch=branch)
    except Exception:
        repo = Repo.init(folder)
        repo.git.symbolic_ref("HEAD", f"refs/heads/{branch}")
        return repo


def aur_regen_srcinfo(folder):
    """Erzeugt .SRCINFO aus der PKGBUILD neu. Gibt '' bei Erfolg zurück,
    sonst eine Fehlerbeschreibung (makepkg fehlt oder meldet einen Fehler)."""
    if not os.path.isfile(os.path.join(folder, "PKGBUILD")):
        return ""
    if not shutil.which("makepkg"):
        return "makepkg nicht gefunden"
    try:
        out = subprocess.run(["makepkg", "--printsrcinfo"], cwd=folder,
                             check=True, capture_output=True, text=True)
        with open(os.path.join(folder, ".SRCINFO"), "w", encoding="utf-8") as f:
            f.write(out.stdout)
        return ""
    except subprocess.CalledProcessError as e:
        return (e.stderr or e.stdout or str(e)).strip()
    except Exception as e:
        return str(e)


def aur_check_pkgbase(repo, srcinfo_error=""):
    """Prüft vor dem Push, ob der Paketname (pkgbase, sonst pkgname) in
    PKGBUILD und .SRCINFO zum Namen des AUR-Repositorys (origin-URL) passt.
    Der AUR-Hook lehnt sonst mit 'invalid pkgbase: X, expected Y' ab - dann
    wäre schon ein Commit entstanden, der nicht gepusht werden kann."""
    folder = repo.working_tree_dir
    if not repo.remotes:
        return
    url = next(iter(repo.remotes.origin.urls), "")
    remote_name = os.path.basename(url.rstrip("/"))
    if remote_name.endswith(".git"):
        remote_name = remote_name[:-4]

    def read(name):
        path = os.path.join(folder, name)
        if os.path.isfile(path):
            with open(path, encoding="utf-8", errors="replace") as f:
                return f.read()
        return ""

    pb_text, si_text = read("PKGBUILD"), read(".SRCINFO")
    pb_name = si_name = ""
    if pb_text:
        m = (re.search(r"^pkgbase=['\"]?([^\s'\")]+)", pb_text, re.M)
             or re.search(r"^pkgname=['\"]?([^\s'\"(]+)", pb_text, re.M))
        pb_name = m.group(1) if m else ""
        if "$" in pb_name:
            pb_name = ""   # Name aus Variablen zusammengesetzt: nur .SRCINFO zählt
    if si_text:
        m = re.search(r"^pkgbase\s*=\s*(\S+)", si_text, re.M)
        si_name = m.group(1) if m else ""
    if not remote_name:
        return
    if pb_name and pb_name != remote_name:
        raise RuntimeError(tr("err_aur_pkgbase_mismatch", pkgbase=pb_name, repo=remote_name))
    if si_name and si_name != remote_name:
        # PKGBUILD passt, aber die .SRCINFO ist veraltet (z.B. nach einer
        # Namensänderung) und konnte nicht neu erzeugt werden.
        raise RuntimeError(tr("err_aur_srcinfo_stale", srcinfo=si_name, repo=remote_name,
                              error=srcinfo_error or "-"))


def aur_has_unpushed_commits(repo):
    """True, wenn lokale Commits existieren, die noch nicht im AUR liegen
    (Branch ohne Upstream oder dem Upstream voraus)."""
    try:
        if not repo.head.is_valid():
            return False
        branch = repo.active_branch
        tracking = branch.tracking_branch()
        if tracking is None or not tracking.is_valid():
            return True
        return int(repo.git.rev_list("--count", f"{tracking.name}..HEAD")) > 0
    except Exception:
        return False


def aur_push(repo, origin):
    """Pusht den aktuellen Stand zum AUR. Das AUR akzeptiert nur 'master'.
    Hat der lokale Branch noch keinen Upstream (frisch angelegtes Paket),
    wird er beim ersten Push explizit auf origin/master gesetzt - sonst
    bricht 'git push' mit 'has no upstream branch' ab.

    Läuft über das git-Kommando selbst, damit die Meldungen des AUR-Servers
    ('remote: error: ...', z.B. warum ein Hook den Push ablehnt) erhalten
    bleiben. Wirft RuntimeError mit dieser Ausgabe, wenn der Push scheitert."""
    try:
        has_upstream = repo.active_branch.tracking_branch() is not None
    except Exception:
        has_upstream = False
    args = ["origin"] if has_upstream else ["-u", "origin", "HEAD:refs/heads/master"]
    ssh_cmd = "ssh -o BatchMode=yes -o StrictHostKeyChecking=accept-new"
    with repo.git.custom_environment(GIT_SSH_COMMAND=ssh_cmd, GIT_TERMINAL_PROMPT="0"):
        status, out, err = repo.git.push(*args, with_extended_output=True,
                                         with_exceptions=False)
    if status != 0:
        detail = "\n".join(x for x in (str(err).strip(), str(out).strip()) if x)
        raise RuntimeError(tr("err_aur_push_rejected", summaries=detail))
    return True


def aur_remote_url(pkgname):
    return f"ssh://aur@aur.archlinux.org/{pkgname}.git"


def prepare_aur_repo(folder, pkgname):
    """Legt den lokalen AUR-Ordner an - wie die AUR-Anleitung es vorsieht:
    zuerst 'git clone ssh://aur@aur.archlinux.org/<paket>.git <ordner>'
    (legt den Ordner an, setzt origin und - bei neuem Paket - ein leeres
    Repository mit Branch master). Schlägt der Clone fehl (kein SSH-Schlüssel,
    kein Netz), wird der Ordner lokal mit 'git init' + origin angelegt.

    Gibt (repo, cloned, clone_error) zurück."""
    url = aur_remote_url(pkgname)
    clone_error = ""
    env = dict(os.environ)
    env["GIT_SSH_COMMAND"] = "ssh -o BatchMode=yes -o StrictHostKeyChecking=accept-new -o ConnectTimeout=15"
    env["GIT_TERMINAL_PROMPT"] = "0"
    try:
        proc = subprocess.run(["git", "clone", url, folder], env=env,
                              capture_output=True, text=True, timeout=60)
        if proc.returncode == 0 and os.path.isdir(os.path.join(folder, ".git")):
            repo = Repo(folder)
            if not repo.head.is_valid():
                # leeres (neues) AUR-Repository: AUR akzeptiert nur 'master'
                repo.git.symbolic_ref("HEAD", "refs/heads/master")
            return repo, True, ""
        clone_error = (proc.stderr or proc.stdout or "").strip()
    except Exception as e:
        clone_error = str(e)
    # Fallback: lokal initialisieren
    os.makedirs(folder, exist_ok=True)
    repo = _init_repo_with_branch(folder, "master")
    if "origin" not in [r.name for r in repo.remotes]:
        repo.create_remote("origin", url)
    return repo, False, clone_error


class NewProjectAssistantDialog(QDialog):
    """Geführter Assistent zum Anlegen eines neuen Projekts.

    mode = "both":   Schritt 1 neues GitHub-Repository, Schritt 2 neues
                     AUR-Paket (Felder werden aus Schritt 1 vorbelegt).
    mode = "github": nur das neue GitHub-Repository.
    mode = "aur":    nur das neue AUR-Paket.

    Jeder Schritt legt erst nach Klick auf seinen Erstellen-Button etwas an
    und kann nicht doppelt ausgeführt werden. Der Dialog ist modal;
    während ein Hintergrund-Task läuft, lässt er sich nicht schliessen
    (sonst würde der QThread zu früh zerstört)."""

    def __init__(self, main_window, mode="both"):
        super().__init__(main_window)
        self.main_window = main_window
        self.mode = mode
        self.setModal(True)
        self.resize(580, 560)
        self.setWindowTitle(tr({
            "both": "newproj_title_both",
            "github": "newproj_title_github",
            "aur": "newproj_title_aur",
        }[mode]))

        self._steps = {"both": ["github", "upload", "aur"], "github": ["github", "upload"], "aur": ["aur"]}[mode]
        # Wie im Update-Assistenten: Ist noch keine GitHub-Verbindung da,
        # kommt zuerst die Frage, ob mit der gespeicherten Verbindung
        # verbunden werden soll. Besteht sie schon, entfällt der Schritt.
        if mode in ("both", "github") and not (
            getattr(main_window, "github", None) and getattr(main_window, "current_user", None)
        ):
            self._steps.insert(0, "connect")
        self._pos = 0
        self._done = set()
        self._busy = False
        self._workers = []
        self._gh_result = None
        self._aur_result = None
        self._aur_prefilled = False
        self._uploaded = False         # Dateien im lokalen GitHub-Ordner erkannt
        self._upload_skipped = False   # Upload bewusst auf später verschoben
        self._inner = None             # eingebetteter Ablauf (Commit/Push/Release/AUR)

        outer = QVBoxLayout(self)
        self.progress_label = QLabel()
        self.progress_label.setWordWrap(True)
        self.progress_label.setStyleSheet("font-weight: bold;")
        outer.addWidget(self.progress_label)

        self.stack = QStackedWidget()
        outer.addWidget(self.stack, 1)
        self.pages = {}
        if "connect" in self._steps:
            self.pages["connect"] = self._build_connect_page()
            self.stack.addWidget(self.pages["connect"])
        if "github" in self._steps:
            self.pages["github"] = self._build_github_page()
            self.stack.addWidget(self.pages["github"])
        if "upload" in self._steps:
            self.pages["upload"] = self._build_upload_page()
            self.stack.addWidget(self.pages["upload"])
        if "aur" in self._steps:
            self.pages["aur"] = self._build_aur_page()
            self.stack.addWidget(self.pages["aur"])

        nav = QHBoxLayout()
        self.back_btn = QPushButton(tr("wizard_btn_back"))
        self.back_btn.clicked.connect(self._on_back)
        nav.addWidget(self.back_btn)
        nav.addStretch(1)
        self.close_btn = QPushButton(tr("wizard_btn_close"))
        self.close_btn.clicked.connect(self.reject)
        nav.addWidget(self.close_btn)
        self.next_btn = QPushButton(tr("wizard_btn_next"))
        self.next_btn.clicked.connect(self._on_next)
        nav.addWidget(self.next_btn)
        outer.addLayout(nav)
        self._nav_widgets = (self.progress_label, self.back_btn, self.close_btn, self.next_btn)

        self._apply_tooltips()
        if mode == "aur":
            self._prefill_aur_from_selection()
        self._show_step(0)

    # ------------------------------------------------------------------
    # Seiten
    # ------------------------------------------------------------------
    def _location_row(self, start_path):
        row = QHBoxLayout()
        edit = QLineEdit(start_path)
        edit.setReadOnly(True)
        row.addWidget(edit, 1)
        btn = QPushButton(tr("newproj_browse_btn"))
        btn.clicked.connect(lambda: self._browse(edit))
        row.addWidget(btn)
        return row, edit, btn

    def _ensure_location(self, location):
        """Legt den vorausgewählten Speicherort bei Bedarf an (der Vorschlag
        ~/GitHub bzw. ~/aur existiert beim ersten Mal womöglich noch nicht)."""
        if not location:
            QMessageBox.warning(self, tr("msg_error_title"), tr("newproj_location_missing"))
            return False
        try:
            os.makedirs(location, exist_ok=True)
        except OSError:
            QMessageBox.warning(self, tr("msg_error_title"),
                                tr("newproj_location_error", location=location))
            return False
        return True

    def _browse(self, edit):
        start = edit.text() or os.path.expanduser("~")
        folder = QFileDialog.getExistingDirectory(
            self, tr("newproj_browse_title"), start, QFileDialog.Option.ShowDirsOnly
        )
        if folder:
            edit.setText(folder)

    def _build_connect_page(self):
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.addWidget(QLabel(tr("wizard_setup_connect_title")))

        self.sc_info = QLabel()
        self.sc_info.setWordWrap(True)
        lay.addWidget(self.sc_info)

        self.sc_saved_row = QWidget()
        saved_layout = QHBoxLayout(self.sc_saved_row)
        saved_layout.setContentsMargins(0, 0, 0, 0)
        self.sc_saved_btn = QPushButton(tr("wizard_setup_connect_yes"))
        self.sc_saved_btn.clicked.connect(self._connect_saved)
        saved_layout.addWidget(self.sc_saved_btn)
        self.sc_other_btn = QPushButton(tr("wizard_setup_connect_other"))
        self.sc_other_btn.clicked.connect(lambda: self.sc_manual_group.setVisible(True))
        saved_layout.addWidget(self.sc_other_btn)
        saved_layout.addStretch(1)
        lay.addWidget(self.sc_saved_row)

        self.sc_manual_group = QWidget()
        form = QFormLayout(self.sc_manual_group)
        form.setContentsMargins(0, 0, 0, 0)
        self.sc_user_edit = QLineEdit()
        form.addRow(tr("wizard_setup_connect_user"), self.sc_user_edit)
        self.sc_token_edit = QLineEdit()
        self.sc_token_edit.setEchoMode(QLineEdit.EchoMode.Password)
        form.addRow(tr("wizard_setup_connect_token"), self.sc_token_edit)
        btn_row = QHBoxLayout()
        self.sc_create_token_btn = QPushButton(tr("wizard_setup_connect_create_token"))
        self.sc_create_token_btn.clicked.connect(self.main_window.on_create_token)
        btn_row.addWidget(self.sc_create_token_btn)
        self.sc_connect_btn = QPushButton(tr("wizard_setup_connect_btn"))
        self.sc_connect_btn.clicked.connect(self._connect_manual)
        btn_row.addWidget(self.sc_connect_btn)
        btn_row.addStretch(1)
        form.addRow(btn_row)
        lay.addWidget(self.sc_manual_group)

        self.sc_status = QLabel()
        self.sc_status.setWordWrap(True)
        lay.addWidget(self.sc_status)
        lay.addStretch(1)
        return page

    def _refresh_connect(self):
        mw = self.main_window
        if getattr(mw, "github", None) and getattr(mw, "current_user", None):
            # Schon verbunden (z.B. über "Zurück"): nichts mehr zu fragen
            self._done.add("connect")
            self.sc_info.setText(tr("wizard_setup_connected", username=mw.current_user.login))
            self.sc_saved_row.setVisible(False)
            self.sc_manual_group.setVisible(False)
            self.sc_status.setText("")
            return
        cfg = load_config()
        self.sc_status.setText("")
        has_saved = bool(cfg.get("username") and cfg.get("token"))
        if has_saved:
            self.sc_info.setText(tr("wizard_setup_connect_saved", username=cfg["username"]))
            self.sc_manual_group.setVisible(False)
        else:
            self.sc_info.setText(tr("wizard_setup_connect_none"))
            self.sc_manual_group.setVisible(True)
        self.sc_saved_row.setVisible(has_saved)
        self.sc_user_edit.setText(cfg.get("username", "") or mw.user_edit.text())
        if not self.sc_token_edit.text():
            self.sc_token_edit.setText(cfg.get("token", ""))

    def _connect_busy(self, busy):
        for w in (self.sc_saved_btn, self.sc_other_btn, self.sc_connect_btn,
                  self.sc_create_token_btn):
            w.setEnabled(not busy)
        self._busy = busy
        self._update_nav()

    def _connect_saved(self):
        cfg = load_config()
        self._do_connect(cfg.get("username", ""), cfg.get("token", ""))

    def _connect_manual(self):
        self._do_connect(self.sc_user_edit.text().strip(), self.sc_token_edit.text().strip())

    def _do_connect(self, username, token):
        if not username or not token:
            self.sc_manual_group.setVisible(True)
            self.sc_status.setText(tr("wizard_setup_connect_missing"))
            return
        mw = self.main_window
        mw.user_edit.setText(username)
        mw.token_edit.setText(token)
        before = getattr(mw, "worker", None)
        self.sc_status.setText(tr("wizard_setup_connecting"))
        self._connect_busy(True)
        mw.on_connect()
        after = getattr(mw, "worker", None)
        if after is None or after is before:
            self._connect_busy(False)
            self.sc_status.setText(tr("wizard_setup_connect_fail_other"))
            return
        # Das Hauptfenster hat sein finished-Signal zuerst verarbeitet:
        # github/repos sind danach gesetzt, die Zugangsdaten gespeichert.
        after.finished.connect(self._on_connected)
        after.error.connect(self._on_connect_failed)

    def _on_connected(self, _result):
        if self._current_key() != "connect":
            return
        self._connect_busy(False)
        self._done.add("connect")
        self.sc_status.setText(tr("wizard_setup_connected", username=self.main_window.current_user.login))
        self._show_step(self._pos + 1)

    def _on_connect_failed(self, error_msg):
        if self._current_key() != "connect":
            return
        self._connect_busy(False)
        self.sc_manual_group.setVisible(True)
        if "401" in error_msg or "Bad credentials" in error_msg:
            text = tr("wizard_setup_connect_fail_token")
        elif any(w in error_msg for w in ("Connection", "resolve", "timed out", "Max retries", "Network")):
            text = tr("wizard_setup_connect_fail_network")
        else:
            text = tr("wizard_setup_connect_fail_other")
        self.sc_status.setText(text)

    def _build_github_page(self):
        mw = self.main_window
        page = QWidget()
        lay = QVBoxLayout(page)
        intro = QLabel(tr("newproj_gh_intro"))
        intro.setWordWrap(True)
        lay.addWidget(intro)

        form = QFormLayout()
        self.gh_name_edit = QLineEdit()
        self.gh_name_edit.setPlaceholderText(tr("dlg_newrepo_name_placeholder"))
        form.addRow(tr("dlg_newrepo_name_label"), self.gh_name_edit)
        self.gh_desc_edit = QLineEdit()
        self.gh_desc_edit.setPlaceholderText(tr("dlg_newrepo_desc_placeholder"))
        form.addRow(tr("dlg_newrepo_desc_label"), self.gh_desc_edit)
        self.gh_private_check = QCheckBox(tr("dlg_newrepo_private_checkbox"))
        form.addRow(tr("dlg_newrepo_visibility_label"), self.gh_private_check)

        self.gh_local_check = QCheckBox(tr("newproj_gh_local_checkbox"))
        self.gh_local_check.setChecked(True)
        form.addRow("", self.gh_local_check)

        start = getattr(mw, "default_folder", None) or os.path.expanduser("~")
        row, self.gh_location_edit, self.gh_browse_btn = self._location_row(start)
        form.addRow(tr("newproj_location_label"), row)

        self.gh_readme_check = QCheckBox(tr("newproj_gh_readme_checkbox"))
        self.gh_readme_check.setChecked(True)
        form.addRow("", self.gh_readme_check)

        self.gh_target_label = QLabel()
        self.gh_target_label.setWordWrap(True)
        self.gh_target_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        form.addRow("", self.gh_target_label)

        def toggle_local(on):
            self.gh_location_edit.setEnabled(on)
            self.gh_browse_btn.setEnabled(on)
            self.gh_readme_check.setEnabled(on)
            self._update_gh_target()
        self.gh_local_check.toggled.connect(toggle_local)
        self.gh_name_edit.textChanged.connect(self._update_gh_target)
        self.gh_location_edit.textChanged.connect(self._update_gh_target)
        self._update_gh_target()
        lay.addLayout(form)

        self.gh_create_btn = QPushButton(tr("newproj_gh_create_btn"))
        self.gh_create_btn.clicked.connect(self._on_create_github)
        lay.addWidget(self.gh_create_btn)

        self.gh_status = QLabel()
        self.gh_status.setWordWrap(True)
        self.gh_status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lay.addWidget(self.gh_status)
        lay.addStretch(1)
        return page

    def _build_aur_page(self):
        mw = self.main_window
        page = QWidget()
        lay = QVBoxLayout(page)
        intro = QLabel(tr("newproj_aur_intro"))
        intro.setWordWrap(True)
        lay.addWidget(intro)

        form = QFormLayout()
        self.aur_pkgname_edit = QLineEdit()
        self.aur_pkgname_edit.setPlaceholderText(tr("dlg_newaur_pkgname_placeholder"))
        form.addRow(tr("dlg_newaur_pkgname_label"), self.aur_pkgname_edit)
        self.aur_pkgver_edit = QLineEdit("1.0.0")
        form.addRow(tr("dlg_newaur_pkgver_label"), self.aur_pkgver_edit)
        self.aur_pkgdesc_edit = QLineEdit()
        self.aur_pkgdesc_edit.setPlaceholderText(tr("dlg_newaur_pkgdesc_placeholder"))
        form.addRow(tr("dlg_newaur_pkgdesc_label"), self.aur_pkgdesc_edit)
        self.aur_url_edit = QLineEdit()
        self.aur_url_edit.setToolTip(tr("dlg_newaur_url_tooltip"))
        form.addRow(tr("dlg_newaur_url_label"), self.aur_url_edit)

        self.aur_license_combo = QComboBox()
        for label, spdx_id in AUR_LICENSE_CHOICES:
            self.aur_license_combo.addItem(label, spdx_id)
        self.aur_license_combo.addItem(tr("dlg_newaur_license_custom_option"), None)
        form.addRow(tr("dlg_newaur_license_label"), self.aur_license_combo)
        self.aur_license_custom_edit = QLineEdit()
        self.aur_license_custom_edit.setPlaceholderText(tr("dlg_newaur_license_custom_placeholder"))
        self.aur_license_custom_edit.setEnabled(False)
        self.aur_license_combo.currentIndexChanged.connect(
            lambda i: self.aur_license_custom_edit.setEnabled(self.aur_license_combo.itemData(i) is None)
        )
        form.addRow("", self.aur_license_custom_edit)

        self.aur_arch_edit = QLineEdit("x86_64")
        self.aur_arch_edit.setPlaceholderText(tr("dlg_newaur_arch_placeholder"))
        form.addRow(tr("dlg_newaur_arch_label"), self.aur_arch_edit)
        self.aur_depends_edit = QLineEdit()
        self.aur_depends_edit.setPlaceholderText(tr("dlg_newaur_depends_placeholder"))
        form.addRow(tr("dlg_newaur_depends_label"), self.aur_depends_edit)

        row, self.aur_location_edit, self.aur_browse_btn = self._location_row(
            mw.get_aur_base_folder()
        )
        form.addRow(tr("newproj_location_label"), row)

        self.aur_target_label = QLabel()
        self.aur_target_label.setWordWrap(True)
        self.aur_target_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        form.addRow("", self.aur_target_label)
        self.aur_pkgname_edit.textChanged.connect(self._update_aur_target)
        self.aur_location_edit.textChanged.connect(self._update_aur_target)
        self._update_aur_target()

        self.aur_push_check = QCheckBox(tr("newproj_aur_push_checkbox"))
        self.aur_push_check.setToolTip(tr("newproj_aur_push_tooltip"))
        form.addRow("", self.aur_push_check)
        lay.addLayout(form)

        self.aur_create_btn = QPushButton(tr("newproj_aur_create_btn"))
        self.aur_create_btn.clicked.connect(self._on_create_aur)
        lay.addWidget(self.aur_create_btn)

        self.aur_status = QLabel()
        self.aur_status.setWordWrap(True)
        self.aur_status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lay.addWidget(self.aur_status)
        lay.addStretch(1)
        return page

    def _apply_tooltips(self):
        """Tooltips für alle Bedienelemente (die Schritte selbst werden
        über den Tooltip der Fortschrittszeile erklärt, siehe _show_step)."""
        pairs = (
            ("back_btn", "tip_btn_back"), ("next_btn", "tip_btn_next"),
            ("close_btn", "tip_btn_close"),
            ("sc_saved_btn", "tip_connect_saved"), ("sc_other_btn", "tip_connect_other"),
            ("sc_user_edit", "tip_connect_user"), ("sc_token_edit", "tip_connect_token"),
            ("sc_create_token_btn", "tip_connect_create_token"),
            ("sc_connect_btn", "tip_connect_btn"),
            ("gh_name_edit", "tip_newproj_gh_name"), ("gh_desc_edit", "tip_newproj_gh_desc"),
            ("gh_private_check", "tip_newproj_gh_private"),
            ("gh_local_check", "tip_newproj_gh_local"),
            ("gh_location_edit", "tip_newproj_gh_location"),
            ("gh_browse_btn", "tip_newproj_browse"),
            ("gh_readme_check", "tip_newproj_gh_readme"),
            ("gh_create_btn", "tip_newproj_gh_create"),
            ("up_open_btn", "tip_newproj_up_open"), ("up_check_btn", "tip_newproj_up_check"),
            ("up_zip_btn", "tip_newproj_up_zip"), ("up_dir_btn", "tip_newproj_up_dir"),
            ("up_skip_btn", "tip_newproj_up_skip"),
            ("aur_pkgname_edit", "tip_newproj_aur_pkgname"),
            ("aur_pkgver_edit", "tip_newproj_aur_pkgver"),
            ("aur_pkgdesc_edit", "tip_newproj_aur_pkgdesc"),
            ("aur_license_combo", "tip_newproj_aur_license"),
            ("aur_license_custom_edit", "tip_newproj_aur_license_custom"),
            ("aur_arch_edit", "tip_newproj_aur_arch"),
            ("aur_depends_edit", "tip_newproj_aur_depends"),
            ("aur_location_edit", "tip_newproj_aur_location"),
            ("aur_browse_btn", "tip_newproj_browse"),
            ("aur_create_btn", "tip_newproj_aur_create"),
        )
        for attr, key in pairs:
            widget = getattr(self, attr, None)
            if widget is not None:
                widget.setToolTip(tr(key))

    def _update_gh_target(self, *_):
        name = self.gh_name_edit.text().strip()
        location = self.gh_location_edit.text().strip()
        if self.gh_local_check.isChecked() and name and location:
            self.gh_target_label.setText(
                tr("newproj_target_label", folder=resolve_target_folder(location, name)))
        else:
            self.gh_target_label.setText("")

    def _update_aur_target(self, *_):
        name = self.aur_pkgname_edit.text().strip()
        location = self.aur_location_edit.text().strip()
        if name and location:
            self.aur_target_label.setText(
                tr("newproj_target_label", folder=resolve_target_folder(location, name)))
        else:
            self.aur_target_label.setText("")

    def _prefill_aur_from_selection(self):
        repo = getattr(self.main_window, "selected_repo", None)
        if repo is not None and hasattr(repo, "name"):
            self._prefill_aur(repo.name, repo.html_url or "", (repo.description or "").strip())

    def _prefill_aur(self, name, url, desc):
        self.aur_pkgname_edit.setText(re.sub(r'[^a-z0-9@._+-]', '-', name.lower()))
        self.aur_url_edit.setText(url)
        self.aur_pkgdesc_edit.setText(desc)
        self._aur_prefilled = True

    # ------------------------------------------------------------------
    # Navigation
    # ------------------------------------------------------------------
    def _current_key(self):
        return self._steps[self._pos]

    def _show_step(self, pos):
        self._pos = pos
        key = self._current_key()
        if key == "aur" and self.mode == "both" and self._gh_result and not self._aur_prefilled:
            r = self._gh_result
            self._prefill_aur(r["name"], r["html_url"], r["description"])
        self.stack.setCurrentWidget(self.pages[key])
        title = tr({"connect": "newproj_step_connect", "github": "newproj_step_github",
                    "upload": "newproj_step_upload", "aur": "newproj_step_aur"}[key])
        if key == "connect":
            self._refresh_connect()
        if key == "upload":
            self._refresh_upload()
        self.progress_label.setText(
            tr("newproj_step_label", n=pos + 1, total=len(self._steps), title=title)
        )
        self.progress_label.setToolTip(tr("tip_newproj_step_" + key))
        self._update_nav()

    def _update_nav(self):
        last = self._pos == len(self._steps) - 1
        self.back_btn.setVisible(self._pos > 0)
        self.back_btn.setEnabled(not self._busy)
        self.close_btn.setEnabled(not self._busy)
        self.close_btn.setVisible(not (last and self._current_key() in self._done))
        if last:
            finish_key = {
                "full": "newproj_btn_finish_update",
                "github": "newproj_btn_finish_update_github",
                "aur": "newproj_btn_finish_update_aur",
            }.get(self._followup_mode(), "newproj_btn_finish")
            self.next_btn.setText(tr(finish_key))
        else:
            self.next_btn.setText(tr("wizard_btn_next"))
        self.next_btn.setEnabled(not self._busy and self._current_key() in self._done)

    def _on_back(self):
        if self._pos > 0 and not self._busy:
            self._show_step(self._pos - 1)

    def _on_next(self):
        if self._busy or self._current_key() not in self._done:
            return
        if self._pos < len(self._steps) - 1:
            self._show_step(self._pos + 1)
        elif self._followup_mode():
            self._start_publish_flow()
        else:
            self.accept()

    def _start_publish_flow(self):
        """Geht im selben Fenster weiter mit Commit, Push, Release und
        AUR-Aktualisierung. Der Ablauf wird als Seite eingebettet, es
        öffnet sich also kein zweites Fenster."""
        mode = self._followup_mode()
        self._apply_results_to_main_window()
        kwargs = {"initial_version": self._aur_result["pkgver"] if self._aur_result else "1.0.0"}
        if mode == "github":
            kwargs["github_only"] = True
        elif mode == "aur":
            kwargs["aur_only"] = True
        inner = UpdateAssistantDialog(self.main_window, **kwargs)
        inner.setParent(self.stack)
        inner.setWindowFlags(Qt.WindowType.Widget)
        inner.setModal(False)
        inner.finished.connect(self._on_publish_finished)
        self._inner = inner
        self.stack.addWidget(inner)
        self.stack.setCurrentWidget(inner)
        inner.show()
        for w in self._nav_widgets:
            w.setVisible(False)
        self.resize(max(self.width(), 620), max(self.height(), 560))

    def _on_publish_finished(self, _result):
        self._inner = None
        self.accept()

    def reject(self):
        # Läuft schon der Ablauf (Commit/Release/AUR), entscheidet dessen
        # Warnung vor offenen Schritten, ob geschlossen wird.
        if self._inner is not None:
            self._inner.reject()
            return
        super().reject()

    def _set_busy(self, busy, status_label=None, text=""):
        self._busy = busy
        if status_label is not None:
            status_label.setText(text)
        if "github" in self.pages and "github" not in self._done:
            self.gh_create_btn.setEnabled(not busy)
        if "aur" in self.pages and "aur" not in self._done:
            self.aur_create_btn.setEnabled(not busy)
        if "upload" in self.pages:
            for b in (self.up_open_btn, self.up_zip_btn, self.up_dir_btn,
                      self.up_check_btn, self.up_skip_btn):
                b.setEnabled(not busy)
        self._update_nav()

    def done(self, result):
        # Während ein Hintergrund-Task läuft, nicht schliessen.
        if self._busy:
            return
        self._apply_results_to_main_window()
        super().done(result)

    def _apply_results_to_main_window(self):
        """Lädt die neu angelegten Ordner im Hauptfenster."""
        mw = self.main_window
        try:
            if self._gh_result and self._gh_result.get("folder"):
                mw.tabs.setCurrentIndex(0)
                mw._load_repo(self._gh_result["folder"])
            if self._aur_result:
                mw.tabs.setCurrentWidget(mw.aur_tab_widget)
                mw._load_aur_repo(self._aur_result["folder"], show_errors=False)
        except Exception:
            pass

    def _start_worker(self, func, data, on_done, on_error):
        worker = GithubWorker(func, data)
        self._workers.append(worker)
        worker.finished.connect(on_done)
        worker.error.connect(on_error)
        worker.start()

    # ------------------------------------------------------------------
    # Schritt: GitHub-Repository
    # ------------------------------------------------------------------
    def _on_create_github(self):
        mw = self.main_window
        if not getattr(mw, "github", None) or not getattr(mw, "current_user", None):
            QMessageBox.warning(self, tr("msg_error_title"), tr("msg_connect_first"))
            return
        name = self.gh_name_edit.text().strip()
        if not name:
            QMessageBox.warning(self, tr("msg_error_title"), tr("msg_repo_name_empty"))
            return
        if not NEWPROJ_NAME_RE.match(name) or name in (".", ".."):
            QMessageBox.warning(self, tr("msg_error_title"), tr("newproj_gh_name_invalid"))
            return
        desc = re.sub(r'[\x00-\x1F\x7F]', ' ', self.gh_desc_edit.text())
        desc = re.sub(r'\s+', ' ', desc).strip()

        local = self.gh_local_check.isChecked()
        folder = ""
        if local:
            location = self.gh_location_edit.text().strip()
            if not self._ensure_location(location):
                return
            folder = resolve_target_folder(location, name)
            if not folder_is_free(folder):
                QMessageBox.warning(self, tr("msg_error_title"),
                                    tr("newproj_folder_exists", folder=folder))
                return

        data = {
            "name": name, "description": desc,
            "private": self.gh_private_check.isChecked(),
            "folder": folder,
            "readme": local and self.gh_readme_check.isChecked(),
        }
        self._set_busy(True, self.gh_status, tr("newproj_gh_creating", name=name))
        self._start_worker(self._do_create_github, data,
                           self._on_github_created, self._on_github_error)

    def _do_create_github(self, data):
        mw = self.main_window
        existing = bool(data.get("use_existing"))
        if existing:
            repo = mw.current_user.get_repo(data["name"])
        else:
            try:
                repo = mw.current_user.create_repo(
                    name=data["name"], description=data["description"],
                    private=data["private"]
                )
            except GithubException as e:
                if _is_name_exists_error(e):
                    # Kein Fehler-Dialog: der Benutzer wird gefragt, ob das
                    # bestehende Repository verwendet werden soll.
                    return {"exists": True, "name": data["name"], "data": data}
                raise
        result = {
            "name": repo.name, "html_url": repo.html_url,
            "description": data["description"] or (repo.description or ""),
            "folder": "", "pushed": False, "warning": "",
            "existing": existing,
        }
        if not data["folder"]:
            return result
        token = mw.token
        try:
            login = mw.current_user.login
            auth_url = f"https://{login}:{token}@{repo.clone_url[8:]}"
            has_commits = False
            if existing:
                try:
                    has_commits = repo.get_commits().totalCount > 0
                except GithubException:
                    has_commits = False  # leeres Repository (HTTP 409)
            if existing and has_commits:
                # Bestehendes Repository mit Inhalt: klonen statt neu
                # initialisieren (sonst würde der erste Push abgelehnt).
                Repo.clone_from(auth_url, data["folder"])
                result["folder"] = data["folder"]
                return result
            os.makedirs(data["folder"], exist_ok=True)
            local = _init_repo_with_branch(data["folder"], "main")
            local.create_remote("origin", auth_url)
            result["folder"] = data["folder"]
            if data["readme"]:
                readme = os.path.join(data["folder"], "README.md")
                with open(readme, "w", encoding="utf-8") as f:
                    f.write(f"# {repo.name}\n")
                    if data["description"]:
                        f.write(f"\n{data['description']}\n")
                local.index.add(["README.md"])
                local.index.commit("Initial commit")
                local.git.push("-u", "origin", "main")
                result["pushed"] = True
        except Exception as e:
            result["warning"] = _mask_secret(str(e), token)
        return result

    def _on_github_created(self, result):
        if result.get("exists"):
            self._set_busy(False, self.gh_status, "")
            reply = QMessageBox.question(
                self, tr("newproj_gh_exists_title"),
                tr("newproj_gh_exists_text", name=result["name"]),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No
            )
            if reply == QMessageBox.StandardButton.Yes:
                data = dict(result["data"])
                data["use_existing"] = True
                self._set_busy(True, self.gh_status,
                               tr("newproj_gh_using_existing", name=result["name"]))
                self._start_worker(self._do_create_github, data,
                                   self._on_github_created, self._on_github_error)
            else:
                self.gh_status.setText(tr("newproj_gh_exists_hint", name=result["name"]))
            return
        self._gh_result = result
        self._done.add("github")
        if not result["folder"] and "upload" in self._steps:
            # Kein lokaler Ordner: der Upload-Schritt entfällt
            self._steps.remove("upload")
        lines = [tr("newproj_gh_done", name=result["name"], url=result["html_url"])]
        if result["folder"]:
            lines.append(tr("newproj_gh_done_folder", folder=result["folder"]))
        if result["pushed"]:
            lines.append(tr("newproj_gh_done_pushed"))
        if result["warning"]:
            lines.append(tr("newproj_gh_local_warning", error=result["warning"]))
        for w in (self.gh_name_edit, self.gh_desc_edit, self.gh_private_check,
                  self.gh_local_check, self.gh_location_edit, self.gh_browse_btn,
                  self.gh_readme_check):
            w.setEnabled(False)
        self.gh_create_btn.setEnabled(False)
        self._set_busy(False, self.gh_status, "\n\n".join(lines))
        try:
            self.main_window.on_refresh()
        except Exception:
            pass

    def _on_github_error(self, error_msg):
        self._set_busy(False, self.gh_status, "")
        if _is_name_exists_error(error_msg):
            QMessageBox.warning(self, tr("msg_error_title"), tr("msg_repo_name_exists"))
            return
        QMessageBox.critical(self, tr("msg_error_title"), tr("msg_create_error", error=error_msg))

    # ------------------------------------------------------------------
    # Schritt: Release hochladen (nach dem Anlegen des leeren Repositorys)
    # ------------------------------------------------------------------
    def _build_upload_page(self):
        page = QWidget()
        lay = QVBoxLayout(page)
        self.up_intro = QLabel()
        self.up_intro.setWordWrap(True)
        self.up_intro.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lay.addWidget(self.up_intro)

        grid = QGridLayout()
        self.up_open_btn = QPushButton(tr("newproj_up_open_btn"))
        self.up_open_btn.clicked.connect(self._upload_open_folder)
        grid.addWidget(self.up_open_btn, 0, 0)
        self.up_check_btn = QPushButton(tr("newproj_up_check_btn"))
        self.up_check_btn.clicked.connect(self._refresh_upload)
        grid.addWidget(self.up_check_btn, 0, 1)
        self.up_zip_btn = QPushButton(tr("newproj_up_zip_btn"))
        self.up_zip_btn.clicked.connect(self._upload_from_zip)
        grid.addWidget(self.up_zip_btn, 1, 0)
        self.up_dir_btn = QPushButton(tr("newproj_up_dir_btn"))
        self.up_dir_btn.clicked.connect(self._upload_from_dir)
        grid.addWidget(self.up_dir_btn, 1, 1)
        lay.addLayout(grid)

        self.up_status = QLabel()
        self.up_status.setWordWrap(True)
        lay.addWidget(self.up_status)

        self.up_skip_btn = QPushButton(tr("newproj_up_skip_btn"))
        self.up_skip_btn.clicked.connect(self._upload_skip)
        lay.addWidget(self.up_skip_btn)
        lay.addStretch(1)
        return page

    def _upload_folder(self):
        return (self._gh_result or {}).get("folder", "")

    @staticmethod
    def _count_local_changes(folder):
        """Anzahl neuer (untracked) und geänderter Dateien im lokalen Ordner."""
        try:
            repo = Repo(folder)
            return len(repo.untracked_files) + len(repo.index.diff(None))
        except Exception:
            return 0

    def _refresh_upload(self):
        folder = self._upload_folder()
        key = "newproj_up_intro_both" if self.mode == "both" else "newproj_up_intro"
        self.up_intro.setText(tr(key, folder=folder))
        count = self._count_local_changes(folder) if folder else 0
        self._uploaded = count > 0
        if self._uploaded:
            self._upload_skipped = False
            self._done.add("upload")
            self.up_status.setText(tr("newproj_up_found", n=count))
        elif self._upload_skipped:
            self.up_status.setText(tr("newproj_up_skipped"))
        else:
            self._done.discard("upload")
            self.up_status.setText(tr("newproj_up_none"))
        self._update_nav()

    def _upload_open_folder(self):
        folder = self._upload_folder()
        if folder and os.path.isdir(folder):
            QDesktopServices.openUrl(QUrl.fromLocalFile(folder))

    def _upload_skip(self):
        self._upload_skipped = True
        self._done.add("upload")
        self.up_status.setText(tr("newproj_up_skipped"))
        self._update_nav()

    def _upload_from_zip(self):
        src, _ = QFileDialog.getOpenFileName(
            self, tr("newproj_up_zip_title"), os.path.expanduser("~"), "ZIP (*.zip)"
        )
        if src:
            self._start_upload_copy(src, True)

    def _upload_from_dir(self):
        src = QFileDialog.getExistingDirectory(
            self, tr("newproj_up_dir_title"), os.path.expanduser("~"),
            QFileDialog.Option.ShowDirsOnly
        )
        if src:
            self._start_upload_copy(src, False)

    def _start_upload_copy(self, src, is_zip):
        dst = self._upload_folder()
        if not dst or not os.path.isdir(dst):
            return
        if not is_zip and os.path.realpath(src) == os.path.realpath(dst):
            QMessageBox.warning(self, tr("msg_error_title"), tr("newproj_up_same_folder"))
            return
        self._set_busy(True, self.up_status, tr("newproj_up_copying"))
        self._start_worker(self._do_upload_copy, {"src": src, "dst": dst, "zip": is_zip},
                           self._on_upload_copied, self._on_upload_error)

    def _do_upload_copy(self, data):
        """Kopiert den Inhalt eines Ordners bzw. Zip-Archivs in den lokalen
        Repository-Ordner (ohne .git). Enthält ein Archiv genau einen
        Oberordner (wie bei GitHub-Releases üblich), wird dessen Inhalt
        übernommen."""
        src, dst = data["src"], data["dst"]
        tmp = None
        try:
            if data["zip"]:
                tmp = tempfile.mkdtemp(prefix="ghm-")
                base = os.path.realpath(tmp)
                with zipfile.ZipFile(src) as zf:
                    for member in zf.namelist():
                        target = os.path.realpath(os.path.join(base, member))
                        if target != base and not target.startswith(base + os.sep):
                            raise RuntimeError(tr("newproj_up_zip_unsafe"))
                    zf.extractall(base)
                entries = [e for e in os.listdir(base) if e != "__MACOSX"]
                if len(entries) == 1 and os.path.isdir(os.path.join(base, entries[0])):
                    src_dir = os.path.join(base, entries[0])
                else:
                    src_dir = base
            else:
                src_dir = src
            shutil.copytree(src_dir, dst, dirs_exist_ok=True, symlinks=True,
                            ignore=shutil.ignore_patterns(".git"))
        finally:
            if tmp:
                shutil.rmtree(tmp, ignore_errors=True)
        return {"src": src}

    def _on_upload_copied(self, _result):
        self._set_busy(False, self.up_status, "")
        self._refresh_upload()

    def _on_upload_error(self, error_msg):
        self._set_busy(False, self.up_status, "")
        QMessageBox.critical(self, tr("msg_error_title"),
                             tr("newproj_up_copy_error", error=error_msg))
        self._refresh_upload()

    def _followup_mode(self):
        """Welcher Update-Assistent nach dem Anlegen sinnvoll ist: GitHub
        (Release-Dateien committen/pushen), AUR (Version + Prüfsummen +
        Push) oder beides."""
        gh = bool(self._gh_result and self._gh_result.get("folder")) and self._uploaded
        aur = bool(self._aur_result) and not self._aur_result.get("pushed")
        if gh and aur:
            return "full"
        if gh:
            return "github"
        if aur:
            return "aur"
        return None

    # ------------------------------------------------------------------
    # Schritt: AUR-Paket
    # ------------------------------------------------------------------
    def _on_create_aur(self):
        mw = self.main_window
        pkgname = self.aur_pkgname_edit.text().strip()
        pkgver = self.aur_pkgver_edit.text().strip()
        url = self.aur_url_edit.text().strip()
        if not pkgname or not AUR_PKGNAME_RE.match(pkgname):
            QMessageBox.warning(self, tr("msg_error_title"), tr("msg_aur_pkgname_invalid"))
            return
        if not pkgver or re.search(r'\s', pkgver):
            QMessageBox.warning(self, tr("msg_error_title"), tr("msg_aur_version_invalid"))
            return
        if not url:
            QMessageBox.warning(self, tr("msg_error_title"), tr("msg_aur_url_required"))
            return
        location = self.aur_location_edit.text().strip()
        if not self._ensure_location(location):
            return
        folder = resolve_target_folder(location, pkgname)
        if not folder_is_free(folder):
            QMessageBox.warning(self, tr("msg_error_title"), tr("msg_aur_folder_exists", folder=folder))
            return
        # Gemerkt wird der Elternordner, nicht der Paketordner selbst
        base_location = os.path.dirname(folder)

        push = self.aur_push_check.isChecked()
        if push:
            reply = QMessageBox.question(
                self, tr("newproj_aur_push_confirm_title"),
                tr("newproj_aur_push_confirm_text", pkgname=pkgname),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No
            )
            if reply != QMessageBox.StandardButton.Yes:
                return

        license_id = self.aur_license_combo.currentData()
        if license_id is None:
            license_id = self.aur_license_custom_edit.text().strip()
        data = {
            "pkgname": pkgname, "pkgver": pkgver, "url": url,
            "pkgdesc": self.aur_pkgdesc_edit.text().strip(),
            "license": license_id or "MIT",
            "arch": [a.strip() for a in self.aur_arch_edit.text().split(",") if a.strip()] or ["x86_64"],
            "depends": [d.strip() for d in self.aur_depends_edit.text().split(",") if d.strip()],
            "folder": folder, "push": push,
        }
        try:
            # current_user.name kann einen API-Aufruf auslösen: hier im
            # GUI-Thread absichern, damit ein Netzwerkfehler nichts abstürzt.
            user = getattr(mw, "current_user", None)
            data["maintainer"] = f"{user.name or user.login} <>" if user else ""
        except Exception:
            data["maintainer"] = ""

        settings = load_settings()
        settings['aur_default_folder'] = base_location
        save_settings(settings)
        mw.aur_default_folder = base_location

        self._set_busy(True, self.aur_status, tr("newproj_aur_creating", pkgname=pkgname))
        self._start_worker(self._do_create_aur, data,
                           self._on_aur_created, self._on_aur_error)

    def _do_create_aur(self, data):
        pkgname = data["pkgname"]
        # 1. Ist der Paketname im AUR schon vergeben? (Netzwerkfehler -> ignorieren)
        taken = False
        try:
            rpc = "https://aur.archlinux.org/rpc/v5/info?arg%5B%5D=" + urllib.parse.quote(pkgname)
            with urllib.request.urlopen(rpc, timeout=10) as resp:
                taken = json.loads(resp.read().decode("utf-8")).get("resultcount", 0) > 0
        except Exception:
            pass

        # 2. Ordner anlegen und initialisieren: git clone ssh://aur@.../<paket>.git
        #    (Fallback: git init + origin), danach PKGBUILD schreiben
        local, cloned, clone_error = prepare_aur_repo(data["folder"], pkgname)
        pkgbuild = os.path.join(data["folder"], "PKGBUILD")
        existing = os.path.isfile(pkgbuild)
        if not existing:
            with open(pkgbuild, "w", encoding="utf-8") as f:
                f.write(build_pkgbuild_template(data))
        elif taken:
            data["push"] = False   # bestehendes AUR-Paket nicht überschreiben

        # 3. .SRCINFO (best effort, braucht makepkg)
        srcinfo_ok = False
        try:
            out = subprocess.run(["makepkg", "--printsrcinfo"], cwd=data["folder"],
                                 check=True, capture_output=True, text=True)
            with open(os.path.join(data["folder"], ".SRCINFO"), "w", encoding="utf-8") as f:
                f.write(out.stdout)
            srcinfo_ok = True
        except Exception:
            pass

        result = {"pkgname": pkgname, "pkgver": data["pkgver"], "folder": data["folder"],
                  "srcinfo": srcinfo_ok, "pushed": False, "warning": "",
                  "cloned": cloned, "clone_error": clone_error,
                  "existing": existing and taken}

        # 4. Optional: erster Commit + Push (legt das Paket im AUR an)
        if data["push"]:
            try:
                if not srcinfo_ok:
                    raise RuntimeError(tr("newproj_aur_push_needs_srcinfo"))
                local.index.add(["PKGBUILD", ".SRCINFO"])
                local.index.commit("Initial commit")
                ssh_cmd = "ssh -o BatchMode=yes -o StrictHostKeyChecking=accept-new"
                with local.git.custom_environment(GIT_SSH_COMMAND=ssh_cmd):
                    local.git.push("-u", "origin", "master")
                result["pushed"] = True
            except Exception as e:
                result["warning"] = str(e)
        return result

    def _on_aur_created(self, result):
        self._aur_result = result
        self._done.add("aur")
        lines = [tr("newproj_aur_done", pkgname=result["pkgname"], folder=result["folder"])]
        # Das neue Verzeichnis gleich im Reiter AUR aktivieren (laden)
        try:
            activated = bool(self.main_window._load_aur_repo(result["folder"], show_errors=False))
        except Exception:
            activated = False
        if activated:
            lines.append(tr("newproj_aur_activated"))
        if result.get("cloned"):
            lines.append(tr("newproj_aur_cloned"))
        else:
            lines.append(tr("newproj_aur_clone_failed", error=result.get("clone_error", "")))
        if result.get("existing"):
            lines.append(tr("newproj_aur_existing"))
        if result["pushed"]:
            lines.append(tr("newproj_aur_done_pushed", pkgname=result["pkgname"]))
        else:
            lines.append(tr("newproj_aur_followup"))
        if result["warning"]:
            lines.append(tr("newproj_aur_push_warning", error=result["warning"]))
        for w in (self.aur_pkgname_edit, self.aur_pkgver_edit, self.aur_pkgdesc_edit,
                  self.aur_url_edit, self.aur_license_combo, self.aur_license_custom_edit,
                  self.aur_arch_edit, self.aur_depends_edit, self.aur_location_edit,
                  self.aur_browse_btn, self.aur_push_check):
            w.setEnabled(False)
        self.aur_create_btn.setEnabled(False)
        self._set_busy(False, self.aur_status, "\n\n".join(lines))

    def _on_aur_error(self, error_msg):
        self._set_busy(False, self.aur_status, "")
        QMessageBox.critical(self, tr("msg_error_title"),
                             tr("msg_aur_package_create_error", error=error_msg))


class HelpDialog(QDialog):
    """Benutzerhandbuch als scrollbarer Dialog."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(tr("dlg_help_title"))
        self.setModal(True)
        self.resize(680, 600)

        layout = QVBoxLayout(self)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        content = QWidget()
        content_layout = QVBoxLayout(content)
        content_layout.setSpacing(8)

        help_text = QTextEdit()
        help_text.setReadOnly(True)
        help_text.setHtml(tr("help_html"))
        content_layout.addWidget(help_text)
        scroll.setWidget(content)
        layout.addWidget(scroll)

        btn_box = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        btn_box.rejected.connect(self.reject)
        layout.addWidget(btn_box)


class AboutDialog(QDialog):
    """Über-Dialog mit Version und Autor."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(tr("dlg_about_title"))
        self.setModal(True)
        self.setFixedSize(400, 280)

        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        title = QLabel(f"<b style='font-size:15px;'>{tr('about_app_title')}</b>")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(title)

        version = QLabel(tr("about_version", version=__version__))
        version.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(version)

        separator = QLabel("<hr>")
        layout.addWidget(separator)

        author = QLabel(tr("about_author_block"))
        author.setAlignment(Qt.AlignmentFlag.AlignCenter)
        author.setOpenExternalLinks(True)
        author.setTextFormat(Qt.TextFormat.RichText)
        layout.addWidget(author)

        desc = QLabel(tr("about_desc"))
        desc.setAlignment(Qt.AlignmentFlag.AlignCenter)
        desc.setWordWrap(True)
        layout.addWidget(desc)

        btn_box = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok)
        btn_box.accepted.connect(self.accept)
        layout.addWidget(btn_box)


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(tr("main_window_title"))
        self.setMinimumSize(650, 650)

        self.github = None
        self.current_user = None
        self.repos = []
        self.selected_repo = None

        self.local_repo_path = None
        self.repo_obj = None
        self.default_folder = None
        self.token = None
        # Anzahl offener Update-Assistenten. Solange einer läuft, stellt das
        # Hauptfenster keine Fragen zu einem anderen Teil (z.B. "AUR auch
        # aktualisieren?" nach dem Push): der Assistent führt selbst durch
        # seine Schritte und bleibt bei seinem Umfang (GitHub oder AUR).
        self._assistant_depth = 0
        self._last_state = None  # letztes Ergebnis von _analyze_repo_state()

        # AUR-Tab
        self.aur_folder = None
        self.aur_repo_obj = None
        self.aur_default_folder = None
        self.aur_worker = None
        # Alle gestarteten QThreads bis zum Ende des Fensters stark referenzieren.
        # Ein Worker emittiert sein Ergebnissignal noch innerhalb von run(); der
        # Slot kann sofort den naechsten Worker starten. Ein einzelnes Attribut
        # (self.worker/self.aur_worker) reicht dann nicht als Lebenszeitschutz.
        self._workers = []
        self._aur_last_state = None  # letztes Ergebnis von _analyze_aur_state()
        # True, sobald in diesem Durchlauf (seit dem Laden des Ordners bzw.
        # seit dem letzten erfolgreichen AUR-Push) "Version aktualisieren"
        # erfolgreich gelaufen ist. Dient als Reihenfolge-Sperre: commit/push
        # zum AUR fragen nach, wenn dieser Schritt noch fehlt (siehe
        # _guard_aur_push_order()).
        self.aur_version_updated = False

        self._saved_username = ""
        self._saved_token = ""
        self._token_save_prompt_open = False
        self.init_ui()
        self.load_saved_credentials()
        self.load_settings()
        self.status_bar.showMessage(tr("status_ready"))

    # ------------------------------------------------------------------
    # Update-Assistent
    # ------------------------------------------------------------------
    def start_update_assistant(self, mode="full"):
        """Startet die ausgewählte Variante des Update-Assistenten."""
        if mode == "github":
            dialog = UpdateAssistantDialog(self, github_only=True)
        elif mode == "aur":
            dialog = UpdateAssistantDialog(self, aur_only=True)
        else:
            dialog = UpdateAssistantDialog(self)
        dialog.exec()

    def start_new_project_assistant(self, mode="both"):
        """Startet den Assistenten für ein neues GitHub-Repository
        und/oder ein neues AUR-Paket. Fehlt die GitHub-Verbindung, fragt
        der Assistent als ersten Schritt danach (wie der Update-Assistent);
        das AUR allein braucht sie nicht."""
        NewProjectAssistantDialog(self, mode=mode).exec()

    # ------------------------------------------------------------------
    # Hilfe / Über
    # ------------------------------------------------------------------
    def on_show_help(self):
        dialog = HelpDialog(self)
        dialog.exec()

    def on_show_about(self):
        dialog = AboutDialog(self)
        dialog.exec()

    # ------------------------------------------------------------------
    # Sprache
    # ------------------------------------------------------------------
    def on_change_language(self, lang_code):
        if lang_code == get_current_language():
            return
        set_language(lang_code)
        self.retranslate_ui()

    def retranslate_ui(self):
        """Aktualisiert alle sichtbaren Texte auf die aktuell aktive Sprache,
        ohne dass die Anwendung neu gestartet werden muss."""
        self.setWindowTitle(tr("main_window_title"))

        # Menü
        self.tools_menu.setTitle(tr("menu_tools"))
        self.action_assistant_full.setText(tr("dlg_assistant_scope_full"))
        self.action_assistant_github.setText(tr("dlg_assistant_scope_github"))
        self.action_assistant_aur.setText(tr("dlg_assistant_scope_aur"))
        self.action_new_project_both.setText(tr("newproj_menu_both"))
        self.action_new_project_github.setText(tr("newproj_menu_github"))
        self.action_new_project_aur.setText(tr("newproj_menu_aur"))
        self.settings_menu.setTitle(tr("menu_settings"))
        self.action_remember_repo.setText(tr("menu_action_remember_repo"))
        self.action_remember_repo.setToolTip(tr("menu_action_remember_repo_tooltip"))
        self.action_remember_repo.setStatusTip(tr("menu_action_remember_repo_tooltip"))
        self.action_default_repo.setText(tr("menu_action_default_repo"))
        self.action_default_repo.setToolTip(tr("menu_action_default_repo_tooltip"))
        self.action_default_repo.setStatusTip(tr("menu_action_default_repo_tooltip"))
        self.help_menu.setTitle(tr("menu_help"))
        self.action_help.setText(tr("menu_action_manual"))
        self.action_help.setToolTip(tr("menu_action_manual_tooltip"))
        self.action_help.setStatusTip(tr("menu_action_manual_tooltip"))
        self.action_about.setText(tr("menu_action_about"))
        self.action_about.setToolTip(tr("menu_action_about_tooltip"))
        self.action_about.setStatusTip(tr("menu_action_about_tooltip"))
        self.language_menu.setTitle(tr("menu_language"))
        for code, display_name in AVAILABLE_LANGUAGES.items():
            for action in self.language_action_group.actions():
                if action.text() == display_name:
                    tooltip = tr("menu_language_item_tooltip", language=display_name)
                    action.setToolTip(tooltip)
                    action.setStatusTip(tooltip)
                    break

        # Login
        self.login_group.setTitle(tr("login_group_title"))
        self.user_label.setText(tr("login_username_label"))
        self.user_edit.setPlaceholderText(tr("login_username_placeholder"))
        self.user_edit.setToolTip(tr("login_username_tooltip"))
        self.token_label.setText(tr("login_token_label"))
        self.token_edit.setPlaceholderText(tr("login_token_placeholder"))
        self.token_edit.setToolTip(tr("login_token_tooltip"))
        self.save_token_btn.setToolTip("Token speichern")
        self.connect_btn.setText(tr("btn_connect"))
        self.connect_btn.setToolTip(tr("btn_connect_tooltip"))
        self.create_token_btn.setText(tr("btn_create_token"))
        self.create_token_btn.setToolTip(tr("btn_create_token_tooltip"))

        # Repository-Liste
        self.list_group.setTitle(tr("repolist_group_title"))
        self.repo_list.setToolTip(tr("repolist_tooltip"))
        self.new_btn.setText(tr("btn_new_repo"))
        self.new_btn.setToolTip(tr("btn_new_repo_tooltip"))
        self.delete_btn.setText(tr("btn_delete_repo"))
        self.delete_btn.setToolTip(tr("btn_delete_repo_tooltip"))
        self.refresh_btn.setText(tr("btn_refresh"))
        self.refresh_btn.setToolTip(tr("btn_refresh_tooltip"))

        # Lokales Repository
        self.local_group.setTitle(tr("local_group_title"))
        self.default_folder_label.setText(tr("local_default_folder_label"))
        self.default_folder_edit.setPlaceholderText(tr("local_default_folder_placeholder"))
        self.change_default_btn.setText(tr("btn_change_default"))
        self.change_default_btn.setToolTip(tr("btn_change_default_tooltip"))
        self.clone_btn.setText(tr("btn_clone"))
        self.clone_btn.setToolTip(tr("btn_clone_tooltip"))
        self.init_btn.setText(tr("btn_init"))
        self.init_btn.setToolTip(tr("btn_init_tooltip"))
        self.browse_btn.setText(tr("btn_browse"))
        self.browse_btn.setToolTip(tr("btn_browse_tooltip"))
        self.path_label.setText(tr("local_loaded_label"))
        self.path_edit.setPlaceholderText(tr("local_loaded_placeholder"))
        self.commit_label.setText(tr("local_commit_msg_label"))
        self.commit_msg_edit.setPlaceholderText(tr("local_commit_msg_placeholder"))
        self.commit_btn.setText(tr("btn_commit"))
        self.commit_btn.setToolTip(tr("btn_commit_tooltip"))
        self.push_btn.setText(tr("btn_push"))
        self.push_btn.setToolTip(tr("btn_push_tooltip"))
        self.pull_btn.setText(tr("btn_pull"))
        self.pull_btn.setToolTip(tr("btn_pull_tooltip"))
        self.link_remote_btn.setText(tr("btn_link_remote"))
        self.link_remote_btn.setToolTip(tr("btn_link_remote_tooltip"))

        self.check_status_btn.setText(tr("btn_check_status"))
        self.check_status_btn.setToolTip(tr("btn_check_status_tooltip"))
        self.suggested_action_btn.setToolTip(tr("btn_suggested_action_tooltip"))
        if self._last_state:
            # Empfehlungstext und Aktionsbutton in neuer Sprache neu aufbauen
            self._apply_recommendation(self._last_state)
        else:
            self.recommendation_label.setText(tr("recommendation_none"))
            self.suggested_action_btn.setText(tr("btn_suggested_action"))

        # Tabs
        self.tabs.setTabText(0, tr("tab_github"))
        self.tabs.setTabText(1, tr("tab_aur"))

        # AUR-Tab
        self.aur_group.setTitle(tr("aur_group_title"))
        self.aur_intro_label.setText(tr("aur_intro_text"))
        self.aur_folder_label.setText(tr("aur_folder_label"))
        self.aur_folder_edit.setPlaceholderText(tr("aur_folder_placeholder"))
        self.aur_browse_btn.setText(tr("btn_aur_browse"))
        self.aur_browse_btn.setToolTip(tr("btn_aur_browse_tooltip"))
        self.aur_new_package_btn.setText(tr("btn_aur_new_package"))
        self.aur_new_package_btn.setToolTip(tr("btn_aur_new_package_tooltip"))
        self.aur_version_label.setText(tr("aur_version_label"))
        self.aur_version_edit.setPlaceholderText(tr("aur_version_placeholder"))
        self.aur_update_btn.setText(tr("btn_aur_update"))
        self.aur_update_btn.setToolTip(tr("btn_aur_update_tooltip"))
        self.aur_commit_label.setText(tr("aur_commit_msg_label"))
        self.aur_commit_msg_edit.setPlaceholderText(tr("aur_commit_msg_placeholder"))
        self.aur_commit_push_btn.setText(tr("btn_aur_commit_push"))
        self.aur_commit_push_btn.setToolTip(tr("btn_aur_commit_push_tooltip"))
        if not self.aur_repo_obj:
            self.aur_info_label.setText(tr("aur_info_none"))

        self.aur_check_status_btn.setText(tr("btn_aur_check_status"))
        self.aur_check_status_btn.setToolTip(tr("btn_aur_check_status_tooltip"))
        self.aur_suggested_action_btn.setToolTip(tr("btn_aur_suggested_action_tooltip"))
        if self._aur_last_state:
            self._apply_aur_recommendation(self._aur_last_state)
        else:
            self.aur_recommendation_label.setText(tr("aur_recommendation_none"))
            self.aur_suggested_action_btn.setText(tr("btn_aur_suggested_action"))
        self._update_aur_step_indicator()

        if self.repo_obj:
            self.branch_label.setText(tr("branch_label", branch=self.repo_obj.active_branch.name))
        else:
            self.branch_label.setText(tr("branch_label_empty"))

        self.status_bar.showMessage(tr("status_ready"))

    # ------------------------------------------------------------------
    # Hilfsmethode: Remote-URL immer korrekt mit Token setzen
    # ------------------------------------------------------------------
    def _ensure_auth_url(self, origin):
        """Setzt die Remote-URL auf die authentifizierte Version mit aktuellem Token.
        Entfernt vorher eventuell vorhandene Token/User-Info."""
        url = origin.url
        # Extrahiere die Basis-URL (ohne Token/Benutzername)
        if "@" in url and "://" in url:
            # Beispiel: https://user:token@github.com/user/repo.git
            # Nimm den Teil nach dem @
            base_url = "https://" + url.split("@")[-1]
        else:
            base_url = url
        # Jetzt die authentifizierte URL mit aktuellem Token erstellen
        username = self.current_user.login
        token = self.token
        auth_url = f"https://{username}:{token}@{base_url[8:]}"
        origin.set_url(auth_url)
        return auth_url

    def _push_error_text(self, error_msg):
        """Fehlertext für einen gescheiterten Push. Bei HTTP 403 (angemeldet,
        aber nicht schreibberechtigt) kommt eine Erklärung mit Lösungs-
        vorschlägen dazu - der Rohfehler allein sagt dazu nichts."""
        text = tr("msg_push_error", error=error_msg)
        if "403" in error_msg:
            user = self.current_user.login if self.current_user else "?"
            owner = "?"
            try:
                m = re.search(r"github\.com[/:]([^/]+)/", self.repo_obj.remotes.origin.url)
                if m:
                    owner = m.group(1)
            except Exception:
                pass
            text += "\n\n" + tr("msg_push_403_hint", user=user, owner=owner)
            if user.lower() != owner.lower():
                text += "\n\n" + tr("msg_push_403_owner", user=user, owner=owner)
        return text

    # ------------------------------------------------------------------
    # UI initialisieren
    # ------------------------------------------------------------------
    def init_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        outer_layout = QVBoxLayout(central)

        self.tabs = QTabWidget()
        outer_layout.addWidget(self.tabs)

        github_tab = QWidget()
        main_layout = QVBoxLayout(github_tab)

        # ---------- Menüleiste ----------
        menubar = self.menuBar()

        self.tools_menu = menubar.addMenu(tr("menu_tools"))

        # Die drei Assistenten stehen direkt im Menü "Assistenten".
        # Es gibt bewusst keinen vorgeschalteten Eintrag "Update-Assistent".
        self.action_assistant_full = QAction(tr("dlg_assistant_scope_full"), self)
        self.action_assistant_full.triggered.connect(
            lambda checked=False: self.start_update_assistant("full")
        )
        self.tools_menu.addAction(self.action_assistant_full)

        self.action_assistant_github = QAction(tr("dlg_assistant_scope_github"), self)
        self.action_assistant_github.triggered.connect(
            lambda checked=False: self.start_update_assistant("github")
        )
        self.tools_menu.addAction(self.action_assistant_github)

        self.action_assistant_aur = QAction(tr("dlg_assistant_scope_aur"), self)
        self.action_assistant_aur.triggered.connect(
            lambda checked=False: self.start_update_assistant("aur")
        )
        self.tools_menu.addAction(self.action_assistant_aur)

        # Assistenten für neue Projekte (neues Repository / neues AUR-Paket)
        self.tools_menu.addSeparator()
        self.action_new_project_both = QAction(tr("newproj_menu_both"), self)
        self.action_new_project_both.triggered.connect(
            lambda checked=False: self.start_new_project_assistant("both")
        )
        self.tools_menu.addAction(self.action_new_project_both)

        self.action_new_project_github = QAction(tr("newproj_menu_github"), self)
        self.action_new_project_github.triggered.connect(
            lambda checked=False: self.start_new_project_assistant("github")
        )
        self.tools_menu.addAction(self.action_new_project_github)

        self.action_new_project_aur = QAction(tr("newproj_menu_aur"), self)
        self.action_new_project_aur.triggered.connect(
            lambda checked=False: self.start_new_project_assistant("aur")
        )
        self.tools_menu.addAction(self.action_new_project_aur)


        # ---------- Einstellungen ----------
        self.settings_menu = menubar.addMenu(tr("menu_settings"))
        self.action_remember_repo = QAction(tr("menu_action_remember_repo"), self)
        self.action_remember_repo.setCheckable(True)
        self.action_remember_repo.setChecked(
            bool(load_settings().get("remember_last_repo", True))
        )
        self.action_remember_repo.setToolTip(tr("menu_action_remember_repo_tooltip"))
        self.action_remember_repo.setStatusTip(tr("menu_action_remember_repo_tooltip"))
        self.action_remember_repo.toggled.connect(self.on_toggle_remember_repo)
        self.settings_menu.addAction(self.action_remember_repo)

        self.action_default_repo = QAction(tr("menu_action_default_repo"), self)
        self.action_default_repo.setToolTip(tr("menu_action_default_repo_tooltip"))
        self.action_default_repo.setStatusTip(tr("menu_action_default_repo_tooltip"))
        self.action_default_repo.triggered.connect(self.on_set_default_repo)
        self.settings_menu.addAction(self.action_default_repo)

        self.help_menu = menubar.addMenu(tr("menu_help"))

        self.action_help = QAction(tr("menu_action_manual"), self)
        self.action_help.setShortcut("F1")
        self.action_help.setToolTip(tr("menu_action_manual_tooltip"))
        self.action_help.setStatusTip(tr("menu_action_manual_tooltip"))
        self.action_help.triggered.connect(self.on_show_help)
        self.help_menu.addAction(self.action_help)

        self.help_menu.addSeparator()

        self.action_about = QAction(tr("menu_action_about"), self)
        self.action_about.setToolTip(tr("menu_action_about_tooltip"))
        self.action_about.setStatusTip(tr("menu_action_about_tooltip"))
        self.action_about.triggered.connect(self.on_show_about)
        self.help_menu.addAction(self.action_about)

        # ---------- Sprachmenü ----------
        self.language_menu = menubar.addMenu(tr("menu_language"))
        self.language_action_group = QActionGroup(self)
        self.language_action_group.setExclusive(True)
        current_lang = get_current_language()
        for code, display_name in AVAILABLE_LANGUAGES.items():
            lang_action = QAction(display_name, self)
            lang_action.setCheckable(True)
            lang_action.setChecked(code == current_lang)
            tooltip = tr("menu_language_item_tooltip", language=display_name)
            lang_action.setToolTip(tooltip)
            lang_action.setStatusTip(tooltip)
            lang_action.triggered.connect(
                lambda checked, c=code: self.on_change_language(c)
            )
            self.language_action_group.addAction(lang_action)
            self.language_menu.addAction(lang_action)

        # ---------- Login ----------
        self.login_group = QGroupBox(tr("login_group_title"))
        login_layout = QVBoxLayout(self.login_group)

        user_layout = QHBoxLayout()
        self.user_label = QLabel(tr("login_username_label"))
        user_layout.addWidget(self.user_label)
        self.user_edit = QLineEdit()
        self.user_edit.setPlaceholderText(tr("login_username_placeholder"))
        self.user_edit.setToolTip(tr("login_username_tooltip"))
        user_layout.addWidget(self.user_edit)
        login_layout.addLayout(user_layout)

        token_layout = QHBoxLayout()
        self.token_label = QLabel(tr("login_token_label"))
        token_layout.addWidget(self.token_label)
        self.token_edit = QLineEdit()
        self.token_edit.setPlaceholderText(tr("login_token_placeholder"))
        self.token_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.token_edit.setToolTip(tr("login_token_tooltip"))
        token_layout.addWidget(self.token_edit)
        self.save_token_btn = QPushButton()
        self.save_token_btn.setIcon(
            self.style().standardIcon(QStyle.StandardPixmap.SP_DialogSaveButton)
        )
        self.save_token_btn.setToolTip("Token speichern")
        self.save_token_btn.setAccessibleName("Token speichern")
        self.save_token_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.save_token_btn.setAutoDefault(False)
        self.save_token_btn.setDefault(False)
        # Explizite Wrapper verhindern, dass das von clicked ausgesendete
        # bool-Argument die Slot-Aufrufsignatur beeinflusst.
        self.save_token_btn.clicked.connect(
            lambda checked=False: self.on_save_token()
        )
        token_layout.addWidget(self.save_token_btn)
        # Änderungen an Benutzername UND Token gemeinsam behandeln.
        self.user_edit.installEventFilter(self)
        self.token_edit.installEventFilter(self)
        login_layout.addLayout(token_layout)

        btn_login_layout = QHBoxLayout()
        self.create_token_btn = QPushButton(tr("btn_create_token"))
        self.create_token_btn.setToolTip(tr("btn_create_token_tooltip"))
        self.create_token_btn.clicked.connect(self.on_create_token)
        btn_login_layout.addWidget(self.create_token_btn)

        self.connect_btn = QPushButton(tr("btn_connect"))
        self.connect_btn.setToolTip(tr("btn_connect_tooltip"))
        self.connect_btn.clicked.connect(self.on_connect)
        btn_login_layout.addWidget(self.connect_btn)

        login_layout.addLayout(btn_login_layout)
        main_layout.addWidget(self.login_group)

        # ---------- Repository-Liste ----------
        self.list_group = QGroupBox(tr("repolist_group_title"))
        list_layout = QVBoxLayout(self.list_group)

        self.repo_list = QListWidget()
        self.repo_list.setToolTip(tr("repolist_tooltip"))
        self.repo_list.itemSelectionChanged.connect(self.on_repo_selected)
        list_layout.addWidget(self.repo_list)

        btn_layout = QHBoxLayout()
        self.refresh_btn = QPushButton(tr("btn_refresh"))
        self.refresh_btn.setToolTip(tr("btn_refresh_tooltip"))
        self.refresh_btn.clicked.connect(self.on_refresh)
        self.refresh_btn.setEnabled(False)
        btn_layout.addWidget(self.refresh_btn)

        self.new_btn = QPushButton(tr("btn_new_repo"))
        self.new_btn.setToolTip(tr("btn_new_repo_tooltip"))
        self.new_btn.clicked.connect(self.on_new_repo)
        self.new_btn.setEnabled(False)
        btn_layout.addWidget(self.new_btn)

        self.delete_btn = QPushButton(tr("btn_delete_repo"))
        self.delete_btn.setToolTip(tr("btn_delete_repo_tooltip"))
        self.delete_btn.clicked.connect(self.on_delete_repo)
        self.delete_btn.setEnabled(False)
        btn_layout.addWidget(self.delete_btn)

        list_layout.addLayout(btn_layout)
        main_layout.addWidget(self.list_group)

        # ---------- Lokales Repository ----------
        self.local_group = QGroupBox(tr("local_group_title"))
        local_layout = QVBoxLayout(self.local_group)

        # 1. Standardordner (Zielordner für Klonen / Neu anlegen)
        default_layout = QHBoxLayout()
        self.default_folder_label = QLabel(tr("local_default_folder_label"))
        default_layout.addWidget(self.default_folder_label)
        self.default_folder_edit = QLineEdit()
        self.default_folder_edit.setReadOnly(True)
        self.default_folder_edit.setPlaceholderText(tr("local_default_folder_placeholder"))
        default_layout.addWidget(self.default_folder_edit)

        self.change_default_btn = QPushButton(tr("btn_change_default"))
        self.change_default_btn.setToolTip(tr("btn_change_default_tooltip"))
        self.change_default_btn.clicked.connect(self.on_change_default_folder)
        default_layout.addWidget(self.change_default_btn)

        local_layout.addLayout(default_layout)

        # 2. Lokales Repository bereitstellen: klonen / neu anlegen /
        #    vorhandenen Ordner laden / Ordner nachträglich verknüpfen
        action_layout = QHBoxLayout()
        self.clone_btn = QPushButton(tr("btn_clone"))
        self.clone_btn.setToolTip(tr("btn_clone_tooltip"))
        self.clone_btn.clicked.connect(self.on_clone_repo)
        self.clone_btn.setEnabled(False)
        action_layout.addWidget(self.clone_btn)

        self.init_btn = QPushButton(tr("btn_init"))
        self.init_btn.setToolTip(tr("btn_init_tooltip"))
        self.init_btn.clicked.connect(self.on_init_repo)
        self.init_btn.setEnabled(False)
        action_layout.addWidget(self.init_btn)

        self.browse_btn = QPushButton(tr("btn_browse"))
        self.browse_btn.setToolTip(tr("btn_browse_tooltip"))
        self.browse_btn.clicked.connect(self.on_browse_folder)
        self.browse_btn.setEnabled(False)
        action_layout.addWidget(self.browse_btn)

        self.link_remote_btn = QPushButton(tr("btn_link_remote"))
        self.link_remote_btn.setToolTip(tr("btn_link_remote_tooltip"))
        self.link_remote_btn.clicked.connect(self.on_link_remote)
        self.link_remote_btn.setEnabled(False)
        action_layout.addWidget(self.link_remote_btn)

        local_layout.addLayout(action_layout)

        # 3. Geladenes Repository: Pfad und aktueller Branch
        path_layout = QHBoxLayout()
        self.path_label = QLabel(tr("local_loaded_label"))
        path_layout.addWidget(self.path_label)
        self.path_edit = QLineEdit()
        self.path_edit.setReadOnly(True)
        self.path_edit.setPlaceholderText(tr("local_loaded_placeholder"))
        path_layout.addWidget(self.path_edit, 1)
        self.branch_label = QLabel(tr("branch_label_empty"))
        path_layout.addWidget(self.branch_label)
        local_layout.addLayout(path_layout)

        # 4. Status-Analyse / Aktionsempfehlung. Die Analyse läuft nach dem
        #    Laden sowie nach Commit/Push/Pull automatisch; der Button dient
        #    zum manuellen Aktualisieren (z. B. nach externen Änderungen).
        recommend_layout = QHBoxLayout()
        self.check_status_btn = QPushButton(tr("btn_check_status"))
        self.check_status_btn.setToolTip(tr("btn_check_status_tooltip"))
        self.check_status_btn.clicked.connect(self.on_check_status)
        self.check_status_btn.setEnabled(False)
        recommend_layout.addWidget(self.check_status_btn)

        self.recommendation_label = QLabel(tr("recommendation_none"))
        self.recommendation_label.setWordWrap(True)
        recommend_layout.addWidget(self.recommendation_label, 1)

        self.suggested_action_btn = QPushButton(tr("btn_suggested_action"))
        self.suggested_action_btn.setToolTip(tr("btn_suggested_action_tooltip"))
        self.suggested_action_btn.clicked.connect(self.on_suggested_action)
        self.suggested_action_btn.setEnabled(False)
        recommend_layout.addWidget(self.suggested_action_btn)

        local_layout.addLayout(recommend_layout)

        # 5. Commit
        commit_layout = QHBoxLayout()
        self.commit_label = QLabel(tr("local_commit_msg_label"))
        commit_layout.addWidget(self.commit_label)
        self.commit_msg_edit = QLineEdit()
        self.commit_msg_edit.setPlaceholderText(tr("local_commit_msg_placeholder"))
        commit_layout.addWidget(self.commit_msg_edit)

        self.commit_btn = QPushButton(tr("btn_commit"))
        self.commit_btn.setToolTip(tr("btn_commit_tooltip"))
        self.commit_btn.clicked.connect(self.on_commit)
        self.commit_btn.setEnabled(False)
        commit_layout.addWidget(self.commit_btn)

        local_layout.addLayout(commit_layout)

        # 6. Mit GitHub abgleichen: erst holen (Pull), dann senden (Push),
        #    zuletzt optional ein Release erstellen
        sync_layout = QHBoxLayout()
        self.pull_btn = QPushButton(tr("btn_pull"))
        self.pull_btn.setToolTip(tr("btn_pull_tooltip"))
        self.pull_btn.clicked.connect(self.on_pull)
        self.pull_btn.setEnabled(False)
        sync_layout.addWidget(self.pull_btn)

        self.push_btn = QPushButton(tr("btn_push"))
        self.push_btn.setToolTip(tr("btn_push_tooltip"))
        self.push_btn.clicked.connect(self.on_push)
        self.push_btn.setEnabled(False)
        sync_layout.addWidget(self.push_btn)

        self.release_btn = QPushButton(tr("btn_release"))
        self.release_btn.setToolTip(tr("btn_release_tooltip"))
        self.release_btn.clicked.connect(self.on_create_release)
        self.release_btn.setEnabled(False)
        sync_layout.addWidget(self.release_btn)

        local_layout.addLayout(sync_layout)

        main_layout.addWidget(self.local_group)

        self.tabs.addTab(github_tab, tr("tab_github"))

        # ---------- AUR-Tab ----------
        aur_tab = QWidget()
        aur_outer_layout = QVBoxLayout(aur_tab)

        self.aur_group = QGroupBox(tr("aur_group_title"))
        aur_layout = QVBoxLayout(self.aur_group)

        aur_intro = QLabel(tr("aur_intro_text"))
        aur_intro.setWordWrap(True)
        aur_layout.addWidget(aur_intro)
        self.aur_intro_label = aur_intro

        # Ordner des lokal geklonten AUR-Repositories
        aur_folder_layout = QHBoxLayout()
        self.aur_folder_label = QLabel(tr("aur_folder_label"))
        aur_folder_layout.addWidget(self.aur_folder_label)
        self.aur_folder_edit = QLineEdit()
        self.aur_folder_edit.setReadOnly(True)
        self.aur_folder_edit.setPlaceholderText(tr("aur_folder_placeholder"))
        aur_folder_layout.addWidget(self.aur_folder_edit)
        self.aur_browse_btn = QPushButton(tr("btn_aur_browse"))
        self.aur_browse_btn.setToolTip(tr("btn_aur_browse_tooltip"))
        self.aur_browse_btn.clicked.connect(self.on_aur_browse_folder)
        aur_folder_layout.addWidget(self.aur_browse_btn)
        self.aur_new_package_btn = QPushButton(tr("btn_aur_new_package"))
        self.aur_new_package_btn.setToolTip(tr("btn_aur_new_package_tooltip"))
        self.aur_new_package_btn.clicked.connect(self.on_new_aur_package)
        aur_folder_layout.addWidget(self.aur_new_package_btn)
        aur_layout.addLayout(aur_folder_layout)

        # Aktuell erkannte Paketinfo (Name/Version/Release aus der PKGBUILD)
        self.aur_info_label = QLabel(tr("aur_info_none"))
        self.aur_info_label.setWordWrap(True)
        aur_layout.addWidget(self.aur_info_label)

        # Neue Version eingeben
        aur_version_layout = QHBoxLayout()
        self.aur_version_label = QLabel(tr("aur_version_label"))
        aur_version_layout.addWidget(self.aur_version_label)
        self.aur_version_edit = QLineEdit()
        self.aur_version_edit.setPlaceholderText(tr("aur_version_placeholder"))
        aur_version_layout.addWidget(self.aur_version_edit)
        self.aur_update_btn = QPushButton(tr("btn_aur_update"))
        self.aur_update_btn.setToolTip(tr("btn_aur_update_tooltip"))
        self.aur_update_btn.clicked.connect(self.on_aur_update_version)
        self.aur_update_btn.setEnabled(False)
        aur_version_layout.addWidget(self.aur_update_btn)
        aur_layout.addLayout(aur_version_layout)

        # Sichtbarer Reihenfolge-Hinweis: zeigt, ob "Version aktualisieren"
        # in diesem Durchlauf bereits gelaufen ist, bevor committet/gepusht
        # wird (siehe _guard_aur_push_order()).
        self.aur_step_indicator_label = QLabel()
        self.aur_step_indicator_label.setWordWrap(True)
        aur_layout.addWidget(self.aur_step_indicator_label)

        # Commit & Push zum AUR
        aur_commit_layout = QHBoxLayout()
        self.aur_commit_label = QLabel(tr("aur_commit_msg_label"))
        aur_commit_layout.addWidget(self.aur_commit_label)
        self.aur_commit_msg_edit = QLineEdit()
        self.aur_commit_msg_edit.setPlaceholderText(tr("aur_commit_msg_placeholder"))
        aur_commit_layout.addWidget(self.aur_commit_msg_edit)
        self.aur_commit_push_btn = QPushButton(tr("btn_aur_commit_push"))
        self.aur_commit_push_btn.setToolTip(tr("btn_aur_commit_push_tooltip"))
        self.aur_commit_push_btn.clicked.connect(self.on_aur_commit_push)
        self.aur_commit_push_btn.setEnabled(False)
        aur_commit_layout.addWidget(self.aur_commit_push_btn)
        aur_layout.addLayout(aur_commit_layout)

        # Status-Analyse / Aktionsempfehlung (analog zum GitHub-Tab)
        aur_recommend_layout = QHBoxLayout()
        self.aur_check_status_btn = QPushButton(tr("btn_aur_check_status"))
        self.aur_check_status_btn.setToolTip(tr("btn_aur_check_status_tooltip"))
        self.aur_check_status_btn.clicked.connect(self.on_aur_check_status)
        self.aur_check_status_btn.setEnabled(False)
        aur_recommend_layout.addWidget(self.aur_check_status_btn)

        self.aur_recommendation_label = QLabel(tr("aur_recommendation_none"))
        self.aur_recommendation_label.setWordWrap(True)
        aur_recommend_layout.addWidget(self.aur_recommendation_label, 1)

        self.aur_suggested_action_btn = QPushButton(tr("btn_aur_suggested_action"))
        self.aur_suggested_action_btn.setToolTip(tr("btn_aur_suggested_action_tooltip"))
        self.aur_suggested_action_btn.clicked.connect(self.on_aur_suggested_action)
        self.aur_suggested_action_btn.setEnabled(False)
        aur_recommend_layout.addWidget(self.aur_suggested_action_btn)

        aur_layout.addLayout(aur_recommend_layout)

        aur_outer_layout.addWidget(self.aur_group)
        aur_outer_layout.addStretch()

        self.tabs.addTab(aur_tab, tr("tab_aur"))
        self.aur_tab_widget = aur_tab

        self.status_bar = QStatusBar()
        self.setStatusBar(self.status_bar)

    # ------------------------------------------------------------------
    # Standardordner
    # ------------------------------------------------------------------
    def load_settings(self):
        settings = load_settings()
        if 'default_folder' in settings:
            self.default_folder = settings['default_folder']
            self.default_folder_edit.setText(self.default_folder)
        else:
            default = os.path.join(os.path.expanduser("~"), "GitHub")
            if os.path.exists(default) or os.access(os.path.dirname(default), os.W_OK):
                self.default_folder = default
                self.default_folder_edit.setText(default)
                settings['default_folder'] = default
                save_settings(settings)

        aur_folder = settings.get('aur_default_folder')
        if aur_folder and os.path.isdir(aur_folder):
            # Bewusst ohne Fehlerdialoge: der gespeicherte Ordner könnte
            # zwischenzeitlich verschoben oder gelöscht worden sein - in
            # dem Fall soll der Start nicht durch eine Meldung gestört werden.
            self._load_aur_repo(aur_folder, show_errors=False)

    def save_default_folder(self, folder):
        self.default_folder = folder
        self.default_folder_edit.setText(folder)
        settings = load_settings()
        settings['default_folder'] = folder
        save_settings(settings)

    def get_aur_base_folder(self):
        """Übergeordneter Ordner, in dem die AUR-Paketordner liegen - das
        Gegenstück zum GitHub-Standardordner. 'aur_default_folder' kann
        entweder dieser Ordner selbst sein (nach 'Neues AUR-Paket') oder ein
        Paketordner (nach 'Ordner wählen'); im zweiten Fall zählt dessen
        Elternordner. Ist noch nichts bekannt, gilt ~/aur (so wie ~/GitHub
        beim GitHub-Standardordner)."""
        cand = self.aur_default_folder
        if cand and os.path.isdir(cand):
            if os.path.isfile(os.path.join(cand, "PKGBUILD")):
                cand = os.path.dirname(cand)
            return cand
        # Standard ist ~/aur (klein geschrieben); ein vorhandenes ~/AUR
        # wird weiter verwendet, aber nur, wenn es kein ~/aur gibt.
        home = os.path.expanduser("~")
        for name in ("aur", "AUR"):
            if os.path.isdir(os.path.join(home, name)):
                return os.path.join(home, name)
        return os.path.join(home, "aur")

    def _aur_dialog_start_dir(self):
        """Startordner für AUR-Ordnerdialoge: der Paketordner zum gewählten
        GitHub-Repository (Basisordner/Name), sonst der geladene Paketordner,
        sonst der AUR-Basisordner."""
        base = self.get_aur_base_folder()
        if self.selected_repo is not None:
            name = re.sub(r'[^a-z0-9@._+-]', '-', self.selected_repo.name.lower())
            cand = os.path.join(base, name)
            if os.path.isdir(cand):
                return cand
        if self.aur_folder and os.path.isdir(self.aur_folder):
            return self.aur_folder
        if os.path.isdir(base):
            return base
        return os.path.expanduser("~")

    def on_change_default_folder(self):
        folder = QFileDialog.getExistingDirectory(
            self,
            tr("dlg_choose_default_folder"),
            self.default_folder or os.path.expanduser("~"),
            QFileDialog.Option.ShowDirsOnly
        )
        if folder:
            self.save_default_folder(folder)
            self.status_bar.showMessage(tr("status_default_folder_changed", folder=folder))

    # ------------------------------------------------------------------
    # Login / Token
    # ------------------------------------------------------------------
    def load_saved_credentials(self):
        config = load_config()
        if 'username' in config:
            self.user_edit.setText(config['username'])
            self._saved_username = config['username']
        if 'token' in config:
            self.token = config['token']
            self.token_edit.setText(config['token'])
            self._saved_token = config['token']
            if 'saved_at' in config:
                try:
                    saved = datetime.datetime.fromisoformat(config['saved_at'])
                    age = datetime.datetime.now() - saved
                    days = age.days
                    self.status_bar.showMessage(tr("status_token_saved_days", days=days))
                except:
                    pass
            self.on_check_token()

    def eventFilter(self, watched, event):
        """Speicherabfrage, wenn Benutzername oder Token verlassen werden.

        Beim Wechsel zwischen den beiden Eingabefeldern wird noch nicht
        gefragt; erst wenn der Fokus den gesamten Zugangsdatenbereich verlässt.
        """
        if (watched in (getattr(self, "user_edit", None),
                        getattr(self, "token_edit", None))
                and event.type() == QEvent.Type.FocusOut):
            QTimer.singleShot(0, self._save_credentials_if_focus_left)
        return super().eventFilter(watched, event)

    def _save_credentials_if_focus_left(self):
        focus = QApplication.focusWidget()
        if focus in (self.user_edit, self.token_edit):
            return
        self.on_save_token()

    def on_save_token(self):
        """Speichert oder löscht Benutzername und Token gemeinsam."""
        if self._token_save_prompt_open:
            return

        username = self.user_edit.text().strip()
        token = self.token_edit.text().strip()
        old_pair = (self._saved_username, self._saved_token)
        new_pair = (username, token)
        if new_pair == old_pair:
            return

        self._token_save_prompt_open = True
        try:
            if not username and not token:
                reply = QMessageBox.question(
                    self, "Zugangsdaten löschen?",
                    "Benutzername und Token sind leer. Sollen die gespeicherten\n"
                    "GitHub-Zugangsdaten vollständig gelöscht werden?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.Yes
                )
                if reply != QMessageBox.StandardButton.Yes:
                    return
                try:
                    clear_config()
                except OSError as error:
                    QMessageBox.critical(
                        self, tr("msg_error_title"),
                        f"Die Zugangsdaten konnten nicht gelöscht werden:\n{error}"
                    )
                    return
                self._saved_username = ""
                self._saved_token = ""
                self.token = None
                self.status_bar.showMessage("GitHub-Zugangsdaten gelöscht")
                return

            if not username or not token:
                QMessageBox.warning(
                    self, tr("msg_error_title"),
                    "Bitte Benutzername und Token eingeben. Um gespeicherte "
                    "Zugangsdaten zu löschen, beide Felder leeren."
                )
                return

            reply = QMessageBox.question(
                self,
                "Zugangsdaten speichern?",
                "Benutzername und/oder Token wurden geändert. Sollen die neuen\n"
                "GitHub-Zugangsdaten lokal gespeichert werden?",
                QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Save
            )
            if reply != QMessageBox.StandardButton.Save:
                return
            try:
                save_config(username, token)
            except OSError as error:
                QMessageBox.critical(
                    self, tr("msg_error_title"),
                    f"Die Zugangsdaten konnten nicht gespeichert werden:\n{error}"
                )
                return

            self._saved_username = username
            self._saved_token = token
            self.token = token
            self.status_bar.showMessage("GitHub-Zugangsdaten gespeichert")
        finally:
            self._token_save_prompt_open = False

    def on_check_token(self):
        token = self.token_edit.text().strip()
        if not token:
            QMessageBox.information(self, tr("msg_token_check_title"), tr("msg_token_check_empty"))
            return

        self.status_bar.showMessage(tr("status_checking_token"))

        def test_token():
            auth = Auth.Token(token)
            g = Github(auth=auth)
            user = g.get_user()
            return user.login

        self.worker = GithubWorker(test_token)
        self._workers.append(self.worker)
        self.worker.finished.connect(self._on_token_valid)
        self.worker.error.connect(self._on_token_invalid)
        self.worker.start()

    def _on_token_valid(self, username):
        config = load_config()
        if 'saved_at' in config:
            try:
                saved = datetime.datetime.fromisoformat(config['saved_at'])
                age = datetime.datetime.now() - saved
                days = age.days
                self.status_bar.showMessage(
                    tr("status_token_valid_days", username=username, days=days)
                )
            except:
                self.status_bar.showMessage(tr("status_token_valid", username=username))
        else:
            self.status_bar.showMessage(tr("status_token_valid", username=username))

    def _on_token_invalid(self, error_msg):
        self.status_bar.showMessage(tr("status_token_invalid"))
        if "401" in error_msg or "Bad credentials" in error_msg:
            reply = QMessageBox.warning(
                self,
                tr("msg_token_invalid_title"),
                tr("msg_token_invalid_text"),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes
            )
            if reply == QMessageBox.StandardButton.Yes:
                self.token_edit.clear()
                self.token_edit.setFocus()
        else:
            QMessageBox.critical(self, tr("msg_error_title"), tr("msg_token_check_error", error=error_msg))

    def on_create_token(self):
        webbrowser.open("https://github.com/settings/tokens")
        QMessageBox.information(
            self,
            tr("msg_create_token_title"),
            tr("msg_create_token_text")
        )

    def on_connect(self):
        username = self.user_edit.text().strip()
        token = self.token_edit.text().strip()
        if not username or not token:
            QMessageBox.warning(self, tr("msg_error_title"), tr("msg_username_token_required"))
            return
        self.status_bar.showMessage(tr("status_connecting"))
        self.connect_btn.setEnabled(False)

        self.worker = GithubWorker(self._connect_to_github, username, token)
        self._workers.append(self.worker)
        self.worker.finished.connect(self._on_connect_finished)
        self.worker.error.connect(self._on_connect_error)
        self.worker.start()

    def _connect_to_github(self, username, token):
        auth = Auth.Token(token)
        g = Github(auth=auth)
        user = g.get_user()
        repos = list(user.get_repos())
        return (g, user, repos, token)

    def _on_connect_finished(self, result):
        self.github, self.current_user, self.repos, self.token = result
        self.connect_btn.setEnabled(True)
        self.new_btn.setEnabled(True)
        self.refresh_btn.setEnabled(True)
        self.browse_btn.setEnabled(True)
        self.clone_btn.setEnabled(True)
        self.init_btn.setEnabled(True)
        self.status_bar.showMessage(tr("status_connected_as", username=self.current_user.login))
        self._populate_repo_list()
        saved_username = self.user_edit.text().strip()
        save_config(saved_username, self.token)
        self._saved_username = saved_username
        self._saved_token = self.token

    def _on_connect_error(self, error_msg):
        self.connect_btn.setEnabled(True)
        self.status_bar.showMessage(tr("status_connect_failed"))
        QMessageBox.critical(self, tr("msg_connect_error_title"), tr("msg_connect_error_text", error=error_msg))

    # ------------------------------------------------------------------
    # Repository-Liste
    # ------------------------------------------------------------------
    def _populate_repo_list(self):
        self.repo_list.clear()
        for repo in self.repos:
            item = QListWidgetItem(repo.name)
            item.setData(Qt.ItemDataRole.UserRole, repo)
            self.repo_list.addItem(item)
        self._restore_last_repo()

    def _restore_last_repo(self):
        """Wählt das zuletzt benutzte Repository wieder aus (falls die
        Einstellung 'Letztes Repository merken' aktiv ist)."""
        settings = load_settings()
        # Ein festgelegtes Standard-Repository hat Vorrang vor dem zuletzt
        # benutzten.
        last = settings.get("default_repo")
        if not last and self.action_remember_repo.isChecked():
            last = settings.get("last_repo")
        if not last:
            return
        for i in range(self.repo_list.count()):
            item = self.repo_list.item(i)
            if item.data(Qt.ItemDataRole.UserRole).full_name == last:
                self.repo_list.setCurrentItem(item)
                self.repo_list.scrollToItem(item)
                break

    def on_set_default_repo(self):
        if not self.repos:
            QMessageBox.information(
                self, tr("dlg_default_repo_title"), tr("msg_default_repo_need_login")
            )
            return
        none_label = tr("dlg_default_repo_none")
        names = [none_label] + sorted(r.full_name for r in self.repos)
        settings = load_settings()
        current = settings.get("default_repo")
        start = names.index(current) if current in names else 0
        choice, ok = QInputDialog.getItem(
            self, tr("dlg_default_repo_title"), tr("dlg_default_repo_label"),
            names, start, False
        )
        if not ok:
            return
        if choice == none_label:
            settings.pop("default_repo", None)
            save_settings(settings)
            self.status_bar.showMessage(tr("status_default_repo_cleared"))
        else:
            settings["default_repo"] = choice
            save_settings(settings)
            self.status_bar.showMessage(tr("status_default_repo_set", repo=choice))
            self._restore_last_repo()

    def on_toggle_remember_repo(self, checked):
        settings = load_settings()
        settings["remember_last_repo"] = bool(checked)
        if not checked:
            settings.pop("last_repo", None)
        elif self.selected_repo is not None:
            settings["last_repo"] = self.selected_repo.full_name
        save_settings(settings)

    def on_repo_selected(self):
        selected_items = self.repo_list.selectedItems()
        if selected_items:
            self.selected_repo = selected_items[0].data(Qt.ItemDataRole.UserRole)
            if self.action_remember_repo.isChecked():
                settings = load_settings()
                if settings.get("last_repo") != self.selected_repo.full_name:
                    settings["last_repo"] = self.selected_repo.full_name
                    save_settings(settings)
            self.delete_btn.setEnabled(True)
            self.release_btn.setEnabled(True)
        else:
            self.selected_repo = None
            self.delete_btn.setEnabled(False)
            self.release_btn.setEnabled(False)

    def on_refresh(self):
        if not self.github or not self.current_user:
            return
        self.status_bar.showMessage(tr("status_loading_repos"))
        self.refresh_btn.setEnabled(False)
        self.worker = GithubWorker(self._refresh_repos)
        self._workers.append(self.worker)
        self.worker.finished.connect(self._on_refresh_finished)
        self.worker.error.connect(self._on_refresh_error)
        self.worker.start()

    def _refresh_repos(self):
        return list(self.current_user.get_repos())

    def _on_refresh_finished(self, repos):
        self.repos = repos
        self._populate_repo_list()
        self.refresh_btn.setEnabled(True)
        self.status_bar.showMessage(tr("status_repos_refreshed"))

    def _on_refresh_error(self, error_msg):
        self.refresh_btn.setEnabled(True)
        self.status_bar.showMessage(tr("status_refresh_failed"))
        QMessageBox.critical(self, tr("msg_error_title"), tr("msg_connect_error_text", error=error_msg))

    # ------------------------------------------------------------------
    # Neues Repository / Löschen
    # ------------------------------------------------------------------
    def on_new_repo(self):
        if not self.github:
            return
        dialog = NewRepoDialog(self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            data = dialog.get_repo_data()
            if not data["name"]:
                QMessageBox.warning(self, tr("msg_error_title"), tr("msg_repo_name_empty"))
                return
            # Beschreibung bereinigen
            description = data["description"]
            cleaned_description = re.sub(r'[\x00-\x1F\x7F]', ' ', description)
            cleaned_description = re.sub(r'\s+', ' ', cleaned_description).strip()
            data["description"] = cleaned_description

            self.status_bar.showMessage(tr("status_creating_repo", name=data['name']))
            self.new_btn.setEnabled(False)
            self.worker = GithubWorker(self._create_repo, data)
            self._workers.append(self.worker)
            self.worker.finished.connect(self._on_create_finished)
            self.worker.error.connect(self._on_create_error)
            self.worker.start()

    def _create_repo(self, data):
        return self.current_user.create_repo(
            name=data["name"],
            description=data["description"],
            private=data["private"]
        )

    def _on_create_finished(self, repo):
        self.new_btn.setEnabled(True)
        self.status_bar.showMessage(tr("status_repo_created", name=repo.name))
        self.on_refresh()
        if self._assistant_depth:
            return
        reply = QMessageBox.question(
            self, tr("msg_aur_offer_title"),
            tr("msg_aur_offer_text", name=repo.name),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No
        )
        if reply == QMessageBox.StandardButton.Yes:
            self.on_new_aur_package(prefill_repo=repo)

    def _on_create_error(self, error_msg):
        self.new_btn.setEnabled(True)
        self.status_bar.showMessage(tr("status_create_failed"))
        if _is_name_exists_error(error_msg):
            QMessageBox.warning(self, tr("msg_error_title"), tr("msg_repo_name_exists"))
            return
        QMessageBox.critical(self, tr("msg_error_title"), tr("msg_create_error", error=error_msg))

    def on_delete_repo(self):
        if not self.selected_repo:
            return
        repo_name = self.selected_repo.name
        reply = QMessageBox.question(
            self,
            tr("msg_delete_confirm_title"),
            tr("msg_delete_confirm_text", name=repo_name),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        self.status_bar.showMessage(tr("status_deleting_repo", name=repo_name))
        self.delete_btn.setEnabled(False)
        self.worker = GithubWorker(self._delete_repo, self.selected_repo)
        self._workers.append(self.worker)
        self.worker.finished.connect(self._on_delete_finished)
        self.worker.error.connect(self._on_delete_error)
        self.worker.start()

    def _delete_repo(self, repo):
        repo.delete()

    def _on_delete_finished(self, _):
        self.delete_btn.setEnabled(True)
        self.status_bar.showMessage(tr("status_repo_deleted"))
        self.selected_repo = None
        self.on_refresh()

    def _on_delete_error(self, error_msg):
        self.delete_btn.setEnabled(True)
        self.status_bar.showMessage(tr("status_delete_failed"))
        QMessageBox.critical(self, tr("msg_error_title"), tr("msg_delete_error", error=error_msg))

    def _local_repo_matches_selected(self):
        """True, wenn das aktuell lokal geladene Repository (self.repo_obj)
        zum in der Liste ausgewählten GitHub-Repository (self.selected_repo)
        gehört (Vergleich über die Remote-URL). Nur wenn das zutrifft, kann
        vor einem Release sinnvoll geprüft werden, ob committete/gepushte
        Änderungen fehlen."""
        if not self.repo_obj or not self.selected_repo or not self.repo_obj.remotes:
            return False
        try:
            origin_url = self.repo_obj.remotes.origin.url
        except Exception:
            return False
        if "@" in origin_url and "://" in origin_url:
            base = "https://" + origin_url.split("@")[-1]
        else:
            base = origin_url
        base = base.rstrip("/")
        if base.lower().endswith(".git"):
            base = base[:-4]
        return base.lower().endswith(self.selected_repo.full_name.lower())

    def on_create_release(self):
        """Erstellt ein neues GitHub-Release (inkl. Tag) für das aktuell
        ausgewählte Repository. Benötigt kein lokal ausgechecktes Repo -
        die Auswahl in der Repo-Liste genügt.

        Reihenfolge-Sperre: ein Release taggt den aktuellen Stand AUF
        GITHUB. Ist zufällig das passende lokale Repo geladen und dort
        gibt es noch uncommittete Änderungen oder ungepushte Commits,
        würde das Release diese NICHT enthalten. Wird das erkannt (nach
        einem kurzen Status-Check), fragt das Tool vorher nach, statt
        stillschweigend ein Release auf einem veralteten Stand zu bauen."""
        if not self.selected_repo:
            QMessageBox.warning(self, tr("msg_no_github_repo_title"), tr("msg_no_github_repo_text_release"))
            return

        if self._local_repo_matches_selected():
            self.status_bar.showMessage(tr("status_checking_repo_state"))
            self.release_btn.setEnabled(False)
            self.worker = GithubWorker(self._analyze_repo_state)
            self._workers.append(self.worker)
            self.worker.finished.connect(self._on_release_precheck_finished)
            self.worker.error.connect(self._on_release_precheck_error)
            self.worker.start()
        else:
            # Kein passendes lokales Repo geladen - wir können den
            # Commit/Push-Stand nicht prüfen, also direkt zum Dialog.
            self._open_release_dialog()

    def _on_release_precheck_finished(self, result):
        self.release_btn.setEnabled(True)
        self.status_bar.showMessage(tr("status_ready"))
        if self._confirm_release_order(result):
            self._open_release_dialog()

    def _on_release_precheck_error(self, _error_msg):
        # Status konnte nicht ermittelt werden (z.B. kein Netzwerk beim
        # Fetch) - lieber nicht blockieren, aber auch nicht so tun, als
        # wäre geprüft worden.
        self.release_btn.setEnabled(True)
        self.status_bar.showMessage(tr("status_ready"))
        self._open_release_dialog()

    def _confirm_release_order(self, state):
        """Zeigt bei Bedarf die Reihenfolge-Warnung (Commit -> Push ->
        Release) und gibt True zurück, wenn trotzdem fortgefahren werden
        soll (bzw. wenn alles bereits sauber ist)."""
        kind = state.get("state")
        if kind == "merge_pending":
            text_key = "msg_release_order_warning_merge"
        elif kind == "commit_needed":
            text_key = "msg_release_order_warning_commit"
        elif kind in ("push_needed", "diverged"):
            text_key = "msg_release_order_warning_push"
        else:
            # up_to_date, pull_needed, no_remote, no_auth, unknown: kein
            # committeter/gepushter Stand fehlt erkennbar - nichts zu tun.
            return True

        reply = QMessageBox.question(
            self,
            tr("msg_release_order_warning_title"),
            tr(text_key),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No
        )
        return reply == QMessageBox.StandardButton.Yes

    def _open_release_dialog(self, suggested_tag=""):
        # Standard-Branch als Vorschlag für das Ziel des Tags vorbelegen
        try:
            default_branch = self.selected_repo.default_branch
        except Exception:
            default_branch = ""

        dialog = NewReleaseDialog(self, suggested_tag=suggested_tag)
        dialog.target_branch_edit.setText(default_branch or "")
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return

        data = dialog.get_release_data()
        if not data["tag"]:
            QMessageBox.warning(self, tr("msg_error_title"), tr("msg_release_tag_empty"))
            return

        release_title = data["title"] or data["tag"]

        self.status_bar.showMessage(tr("status_creating_release", tag=data["tag"]))
        self.release_btn.setEnabled(False)
        self.worker = GithubWorker(
            self._create_release,
            self.selected_repo,
            data["tag"],
            release_title,
            data["notes"],
            data["prerelease"],
            data["draft"],
            data["target_branch"],
        )
        self._workers.append(self.worker)
        self.worker.finished.connect(self._on_release_finished)
        self.worker.error.connect(self._on_release_error)
        self.worker.start()

    def _create_release(self, repo, tag, title, notes, prerelease, draft, target_branch):
        kwargs = {
            "tag": tag,
            "name": title,
            "message": notes,
            "draft": draft,
            "prerelease": prerelease,
        }
        # target_commitish nur setzen, wenn explizit angegeben - sonst
        # verwendet GitHub automatisch den Standard-Branch des Repos.
        if target_branch:
            kwargs["target_commitish"] = target_branch
        # Gibt es zu dem Tag schon ein Release, nicht erst GitHub mit einem
        # 422 antworten lassen, sondern gleich eine verständliche Meldung.
        try:
            existing = repo.get_release(tag)
        except GithubException as e:
            if getattr(e, "status", None) != 404:
                raise
            existing = None
        if existing is not None:
            raise ReleaseExistsError(tag, existing.html_url)
        try:
            return repo.create_git_release(**kwargs)
        except GithubException as e:
            if getattr(e, "status", None) == 422 and "already_exists" in str(e) and "tag_name" in str(e):
                raise ReleaseExistsError(tag, "") from e
            raise

    def _on_release_finished(self, release):
        self.release_btn.setEnabled(True)
        self.status_bar.showMessage(tr("status_release_created", tag=release.tag_name))
        QMessageBox.information(
            self,
            tr("msg_release_created_title"),
            tr("msg_release_created_text", tag=release.tag_name, url=release.html_url)
        )

    def _on_release_error(self, error_msg):
        self.release_btn.setEnabled(True)
        self.status_bar.showMessage(tr("status_release_failed"))
        if self._assistant_depth:
            # Im Assistenten zeigt dessen Release-Schritt die Meldung selbst
            # (sonst käme sie doppelt).
            return
        exists = parse_release_exists(error_msg)
        if exists:
            tag, url = exists
            reply = QMessageBox.question(
                self, tr("msg_release_exists_title"),
                tr("msg_release_exists_retry", tag=tag, url=url),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes
            )
            if reply == QMessageBox.StandardButton.Yes:
                nxt = bump_semver(tag, "patch") if parse_semver(tag) else ""
                self._open_release_dialog(suggested_tag=version_as_tag(nxt) if nxt else "")
            return
        QMessageBox.critical(self, tr("msg_error_title"), tr("msg_release_error", error=error_msg))

    # ------------------------------------------------------------------
    # Lokales Repository
    # ------------------------------------------------------------------
    def _load_repo(self, folder):
        try:
            repo = Repo(folder)
            branch = repo.active_branch.name
            self.branch_label.setText(tr("branch_label", branch=branch))
            self.local_repo_path = folder
            self.repo_obj = repo
            self.path_edit.setText(folder)
            self.commit_btn.setEnabled(True)
            self.check_status_btn.setEnabled(True)

            if not repo.remotes:
                # Kein Remote vorhanden: Repo trotzdem laden (Commit ist ja
                # unabhängig von GitHub möglich), aber Push/Pull sind erst
                # nach Verknüpfung mit einem GitHub-Repository sinnvoll.
                self.push_btn.setEnabled(False)
                self.pull_btn.setEnabled(False)
                self.link_remote_btn.setEnabled(True)
                self.status_bar.showMessage(tr("status_local_repo_loaded_no_remote", folder=folder))
                QMessageBox.information(
                    self,
                    tr("msg_no_remote_title"),
                    tr("msg_no_remote_text", folder=folder)
                )
            else:
                self.push_btn.setEnabled(True)
                self.pull_btn.setEnabled(True)
                self.link_remote_btn.setEnabled(True)
                self.status_bar.showMessage(tr("status_local_repo_loaded", folder=folder))
            self.on_check_status()
            return True
        except InvalidGitRepositoryError:
            QMessageBox.critical(self, tr("msg_no_git_repo_title"), tr("msg_no_git_repo_text", folder=folder))
        except Exception as e:
            QMessageBox.critical(self, tr("msg_error_title"), tr("msg_load_error", error=e))
        return False

    def on_link_remote(self):
        """Verknüpft das geladene lokale Repository mit dem ausgewählten
        GitHub-Repository, indem der Remote 'origin' gesetzt bzw. überschrieben wird."""
        if not self.repo_obj:
            QMessageBox.warning(self, tr("msg_no_repo_title"), tr("msg_load_local_first"))
            return
        if not self.selected_repo:
            QMessageBox.warning(
                self,
                tr("msg_no_github_repo_title"),
                tr("msg_no_github_repo_text_link")
            )
            return
        if not self.token or not self.current_user:
            QMessageBox.warning(self, tr("msg_error_title"), tr("msg_connect_first"))
            return

        try:
            username = self.current_user.login
            token = self.token
            clone_url = self.selected_repo.clone_url
            auth_url = f"https://{username}:{token}@{clone_url[8:]}"

            if "origin" in [r.name for r in self.repo_obj.remotes]:
                origin = self.repo_obj.remotes.origin
                origin.set_url(auth_url)
            else:
                self.repo_obj.create_remote("origin", auth_url)

            self.push_btn.setEnabled(True)
            self.pull_btn.setEnabled(True)
            self.status_bar.showMessage(
                tr("status_linked_to_repo", full_name=self.selected_repo.full_name)
            )
            QMessageBox.information(
                self,
                tr("msg_linked_title"),
                tr("msg_linked_text", full_name=self.selected_repo.full_name)
            )
            self.on_check_status()
        except Exception as e:
            QMessageBox.critical(self, tr("msg_error_title"), tr("msg_link_error", error=e))

    def on_browse_folder(self):
        start_dir = self.default_folder if self.default_folder else os.path.expanduser("~")
        folder = QFileDialog.getExistingDirectory(
            self,
            tr("dlg_choose_local_repo_folder"),
            start_dir,
            QFileDialog.Option.ShowDirsOnly
        )
        if folder:
            self._load_repo(folder)

    def on_clone_repo(self):
        if not self.selected_repo:
            QMessageBox.warning(self, tr("msg_no_repo_title"), tr("msg_load_local_first"))
            return
        if not self.default_folder:
            QMessageBox.warning(self, tr("msg_no_default_folder_title"), tr("msg_no_default_folder_text"))
            return
        if not self.token or not self.current_user:
            QMessageBox.warning(self, tr("msg_error_title"), tr("msg_connect_first"))
            return

        repo_name = self.selected_repo.name
        target_dir = os.path.join(self.default_folder, repo_name)

        if os.path.exists(target_dir):
            reply = QMessageBox.question(
                self,
                tr("msg_folder_exists_title"),
                tr("msg_folder_exists_text", folder=target_dir),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No
            )
            if reply != QMessageBox.StandardButton.Yes:
                return

        self.status_bar.showMessage(tr("status_cloning", name=repo_name))
        self.clone_btn.setEnabled(False)

        def do_clone():
            username = self.current_user.login
            token = self.token
            url = self.selected_repo.clone_url
            auth_url = f"https://{username}:{token}@{url[8:]}"
            repo = Repo.clone_from(auth_url, target_dir)
            return repo

        self.worker = GithubWorker(do_clone)
        self._workers.append(self.worker)
        self.worker.finished.connect(self._on_clone_finished)
        self.worker.error.connect(self._on_clone_error)
        self.worker.start()

    def _on_clone_finished(self, repo):
        self.clone_btn.setEnabled(True)
        self.status_bar.showMessage(tr("status_cloned", path=repo.working_dir))
        self._load_repo(repo.working_dir)

    def _on_clone_error(self, error_msg):
        self.clone_btn.setEnabled(True)
        self.status_bar.showMessage(tr("status_clone_failed"))
        QMessageBox.critical(self, tr("msg_error_title"), tr("msg_clone_error", error=error_msg))

    def on_init_repo(self):
        if not self.default_folder:
            QMessageBox.warning(self, tr("msg_no_default_folder_title"), tr("msg_no_default_folder_text"))
            return
        if not self.token or not self.current_user:
            QMessageBox.warning(self, tr("msg_error_title"), tr("msg_connect_first"))
            return
        if not self.selected_repo:
            # Das ist die Ursache von "Kein Remote konfiguriert": ein frisch mit
            # 'git init' erstelltes Repository hat noch keinen Remote. Ohne ein
            # ausgewähltes GitHub-Repository wüsste die App nicht, welches
            # Remote sie setzen soll.
            QMessageBox.warning(
                self,
                tr("msg_no_github_repo_title"),
                tr("msg_no_github_repo_text_init")
            )
            return

        # Warnung, falls das GitHub-Repository bereits Inhalte hat: 'git init' +
        # Push würde dann auf unzusammenhängende Historien treffen und scheitern
        # (bzw. einen Force-Push erfordern). In diesem Fall ist 'Repository
        # klonen' der richtige Weg.
        if getattr(self.selected_repo, "size", 0) and self.selected_repo.size > 0:
            reply = QMessageBox.question(
                self,
                tr("msg_repo_not_empty_title"),
                tr("msg_repo_not_empty_text", name=self.selected_repo.name),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No
            )
            if reply != QMessageBox.StandardButton.Yes:
                return

        name, ok = QInputDialog.getText(
            self,
            tr("msg_new_repo_dialog_title"),
            tr("msg_new_repo_dialog_label"),
            text=self.selected_repo.name
        )
        if not ok or not name.strip():
            return
        name = name.strip()
        target_dir = os.path.join(self.default_folder, name)

        if os.path.exists(target_dir):
            QMessageBox.warning(self, tr("msg_exists_title"), tr("msg_exists_text", folder=target_dir))
            return

        try:
            os.makedirs(target_dir)
            repo = Repo.init(target_dir)

            # Remote 'origin' auf das ausgewählte GitHub-Repository setzen –
            # ohne diesen Schritt bleibt das Repo dauerhaft ohne Remote.
            username = self.current_user.login
            token = self.token
            clone_url = self.selected_repo.clone_url
            auth_url = f"https://{username}:{token}@{clone_url[8:]}"
            repo.create_remote("origin", auth_url)

            self.status_bar.showMessage(
                tr("status_init_done", full_name=self.selected_repo.full_name, path=target_dir)
            )
            self._load_repo(target_dir)
        except Exception as e:
            QMessageBox.critical(self, tr("msg_error_title"), tr("msg_init_error", error=e))

    # ------------------------------------------------------------------
    # Merge-Status prüfen und auflösen (vor Push/Pull)
    # ------------------------------------------------------------------
    def _merge_in_progress(self, repo=None):
        """True, wenn im Repo ein Merge begonnen, aber nicht abgeschlossen
        wurde. Git legt dafür die Datei .git/MERGE_HEAD an und entfernt sie
        erst wieder, wenn der Merge-Commit gemacht oder der Merge mit
        'git merge --abort' verworfen wird. Ohne Angabe wird das GitHub-Repo
        geprüft (bisheriges Verhalten); für den AUR-Tab wird self.aur_repo_obj
        übergeben."""
        if repo is None:
            repo = self.repo_obj
        if not repo:
            return False
        return os.path.exists(os.path.join(repo.git_dir, "MERGE_HEAD"))

    def _has_unresolved_conflicts(self, repo=None):
        """True, wenn 'git status --porcelain' noch nicht zusammengeführte
        Pfade zeigt (Statuscodes UU/AA/DD/AU/UA/UD/DU = Konfliktmarker
        wurden noch nicht von Hand aufgelöst)."""
        if repo is None:
            repo = self.repo_obj
        conflict_codes = {"UU", "AA", "DD", "AU", "UA", "UD", "DU"}
        status_output = repo.git.status(porcelain=True)
        return any(line[:2] in conflict_codes for line in status_output.splitlines())

    def _resolve_pending_merge(self, repo=None):
        """Wird vor jedem Push/Pull aufgerufen. Prüft, ob noch ein
        unabgeschlossener Merge offen ist (z.B. weil eine frühere
        Konfliktlösung nicht zu Ende geführt wurde) und lässt den Nutzer
        entscheiden: Merge committen oder verwerfen. Läuft bewusst im
        GUI-Thread (vor dem Start des Workers), da QMessageBox-Dialoge
        keinen Worker-Thread verwenden dürfen. Ohne Angabe wird das
        GitHub-Repo verwendet; für den AUR-Tab wird self.aur_repo_obj
        übergeben.

        Rückgabe: True, wenn fortgefahren werden kann (kein offener Merge,
        oder er wurde soeben aufgelöst). False, wenn der Nutzer abgebrochen
        hat oder die Auflösung fehlschlug."""
        if repo is None:
            repo = self.repo_obj
        if not self._merge_in_progress(repo):
            return True

        if self._has_unresolved_conflicts(repo):
            box = QMessageBox(self)
            box.setIcon(QMessageBox.Icon.Warning)
            box.setWindowTitle(tr("msg_merge_pending_title"))
            box.setText(tr("msg_merge_conflicts_unresolved_text"))
            btn_abort = box.addButton(tr("btn_merge_abort"), QMessageBox.ButtonRole.DestructiveRole)
            box.addButton(tr("btn_cancel"), QMessageBox.ButtonRole.RejectRole)
            box.setDefaultButton(btn_abort)
            box.exec()
            if box.clickedButton() == btn_abort:
                try:
                    repo.git.merge(abort=True)
                    self.status_bar.showMessage(tr("status_merge_aborted"))
                    return True
                except GitCommandError as e:
                    QMessageBox.critical(self, tr("msg_error_title"), tr("msg_merge_abort_error", error=e))
            return False

        # Keine offenen Konflikte mehr - der Merge wurde nur noch nicht
        # committet (z.B. weil das Programm oder das Terminal dazwischen
        # geschlossen wurde).
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle(tr("msg_merge_pending_title"))
        box.setText(tr("msg_merge_pending_text"))
        btn_commit = box.addButton(tr("btn_merge_commit"), QMessageBox.ButtonRole.AcceptRole)
        btn_abort = box.addButton(tr("btn_merge_abort"), QMessageBox.ButtonRole.DestructiveRole)
        box.addButton(tr("btn_cancel"), QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(btn_commit)
        box.exec()
        clicked = box.clickedButton()
        try:
            if clicked == btn_commit:
                repo.git.commit(no_edit=True)
                self.status_bar.showMessage(tr("status_merge_committed"))
                return True
            if clicked == btn_abort:
                repo.git.merge(abort=True)
                self.status_bar.showMessage(tr("status_merge_aborted"))
                return True
        except GitCommandError as e:
            QMessageBox.critical(self, tr("msg_error_title"), tr("msg_merge_resolve_error", error=e))
        return False

    # ------------------------------------------------------------------
    # Status-Analyse und Aktionsempfehlung
    # ------------------------------------------------------------------
    def _analyze_repo_state(self):
        """Ermittelt den aktuellen Zustand des geladenen Repositories und
        leitet daraus eine empfohlene nächste Aktion ab. Läuft im
        Worker-Thread, da das Ermitteln von Ahead/Behind einen 'fetch'
        (Netzwerkzugriff) erfordert.

        Reihenfolge der Prüfung (jede weitere Prüfung ist nur sinnvoll,
        wenn die vorherige unauffällig ist):
        1. Offener, unabgeschlossener Merge?
        2. Uncommittete Änderungen (staged/unstaged/untracked)?
        3. Kein Remote verknüpft?
        4. Nicht angemeldet (kein Token/Benutzer)?
        5. Ahead/Behind-Vergleich mit dem Remote-Branch nach 'fetch'.
        """
        result = {"state": "unknown", "dirty_count": 0, "ahead": 0, "behind": 0}

        if self._merge_in_progress():
            result["state"] = "merge_pending"
            return result

        status_output = self.repo_obj.git.status(porcelain=True)
        dirty_lines = [line for line in status_output.splitlines() if line.strip()]
        result["dirty_count"] = len(dirty_lines)
        if dirty_lines:
            result["state"] = "commit_needed"
            return result

        if not self.repo_obj.remotes:
            result["state"] = "no_remote"
            return result

        if not self.token or not self.current_user:
            result["state"] = "no_auth"
            return result

        local_branch = self.repo_obj.active_branch.name
        remote_branch = local_branch
        if self.selected_repo is not None:
            try:
                default_branch = self.selected_repo.default_branch
                if default_branch:
                    remote_branch = default_branch
            except Exception:
                pass
        result["remote_branch"] = remote_branch

        origin = self.repo_obj.remotes.origin
        self._ensure_auth_url(origin)
        try:
            origin.fetch()
            remote_ref = f"origin/{remote_branch}"
            ahead = list(self.repo_obj.iter_commits(f"{remote_ref}..{local_branch}"))
            behind = list(self.repo_obj.iter_commits(f"{local_branch}..{remote_ref}"))
        except GitCommandError:
            # Remote-Branch existiert vermutlich noch nicht (erster Push steht aus).
            result["state"] = "push_needed"
            result["ahead"] = 0
            return result

        result["ahead"] = len(ahead)
        result["behind"] = len(behind)

        if result["ahead"] and result["behind"]:
            result["state"] = "diverged"
        elif result["ahead"]:
            result["state"] = "push_needed"
        elif result["behind"]:
            result["state"] = "pull_needed"
        else:
            result["state"] = "up_to_date"
        return result

    def on_check_status(self):
        """Startet die Statusanalyse im Hintergrund und aktualisiert danach
        die Empfehlungsanzeige."""
        if not self.repo_obj:
            return
        self.status_bar.showMessage(tr("status_checking_repo_state"))
        self.check_status_btn.setEnabled(False)
        self.suggested_action_btn.setEnabled(False)

        self.worker = GithubWorker(self._analyze_repo_state)
        self._workers.append(self.worker)
        self.worker.finished.connect(self._on_check_status_finished)
        self.worker.error.connect(self._on_check_status_error)
        self.worker.start()

    def _on_check_status_finished(self, result):
        self.check_status_btn.setEnabled(True)
        self._apply_recommendation(result)
        self.status_bar.showMessage(tr("status_check_done"))

    def _on_check_status_error(self, error_msg):
        self.check_status_btn.setEnabled(True)
        self._last_state = None
        self.recommendation_label.setText(tr("recommendation_error"))
        self.suggested_action_btn.setText(tr("btn_suggested_action"))
        self.suggested_action_btn.setEnabled(False)
        self.status_bar.showMessage(tr("status_check_failed"))
        QMessageBox.critical(self, tr("msg_error_title"), tr("msg_check_status_error", error=error_msg))

    def _apply_recommendation(self, result):
        """Aktualisiert Empfehlungstext und Aktionsbutton anhand des von
        _analyze_repo_state() gelieferten Zustands. Wird auch bei
        Sprachwechsel erneut aufgerufen, um die Anzeige neu zu übersetzen."""
        self._last_state = result
        state = result.get("state")

        if state == "merge_pending":
            self.recommendation_label.setText(tr("recommendation_merge_pending"))
            self.suggested_action_btn.setText(tr("action_btn_resolve_merge"))
            self.suggested_action_btn.setEnabled(True)
        elif state == "commit_needed":
            self.recommendation_label.setText(
                tr("recommendation_commit_needed", count=result.get("dirty_count", 0))
            )
            self.suggested_action_btn.setText(tr("action_btn_commit"))
            self.suggested_action_btn.setEnabled(True)
        elif state == "no_remote":
            self.recommendation_label.setText(tr("recommendation_no_remote"))
            self.suggested_action_btn.setText(tr("btn_suggested_action"))
            self.suggested_action_btn.setEnabled(False)
        elif state == "no_auth":
            self.recommendation_label.setText(tr("recommendation_no_auth"))
            self.suggested_action_btn.setText(tr("btn_suggested_action"))
            self.suggested_action_btn.setEnabled(False)
        elif state == "push_needed":
            self.recommendation_label.setText(
                tr("recommendation_push_needed", ahead=result.get("ahead", 0))
            )
            self.suggested_action_btn.setText(tr("action_btn_push"))
            self.suggested_action_btn.setEnabled(True)
        elif state == "pull_needed":
            self.recommendation_label.setText(
                tr("recommendation_pull_needed", behind=result.get("behind", 0))
            )
            self.suggested_action_btn.setText(tr("action_btn_pull"))
            self.suggested_action_btn.setEnabled(True)
        elif state == "diverged":
            self.recommendation_label.setText(
                tr("recommendation_diverged", ahead=result.get("ahead", 0), behind=result.get("behind", 0))
            )
            self.suggested_action_btn.setText(tr("action_btn_pull"))
            self.suggested_action_btn.setEnabled(True)
        elif state == "up_to_date":
            self.recommendation_label.setText(tr("recommendation_up_to_date"))
            self.suggested_action_btn.setText(tr("btn_suggested_action"))
            self.suggested_action_btn.setEnabled(False)
        else:
            self.recommendation_label.setText(tr("recommendation_none"))
            self.suggested_action_btn.setText(tr("btn_suggested_action"))
            self.suggested_action_btn.setEnabled(False)

    def on_suggested_action(self):
        """Führt die aktuell empfohlene Aktion aus. Bei 'Commit empfohlen'
        wird - falls das Textfeld noch leer ist - nur der Fokus dorthin
        gesetzt, damit der Nutzer den Commit-Text eingeben kann; ein
        erneuter Klick (oder Enter im Feld) löst dann den Commit aus."""
        state = self._last_state
        if not state:
            return
        kind = state.get("state")

        if kind == "merge_pending":
            if self._resolve_pending_merge():
                self.on_check_status()
        elif kind == "commit_needed":
            if not self.commit_msg_edit.text().strip():
                self.commit_msg_edit.setFocus()
                self.status_bar.showMessage(tr("status_enter_commit_message"))
                return
            self.on_commit()
        elif kind == "push_needed":
            self.on_push()
        elif kind in ("pull_needed", "diverged"):
            self.on_pull()
        elif kind == "no_remote":
            QMessageBox.information(
                self, tr("msg_no_remote_title"),
                tr("msg_no_remote_text", folder=self.local_repo_path or "")
            )
        elif kind == "no_auth":
            QMessageBox.warning(self, tr("msg_error_title"), tr("msg_connect_first"))
        # "up_to_date": nichts zu tun, Button ist ohnehin deaktiviert

    # ------------------------------------------------------------------
    # Commit / Push / Pull
    # ------------------------------------------------------------------
    def on_commit(self):
        if not self.repo_obj:
            QMessageBox.warning(self, tr("msg_error_title"), tr("msg_no_local_repo"))
            return
        msg = self.commit_msg_edit.text().strip()
        if not msg:
            QMessageBox.warning(self, tr("msg_error_title"), tr("msg_commit_msg_required"))
            return

        self.status_bar.showMessage(tr("status_commit_in_progress"))
        self.commit_btn.setEnabled(False)

        def do_commit():
            self.repo_obj.git.add(A=True)
            # Prüfen, ob nach dem Staging überhaupt etwas zu committen ist.
            # git status --porcelain ist die zuverlässigste Methode: liefert
            # für jede staged Änderung eine Zeile (A, M, D, R …).
            # GitPython-interne Methoden (index.diff, is_dirty) können im
            # Worker-Thread veraltete Objekt-Zustände zurückgeben.
            status_output = self.repo_obj.git.status(porcelain=True)
            staged_lines = [
                line for line in status_output.splitlines()
                if line and line[0] != ' ' and line[0] != '?'
            ]
            if not staged_lines:
                raise RuntimeError(tr("err_no_changes_to_commit"))
            commit = self.repo_obj.index.commit(msg)
            return commit

        self.worker = GithubWorker(do_commit)
        self._workers.append(self.worker)
        self.worker.finished.connect(self._on_commit_finished)
        self.worker.error.connect(self._on_commit_error)
        self.worker.start()

    def _on_commit_finished(self, commit):
        self.commit_btn.setEnabled(True)
        self.status_bar.showMessage(tr("status_commit_success", hash=commit.hexsha[:7]))
        self.commit_msg_edit.clear()
        if self.repo_obj:
            self.branch_label.setText(tr("branch_label", branch=self.repo_obj.active_branch.name))
        self.on_check_status()

    def _on_commit_error(self, error_msg):
        self.commit_btn.setEnabled(True)
        self.status_bar.showMessage(tr("status_commit_failed"))
        if self._assistant_depth:
            # Im Assistenten zeigt der jeweilige Schritt die Meldung selbst
            # (sonst käme sie doppelt, einmal davor und einmal dahinter).
            return
        QMessageBox.critical(self, tr("msg_error_title"), tr("msg_commit_error", error=error_msg))

    def on_push(self):
        if not self.repo_obj:
            QMessageBox.warning(self, tr("msg_error_title"), tr("msg_no_local_repo"))
            return
        if not self.token or not self.current_user:
            QMessageBox.warning(self, tr("msg_error_title"), tr("msg_no_token_user"))
            return

        # Erst einen evtl. noch offenen Merge klären (z.B. aus einem
        # vorherigen, nicht abgeschlossenen Pull) - sonst lehnt Git jeden
        # weiteren Push/Pull mit "MERGE_HEAD exists" ab.
        if not self._resolve_pending_merge():
            self.status_bar.showMessage(tr("status_push_cancelled"))
            return

        local_branch = self.repo_obj.active_branch.name
        target_branch = local_branch  # Standard: gleicher Name auf dem Remote

        # Weicht der lokale Branch vom Standard-Branch auf GitHub ab (z.B.
        # lokal 'master', GitHub 'main'), VORHER fragen statt nur danach zu
        # warnen. So landet der Push dort, wo der Nutzer ihn auf GitHub
        # tatsächlich sehen will.
        default_branch = None
        if self.selected_repo is not None:
            try:
                default_branch = self.selected_repo.default_branch
            except Exception:
                default_branch = None

        if default_branch and local_branch != default_branch:
            box = QMessageBox(self)
            box.setIcon(QMessageBox.Icon.Question)
            box.setWindowTitle(tr("msg_branch_mismatch_title"))
            box.setText(
                tr("msg_branch_mismatch_text", local=local_branch, default=default_branch)
            )
            btn_default = box.addButton(
                tr("btn_push_to_default", branch=default_branch), QMessageBox.ButtonRole.AcceptRole
            )
            btn_same = box.addButton(
                tr("btn_push_to_local", branch=local_branch), QMessageBox.ButtonRole.ActionRole
            )
            box.addButton(tr("btn_cancel"), QMessageBox.ButtonRole.RejectRole)
            box.setDefaultButton(btn_default)
            box.exec()
            clicked = box.clickedButton()
            if clicked == btn_default:
                target_branch = default_branch
            elif clicked == btn_same:
                target_branch = local_branch
            else:
                self.status_bar.showMessage(tr("status_push_cancelled"))
                return

        self.status_bar.showMessage(tr("status_pushing"))
        self.push_btn.setEnabled(False)

        def do_push():
            origin = self.repo_obj.remotes.origin
            # URL auf korrekte authentifizierte Version setzen
            self._ensure_auth_url(origin)
            branch = self.repo_obj.active_branch
            refspec = f"{branch.name}:{target_branch}"

            # Vorab per Fetch den tatsächlichen Git-Status ermitteln, statt
            # das erst über einen abgelehnten Push herauszufinden:
            # - Gibt es lokale Commits, die der Remote-Branch noch nicht hat
            #   (sonst ist gar kein Push nötig)?
            # - Hat der Remote-Branch Commits, die lokal fehlen (dann würde
            #   der Push ohnehin abgelehnt und ein Pull ist zuerst nötig)?
            ahead = behind = None
            try:
                origin.fetch()
                remote_ref = f"origin/{target_branch}"
                ahead = list(self.repo_obj.iter_commits(f"{remote_ref}..{branch.name}"))
                behind = list(self.repo_obj.iter_commits(f"{branch.name}..{remote_ref}"))
            except GitCommandError:
                # Remote-Branch existiert vermutlich noch nicht (erster Push
                # dieses Branches) - normal fortfahren.
                pass

            if ahead is not None and not ahead:
                # Keine lokalen Commits, die übertragen werden müssten.
                return {
                    "local_branch": branch.name,
                    "remote_branch": target_branch,
                    "up_to_date": True,
                }

            if behind:
                # Remote hat Commits, die lokal fehlen - ein Push würde
                # jetzt ohnehin scheitern. Statt es zu versuchen, direkt
                # zurückmelden, dass zuerst gepullt werden muss.
                return {
                    "local_branch": branch.name,
                    "remote_branch": target_branch,
                    "needs_pull": True,
                }

            try:
                push_infos = origin.push(refspec=refspec)
            except GitCommandError as e:
                if "does not exist" in str(e) or "upstream" in str(e):
                    push_infos = origin.push(refspec=refspec, set_upstream=True)
                else:
                    raise

            # WICHTIG: GitPython wirft bei einem von GitHub abgelehnten Push
            # (z.B. non-fast-forward, Schreibschutz, falscher Branch) keine
            # Exception – der Aufruf "gelingt" technisch, ohne dass tatsächlich
            # etwas übertragen wurde. Deshalb müssen die zurückgegebenen
            # PushInfo-Objekte explizit auf Fehler-Flags geprüft werden.
            if not push_infos:
                raise RuntimeError(tr("err_push_no_feedback"))

            error_flags = (
                git.PushInfo.ERROR
                | git.PushInfo.REJECTED
                | git.PushInfo.REMOTE_REJECTED
                | git.PushInfo.REMOTE_FAILURE
            )
            error_summaries = []
            up_to_date = False
            for info in push_infos:
                if info.flags & error_flags:
                    error_summaries.append(info.summary.strip())
                if info.flags & git.PushInfo.UP_TO_DATE:
                    up_to_date = True

            if error_summaries:
                raise RuntimeError(
                    tr("err_push_rejected", summaries="\n".join(error_summaries))
                )

            return {
                "local_branch": branch.name,
                "remote_branch": target_branch,
                "up_to_date": up_to_date,
            }

        self.worker = GithubWorker(do_push)
        self._workers.append(self.worker)
        self.worker.finished.connect(self._on_push_finished)
        self.worker.error.connect(self._on_push_error)
        self.worker.start()

    def _on_push_finished(self, result):
        self.push_btn.setEnabled(True)
        local_branch = result.get("local_branch", "?")
        remote_branch = result.get("remote_branch", local_branch)

        if result.get("needs_pull"):
            self.status_bar.showMessage(tr("status_push_needs_pull"))
            reply = QMessageBox.question(
                self,
                tr("msg_remote_ahead_title"),
                tr("msg_remote_ahead_text", branch=remote_branch),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes
            )
            if reply == QMessageBox.StandardButton.Yes:
                self.on_pull()
            return

        if result.get("up_to_date"):
            self.status_bar.showMessage(
                tr("status_push_up_to_date", branch=remote_branch)
            )
            QMessageBox.information(
                self,
                tr("msg_up_to_date_title"),
                tr("msg_up_to_date_text", branch=remote_branch)
            )
        elif local_branch != remote_branch:
            self.status_bar.showMessage(
                tr("status_push_success_renamed", local=local_branch, remote=remote_branch)
            )
        else:
            self.status_bar.showMessage(tr("status_push_success", branch=remote_branch))
        self.on_check_status()

        # Nach einem tatsächlichen Push (nicht bei "bereits aktuell") anbieten,
        # gleich auch das AUR-Paket zu aktualisieren - aber nur, wenn dafür
        # ein AUR-Ordner konfiguriert ist.
        if (not result.get("up_to_date") and self.aur_repo_obj
                and not self._assistant_depth):
            reply = QMessageBox.question(
                self,
                tr("msg_aur_after_push_title"),
                tr("msg_aur_after_push_text"),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes
            )
            if reply == QMessageBox.StandardButton.Yes:
                self.tabs.setCurrentWidget(self.aur_tab_widget)

    def _on_push_error(self, error_msg):
        self.push_btn.setEnabled(True)
        self.status_bar.showMessage(tr("status_push_failed"))
        if self._assistant_depth:
            # Im Assistenten zeigt der jeweilige Schritt die Meldung selbst
            # (sonst käme sie doppelt, einmal davor und einmal dahinter).
            return
        if "non-fast-forward" in error_msg or "rejected" in error_msg.lower():
            reply = QMessageBox.critical(
                self,
                tr("msg_error_title"),
                tr("msg_push_error_pull_question", error=error_msg),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes
            )
            if reply == QMessageBox.StandardButton.Yes:
                self.on_pull()
        else:
            QMessageBox.critical(self, tr("msg_error_title"), self._push_error_text(error_msg))

    def on_pull(self):
        if not self.repo_obj:
            QMessageBox.warning(self, tr("msg_error_title"), tr("msg_no_local_repo"))
            return
        if not self.token or not self.current_user:
            QMessageBox.warning(self, tr("msg_error_title"), tr("msg_no_token_user"))
            return

        # Erst einen evtl. noch offenen Merge klären (z.B. aus einem
        # vorherigen, nicht abgeschlossenen Pull) - sonst lehnt Git jeden
        # weiteren Pull mit "MERGE_HEAD exists" ab.
        if not self._resolve_pending_merge():
            self.status_bar.showMessage(tr("status_pull_cancelled"))
            return

        self.status_bar.showMessage(tr("status_pulling"))
        self.pull_btn.setEnabled(False)

        def do_pull():
            origin = self.repo_obj.remotes.origin
            self._ensure_auth_url(origin)
            local_branch = self.repo_obj.active_branch.name

            # Remote-Branch ermitteln: bevorzugt den Standard-Branch des
            # ausgewählten GitHub-Repositories (passend zur Push-Logik), da
            # dort die eigentlich relevanten Commits liegen, auch wenn der
            # lokale Branch anders heißt (z.B. 'master' vs. 'main').
            remote_branch = local_branch
            if self.selected_repo is not None:
                try:
                    default_branch = self.selected_repo.default_branch
                    if default_branch:
                        remote_branch = default_branch
                except Exception:
                    pass

            origin.fetch()

            try:
                # Explizit --no-rebase übergeben, damit Git 2.27+ nicht mit
                # "Need to specify how to reconcile divergent branches" abbricht.
                # Merge ist die sichere Standardstrategie für GUI-Nutzer.
                self.repo_obj.git.pull(
                    "origin", remote_branch, no_rebase=True
                )
            except GitCommandError as e:
                msg = str(e)
                if "unrelated histories" in msg.lower() or "refusing to merge" in msg.lower():
                    # Tritt typischerweise auf, wenn ein lokal frisch initialisiertes
                    # Repository mit einem bereits befüllten GitHub-Repository
                    # verknüpft wurde (z.B. README über die Weboberfläche erstellt).
                    try:
                        self.repo_obj.git.pull(
                            "origin", remote_branch,
                            allow_unrelated_histories=True, no_rebase=True
                        )
                    except GitCommandError as e2:
                        if "conflict" in str(e2).lower():
                            raise RuntimeError(tr("err_merge_conflict_unrelated"))
                        raise RuntimeError(tr("err_pull_failed", error=e2))
                elif "conflict" in msg.lower():
                    raise RuntimeError(tr("err_merge_conflict"))
                else:
                    raise

            return remote_branch

        self.worker = GithubWorker(do_pull)
        self._workers.append(self.worker)
        self.worker.finished.connect(self._on_pull_finished)
        self.worker.error.connect(self._on_pull_error)
        self.worker.start()

    def _on_pull_finished(self, remote_branch):
        self.pull_btn.setEnabled(True)
        self.status_bar.showMessage(tr("status_pull_success", branch=remote_branch))
        if self.repo_obj:
            self.branch_label.setText(tr("branch_label", branch=self.repo_obj.active_branch.name))
        self.on_check_status()

    def _on_pull_error(self, error_msg):
        self.pull_btn.setEnabled(True)
        self.status_bar.showMessage(tr("status_pull_failed"))
        QMessageBox.critical(self, tr("msg_error_title"), tr("msg_pull_error", error=error_msg))

    # ------------------------------------------------------------------
    # AUR-Tab: PKGBUILD-Version/Checksums aktualisieren und zum AUR pushen
    # ------------------------------------------------------------------
    def _parse_pkgbuild(self, text):
        """Liest pkgname/pkgver/pkgrel aus einer PKGBUILD-Textdatei aus.
        Deckt den Regelfall skalarer Werte ab; Bash-Arrays (z.B. bei
        Split-Packages) werden nicht unterstützt."""
        pkgname_m = PKGNAME_RE.search(text)
        pkgver_m = PKGVER_RE.search(text)
        pkgrel_m = PKGREL_RE.search(text)
        pkgname = pkgname_m.group(1).strip() if pkgname_m else "?"
        pkgver = pkgver_m.group(1).strip() if pkgver_m else "?"
        pkgrel = pkgrel_m.group(1).strip() if pkgrel_m else "?"
        return pkgname, pkgver, pkgrel

    def _bump_pkgbuild(self, text, new_version):
        """Setzt pkgver auf new_version. Ist die Version unverändert (reiner
        Rebuild ohne neue Upstream-Version), wird stattdessen nur pkgrel um
        1 erhöht - das ist auf dem AUR die übliche Konvention. Gibt den
        neuen PKGBUILD-Text sowie den verwendeten pkgrel-Wert zurück."""
        old_pkgver_m = PKGVER_RE.search(text)
        old_pkgver = old_pkgver_m.group(1).strip() if old_pkgver_m else None

        if old_pkgver == new_version:
            old_pkgrel_m = PKGREL_RE.search(text)
            old_rel = old_pkgrel_m.group(1).strip() if old_pkgrel_m else "1"
            try:
                new_rel = str(int(old_rel) + 1)
            except ValueError:
                new_rel = "1"
        else:
            new_rel = "1"

        text = PKGVER_RE.sub(f"pkgver={new_version}", text, count=1)
        text = PKGREL_RE.sub(f"pkgrel={new_rel}", text, count=1)
        return text, new_rel

    def _load_aur_repo(self, folder, show_errors=True):
        """Lädt einen lokal bereits geklonten AUR-Ordner (z.B. von
        ssh://aur@aur.archlinux.org/<paket>.git). show_errors=False
        unterdrückt Fehlerdialoge (z.B. beim stillen Laden aus den
        gespeicherten Einstellungen beim Programmstart)."""
        pkgbuild_path = os.path.join(folder, "PKGBUILD")
        if not os.path.isfile(pkgbuild_path):
            if show_errors:
                QMessageBox.critical(self, tr("msg_error_title"), tr("msg_aur_no_pkgbuild", folder=folder))
            return False

        try:
            repo = Repo(folder)
        except InvalidGitRepositoryError:
            if show_errors:
                QMessageBox.critical(self, tr("msg_no_git_repo_title"), tr("msg_no_git_repo_text", folder=folder))
            return False
        except Exception as e:
            if show_errors:
                QMessageBox.critical(self, tr("msg_error_title"), tr("msg_load_error", error=e))
            return False

        try:
            with open(pkgbuild_path, "r", encoding="utf-8") as f:
                text = f.read()
            pkgname, pkgver, pkgrel = self._parse_pkgbuild(text)
        except Exception as e:
            if show_errors:
                QMessageBox.critical(self, tr("msg_error_title"), tr("msg_load_error", error=e))
            return False

        self.aur_folder = folder
        self.aur_repo_obj = repo
        self.aur_folder_edit.setText(folder)
        self.aur_info_label.setText(tr("aur_info", pkgname=pkgname, version=pkgver, rel=pkgrel))
        self.aur_version_edit.setText(pkgver)
        self.aur_update_btn.setEnabled(True)
        self.aur_commit_push_btn.setEnabled(False)
        self.aur_check_status_btn.setEnabled(True)
        self.aur_version_updated = False
        self._update_aur_step_indicator()
        self.status_bar.showMessage(tr("status_aur_folder_loaded", folder=folder))
        self.on_aur_check_status()
        return True

    def on_new_aur_package(self, prefill_repo=None):
        """Dünner Wrapper um _on_new_aur_package_impl(): fängt jede dort
        unerwartet auftretende Exception ab. Der eigentliche Ablauf läuft
        teils synchron im GUI-Thread (Ordnerauswahl, GitHub-Attributzugriffe),
        also außerhalb des try/except in GithubWorker.run(). PyQt6 fängt
        (anders als PyQt5) eine unbehandelte Exception aus einem Slot nicht
        mehr ab, sondern beendet den ganzen Prozess - dieses try/except
        verhindert genau diesen Absturz und zeigt stattdessen einen
        Fehlerdialog."""
        try:
            self._on_new_aur_package_impl(prefill_repo=prefill_repo)
        except Exception as e:
            self.aur_new_package_btn.setEnabled(True)
            QMessageBox.critical(
                self, tr("msg_error_title"),
                tr("msg_aur_package_create_error", error=f"{e}\n\n{traceback.format_exc()}")
            )

    def _on_new_aur_package_impl(self, prefill_repo=None):
        """Legt ein neues AUR-Paket (PKGBUILD-Grundgerüst) für ein
        GitHub-Repository an: Ordner erstellen, PKGBUILD schreiben,
        lokales Git-Repo initialisieren und den AUR-Remote setzen. Danach
        lädt es die App wie einen normal ausgewählten AUR-Ordner.

        Fragt bei jedem Aufruf sowohl den Speicherort als auch den
        Ordnernamen ab (statt den Basisordner nur beim ersten Mal zu
        erfragen und den Ordnernamen automatisch vom Paketnamen
        abzuleiten)."""
        suggested_pkgname = ""
        suggested_url = ""
        suggested_desc = ""
        if prefill_repo is not None and hasattr(prefill_repo, "name"):
            suggested_pkgname = re.sub(r'[^a-z0-9@._+-]', '-', prefill_repo.name.lower())
            suggested_url = prefill_repo.html_url or ""
            suggested_desc = (prefill_repo.description or "").strip()
        elif self.selected_repo is not None and hasattr(self.selected_repo, "name"):
            suggested_pkgname = re.sub(r'[^a-z0-9@._+-]', '-', self.selected_repo.name.lower())
            suggested_url = self.selected_repo.html_url or ""
            suggested_desc = (self.selected_repo.description or "").strip()

        start_dir = self.get_aur_base_folder()
        if not os.path.isdir(start_dir):
            start_dir = os.path.expanduser("~")
        location = QFileDialog.getExistingDirectory(
            self, tr("dlg_choose_aur_location"),
            start_dir, QFileDialog.Option.ShowDirsOnly
        )
        if not location:
            return

        folder_name, ok = QInputDialog.getText(
            self, tr("dlg_aur_folder_name_title"), tr("dlg_aur_folder_name_label"),
            text=suggested_pkgname
        )
        if not ok:
            return
        folder_name = folder_name.strip()
        if not folder_name or os.sep in folder_name or folder_name in (".", ".."):
            QMessageBox.warning(self, tr("msg_error_title"), tr("msg_aur_foldername_invalid"))
            return

        folder = resolve_target_folder(location, folder_name)
        if not folder_is_free(folder):
            QMessageBox.warning(self, tr("msg_error_title"), tr("msg_aur_folder_exists", folder=folder))
            return

        # Speicherort merken, damit der Dateidialog beim naechsten Mal dort
        # startet - abgefragt wird er trotzdem jedes Mal aufs Neue.
        location = os.path.dirname(folder)
        self.aur_default_folder = location
        settings = load_settings()
        settings['aur_default_folder'] = location
        save_settings(settings)

        if not suggested_pkgname:
            suggested_pkgname = re.sub(r'[^a-z0-9@._+-]', '-', folder_name.lower())

        dialog = NewAurPackageDialog(
            self, suggested_pkgname=suggested_pkgname,
            suggested_url=suggested_url, suggested_desc=suggested_desc
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return

        data = dialog.get_package_data()
        if not data["pkgname"] or not AUR_PKGNAME_RE.match(data["pkgname"]):
            QMessageBox.warning(self, tr("msg_error_title"), tr("msg_aur_pkgname_invalid"))
            return
        if not data["pkgver"] or re.search(r'\s', data["pkgver"]):
            QMessageBox.warning(self, tr("msg_error_title"), tr("msg_aur_version_invalid"))
            return
        if not data["url"]:
            QMessageBox.warning(self, tr("msg_error_title"), tr("msg_aur_url_required"))
            return

        data["folder"] = folder
        try:
            # self.current_user.name loest bei PyGithub bei Bedarf einen
            # synchronen API-Aufruf aus (lazy loading). Das laeuft hier
            # noch im GUI-Thread, also ausserhalb des try/except in
            # GithubWorker.run() - ein Netzwerkfehler/Timeout in genau
            # diesem Moment wuerde sonst als unbehandelte Exception aus
            # diesem Slot fliegen. Anders als PyQt5 faengt PyQt6 das nicht
            # ab und beendet stattdessen den ganzen Prozess (Absturz statt
            # Fehlerdialog). Maintainer-Zeile bleibt im Fehlerfall leer,
            # das Anlegen des Pakets soll daran nicht scheitern.
            data["maintainer"] = f"{self.current_user.name or self.current_user.login} <>" if self.current_user else ""
        except Exception:
            data["maintainer"] = ""

        self.status_bar.showMessage(tr("status_aur_creating_package", pkgname=data["pkgname"]))
        self.aur_new_package_btn.setEnabled(False)
        self.aur_worker = GithubWorker(self._create_new_aur_package, data)
        self._workers.append(self.aur_worker)
        self.aur_worker.finished.connect(self._on_new_aur_package_finished)
        self.aur_worker.error.connect(self._on_new_aur_package_error)
        self.aur_worker.start()

    def _create_new_aur_package(self, data):
        repo, cloned, clone_error = prepare_aur_repo(data["folder"], data["pkgname"])
        pkgbuild_path = os.path.join(data["folder"], "PKGBUILD")
        if not os.path.isfile(pkgbuild_path):
            with open(pkgbuild_path, "w", encoding="utf-8") as f:
                f.write(build_pkgbuild_template(data))
        data["cloned"] = cloned
        data["clone_error"] = clone_error
        return data

    def _on_new_aur_package_finished(self, data):
        self.aur_new_package_btn.setEnabled(True)
        self.status_bar.showMessage(tr("status_aur_package_created", pkgname=data["pkgname"]))
        self.tabs.setCurrentWidget(self.aur_tab_widget)
        self._load_aur_repo(data["folder"])
        QMessageBox.information(
            self, tr("msg_aur_package_created_title"),
            tr("msg_aur_package_created_text", pkgname=data["pkgname"], version=data["pkgver"])
        )

    def _on_new_aur_package_error(self, error_msg):
        self.aur_new_package_btn.setEnabled(True)
        self.status_bar.showMessage(tr("status_aur_creating_package_failed"))
        QMessageBox.critical(self, tr("msg_error_title"), tr("msg_aur_package_create_error", error=error_msg))

    def on_aur_browse_folder(self):
        start_dir = self._aur_dialog_start_dir()
        folder = QFileDialog.getExistingDirectory(
            self,
            tr("dlg_choose_aur_folder"),
            start_dir,
            QFileDialog.Option.ShowDirsOnly
        )
        if not folder:
            return
        if self._load_aur_repo(folder):
            self.aur_default_folder = folder
            settings = load_settings()
            settings['aur_default_folder'] = folder
            save_settings(settings)

    def on_aur_update_version(self):
        """Setzt die neue Version in der PKGBUILD, aktualisiert per
        'updpkgsums' die Prüfsummen (lädt dafür die Quellen herunter) und
        erzeugt die .SRCINFO neu (per 'makepkg --printsrcinfo'). Läuft im
        Hintergrund, da sowohl der Download als auch makepkg blockieren."""
        if not self.aur_repo_obj:
            QMessageBox.warning(self, tr("msg_error_title"), tr("msg_aur_no_folder"))
            return
        new_version = self.aur_version_edit.text().strip()
        if not new_version:
            QMessageBox.warning(self, tr("msg_error_title"), tr("msg_aur_version_required"))
            return
        if re.search(r'\s', new_version):
            QMessageBox.warning(self, tr("msg_error_title"), tr("msg_aur_version_invalid"))
            return

        self.status_bar.showMessage(tr("status_aur_updating"))
        self.aur_update_btn.setEnabled(False)
        self.aur_commit_push_btn.setEnabled(False)

        folder = self.aur_folder

        def do_update():
            pkgbuild_path = os.path.join(folder, "PKGBUILD")
            with open(pkgbuild_path, "r", encoding="utf-8") as f:
                text = f.read()
            pkgname, old_version, _ = self._parse_pkgbuild(text)
            new_text, new_rel = self._bump_pkgbuild(text, new_version)
            # Vorab prüfen, bevor die PKGBUILD verändert wird: Einträge in
            # 'source=' ohne URL (und ohne lokale Datei) kann updpkgsums nicht laden.
            bad = _find_local_only_sources(new_text, folder, pkgname, new_version)
            if bad:
                raise RuntimeError(tr("err_aur_source_no_url", entry=", ".join(bad)))
            with open(pkgbuild_path, "w", encoding="utf-8") as f:
                f.write(new_text)

            # Prüfsummen neu ermitteln: lädt die in 'source=' referenzierten
            # Dateien herunter und schreibt sha256sums/b2sums direkt in die
            # PKGBUILD - Standardwerkzeug aus 'pacman-contrib'.
            try:
                subprocess.run(
                    ["updpkgsums"], cwd=folder, check=True,
                    capture_output=True, text=True
                )
            except FileNotFoundError:
                raise RuntimeError(tr("err_aur_updpkgsums_missing"))
            except subprocess.CalledProcessError as e:
                raise RuntimeError(
                    tr("err_aur_updpkgsums_failed", error=(e.stderr or e.stdout or str(e)).strip())
                )

            # .SRCINFO aus der aktualisierten PKGBUILD neu generieren
            try:
                result = subprocess.run(
                    ["makepkg", "--printsrcinfo"], cwd=folder, check=True,
                    capture_output=True, text=True
                )
            except FileNotFoundError:
                raise RuntimeError(tr("err_aur_makepkg_missing"))
            except subprocess.CalledProcessError as e:
                raise RuntimeError(
                    tr("err_aur_makepkg_failed", error=(e.stderr or e.stdout or str(e)).strip())
                )

            with open(os.path.join(folder, ".SRCINFO"), "w", encoding="utf-8") as f:
                f.write(result.stdout)

            return {
                "pkgname": pkgname,
                "old_version": old_version,
                "new_version": new_version,
                "pkgrel": new_rel,
            }

        self.aur_worker = GithubWorker(do_update)
        self._workers.append(self.aur_worker)
        self.aur_worker.finished.connect(self._on_aur_update_finished)
        self.aur_worker.error.connect(self._on_aur_update_error)
        self.aur_worker.start()

    def _on_aur_update_finished(self, result):
        self.aur_update_btn.setEnabled(True)
        new_version = result["new_version"]
        self.aur_info_label.setText(
            tr("aur_info", pkgname=result["pkgname"], version=new_version, rel=result["pkgrel"])
        )
        self.aur_commit_msg_edit.setText(tr("aur_commit_msg_default", version=new_version))
        self.aur_commit_push_btn.setEnabled(True)
        self.aur_version_updated = True
        self._update_aur_step_indicator()
        self.status_bar.showMessage(tr("status_aur_update_done", version=new_version))
        self.on_aur_check_status()

    def _on_aur_update_error(self, error_msg):
        self.aur_update_btn.setEnabled(True)
        self.status_bar.showMessage(tr("status_aur_update_failed"))
        if self._assistant_depth:
            # Im Assistenten zeigt der jeweilige Schritt die Meldung selbst
            # (sonst käme sie doppelt, einmal davor und einmal dahinter).
            return
        QMessageBox.critical(self, tr("msg_error_title"), tr("msg_aur_update_error", error=error_msg))

    def _aur_resolve_name_mismatch(self):
        """Passt der Paketname in der PKGBUILD nicht zum AUR-Repository
        (origin), bietet das Programm die beiden Lösungen direkt an, statt
        den Push vom AUR-Hook ablehnen zu lassen. Gibt True zurück, wenn
        weitergemacht werden kann."""
        repo = self.aur_repo_obj
        if repo is None or not repo.remotes:
            return True
        folder = repo.working_tree_dir
        pkgbuild = os.path.join(folder, "PKGBUILD")
        if not os.path.isfile(pkgbuild):
            return True
        with open(pkgbuild, encoding="utf-8", errors="replace") as f:
            text = f.read()
        m = (re.search(r"^pkgbase=['\"]?([^\s'\")]+)", text, re.M)
             or re.search(r"^pkgname=['\"]?([^\s'\"(]+)", text, re.M))
        if not m:
            return True
        pb_name = m.group(1)
        if "$" in pb_name:
            return True   # Name aus Variablen zusammengesetzt: nicht prüfbar
        url = next(iter(repo.remotes.origin.urls), "")
        remote_name = os.path.basename(url.rstrip("/"))
        if remote_name.endswith(".git"):
            remote_name = remote_name[:-4]
        if not remote_name or pb_name == remote_name:
            return True

        box = QMessageBox(QApplication.activeWindow() or self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle(tr("msg_aur_name_mismatch_title"))
        box.setText(tr("msg_aur_name_mismatch_text", pkgbase=pb_name, repo=remote_name))
        btn_origin = box.addButton(tr("btn_aur_fix_origin", pkgbase=pb_name),
                                   QMessageBox.ButtonRole.AcceptRole)
        btn_pkgname = box.addButton(tr("btn_aur_fix_pkgname", repo=remote_name),
                                    QMessageBox.ButtonRole.AcceptRole)
        box.addButton(QMessageBox.StandardButton.Cancel)
        box.exec()
        clicked = box.clickedButton()
        try:
            if clicked is btn_origin:
                repo.remotes.origin.set_url(f"ssh://aur@aur.archlinux.org/{pb_name}.git")
                return True
            if clicked is btn_pkgname:
                new = re.sub(r"^(pkgname=)(['\"]?)[^\s'\")]+(['\"]?)",
                             lambda mm: f"{mm.group(1)}{mm.group(2)}{remote_name}{mm.group(3)}",
                             text, count=1, flags=re.M)
                if re.search(r"^pkgbase=", new, re.M):
                    new = re.sub(r"^(pkgbase=)(['\"]?)[^\s'\")]+(['\"]?)",
                                 lambda mm: f"{mm.group(1)}{mm.group(2)}{remote_name}{mm.group(3)}",
                                 new, count=1, flags=re.M)
                with open(pkgbuild, "w", encoding="utf-8") as f:
                    f.write(new)
                return True
        except Exception as e:
            QMessageBox.critical(self, tr("msg_error_title"), str(e))
        return False

    def on_aur_commit_push(self):
        if not self.aur_repo_obj:
            QMessageBox.warning(self, tr("msg_error_title"), tr("msg_aur_no_folder"))
            return
        msg = self.aur_commit_msg_edit.text().strip()
        if not msg:
            QMessageBox.warning(self, tr("msg_error_title"), tr("msg_commit_msg_required"))
            return
        if not self._guard_aur_push_order():
            return
        if not self._aur_resolve_name_mismatch():
            return

        self.status_bar.showMessage(tr("status_aur_pushing"))
        self.aur_commit_push_btn.setEnabled(False)
        self.aur_check_status_btn.setEnabled(False)
        self.aur_suggested_action_btn.setEnabled(False)

        repo = self.aur_repo_obj

        def do_commit_push():
            # Bewusst nur diese beiden Dateien staged, statt 'add(A=True)':
            # ein AUR-Arbeitsordner enthält nach 'makepkg' häufig zusätzlich
            # Build-Artefakte (pkg/, src/, *.pkg.tar.zst), die keinesfalls
            # ins AUR-Git-Repo gehören.
            # .SRCINFO aus der aktuellen PKGBUILD neu erzeugen: der AUR-Hook
            # lehnt den Push ab, wenn sie fehlt oder nicht zur PKGBUILD passt.
            srcinfo_error = aur_regen_srcinfo(repo.working_tree_dir)
            aur_check_pkgbase(repo, srcinfo_error)
            repo.git.add(["PKGBUILD", ".SRCINFO"])
            status_output = repo.git.status(porcelain=True)
            staged_lines = [
                line for line in status_output.splitlines()
                if line and line[0] != ' ' and line[0] != '?'
            ]
            if staged_lines:
                repo.index.commit(msg)
            elif not aur_has_unpushed_commits(repo):
                raise RuntimeError(tr("err_no_changes_to_commit"))
            # Sonst gibt es nichts Neues zu committen, aber lokale Commits sind
            # noch nicht im AUR (z.B. ein früherer Push wurde abgelehnt):
            # dann wird nur noch gepusht.

            if not repo.remotes:
                raise RuntimeError(tr("err_aur_no_remote"))

            origin = repo.remotes.origin
            aur_push(repo, origin)
            return True

        self.aur_worker = GithubWorker(do_commit_push)
        self._workers.append(self.aur_worker)
        self.aur_worker.finished.connect(self._on_aur_push_finished)
        self.aur_worker.error.connect(self._on_aur_push_error)
        self.aur_worker.start()

    def _on_aur_push_finished(self, _result):
        self.aur_commit_push_btn.setEnabled(True)
        self.aur_commit_msg_edit.clear()
        # Durchlauf abgeschlossen - für den nächsten Release wieder eine
        # frische Versionsaktualisierung verlangen (siehe _guard_aur_push_order()).
        self.aur_version_updated = False
        self._update_aur_step_indicator()
        self.status_bar.showMessage(tr("status_aur_push_success"))
        QMessageBox.information(self, tr("msg_aur_push_success_title"), tr("msg_aur_push_success_text"))
        self.on_aur_check_status()

    def _on_aur_push_error(self, error_msg):
        self.aur_commit_push_btn.setEnabled(True)
        self.status_bar.showMessage(tr("status_aur_push_failed"))
        if not self._assistant_depth:
            QMessageBox.critical(self, tr("msg_error_title"), tr("msg_aur_push_error", error=error_msg))
        self.on_aur_check_status()

    # ------------------------------------------------------------------
    # AUR-Tab: Status-Analyse und Aktionsempfehlung (analog zum GitHub-Tab)
    # ------------------------------------------------------------------
    def _is_aur_build_artifact(self, path):
        """True, wenn 'path' (aus 'git status --porcelain', unversioniert)
        typischerweise von makepkg/updpkgsums erzeugt wird und NICHT ins
        AUR-Git-Repo gehört (Quell-Tarball, Build-/Paketverzeichnis, etc.)."""
        name = path.rstrip('/')
        base = os.path.basename(name)
        if base in AUR_BUILD_ARTIFACT_DIRS:
            return True
        return any(fnmatch.fnmatch(base, pattern) for pattern in AUR_BUILD_ARTIFACT_PATTERNS)

    def _analyze_aur_state(self):
        """Ermittelt den Zustand des geladenen AUR-Repositories - analog zu
        _analyze_repo_state() für den GitHub-Tab, aber ohne PyGithub-Bezug
        (kein Personal-Access-Token nötig, da AUR-Zugriff über SSH läuft).

        Wichtiger Unterschied zum GitHub-Tab: 'git status' im AUR-Ordner
        zeigt nach 'updpkgsums'/makepkg häufig unversionierte Build-
        Artefakte (heruntergeladene Quell-Tarballs, pkg/, src/), die
        keinesfalls committet werden sollen. Diese werden hier getrennt von
        echten Änderungen (PKGBUILD/.SRCINFO) und von tatsächlich neuen,
        zu versionierenden Dateien behandelt."""
        result = {
            "state": "unknown", "dirty_count": 0, "ahead": 0, "behind": 0,
            "new_files": [], "artifacts": [],
        }
        repo = self.aur_repo_obj

        if self._merge_in_progress(repo):
            result["state"] = "merge_pending"
            return result

        status_output = repo.git.status(porcelain=True)
        lines = [line for line in status_output.splitlines() if line.strip()]

        tracked_changes = []   # bereits versionierte Dateien: modifiziert/staged/gelöscht/umbenannt
        new_relevant = []      # unversionierte Dateien, die vermutlich versioniert werden sollen
        artifacts = []         # unversionierte Build-Artefakte (Tarballs, pkg/, src/, ...)

        for line in lines:
            code = line[:2]
            path = line[3:].strip().strip('"')
            if code == "??":
                if self._is_aur_build_artifact(path):
                    artifacts.append(path)
                else:
                    new_relevant.append(path)
            else:
                tracked_changes.append(path)

        result["dirty_count"] = len(tracked_changes)
        result["new_files"] = new_relevant
        result["artifacts"] = artifacts

        if tracked_changes:
            result["state"] = "commit_needed"
            return result

        if new_relevant:
            result["state"] = "new_files_to_add"
            return result

        if artifacts:
            result["state"] = "build_artifacts_found"
            return result

        if not repo.remotes:
            result["state"] = "no_remote"
            return result

        local_branch = repo.active_branch.name
        origin = repo.remotes.origin
        try:
            origin.fetch()
            remote_ref = f"origin/{local_branch}"
            ahead = list(repo.iter_commits(f"{remote_ref}..{local_branch}"))
            behind = list(repo.iter_commits(f"{local_branch}..{remote_ref}"))
        except GitCommandError:
            # Remote-Branch existiert vermutlich noch nicht (erster Push steht aus).
            result["state"] = "push_needed"
            return result

        result["ahead"] = len(ahead)
        result["behind"] = len(behind)
        if result["ahead"] and result["behind"]:
            result["state"] = "diverged"
        elif result["ahead"]:
            result["state"] = "push_needed"
        elif result["behind"]:
            result["state"] = "pull_needed"
        else:
            result["state"] = "up_to_date"
        return result

    def on_aur_check_status(self):
        if not self.aur_repo_obj:
            return
        self.status_bar.showMessage(tr("status_aur_checking_repo_state"))
        self.aur_check_status_btn.setEnabled(False)
        self.aur_suggested_action_btn.setEnabled(False)

        self.aur_worker = GithubWorker(self._analyze_aur_state)
        self._workers.append(self.aur_worker)
        self.aur_worker.finished.connect(self._on_aur_check_status_finished)
        self.aur_worker.error.connect(self._on_aur_check_status_error)
        self.aur_worker.start()

    def _on_aur_check_status_finished(self, result):
        self.aur_check_status_btn.setEnabled(True)
        self._apply_aur_recommendation(result)
        self.status_bar.showMessage(tr("status_aur_check_done"))

    def _on_aur_check_status_error(self, error_msg):
        self.aur_check_status_btn.setEnabled(True)
        self._aur_last_state = None
        self.aur_recommendation_label.setText(tr("aur_recommendation_error"))
        self.aur_suggested_action_btn.setText(tr("btn_aur_suggested_action"))
        self.aur_suggested_action_btn.setEnabled(False)
        self.status_bar.showMessage(tr("status_aur_check_failed"))
        QMessageBox.critical(self, tr("msg_error_title"), tr("msg_aur_check_status_error", error=error_msg))

    def _apply_aur_recommendation(self, result):
        self._aur_last_state = result
        state = result.get("state")

        if state == "merge_pending":
            self.aur_recommendation_label.setText(tr("aur_recommendation_merge_pending"))
            self.aur_suggested_action_btn.setText(tr("aur_action_btn_resolve_merge"))
            self.aur_suggested_action_btn.setEnabled(True)
        elif state == "commit_needed":
            self.aur_recommendation_label.setText(
                tr("aur_recommendation_commit_needed", count=result.get("dirty_count", 0))
            )
            self.aur_suggested_action_btn.setText(tr("aur_action_btn_commit"))
            self.aur_suggested_action_btn.setEnabled(True)
        elif state == "new_files_to_add":
            self.aur_recommendation_label.setText(
                tr("aur_recommendation_new_files", count=len(result.get("new_files", [])))
            )
            self.aur_suggested_action_btn.setText(tr("aur_action_btn_add_files"))
            self.aur_suggested_action_btn.setEnabled(True)
        elif state == "build_artifacts_found":
            self.aur_recommendation_label.setText(
                tr("aur_recommendation_artifacts_found", count=len(result.get("artifacts", [])))
            )
            self.aur_suggested_action_btn.setText(tr("aur_action_btn_cleanup"))
            self.aur_suggested_action_btn.setEnabled(True)
        elif state == "no_remote":
            self.aur_recommendation_label.setText(tr("aur_recommendation_no_remote"))
            self.aur_suggested_action_btn.setText(tr("btn_aur_suggested_action"))
            self.aur_suggested_action_btn.setEnabled(False)
        elif state == "push_needed":
            self.aur_recommendation_label.setText(
                tr("aur_recommendation_push_needed", ahead=result.get("ahead", 0))
            )
            self.aur_suggested_action_btn.setText(tr("aur_action_btn_push"))
            self.aur_suggested_action_btn.setEnabled(True)
        elif state == "pull_needed":
            self.aur_recommendation_label.setText(
                tr("aur_recommendation_pull_needed", behind=result.get("behind", 0))
            )
            self.aur_suggested_action_btn.setText(tr("aur_action_btn_pull"))
            self.aur_suggested_action_btn.setEnabled(True)
        elif state == "diverged":
            self.aur_recommendation_label.setText(
                tr("aur_recommendation_diverged", ahead=result.get("ahead", 0), behind=result.get("behind", 0))
            )
            self.aur_suggested_action_btn.setText(tr("aur_action_btn_pull"))
            self.aur_suggested_action_btn.setEnabled(True)
        elif state == "up_to_date":
            self.aur_recommendation_label.setText(tr("aur_recommendation_up_to_date"))
            self.aur_suggested_action_btn.setText(tr("btn_aur_suggested_action"))
            self.aur_suggested_action_btn.setEnabled(False)
        else:
            self.aur_recommendation_label.setText(tr("aur_recommendation_none"))
            self.aur_suggested_action_btn.setText(tr("btn_aur_suggested_action"))
            self.aur_suggested_action_btn.setEnabled(False)

    def _update_aur_step_indicator(self):
        """Aktualisiert den sichtbaren Hinweis, ob 'Version aktualisieren'
        in diesem Durchlauf schon gelaufen ist. Rein informativ - die
        eigentliche Sperre sitzt in _guard_aur_push_order()."""
        if not self.aur_repo_obj:
            self.aur_step_indicator_label.setText("")
            return
        if self.aur_version_updated:
            self.aur_step_indicator_label.setText(tr("aur_step_indicator_done"))
        else:
            self.aur_step_indicator_label.setText(tr("aur_step_indicator_pending"))

    def _guard_aur_push_order(self):
        """Reihenfolge-Sperre für den AUR-Tab: fragt nach, bevor committet
        oder gepusht wird, ohne dass in diesem Durchlauf zuvor 'Version
        aktualisieren' gelaufen ist. Verhindert das versehentliche
        Vertauschen der Reihenfolge (z.B. erst pushen/committen und die
        Versionsnummer erst danach hochzusetzen).

        Gibt True zurück, wenn fortgefahren werden darf (Version wurde
        aktualisiert, oder der Nutzer bestätigt den bewussten Verzicht
        darauf - z.B. für einen reinen PKGBUILD-Fix ohne Versionswechsel).
        """
        if self.aur_version_updated:
            return True
        reply = QMessageBox.question(
            self,
            tr("msg_aur_order_warning_title"),
            tr("msg_aur_order_warning_text"),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No
        )
        return reply == QMessageBox.StandardButton.Yes

    def on_aur_suggested_action(self):
        state = self._aur_last_state
        if not state:
            return
        kind = state.get("state")

        if kind == "merge_pending":
            if self._resolve_pending_merge(self.aur_repo_obj):
                self.on_aur_check_status()
        elif kind == "commit_needed":
            if not self.aur_commit_msg_edit.text().strip():
                self.aur_commit_msg_edit.setFocus()
                self.status_bar.showMessage(tr("status_enter_commit_message"))
                return
            self.on_aur_commit_push()
        elif kind == "new_files_to_add":
            self._aur_add_new_files()
        elif kind == "build_artifacts_found":
            self._aur_cleanup_artifacts()
        elif kind == "push_needed":
            self.on_aur_push_only()
        elif kind in ("pull_needed", "diverged"):
            self.on_aur_pull()
        elif kind == "no_remote":
            QMessageBox.warning(self, tr("msg_error_title"), tr("err_aur_no_remote"))
        # "up_to_date": nichts zu tun, Button ist ohnehin deaktiviert

    def on_aur_push_only(self):
        """Pusht bereits vorhandene lokale Commits, ohne vorher etwas zu
        committen (Empfehlung 'push_needed': es gibt nichts Neues zu
        staged, nur der Push zum AUR steht noch aus)."""
        if not self.aur_repo_obj:
            return
        if not self._guard_aur_push_order():
            return
        if not self._aur_resolve_name_mismatch():
            return
        self.status_bar.showMessage(tr("status_aur_pushing"))
        self.aur_commit_push_btn.setEnabled(False)
        self.aur_check_status_btn.setEnabled(False)
        self.aur_suggested_action_btn.setEnabled(False)

        repo = self.aur_repo_obj

        def do_push():
            if not repo.remotes:
                raise RuntimeError(tr("err_aur_no_remote"))
            aur_check_pkgbase(repo)
            origin = repo.remotes.origin
            aur_push(repo, origin)
            return True

        self.aur_worker = GithubWorker(do_push)
        self._workers.append(self.aur_worker)
        self.aur_worker.finished.connect(self._on_aur_push_finished)
        self.aur_worker.error.connect(self._on_aur_push_error)
        self.aur_worker.start()

    def on_aur_pull(self):
        """Holt Änderungen vom AUR-Remote (z.B. Edits eines Co-Maintainers).
        Prüft vorher auf einen offenen Merge, wie beim GitHub-Pull."""
        if not self.aur_repo_obj:
            return
        if not self._resolve_pending_merge(self.aur_repo_obj):
            return

        self.status_bar.showMessage(tr("status_aur_pulling"))
        self.aur_check_status_btn.setEnabled(False)
        self.aur_suggested_action_btn.setEnabled(False)

        repo = self.aur_repo_obj

        def do_pull():
            origin = repo.remotes.origin
            origin.pull()
            return True

        self.aur_worker = GithubWorker(do_pull)
        self._workers.append(self.aur_worker)
        self.aur_worker.finished.connect(self._on_aur_pull_finished)
        self.aur_worker.error.connect(self._on_aur_pull_error)
        self.aur_worker.start()

    def _on_aur_pull_finished(self, _result):
        self.status_bar.showMessage(tr("status_aur_pull_success"))
        # PKGBUILD könnte sich durch den Pull geändert haben (z.B. neue
        # Version durch einen Co-Maintainer) - Anzeige neu laden.
        self._load_aur_repo(self.aur_folder, show_errors=False)

    def _on_aur_pull_error(self, error_msg):
        self.status_bar.showMessage(tr("status_aur_pull_failed"))
        QMessageBox.critical(self, tr("msg_error_title"), tr("msg_aur_pull_error", error=error_msg))
        self.on_aur_check_status()

    def _aur_add_new_files(self):
        """Versioniert neu gefundene, relevante Dateien (z.B. eine neue
        .install-Datei oder ein Patch), die noch nicht Teil des Git-Repos
        sind. Build-Artefakte werden hier nie einbezogen - die Erkennung
        erfolgt bereits in _analyze_aur_state(). Nach dem 'git add' zeigt
        die nächste Statusprüfung automatisch 'Commit empfohlen'."""
        state = self._aur_last_state
        if not state:
            return
        new_files = state.get("new_files", [])
        if not new_files:
            return

        file_list = "\n".join(f"• {f}" for f in new_files)
        reply = QMessageBox.question(
            self,
            tr("msg_aur_add_files_title"),
            tr("msg_aur_add_files_text", files=file_list),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        try:
            self.aur_repo_obj.git.add(new_files)
        except GitCommandError as e:
            QMessageBox.critical(self, tr("msg_error_title"), tr("msg_aur_add_files_error", error=e))
            return

        self.status_bar.showMessage(tr("status_aur_files_added"))
        self.on_aur_check_status()

    def _aur_cleanup_artifacts(self):
        """Löscht unversionierte Build-Artefakte (z.B. das von updpkgsums
        heruntergeladene Quell-Tarball, pkg/- oder src/-Ordner) aus dem
        AUR-Ordner. Diese Dateien gehören nicht ins Git-Repo und würden
        sonst dauerhaft als 'Commit empfohlen' angezeigt."""
        state = self._aur_last_state
        if not state:
            return
        artifacts = state.get("artifacts", [])
        if not artifacts:
            return

        file_list = "\n".join(f"• {f}" for f in artifacts)
        reply = QMessageBox.question(
            self,
            tr("msg_aur_cleanup_title"),
            tr("msg_aur_cleanup_text", files=file_list),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        errors = []
        for rel_path in artifacts:
            full_path = os.path.join(self.aur_folder, rel_path.rstrip('/'))
            try:
                if os.path.islink(full_path) or os.path.isfile(full_path):
                    os.remove(full_path)
                elif os.path.isdir(full_path):
                    shutil.rmtree(full_path)
            except OSError as e:
                errors.append(f"{rel_path}: {e}")

        if errors:
            QMessageBox.warning(
                self, tr("msg_error_title"),
                tr("msg_aur_cleanup_partial_error", errors="\n".join(errors))
            )
        else:
            self.status_bar.showMessage(tr("status_aur_cleanup_done"))
        self.on_aur_check_status()


# ----------------------------------------------------------------------
# 5. Start
# ----------------------------------------------------------------------
def _qt_message_filter(msg_type, context, message):
    """Unterdrückt die harmlose Wayland-Warnung zum Maus-Grab (kommt von
    Popups/Menüs); alle anderen Qt-Meldungen bleiben sichtbar."""
    if "grabbing the mouse only for popup windows" in message:
        return
    sys.stderr.write(message + "\n")


if __name__ == "__main__":
    qInstallMessageHandler(_qt_message_filter)
    app = QApplication(sys.argv)
    app.setApplicationName("github-manager")
    app.setDesktopFileName("github-manager")
    _icon_fallback = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                  "github-manager.svg")
    app.setWindowIcon(QIcon.fromTheme("github-manager", QIcon(_icon_fallback)))
    window = MainWindow()
    window.show()
    sys.exit(app.exec())
