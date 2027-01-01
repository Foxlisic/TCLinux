# RPM для Fedora (и родственных: RHEL/Alma/Rocky с EPEL). Собирается скриптом build-rpm.sh,
# который подставляет версию из version.py и готовит архив исходников.
%global appdir %{_datadir}/tclinux
%{!?python3:%global python3 /usr/bin/python3}

Name:           tclinux
Version:        %{tcl_version}
Release:        1%{?dist}
Summary:        Two-panel file manager in the spirit of Total Commander
Summary(ru):    Двухпанельный файловый менеджер в духе Total Commander
License:        Proprietary
URL:            https://example.invalid/tclinux
Source0:        %{name}-%{version}.tar.gz
BuildArch:      noarch

BuildRequires:  python3
Requires:       python3 >= 3.10
Requires:       python3-pyside6
# Необязательное: без них нет соответствующей функции, программа работает
Recommends:     python3dist(pygments)
Recommends:     python3dist(paramiko)
Recommends:     python3dist(keyring)
Suggests:       python3dist(pymysql)
Suggests:       python3dist(psycopg)
Suggests:       pandoc
Suggests:       texlive-xetex
Suggests:       weasyprint
Suggests:       python3dist(markdown)
Recommends:     glib2
# картинки в F3: WebP, TIFF, TGA… и SVG (PNG, JPEG, GIF — Qt умеет сам)
Recommends:     qt6-qtimageformats
Recommends:     qt6-qtsvg
# музыка в F3
Recommends:     qt6-qtmultimedia
# «Структура» в F3: точный разбор кода; нет — разбор по токенам Pygments (установку не блокирует)
Recommends:     ctags

%description
TCLinux: two-panel file manager (PySide6/Qt6). Local files and SFTP in the same
panels, tabs and bookmarks, viewer with markdown and syntax highlighting,
read-only-by-default MySQL/PostgreSQL browsing with a DDL change journal.

%description -l ru
Двухпанельный файловый менеджер (PySide6/Qt6): локальные файлы и SFTP в одних панелях,
вкладки и закладки, просмотр с markdown и подсветкой кода, базы MySQL/PostgreSQL
(по умолчанию только чтение) с журналом изменений структуры.

%prep
%autosetup -n %{name}-%{version}

%build
# сборки нет — чистый Python

%install
install -d %{buildroot}%{appdir}
install -m 0644 *.py tclinux.svg README.md CHANGELOG.md PLUGIN.md requirements.txt %{buildroot}%{appdir}/
cp -r plugins %{buildroot}%{appdir}/          # встроенные плагины
find %{buildroot}%{appdir}/plugins -type d -exec chmod 0755 {} + -o -type f -exec chmod 0644 {} +
# tclinux.py — модуль, запускается через /usr/bin/tclinux; без +x rpm не трогает его shebang
# байткод под python3 сборочной системы (на Fedora — тот же, что у пользователя)
%{python3} -m compileall -q -d %{appdir} %{buildroot}%{appdir}

install -d %{buildroot}%{_bindir}
cat > %{buildroot}%{_bindir}/tclinux <<'SH'
#!/bin/sh
exec /usr/bin/python3 /usr/share/tclinux/tclinux.py "$@"
SH
chmod 0755 %{buildroot}%{_bindir}/tclinux

install -Dm 0644 tclinux.svg %{buildroot}%{_datadir}/icons/hicolor/scalable/apps/tclinux.svg
install -Dm 0644 /dev/stdin %{buildroot}%{_datadir}/applications/tclinux.desktop <<'DESK'
[Desktop Entry]
Type=Application
Name=TCLinux
GenericName=File Manager
GenericName[ru]=Файловый менеджер
Comment=Two-panel file manager in the spirit of Total Commander
Comment[ru]=Двухпанельный файловый менеджер в духе Total Commander
Exec=tclinux %f
Icon=tclinux
Terminal=false
Categories=System;FileTools;FileManager;
MimeType=inode/directory;
Keywords=files;commander;tc;
DESK

%check
%{python3} -c "import ast,sys,glob; [ast.parse(open(f,encoding='utf-8').read(), f) for f in glob.glob('*.py')]"
for t in tests/test_*.py; do
    case "$t" in */test_struct_log.py) continue ;; esac   # нужен PySide6 и экран
    # вывод теста (нарочно сломанные плагины, предупреждения Qt) — только если тест упал
    QT_QPA_PLATFORM=offscreen %{python3} "$t" > test.log 2>&1 || { echo "FAIL: $t"; tail -n 30 test.log; exit 1; }
done

%files
%license README.md
%doc CHANGELOG.md
%{appdir}/
%{_bindir}/tclinux
%{_datadir}/applications/tclinux.desktop
%{_datadir}/icons/hicolor/scalable/apps/tclinux.svg

%changelog
* %{tcl_date} TCLinux build script - %{version}-1
- См. CHANGELOG.md
