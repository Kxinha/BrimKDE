#!/usr/bin/env bash
# Install the shared Brim payload into an empty package root.
set -euo pipefail
src=$(cd "$(dirname "$0")/.." && pwd)
root=${1:?Provide a package staging directory}
mkdir -p "$root/usr/lib/brim" "$root/usr/bin" "$root/usr/share/applications"
tar -C "$src" --exclude=__pycache__ --exclude='*.pyc' -cf - brim |
  tar --no-same-owner -C "$root/usr/lib/brim" -xf -
cat > "$root/usr/bin/brim" <<'LAUNCH'
#!/usr/bin/python3 -IB
import sys
sys.path.insert(0, "/usr/lib/brim")
from brim.app import main
sys.exit(main())
LAUNCH
chmod 755 "$root/usr/bin/brim"
sed 's|BRIM_EXEC|/usr/bin/brim|' "$src/data/brim.desktop" > "$root/usr/share/applications/brim.desktop"
install -Dm644 "$src/data/icons/brim.svg" "$root/usr/share/icons/hicolor/scalable/apps/brim.svg"
