#!/bin/zsh
set -euo pipefail

project_dir="${0:A:h}"
delivery_dir="${project_dir:h}"
venv_dir="${VIZ_VENV:-$HOME/.venvs/Viz}"          # kept outside this folder, which Box syncs
build_dir="${VIZ_BUILD_DIR:-$HOME/Library/Caches/Viz build}"
app_path="$delivery_dir/Viz.app"

if [[ ! -x "$venv_dir/bin/python" ]]; then
  if command -v python3.12 >/dev/null 2>&1; then
    builder_python="$(command -v python3.12)"
  elif [[ -x /opt/anaconda3/bin/python3.12 ]]; then
    builder_python=/opt/anaconda3/bin/python3.12
  else
    print -u2 'Python 3.12 is required to build Viz.'
    exit 1
  fi
  "$builder_python" -m venv "$venv_dir"
  "$venv_dir/bin/python" -m pip install -r "$project_dir/requirements.txt"
  "$venv_dir/bin/python" -m pip install --no-deps finnpy==2.0.0
fi

mkdir -p "$build_dir"
mkdir -p "$build_dir/source-package"
"$venv_dir/bin/python" - "$project_dir" "$build_dir/source-package/Viz-Source.zip" <<'PY'
from pathlib import Path
import sys
sys.path.insert(0, str(Path(sys.argv[1]) / 'App'))
from review_sharing import source_archive
Path(sys.argv[2]).write_bytes(source_archive(sys.argv[1]))
PY
export PYINSTALLER_CONFIG_DIR="$build_dir/pyinstaller-config"
"$venv_dir/bin/python" -m PyInstaller \
  --noconfirm --onedir --windowed --target-arch arm64 \
  --name 'Viz' \
  --osx-bundle-identifier 'local.intraop.viz' \
  --distpath "$build_dir/dist" \
  --workpath "$build_dir/work" \
  --specpath "$build_dir" \
  --paths "$project_dir/App" \
  --add-data "$build_dir/source-package:project_source" \
  "$project_dir/App/viz.py"

real_app="$build_dir/dist/Viz.app"
version() {
  /usr/libexec/PlistBuddy -c 'Set :CFBundleShortVersionString 3.16.0' "$1"
  /usr/libexec/PlistBuddy -c 'Add :CFBundleVersion string 100' "$1"
  /usr/libexec/PlistBuddy -c 'Add :LSMinimumSystemVersion string 14.4' "$1"  # what Qt needs
}
version "$real_app/Contents/Info.plist"
codesign --force --deep --sign - "$real_app"

# Box does not sync symbolic links, so the app that people open is a small starter with the real app zipped inside.
starter="$build_dir/starter/Viz.app"
rm -rf "$build_dir/starter"
mkdir -p "$starter/Contents/MacOS" "$starter/Contents/Resources"
cp "$real_app/Contents/Info.plist" "$starter/Contents/"
cp "$real_app/Contents/Resources/icon-windowed.icns" "$starter/Contents/Resources/"
ditto -c -k --norsrc --noextattr --keepParent "$real_app" "$starter/Contents/Resources/app.zip"
build_id="3.16.0-$(shasum -a 256 "$starter/Contents/Resources/app.zip" | cut -c1-12)"
clang -O2 -Wall -arch arm64 -mmacosx-version-min=11.0 -framework CoreFoundation \
  -DVIZ_BUILD="\"$build_id\"" -o "$starter/Contents/MacOS/Viz" "$project_dir/App/starter.c"
codesign --force --sign - "$starter"

if [[ -e "$app_path" ]]; then
  rm -rf "$app_path"
fi
ditto "$starter" "$app_path"
rm -rf "$build_dir/dist" "$build_dir/starter"
print "Built $app_path"
